import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { TextInput } from 'react-native';
import { api } from '@/api';
import { Composer } from './Composer';
import { useWaits } from '@/stores/waits';
import { waitKey, type Wait } from '@/waits';
import { MESSAGES, type Target } from './flow';
import { voice } from './voice';

// The message box with the real flow: only the recorder, the transcriber and the network are played.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

jest.mock('expo-router', () => ({ useFocusEffect: () => {} }));
jest.mock('@expo/vector-icons', () => ({ Ionicons: () => null }));
jest.mock('./recorder', () => {
  const clips = { start: async () => {}, stop: async () => ({ uri: 'clip', size: 9 }), discard: () => {} };
  return { useClipRecorder: () => clips, removeClip: () => {} };
});
jest.mock('./transcribe', () => ({ onMachine: async () => 'heard words', onPhone: () => null }));
jest.mock('@/api', () => ({ ...jest.requireActual('@/api'), api: jest.fn() }));
const mockApi = api as jest.Mock;

const op: Target = { kind: 'operator', slug: 'a' };
let renderer: ReactTestRenderer;
const show = (target: Target | null, superOpen = false) =>
  act(() => {
    renderer = create(<Composer target={target} superOpen={superOpen} />);
  });
const box = () => renderer.root.findByType(TextInput);
const button = (label: string) =>
  renderer.root.findAll((n: ReactTestInstance) => n.props.accessibilityLabel === label && typeof n.props.onPress === 'function')[0];
const press = (label: string) =>
  act(async () => {
    button(label)!.props.onPress();
    for (let i = 0; i < 20; i++) await Promise.resolve();
  });

beforeEach(() => mockApi.mockReset().mockResolvedValue({}));
afterEach(() => act(() => renderer.unmount()));

it('typing swaps the record button for Discard and Send, and sends what was typed', async () => {
  show(op);
  expect(button('Record')).toBeDefined();
  expect(button('Send')).toBeUndefined();
  act(() => box().props.onChangeText('how is it going?'));
  expect(button('Record')).toBeUndefined();
  expect(button('Discard')).toBeDefined();
  expect(box().props.value).toBe('how is it going?');
  await press('Send');
  expect(mockApi).toHaveBeenCalledWith('/api/workflows/a/operator/text', expect.objectContaining({ json: { text: 'how is it going?' } }));
  expect(box().props.value).toBe('');
  expect(button('Record')).toBeDefined();
});

it('a recording fills the box, which can be corrected or discarded', async () => {
  show(op);
  await press('Record');
  expect(box().props.placeholder).toBe('Recording 0:00');
  expect(box().props.editable).toBe(false);
  await press('Stop recording');
  expect(box().props.value).toBe('heard words');
  expect(box().props.editable).toBe(true);
  act(() => box().props.onChangeText('heard words, fixed'));
  expect(box().props.value).toBe('heard words, fixed');
  await press('Discard');
  expect(box().props.value).toBe('');
  expect(button('Record')).toBeDefined();
  expect(mockApi).not.toHaveBeenCalled();
});

describe('for a waiting Human input', () => {
  const wait = { run_id: 'r', node_id: 'n', name: 'Ask', type: 'human_input', prompt: '?', schema: { type: 'object' }, iteration: null, since: 1 } as unknown as Wait;
  const ask: Target = { kind: 'answer', key: waitKey(wait), name: 'Ask', json: true };
  beforeEach(() => useWaits.setState({ slug: 'a', waits: [wait], aside: false, sending: false, error: null }));
  afterEach(() => useWaits.getState().reset());

  it('the box answers the node: bad JSON stays with its reason, good JSON is sent', async () => {
    show(ask);
    expect(box().props.autoCorrect).toBe(false);
    act(() => box().props.onChangeText('{"a":'));
    await press('Send');
    expect(mockApi).not.toHaveBeenCalled();
    expect(voice.get()).toMatchObject({ kind: 'review', text: '{"a":', error: "That isn't valid JSON." });
    act(() => box().props.onChangeText('{“a”:1}'));
    await press('Send');
    expect(mockApi).toHaveBeenCalledWith('/api/runs/r/input', { method: 'POST', json: { node_id: 'n', value: { a: 1 } } });
    expect(box().props.value).toBe('');
  });

  it('a text for a node that no longer waits is kept and not sent to the next one', async () => {
    show(ask);
    act(() => box().props.onChangeText('{"a":1}'));
    act(() => useWaits.setState({ waits: [{ ...wait, node_id: 'other' }] }));
    await press('Send');
    expect(mockApi).not.toHaveBeenCalled();
    expect(voice.get()).toMatchObject({ kind: 'review', error: MESSAGES.noLongerWaiting });
  });

  it('a failed send says why and keeps the answer', async () => {
    mockApi.mockRejectedValueOnce(new Error('broken'));
    show(ask);
    act(() => box().props.onChangeText('{"a":1}'));
    await press('Send');
    expect(voice.get()).toMatchObject({ kind: 'review', text: '{"a":1}', error: 'broken' });
  });
});

it('with nowhere to send, nothing can be typed or recorded', () => {
  show(null, true);
  expect(box().props.editable).toBe(false);
  expect(box().props.placeholder).toBe('Super is not running');
  expect(button('Record')!.props.disabled).toBe(true);
  expect(voice.get().kind).toBe('idle');
});
