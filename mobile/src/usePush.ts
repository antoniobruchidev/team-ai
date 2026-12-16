import Constants from 'expo-constants';
import * as Notifications from 'expo-notifications';
import { useRouter } from 'expo-router';
import { useEffect } from 'react';
import { AppState, Platform } from 'react-native';
import { api } from '@/api';
import { NOTIFICATIONS_OFF, projectId, pushAvailable, shouldShow, tapTarget } from '@/push';
import { useWaits } from '@/stores/waits';
import { useWorkflows } from '@/stores/workflows';

/** The Expo push token registered with TeamAI in this session: what sign-out takes back. */
let registered: string | null = null;

const extra = () => Constants.expoConfig?.extra;
export const canPush = (): boolean => pushAvailable(extra(), Platform.OS);

/** Gets this phone's Expo token and tells TeamAI. Only when permission is already granted. */
async function register(): Promise<void> {
  const id = projectId(extra());
  if (!id) return;
  const token = (await Notifications.getExpoPushTokenAsync({ projectId: id })).data;
  await api('/api/push/tokens', { method: 'POST', json: { token } });
  registered = token;
}

async function granted(): Promise<boolean> {
  return (await Notifications.getPermissionsAsync()).granted;
}

/** Takes this session's token back from TeamAI (sign-out). Nothing to do when none was registered. */
export async function removeToken(): Promise<void> {
  const token = registered;
  if (!token) return;
  registered = null;
  await api('/api/push/tokens/remove', { method: 'POST', json: { token } });
}

/** Turns a workflow's notifications on or off. Turning on asks for permission first; when it is refused the
 * switch stays off and `notice` says why. */
export async function enableNotify(slug: string, on: boolean): Promise<{ on: boolean; notice: string | null }> {
  if (on) {
    let ok = await granted();
    if (!ok) ok = (await Notifications.requestPermissionsAsync()).granted;
    if (!ok) return { on: false, notice: NOTIFICATIONS_OFF };
    if (!registered) await register();
  }
  const res = await api<{ on: boolean }>(`/api/workflows/${encodeURIComponent(slug)}/notify`, {
    method: 'PUT',
    json: { on },
  });
  return { on: res.on, notice: null };
}

/** Which workflows the owner gets notifications for. */
export async function notifyList(): Promise<string[]> {
  return (await api<{ on: string[] }>('/api/push/notify')).on;
}

/** Mounted once while signed in: the notification handler, the Android channel, this phone's token (when
 * permission is already granted) and what a tap on a notification does. */
export function usePush(active: boolean): void {
  const router = useRouter();
  useEffect(() => {
    if (!active || !canPush()) return;
    let live = true;

    Notifications.setNotificationHandler({
      handleNotification: async (n) => {
        const show = shouldShow(n.request.content.data, AppState.currentState === 'active', useWorkflows.getState().slug);
        return { shouldShowBanner: show, shouldShowList: show, shouldPlaySound: show, shouldSetBadge: false };
      },
    });

    const open = async (data: unknown) => {
      const target = tapTarget(data);
      if (!target) return;
      if (!useWorkflows.getState().list.some((w) => w.slug === target.slug)) await useWorkflows.getState().load();
      await useWorkflows.getState().pick(target.slug);
      useWaits.getState().reveal();
      router.navigate('/');
    };

    void (async () => {
      try {
        if (Platform.OS === 'android') {
          await Notifications.setNotificationChannelAsync('waits', {
            name: 'Waiting for you',
            importance: Notifications.AndroidImportance.HIGH,
          });
        }
        if (live && (await granted())) await register();
      } catch {
        // no token this time: a switch turned on tries again
      }
      const last = await Notifications.getLastNotificationResponseAsync();
      if (live && last) await open(last.notification.request.content.data);
    })();

    const sub = Notifications.addNotificationResponseReceivedListener((r) => {
      void open(r.notification.request.content.data);
    });
    return () => {
      live = false;
      sub.remove();
    };
  }, [active, router]);
}
