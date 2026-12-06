import * as SecureStore from 'expo-secure-store';
import { SEEN_KEY, stopCountsPolling, useCounts } from './counts';
import { stopOperatorPolling } from './operator';
import { initialSuperStatus, stopSuperPolling, useSuperStatus } from './superStatus';
import { useUi } from './ui';
import { resetUnlock } from '@/unlock';
import { WORKFLOW_KEY, useWorkflows } from './workflows';

/** Sign-out (and any return to the gate): stops every poller, puts the stores back to their start
 * and forgets what was remembered about this server (chosen workflow, files seen). */
export async function resetStores(): Promise<void> {
  stopSuperPolling();
  resetUnlock();
  stopOperatorPolling();
  stopCountsPolling();
  useWorkflows.setState({ list: [], slug: null });
  useCounts.setState({ proposals: 0, tickets: 0, filesNew: false, seen: null, newest: {} });
  useSuperStatus.setState(initialSuperStatus);
  useUi.setState({ superOpen: false });
  await Promise.all(
    [WORKFLOW_KEY, SEEN_KEY].map((k) => SecureStore.deleteItemAsync(k).catch(() => undefined)),
  );
}
