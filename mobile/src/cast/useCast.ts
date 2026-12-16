import Constants from 'expo-constants';
import { activateKeepAwakeAsync, deactivateKeepAwake } from 'expo-keep-awake';
import { useEffect, useState } from 'react';
import { useCastSession, type CastChannel } from 'react-native-google-cast';
import { api, socketUrl } from '@/api';
import { usePrefs } from '@/stores/prefs';
import { useWorkflows } from '@/stores/workflows';
import { chooseMode, CONTROL_V, DirectLink, onTvMessage } from './mode';
import { Relay, type TvToken, type WebSocketLike } from './relay';

/** The channel the TV page listens on; every message on it is a JSON string. */
export const CAST_NAMESPACE = 'urn:x-cast:dev.teamai.tv';

/** The receiver this build casts to (app.config.js puts it in `extra`); empty until the owner registers one. */
export function castAppId(): string {
  const id = (Constants.expoConfig?.extra as { castReceiverAppId?: unknown } | undefined)?.castReceiverAppId;
  return typeof id === 'string' ? id : '';
}

// Not under /api/tv/: that prefix is what the owner's proxy may expose to a TV; issuing is the owner's.
const issue = (slug: string) => api<TvToken>('/api/cast/token', { method: 'POST', json: { slug } });
const revoke = (token: string) => api<void>('/api/cast/token', { method: 'DELETE', json: { token } });

type SocketCtor = new (url: string, protocols: undefined, opts: { headers: Record<string, string> }) => WebSocketLike;

function open(path: string): WebSocketLike {
  const { url, headers } = socketUrl(path, { ownerToken: false });
  return new (WebSocket as unknown as SocketCtor)(url, undefined, { headers });
}

type CastMode = 'direct' | 'relay' | null;

/** The keep-awake tag for relaying: the relay runs in the app, so a locked phone would stop the TV. */
const KEEP_AWAKE_TAG = 'tv-relay';

/** One Cast session: tells the TV how it gets the feed (direct or relay), follows the picked workflow and
 * drops to the relay when the TV cannot reach TeamAI itself. */
class CastLink {
  private _mode: CastMode = null;
  private slug: string | null = null;
  private refusals = 0;
  /** Direct tokens the TV reported refused since the last good one (a renewal or a new workflow). */
  private directRefusals = 0;
  private ended = false;
  private outbox: Promise<void> = Promise.resolve();
  private relay: Relay;
  private direct: DirectLink;

  constructor(
    private channel: CastChannel,
    private onMode: (mode: CastMode) => void = () => {},
  ) {
    const send = (json: string) => this.send(json);
    this.relay = new Relay({
      send: (json) => {
        this.refusals = 0; // the feed is flowing
        send(json);
      },
      open,
      issue,
      revoke,
      onRefused: () => void this.refused(),
    });
    this.direct = new DirectLink({ send, issue, revoke, onRenewed: () => (this.directRefusals = 0) });
  }

  private get mode(): CastMode {
    return this._mode;
  }

  /** How the TV gets its feed; the hook keeps the screen on while it is the relay. */
  private set mode(mode: CastMode) {
    if (mode === this._mode) return;
    this._mode = mode;
    this.onMode(mode);
  }

  /** Starts on the first workflow, switches on every later one. */
  async show(slug: string): Promise<void> {
    if (this.ended || slug === this.slug) return;
    const first = this.slug === null;
    this.slug = slug;
    this.directRefusals = 0;
    try {
      if (!first) {
        if (this.mode !== 'direct') return void (await this.relay.switchTo(slug));
        try {
          await this.direct.switchTo(slug);
        } catch (e) {
          // no token for the new workflow: the TV would go on showing the old one, so the relay takes over
          console.warn('Cast: could not switch the TV, moving to the relay', e);
          await this.toRelay();
        }
        return;
      }
      const chosen = chooseMode(usePrefs.getState().tvAddress);
      if (chosen.mode === 'direct') {
        this.mode = 'direct';
        await this.direct.start(slug, chosen.base);
      } else {
        await this.toRelay();
      }
    } catch (e) {
      console.warn('Cast: could not start the TV feed', e);
    }
  }

  onMessage(data: unknown): void {
    const toRelay = () => void this.toRelay().catch((e) => console.warn('Cast: could not start the relay', e));
    onTvMessage(data, {
      directFailed: () => {
        if (this.mode === 'direct') toRelay();
      },
      directRefused: () => {
        if (this.mode !== 'direct' || !this.slug) return;
        if (++this.directRefusals > 1) return toRelay(); // refused twice in a row: the relay goes on without it
        void this.direct.switchTo(this.slug).catch((e) => {
          // the TV reports a refusal once, so no second one would come: the relay takes over now
          console.warn('Cast: could not renew the TV token, moving to the relay', e);
          toRelay();
        });
      },
    });
  }

  async stop(): Promise<void> {
    this.ended = true;
    this.mode = null;
    await Promise.all([this.direct.stop(), this.relay.stop()]);
  }

  private async toRelay() {
    if (this.ended || !this.slug) return;
    this.mode = 'relay';
    await this.direct.stop();
    this.send(JSON.stringify({ type: 'relay', v: CONTROL_V }));
    await this.relay.start(this.slug);
  }

  /** The backend closed the relay socket with 4401: one fresh token, unless the last one was refused too. */
  private async refused() {
    if (this.ended || this.mode !== 'relay' || !this.slug) return;
    if (++this.refusals > 1) {
      console.warn('Cast: the TV token was refused twice in a row; the relay has stopped');
      return;
    }
    try {
      await this.relay.start(this.slug);
    } catch (e) {
      console.warn('Cast: could not restart the relay', e);
    }
  }

  /** One message at a time, in order. A snapshot is a burst of ~60 KB chunks: handed to the Cast SDK all at
   * once, they never reached the TV. A failed one is logged and the next still goes. */
  private send(json: string) {
    if (this.ended) return;
    this.outbox = this.outbox.then(async () => {
      if (this.ended) return;
      try {
        await this.channel.sendMessage(json);
      } catch (e) {
        if (!this.ended) console.warn('Cast: a message to the TV was not sent', e);
      }
    });
  }
}

/** Casting the picked workflow's canvas to a TV. `available` is false when this build has no receiver
 * (the Cast button is hidden); `casting` while a session is connected and the TV is being fed. */
export function useCast(): { available: boolean; casting: boolean } {
  const available = castAppId() !== '';
  // A locked iPhone suspends the session; keep it, so a direct TV goes on by itself and the relay picks up on return.
  const session = useCastSession({ ignoreSessionUpdatesInBackground: true });
  const slug = useWorkflows((s) => s.slug);
  const [link, setLink] = useState<CastLink | null>(null);
  const [mode, setMode] = useState<CastMode>(null);

  useEffect(() => {
    if (!available || !session) return;
    let live = true;
    let channel: CastChannel | null = null;
    let made: CastLink | null = null;
    session
      .addChannel(CAST_NAMESPACE)
      .then((c) => {
        if (!live) return void c.remove().catch(() => undefined);
        channel = c;
        made = new CastLink(c, (m) => live && setMode(m));
        const current = made;
        c.onMessage((m) => current.onMessage(m));
        setLink(current);
      })
      .catch((e) => console.warn('Cast: could not open the TV channel', e));
    return () => {
      live = false;
      void made?.stop();
      void channel?.remove().catch(() => undefined);
      setLink(null);
      setMode(null);
    };
  }, [available, session]);

  // Only while relaying: a direct TV fetches the feed itself and goes on with the phone locked.
  useEffect(() => {
    if (mode !== 'relay') return;
    void activateKeepAwakeAsync(KEEP_AWAKE_TAG).catch(() => undefined);
    return () => void deactivateKeepAwake(KEEP_AWAKE_TAG).catch(() => undefined);
  }, [mode]);

  useEffect(() => {
    if (link && slug) void link.show(slug);
  }, [link, slug]);

  return { available, casting: link !== null };
}
