import { useSyncExternalStore } from 'react';
import { api } from '@/api';
import { reportFailure } from '@/authSignal';
import { usePrefs } from '@/stores/prefs';
import { useWaits } from '@/stores/waits';
import { ensureUnlock, lapsed } from '@/unlock';
import { createVoiceFlow, VoiceError, MESSAGES, type ClipRecorder, type VoiceState } from './flow';
import { removeClip } from './recorder';
import { onMachine, onPhone } from './transcribe';

// The app's one voice flow, shared by the record button and the review sheet, with its real side effects.

let bound: ClipRecorder | null = null;

/** The record button lends the flow its screen's recorder while it is mounted. Returns the unbind. */
export function bindRecorder(r: ClipRecorder): () => void {
  bound = r;
  return () => {
    if (bound === r) bound = null;
  };
}

const recorder: ClipRecorder = {
  start: () => (bound ? bound.start() : Promise.reject(new VoiceError(MESSAGES.nothingRecorded))),
  stop: () => (bound ? bound.stop() : Promise.reject(new VoiceError(MESSAGES.nothingRecorded))),
  discard: () => bound?.discard(),
};

export const voice = createVoiceFlow({
  mode: () => usePrefs.getState().transcribeOn,
  language: () => usePrefs.getState().phoneLanguage,
  recorder,
  phone: onPhone,
  transcribe: onMachine,
  remove: removeClip,
  toCard: (text) => useWaits.getState().appendDraft(text),
  post: (path, json, opts) => api(path, { method: 'POST', json, unlock: opts?.unlock }),
  unlock: { ensure: ensureUnlock, lapsed },
  now: () => Date.now(),
  later: (fn, ms) => {
    const id = setTimeout(fn, ms);
    return () => clearTimeout(id);
  },
  failed: reportFailure,
});

export function useVoice(): VoiceState {
  return useSyncExternalStore(voice.subscribe, voice.get);
}
