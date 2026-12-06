import {
  AudioQuality,
  IOSOutputFormat,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
  type AudioRecorder,
  type RecordingOptions,
} from 'expo-audio';
import { File } from 'expo-file-system';
import { useMemo } from 'react';
import { MESSAGES, VoiceError, type ClipRecorder } from './flow';

/** AAC in an .m4a, mono, 16 kHz at 32 kbit/s: plenty for speech, about 1.2 MB for the full 5:00. */
export const SPEECH_RECORDING: RecordingOptions = {
  extension: '.m4a',
  sampleRate: 16000,
  numberOfChannels: 1,
  bitRate: 32000,
  android: { outputFormat: 'mpeg4', audioEncoder: 'aac' },
  ios: {
    outputFormat: IOSOutputFormat.MPEG4AAC,
    audioQuality: AudioQuality.MEDIUM,
    linearPCMBitDepth: 16,
    linearPCMIsBigEndian: false,
    linearPCMIsFloat: false,
  },
  web: { mimeType: 'audio/mp4', bitsPerSecond: 32000 },
};

/** Deletes a temporary clip; one already gone is fine. */
export function removeClip(uri: string): void {
  try {
    const file = new File(uri);
    if (file.exists) file.delete();
  } catch {
    // nothing to delete
  }
}

/** Bytes on disk, from the file system (0 when the file is missing or unreadable). */
export function clipSize(uri: string): number {
  try {
    return new File(uri).size ?? 0;
  } catch {
    return 0;
  }
}

/** Recording mode only while recording: left on, it keeps the phone's audio session in record mode. */
const leaveRecordingMode = () => setAudioModeAsync({ allowsRecording: false }).catch(() => undefined);

type Recorderish = Pick<AudioRecorder, 'prepareToRecordAsync' | 'record' | 'stop' | 'uri'>;

/** The flow's ClipRecorder over one expo-audio recorder. */
export function clipRecorder(rec: Recorderish): ClipRecorder {
  return {
    start: async () => {
      const permission = await requestRecordingPermissionsAsync();
      if (!permission.granted) throw new VoiceError(MESSAGES.micRefused);
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      try {
        await rec.prepareToRecordAsync();
        rec.record();
      } catch (e) {
        void leaveRecordingMode();
        throw e;
      }
    },
    stop: async () => {
      try {
        await rec.stop();
      } catch {
        // The phone's own failure, not the network's: say so in the recorder's words.
        throw new VoiceError(MESSAGES.nothingRecorded);
      } finally {
        void leaveRecordingMode();
      }
      const uri = rec.uri;
      if (!uri) throw new VoiceError(MESSAGES.nothingRecorded);
      return { uri, size: clipSize(uri) };
    },
    discard: () => {
      rec
        .stop()
        .catch(() => undefined)
        .then(() => {
          void leaveRecordingMode();
          if (rec.uri) removeClip(rec.uri);
        });
    },
  };
}

/** The screen's recorder (expo-audio releases it when the screen goes away). */
export function useClipRecorder(): ClipRecorder {
  const rec = useAudioRecorder(SPEECH_RECORDING);
  return useMemo(() => clipRecorder(rec), [rec]);
}
