import { requestRecordingPermissionsAsync, setAudioModeAsync } from 'expo-audio';
import { MESSAGES } from './flow';
import { clipRecorder, clipSize, removeClip, SPEECH_RECORDING } from './recorder';

jest.mock('expo-audio', () => ({
  AudioQuality: { MEDIUM: 64 },
  IOSOutputFormat: { MPEG4AAC: 'aac ' },
  requestRecordingPermissionsAsync: jest.fn(async () => ({ granted: true })),
  setAudioModeAsync: jest.fn(async () => undefined),
  useAudioRecorder: jest.fn(),
}));

const mockFiles = new Map<string, number>();
jest.mock('expo-file-system', () => ({
  File: class {
    uri: string;
    constructor(uri: string) {
      this.uri = uri;
    }
    get exists() {
      return mockFiles.has(this.uri);
    }
    get size() {
      return mockFiles.get(this.uri) ?? 0;
    }
    delete() {
      if (!mockFiles.has(this.uri)) throw new Error('missing');
      mockFiles.delete(this.uri);
    }
  },
}));

const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};

function fakeRecorder() {
  const calls: string[] = [];
  const rec = {
    uri: null as string | null,
    prepareToRecordAsync: jest.fn(async () => void calls.push('prepare')),
    record: jest.fn(() => {
      calls.push('record');
      rec.uri = 'file:///cache/rec.m4a';
      mockFiles.set(rec.uri, 0);
    }),
    stop: jest.fn(async () => {
      calls.push('stop');
      if (rec.uri) mockFiles.set(rec.uri, 4096);
    }),
  };
  return { rec, calls };
}

beforeEach(() => {
  mockFiles.clear();
  (requestRecordingPermissionsAsync as jest.Mock).mockResolvedValue({ granted: true });
  (setAudioModeAsync as jest.Mock).mockClear();
});

test('the clip is mono AAC in an .m4a at a speech bitrate', () => {
  expect(SPEECH_RECORDING).toMatchObject({ extension: '.m4a', numberOfChannels: 1, bitRate: 32000 });
  expect(SPEECH_RECORDING.android).toEqual({ outputFormat: 'mpeg4', audioEncoder: 'aac' });
});

test('start asks for the microphone, enters recording mode, prepares and records', async () => {
  const { rec, calls } = fakeRecorder();
  await clipRecorder(rec).start();
  expect(setAudioModeAsync).toHaveBeenCalledWith({ allowsRecording: true, playsInSilentMode: true });
  expect(calls).toEqual(['prepare', 'record']);
});

test('a refused microphone says where to allow it and records nothing', async () => {
  (requestRecordingPermissionsAsync as jest.Mock).mockResolvedValue({ granted: false });
  const { rec, calls } = fakeRecorder();
  await expect(clipRecorder(rec).start()).rejects.toThrow(MESSAGES.micRefused);
  expect(calls).toEqual([]);
});

test('stop returns the file and its size from the file system, and leaves recording mode', async () => {
  const { rec } = fakeRecorder();
  const r = clipRecorder(rec);
  await r.start();
  await expect(r.stop()).resolves.toEqual({ uri: 'file:///cache/rec.m4a', size: 4096 });
  expect(setAudioModeAsync).toHaveBeenLastCalledWith({ allowsRecording: false });
});

test('discard stops and deletes the file', async () => {
  const { rec } = fakeRecorder();
  const r = clipRecorder(rec);
  await r.start();
  r.discard();
  await flush();
  expect(rec.stop).toHaveBeenCalled();
  expect(mockFiles.size).toBe(0);
});

test('removeClip and clipSize tolerate a missing file', () => {
  expect(() => removeClip('file:///gone.m4a')).not.toThrow();
  expect(clipSize('file:///gone.m4a')).toBe(0);
});

test('a stop the phone refuses is the recorder\'s own failure, not a network one', async () => {
  const { rec } = fakeRecorder();
  const r = clipRecorder(rec);
  await r.start();
  rec.stop.mockRejectedValueOnce(new Error('native stop failed'));
  await expect(r.stop()).rejects.toThrow(MESSAGES.nothingRecorded);
});
