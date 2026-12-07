import { File } from 'expo-file-system';
import { ExpoSpeechRecognitionModule } from 'expo-speech-recognition';
import { api, TRANSCRIBE_TIMEOUT_MS } from '@/api';
import { MESSAGES, VoiceError, type PhoneLanguage, type PhoneRecognizer } from './flow';

/** On my machine: the clip goes to TeamAI's backend, which transcribes it and sends nothing on until Send. */
export async function onMachine(uri: string): Promise<string> {
  const form = new FormData();
  // The fetch in Expo SDK 57 (expo/fetch) builds the multipart body itself and refuses React Native's
  // { uri, name, type } file shape; it takes a part that has bytes(), and reads its name and type for the
  // part's headers. The backend accepts .m4a / audio/mp4.
  const clip = new File(uri);
  form.append('audio', { bytes: () => clip.bytes(), name: 'clip.m4a', type: 'audio/mp4' } as unknown as Blob);
  const answer = await api<{ text: string }>('/api/voice/transcribe', { method: 'POST', body: form, timeoutMs: TRANSCRIBE_TIMEOUT_MS });
  return answer.text ?? '';
}

/** How long stop() waits for the recogniser's `end` before keeping what it has. */
const END_WAIT_MS = 8000;

/** Errors that mean "nothing was said", not a failure. */
const SILENT = new Set(['no-speech', 'speech-timeout', 'aborted']);

function errorFor(code: string): VoiceError | null {
  if (SILENT.has(code)) return null;
  if (code === 'not-allowed') return new VoiceError(MESSAGES.micRefused);
  if (code === 'service-not-allowed' || code === 'language-not-supported') return new VoiceError(MESSAGES.noRecognizer);
  return new VoiceError(MESSAGES.couldNotTranscribe);
}

/** On this phone: the phone's own speech recognition listens live; no file is kept and nothing is sent to
 * TeamAI until Send (the phone's speech service may send the audio to Apple's or Google's servers). One
 * recogniser per recording. */
export function onPhone(language: PhoneLanguage): PhoneRecognizer {
  const finals: string[] = [];
  let partial = '';
  let failure: VoiceError | null = null;
  let ended = false;
  let onEnd: (() => void) | null = null;
  // The flow's hook for an end nobody asked for: told once, on the end or on a real error.
  let endedHook: (() => void) | null = null;
  let told = false;
  const tell = () => {
    if (told) return;
    told = true;
    endedHook?.();
  };
  let subs: Array<{ remove(): void }> = [];

  const detach = () => {
    subs.forEach((s) => s.remove());
    subs = [];
  };
  const finish = () => {
    ended = true;
    onEnd?.();
    tell();
  };
  const heard = () => [...finals, partial].map((s) => s.trim()).filter(Boolean).join(' ');

  return {
    onEnded: (fn) => {
      endedHook = fn;
    },
    available: async () => {
      try {
        return ExpoSpeechRecognitionModule.isRecognitionAvailable();
      } catch {
        return false;
      }
    },
    start: async () => {
      const permission = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
      if (!permission.granted) throw new VoiceError(MESSAGES.micRefused);
      subs = [
        // Android's continuous mode gives each segment its own final result; iOS gives one cumulative
        // final at the end. Keeping every final plus the last partial covers both.
        ExpoSpeechRecognitionModule.addListener('result', (e) => {
          const transcript = e.results[0]?.transcript ?? '';
          if (e.isFinal) {
            finals.push(transcript);
            partial = '';
          } else {
            partial = transcript;
          }
        }),
        ExpoSpeechRecognitionModule.addListener('error', (e) => {
          failure = failure ?? errorFor(e.error);
          if (failure) tell(); // shown at once, not only when the owner stops
        }),
        ExpoSpeechRecognitionModule.addListener('end', finish),
      ];
      ExpoSpeechRecognitionModule.start({ lang: language, interimResults: true, continuous: true, addsPunctuation: true });
    },
    stop: () =>
      new Promise<string>((resolve, reject) => {
        let timer: ReturnType<typeof setTimeout> | null = null;
        const settle = () => {
          if (timer) clearTimeout(timer);
          onEnd = null;
          detach();
          if (failure) reject(failure);
          else resolve(heard());
        };
        if (ended) return settle();
        if (failure) {
          // It failed and has not ended: stop it listening and give the error now.
          try {
            ExpoSpeechRecognitionModule.abort();
          } catch {
            // already stopped
          }
          return settle();
        }
        onEnd = settle;
        timer = setTimeout(() => {
          timer = null;
          settle();
          try {
            ExpoSpeechRecognitionModule.abort(); // it never ended: do not leave it listening
          } catch {
            // already stopped
          }
        }, END_WAIT_MS);
        try {
          ExpoSpeechRecognitionModule.stop();
        } catch {
          settle();
        }
      }),
    abort: () => {
      detach();
      try {
        ExpoSpeechRecognitionModule.abort();
      } catch {
        // already stopped
      }
    },
  };
}
