// The message flow as a pure state machine: idle → recording → transcribing → review(text) → sending → idle,
// with error(message). Typing goes from idle straight to review, the one draft typed and heard text share. Every side effect is injected (recorder, recogniser, transcriber, sender, unlock,
// clock), so nothing here imports React or Expo.

/** A waiting Human input: `key` is its wait's, so a text never answers another one. */
export type AnswerTarget = { kind: 'answer'; key: string; name: string; json: boolean };
export type Target = { kind: 'operator'; slug: string } | { kind: 'super' } | AnswerTarget;
export type Mode = 'phone' | 'machine';
export type PhoneLanguage = 'it-IT' | 'en-US';

export type VoiceState =
  | { kind: 'idle'; notice: string | null }
  | { kind: 'recording'; target: Target; startedAt: number }
  | { kind: 'transcribing'; target: Target }
  /** The draft; `error` is why its last send failed. */
  | { kind: 'review'; target: Target; text: string; error?: string }
  | { kind: 'sending'; target: Target; text: string }
  | { kind: 'error'; message: string };

export const MAX_RECORDING_MS = 5 * 60 * 1000;
export const MAX_CLIP_BYTES = 10 * 1024 * 1024;
export const NOTICE_MS = 3000;
/** An error line goes by itself after this long (a tap dismisses it sooner). */
export const ERROR_MS = 8000;

export const MESSAGES = {
  operatorNotRunning: 'The Operator is not running',
  superNotRunning: 'The super-operator is not running',
  stillWorking: 'Still working on the last clip',
  clipTooLong: 'The clip is too long',
  messageTooLong: 'The message is too long',
  formatRefused: "This phone's recording format was refused",
  nothingToSend: 'Nothing to send',
  couldNotTranscribe: 'Could not transcribe',
  cannotReach: 'Cannot reach TeamAI',
  micRefused: "Allow the microphone in the phone's settings",
  noRecognizer: 'This phone has no speech recognition: switch to On my machine in Settings',
  noLongerWaiting: 'This node is no longer waiting for that answer: nothing was sent',
  nothingHeard: 'Nothing was heard',
  nothingRecorded: 'Nothing was recorded',
  mayHaveArrived: 'No answer from TeamAI: it may have arrived. Check the session before sending again.',
} as const;

/** A failure whose message is already the sentence the owner sees. */
export class VoiceError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'VoiceError';
  }
}

export interface Clip {
  uri: string;
  /** Bytes, read from the file system. */
  size: number;
}

/** Records a clip to a file (on-machine mode). `start` throws a VoiceError when the microphone is refused. */
export interface ClipRecorder {
  start(): Promise<void>;
  stop(): Promise<Clip>;
  /** Stops and deletes a recording in progress. */
  discard(): void;
}

/** The phone's own recogniser (on-phone mode): no file, and nothing goes to TeamAI until Send (the phone's
 * speech service may use Apple's or Google's servers). */
export interface PhoneRecognizer {
  available(): Promise<boolean>;
  /** `fn` runs once when recognition ends by itself (the iPhone stops server recognition after about a
   * minute) or fails, while nobody asked it to stop: then `stop()` gives the text heard so far, or the error. */
  onEnded(fn: () => void): void;
  start(): Promise<void>;
  /** The final text. */
  stop(): Promise<string>;
  /** Cancels without a result. */
  abort(): void;
}

export interface GestureAnswer {
  action: 'start' | 'stop';
  status: 'active' | 'stopped' | 'permission_required' | 'unavailable' | 'tracking_failed' | 'tracking_slow';
}

export interface FlowDeps {
  mode(): Mode;
  language(): PhoneLanguage;
  recorder: ClipRecorder;
  phone(language: PhoneLanguage): PhoneRecognizer;
  /** Clip in, text out (POST /api/voice/transcribe). */
  transcribe(uri: string): Promise<string>;
  /** Deletes a temporary clip. */
  remove(uri: string): void;
  /** Answers the waiting node; throws a VoiceError with the reason when it could not. */
  answer(target: AnswerTarget, text: string): Promise<void>;
  post(path: string, json: unknown, opts?: { unlock?: boolean }): Promise<unknown>;
  unlock: { ensure(reason?: string): Promise<boolean>; lapsed(): void };
  now(): number;
  /** Runs `fn` after `ms`; returns the cancel. */
  later(fn: () => void, ms: number): () => void;
  /** Every server failure goes here too (the sign-in gate looks at it). */
  failed?(e: unknown): void;
}

export interface VoiceFlow {
  get(): VoiceState;
  subscribe(fn: () => void): () => void;
  /** The record button: starts in idle or error (capturing `target`), stops while recording, else nothing. */
  tap(target: Target): void;
  /** The text box changed. The first character captures `target`; an emptied box is idle again. */
  edit(text: string, target: Target | null): void;
  send(): void;
  cancel(): void;
  /** The app or the screen was left: a recording in progress is stopped and thrown away. */
  leave(): void;
  /** Back to idle whatever is going on (sign-out); a send already in flight still lands on the server. */
  reset(): void;
  /** A tap on the error line: it goes (a draft stays). Nothing in any other state. */
  dismiss(): void;
}

type Stage = 'record' | 'transcribe' | 'operator' | 'super';

const statusOf = (e: unknown): number | null =>
  typeof e === 'object' && e !== null && typeof (e as { status?: unknown }).status === 'number'
    ? (e as { status: number }).status
    : null;

const sentence = (s: string) => (s ? s[0].toUpperCase() + s.slice(1) : s);

/** The owner's sentence for a failure at one stage of the flow. */
export function voiceMessage(e: unknown, stage: Stage): string {
  if (e instanceof VoiceError) return e.message;
  const status = statusOf(e);
  const own = e instanceof Error && e.message ? sentence(e.message) : null;
  if (status === null) {
    // No status after the recording stage means the request never got an answer. The phone's own
    // failures are VoiceErrors, and the fetch in use throws its own error class, not a TypeError.
    // A text that was already on its way may have been typed into the session: say so, as for a timeout.
    if (stage === 'operator' || stage === 'super') return MESSAGES.mayHaveArrived;
    if (stage === 'transcribe' || e instanceof TypeError) return MESSAGES.cannotReach;
    return own ?? MESSAGES.nothingRecorded;
  }
  if (stage === 'transcribe' || stage === 'record') {
    if (status === 409) return MESSAGES.stillWorking;
    if (status === 413) return MESSAGES.clipTooLong;
    if (status === 415) return MESSAGES.formatRefused;
    if (status === 502 || status === 504 || status === 422) return MESSAGES.couldNotTranscribe;
    return own ?? MESSAGES.couldNotTranscribe;
  }
  // The text may have been typed into the session already: it is never sent again by itself.
  if (status === 408) return MESSAGES.mayHaveArrived;
  const notRunning = stage === 'super' ? MESSAGES.superNotRunning : MESSAGES.operatorNotRunning;
  // A 409 can also be a gesture command's refusal, which carries its own sentence.
  if (status === 409 && (!own || /is not running/i.test(own))) return notRunning;
  if (status === 413) return MESSAGES.messageTooLong;
  if (status === 422) return MESSAGES.nothingToSend;
  return own ?? `Request failed (${status})`;
}

/** The line shown for a gesture command's outcome (wording from the web's Recorder). */
export function gestureOutcome(g: GestureAnswer): { ok: boolean; text: string } {
  if (g.action === 'start') {
    if (g.status === 'active') return { ok: true, text: "Gestures on: the computer's camera is tracking" };
    if (g.status === 'stopped') return { ok: false, text: 'Gestures were stopped before they started.' };
    if (g.status === 'permission_required')
      return { ok: false, text: "Allow the camera on the computer, in the browser's prompt or with Enable camera" };
    if (g.status === 'tracking_failed') return { ok: false, text: 'Hand tracking could not load on the computer' };
    if (g.status === 'tracking_slow')
      return { ok: false, text: 'Hand tracking is still loading on the computer: say it again in a moment' };
    return { ok: false, text: "The computer's camera is unavailable: check it and say it again" };
  }
  if (g.status === 'stopped') return { ok: true, text: "Gestures off: the computer's camera is released" };
  return { ok: false, text: 'Gestures may still be on: check the computer' };
}

/** What the password sheet says it is for, when sending to Super. */
const SUPER_REASON = 'to send to Super';

const isShellLocked = (e: unknown) =>
  statusOf(e) === 403 && (e as { code?: unknown }).code === 'shell_locked';

export function textPath(target: Exclude<Target, { kind: 'answer' }>): string {
  return target.kind === 'super' ? '/api/super/text' : `/api/workflows/${encodeURIComponent(target.slug)}/operator/text`;
}

export function createVoiceFlow(deps: FlowDeps): VoiceFlow {
  let state: VoiceState = { kind: 'idle', notice: null };
  const listeners = new Set<() => void>();
  /** Bumped whenever something is abandoned: an async result from an older generation is dropped. */
  let generation = 0;
  /** A start is asking for the microphone or the recogniser: taps wait for it. */
  let starting = false;
  let capture: { mode: 'machine' } | { mode: 'phone'; recognizer: PhoneRecognizer } | null = null;
  let cancelTimer: (() => void) | null = null;

  const clearTimer = () => {
    cancelTimer?.();
    cancelTimer = null;
  };
  const move = (next: VoiceState) => {
    state = next;
    listeners.forEach((fn) => fn());
  };
  const idle = () => {
    clearTimer();
    move({ kind: 'idle', notice: null });
  };
  const notice = (text: string) => {
    clearTimer();
    move({ kind: 'idle', notice: text });
    cancelTimer = deps.later(() => {
      cancelTimer = null;
      if (state.kind === 'idle' && state.notice === text) move({ kind: 'idle', notice: null });
    }, NOTICE_MS);
  };
  const fail = (message: string) => {
    clearTimer();
    const error: VoiceState = { kind: 'error', message };
    move(error);
    cancelTimer = deps.later(() => {
      cancelTimer = null;
      if (state === error) idle();
    }, ERROR_MS);
  };

  const dropCapture = () => {
    const c = capture;
    capture = null;
    if (!c) return;
    if (c.mode === 'machine') deps.recorder.discard();
    else c.recognizer.abort();
  };

  async function start(target: Target): Promise<void> {
    starting = true;
    clearTimer();
    const mine = ++generation;
    const mode = deps.mode();
    let recognizer: PhoneRecognizer | null = null;
    // Recognition that ends by itself (or fails) while recording is stopped as if the owner tapped, so the
    // clock does not run on while later speech is lost; an end before the recording shows is kept for then.
    let endedEarly = false;
    const ended = () => {
      if (mine !== generation) return;
      if (state.kind === 'recording' && capture?.mode === 'phone' && capture.recognizer === recognizer) void stop();
      else endedEarly = true;
    };
    try {
      if (mode === 'phone') {
        recognizer = deps.phone(deps.language());
        if (!(await recognizer.available())) throw new VoiceError(MESSAGES.noRecognizer);
        if (mine !== generation) return;
        recognizer.onEnded(ended);
        await recognizer.start();
      } else {
        await deps.recorder.start();
      }
    } catch (e) {
      if (mine === generation) fail(voiceMessage(e, 'record'));
      return;
    } finally {
      if (mine === generation) starting = false;
    }
    capture = recognizer ? { mode: 'phone', recognizer } : { mode: 'machine' };
    if (mine !== generation) {
      dropCapture(); // abandoned while the microphone was opening
      return;
    }
    move({ kind: 'recording', target, startedAt: deps.now() });
    if (endedEarly) {
      void stop();
      return;
    }
    cancelTimer = deps.later(() => {
      cancelTimer = null;
      if (mine === generation && state.kind === 'recording') void stop();
    }, MAX_RECORDING_MS);
  }

  async function stop(): Promise<void> {
    if (state.kind !== 'recording' || !capture) return;
    clearTimer();
    const { target } = state;
    const c = capture;
    capture = null;
    const mine = generation;
    move({ kind: 'transcribing', target });
    let text: string;
    try {
      if (c.mode === 'phone') {
        text = await c.recognizer.stop();
      } else {
        const clip = await deps.recorder.stop();
        try {
          if (clip.size <= 0) throw new VoiceError(MESSAGES.nothingRecorded);
          if (clip.size > MAX_CLIP_BYTES) throw new VoiceError(MESSAGES.clipTooLong);
          text = await deps.transcribe(clip.uri);
        } finally {
          deps.remove(clip.uri);
        }
      }
    } catch (e) {
      if (statusOf(e) !== null) deps.failed?.(e);
      if (mine === generation) fail(voiceMessage(e, 'transcribe'));
      return;
    }
    if (mine !== generation) return;
    text = text.trim();
    if (!text) notice(MESSAGES.nothingHeard);
    else move({ kind: 'review', target, text });
  }

  async function deliver(target: Target, text: string): Promise<'sent' | 'cancelled' | { gesture: GestureAnswer }> {
    if (target.kind === 'answer') {
      await deps.answer(target, text);
      return 'sent';
    }
    if (target.kind === 'operator') {
      const answer = (await deps.post(textPath(target), { text })) as { gesture?: GestureAnswer } | undefined;
      return answer?.gesture ? { gesture: answer.gesture } : 'sent';
    }
    if (!(await deps.unlock.ensure(SUPER_REASON))) return 'cancelled';
    try {
      await deps.post(textPath(target), { text }, { unlock: true });
    } catch (e) {
      if (!isShellLocked(e)) throw e;
      deps.unlock.lapsed();
      if (!(await deps.unlock.ensure(SUPER_REASON))) return 'cancelled';
      await deps.post(textPath(target), { text }, { unlock: true });
    }
    return 'sent';
  }

  async function send(): Promise<void> {
    if (state.kind !== 'review') return;
    const { target } = state;
    const text = state.text.trim();
    if (!text) return;
    const mine = generation;
    move({ kind: 'sending', target, text });
    try {
      const outcome = await deliver(target, text);
      if (mine !== generation) return;
      if (outcome === 'cancelled') move({ kind: 'review', target, text });
      else if (outcome === 'sent') idle();
      else {
        const g = gestureOutcome(outcome.gesture);
        if (g.ok) notice(g.text);
        else fail(g.text);
      }
    } catch (e) {
      deps.failed?.(e);
      // The text stays in the box: typing it again on a phone is work.
      if (mine === generation)
        move({ kind: 'review', target, text, error: voiceMessage(e, target.kind === 'answer' ? 'record' : target.kind) });
    }
  }

  return {
    get: () => state,
    subscribe(fn) {
      listeners.add(fn);
      return () => void listeners.delete(fn);
    },
    tap(target) {
      if (starting) return;
      if (state.kind === 'idle' || state.kind === 'error') void start(target);
      else if (state.kind === 'recording') void stop();
    },
    edit(text, target) {
      if (starting) return;
      if (state.kind === 'review') {
        if (text) move({ kind: 'review', target: state.target, text });
        else idle();
      } else if ((state.kind === 'idle' || state.kind === 'error') && target && text) {
        clearTimer();
        move({ kind: 'review', target, text });
      }
    },
    send: () => void send(),
    cancel() {
      if (state.kind === 'review') idle();
    },
    leave() {
      if (state.kind !== 'recording') return;
      generation += 1;
      dropCapture();
      idle();
    },
    reset() {
      generation += 1;
      starting = false;
      dropCapture();
      if (state.kind !== 'idle' || state.notice !== null) idle();
      else clearTimer();
    },
    dismiss() {
      if (state.kind === 'error') idle();
      else if (state.kind === 'review' && state.error) move({ kind: 'review', target: state.target, text: state.text });
    },
  };
}
