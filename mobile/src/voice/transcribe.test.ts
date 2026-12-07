import { api } from '@/api';
import { MESSAGES } from './flow';
import { onMachine, onPhone } from './transcribe';

jest.mock('@/api', () => ({ ...jest.requireActual('@/api'), api: jest.fn() }));

type Handler = (e: unknown) => void;
const mockHandlers = new Map<string, Set<Handler>>();
const mockModule = {
  isRecognitionAvailable: jest.fn(() => true),
  requestPermissionsAsync: jest.fn(async () => ({ granted: true })),
  start: jest.fn(),
  stop: jest.fn(),
  abort: jest.fn(),
  addListener: jest.fn((name: string, fn: Handler) => {
    if (!mockHandlers.has(name)) mockHandlers.set(name, new Set());
    mockHandlers.get(name)!.add(fn);
    return { remove: () => mockHandlers.get(name)!.delete(fn) };
  }),
};
// A getter: the factory runs when transcribe.ts is imported, before mockModule is assigned.
jest.mock('expo-speech-recognition', () => ({
  get ExpoSpeechRecognitionModule() {
    return mockModule;
  },
}));

const mockBytesOf: string[] = [];
jest.mock('expo-file-system', () => ({
  File: class {
    uri: string;
    constructor(uri: string) {
      this.uri = uri;
    }
    async bytes() {
      mockBytesOf.push(this.uri);
      return new Uint8Array([1, 2, 3]);
    }
  },
}));

const emit = (name: string, e: unknown = null) => mockHandlers.get(name)?.forEach((fn) => fn(e));
const result = (transcript: string, isFinal: boolean) => emit('result', { isFinal, results: [{ transcript }] });
const listeners = () => [...mockHandlers.values()].reduce((n, s) => n + s.size, 0);

beforeEach(() => {
  jest.useRealTimers();
  mockHandlers.clear();
  Object.values(mockModule).forEach((f) => (f as jest.Mock).mockClear());
  mockModule.isRecognitionAvailable.mockReturnValue(true);
  mockModule.requestPermissionsAsync.mockResolvedValue({ granted: true });
  (api as jest.Mock).mockReset();
});

test('onMachine uploads the clip as the multipart field audio and returns the text', async () => {
  (api as jest.Mock).mockResolvedValue({ text: 'ciao' });
  const append = jest.spyOn(FormData.prototype, 'append');
  await expect(onMachine('file:///cache/rec-1.m4a')).resolves.toBe('ciao');
  const [path, init] = (api as jest.Mock).mock.calls[0];
  expect(path).toBe('/api/voice/transcribe');
  expect(init.method).toBe('POST');
  expect(init.body).toBeInstanceOf(FormData);
  expect(init.timeoutMs).toBe(270_000); // the machine transcribes before it answers
  // The part carries the clip's bytes, a name and a type: the shape expo/fetch turns into a multipart
  // body. It must not be React Native's { uri } shape, which that fetch refuses before sending anything.
  expect(append.mock.calls).toHaveLength(1);
  const [field, part] = append.mock.calls[0] as unknown as [string, { bytes: () => Promise<Uint8Array>; name: string; type: string; uri?: string }];
  expect(field).toBe('audio');
  expect(part.name).toBe('clip.m4a');
  expect(part.type).toBe('audio/mp4');
  expect(part.uri).toBeUndefined();
  await expect(part.bytes()).resolves.toEqual(new Uint8Array([1, 2, 3]));
  expect(mockBytesOf).toEqual(['file:///cache/rec-1.m4a']);
  append.mockRestore();
});

test('onPhone: available follows the recogniser', async () => {
  await expect(onPhone('it-IT').available()).resolves.toBe(true);
  mockModule.isRecognitionAvailable.mockReturnValue(false);
  await expect(onPhone('it-IT').available()).resolves.toBe(false);
});

test('onPhone: start asks for permission, then listens continuously in the chosen language', async () => {
  const rec = onPhone('en-US');
  await rec.start();
  expect(mockModule.requestPermissionsAsync).toHaveBeenCalled();
  expect(mockModule.start).toHaveBeenCalledWith(expect.objectContaining({ lang: 'en-US', continuous: true, interimResults: true }));
});

test('onPhone: a refused permission says where to allow the microphone and never starts', async () => {
  mockModule.requestPermissionsAsync.mockResolvedValue({ granted: false });
  await expect(onPhone('it-IT').start()).rejects.toThrow(MESSAGES.micRefused);
  expect(mockModule.start).not.toHaveBeenCalled();
});

test('onPhone: stop gathers the final segments and the last partial, then removes its listeners', async () => {
  const rec = onPhone('it-IT');
  await rec.start();
  result('ciao', false);
  result('ciao a tutti', true);
  result('come', false);
  result('come state', false);
  const text = rec.stop();
  expect(mockModule.stop).toHaveBeenCalled();
  emit('end');
  await expect(text).resolves.toBe('ciao a tutti come state');
  expect(listeners()).toBe(0);
});

test('onPhone: no speech is empty text, not an error', async () => {
  const rec = onPhone('it-IT');
  await rec.start();
  emit('error', { error: 'no-speech', message: '' });
  const text = rec.stop();
  emit('end');
  await expect(text).resolves.toBe('');
});

test('onPhone: the recogniser refusing the language or service says there is none', async () => {
  const rec = onPhone('it-IT');
  await rec.start();
  emit('error', { error: 'language-not-supported', message: '' });
  emit('end');
  await expect(rec.stop()).rejects.toThrow(MESSAGES.noRecognizer);
});

test('onPhone: a permission error during recognition says where to allow the microphone', async () => {
  const rec = onPhone('it-IT');
  await rec.start();
  emit('error', { error: 'not-allowed', message: '' });
  emit('end');
  await expect(rec.stop()).rejects.toThrow(MESSAGES.micRefused);
});

test('onPhone: stop gives up waiting for the end after a while and keeps what it heard', async () => {
  jest.useFakeTimers();
  const rec = onPhone('it-IT');
  await rec.start();
  result('hello', true);
  const text = rec.stop();
  jest.advanceTimersByTime(10_000);
  await expect(text).resolves.toBe('hello');
});

test('onPhone: abort cancels and removes its listeners', async () => {
  const rec = onPhone('it-IT');
  await rec.start();
  rec.abort();
  expect(mockModule.abort).toHaveBeenCalled();
  expect(listeners()).toBe(0);
});

test('onPhone: onEnded hears the recogniser end by itself', async () => {
  const rec = onPhone('it-IT');
  const ended = jest.fn();
  rec.onEnded(ended);
  await rec.start();
  result('ciao', true);
  emit('end');
  expect(ended).toHaveBeenCalledTimes(1);
  await expect(rec.stop()).resolves.toBe('ciao');
  expect(mockModule.stop).not.toHaveBeenCalled(); // it had ended already
});

test('onPhone: a real error ends it at once, and stop gives the error without waiting for the end', async () => {
  jest.useFakeTimers();
  const rec = onPhone('it-IT');
  const ended = jest.fn();
  rec.onEnded(ended);
  await rec.start();
  emit('error', { error: 'network', message: '' });
  expect(ended).toHaveBeenCalledTimes(1);
  const p = rec.stop();
  await expect(p).rejects.toThrow(MESSAGES.couldNotTranscribe);
  expect(mockModule.abort).toHaveBeenCalled();
  expect(listeners()).toBe(0);
});

test('onPhone: a silent error is not an end by itself; the end that follows is', async () => {
  const rec = onPhone('it-IT');
  const ended = jest.fn();
  rec.onEnded(ended);
  await rec.start();
  emit('error', { error: 'no-speech', message: '' });
  expect(ended).not.toHaveBeenCalled();
  emit('end');
  expect(ended).toHaveBeenCalledTimes(1);
});
