import {
  createVoiceFlow,
  MAX_CLIP_BYTES,
  MAX_RECORDING_MS,
  NOTICE_MS,
  ERROR_MS,
  VoiceError,
  voiceMessage,
  MESSAGES,
  type FlowDeps,
  type Target,
} from './flow';

const flush = async () => {
  for (let i = 0; i < 20; i++) await Promise.resolve();
};

class Failure extends Error {
  status: number;
  code: string | null;
  constructor(status: number, message = 'x', code: string | null = null) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

type Timer = { at: number; fn: () => void; live: boolean };

function setup(over: Partial<FlowDeps> = {}) {
  let now = 1_000;
  const timers: Timer[] = [];
  const log: string[] = [];
  const posts: Array<{ path: string; json: unknown; unlock: boolean }> = [];
  const recorder = {
    start: jest.fn(async (): Promise<void> => {
      log.push('rec.start');
    }),
    stop: jest.fn(async () => ({ uri: 'file:///clip.m4a', size: 2048 })),
    discard: jest.fn(() => void log.push('rec.discard')),
  };
  let ended: (() => void) | null = null;
  const recognizer = {
    onEnded: jest.fn((fn: () => void) => void (ended = fn)),
    available: jest.fn(async () => true),
    start: jest.fn(async () => void log.push('phone.start')),
    stop: jest.fn(async () => 'ciao dal telefono'),
    abort: jest.fn(() => void log.push('phone.abort')),
  };
  const deps: FlowDeps = {
    mode: () => 'machine',
    language: () => 'it-IT',
    recorder,
    phone: jest.fn(() => recognizer),
    transcribe: jest.fn(async () => 'hello from the machine'),
    remove: jest.fn((uri: string) => void log.push(`remove ${uri}`)),
    post: jest.fn(async (path: string, json: unknown, opts?: { unlock?: boolean }) => {
      posts.push({ path, json, unlock: !!opts?.unlock });
      return path.startsWith('/api/super') ? undefined : { text: (json as { text: string }).text };
    }),
    unlock: { ensure: jest.fn(async () => true), lapsed: jest.fn() },
    now: () => now,
    later: (fn, ms) => {
      const t = { at: now + ms, fn, live: true };
      timers.push(t);
      return () => void (t.live = false);
    },
    answer: jest.fn(async () => {}),
    failed: jest.fn(),
    ...over,
  };
  const flow = createVoiceFlow(deps);
  const advance = (ms: number) => {
    now += ms;
    for (const t of timers) if (t.live && t.at <= now) {
      t.live = false;
      t.fn();
    }
  };
  const endByItself = () => ended?.();
  return { flow, deps, recorder, recognizer, posts, log, advance, endByItself };
}

const op: Target = { kind: 'operator', slug: 'alpha' };

test('happy path on the machine: record, transcribe, review, send, idle; the clip is deleted', async () => {
  const { flow, deps, posts, log } = setup();
  flow.tap(op);
  await flush();
  expect(flow.get()).toMatchObject({ kind: 'recording', target: op, startedAt: 1_000 });
  flow.tap(op);
  expect(flow.get().kind).toBe('transcribing');
  await flush();
  expect(deps.transcribe).toHaveBeenCalledWith('file:///clip.m4a');
  expect(log).toContain('remove file:///clip.m4a');
  expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'hello from the machine' });
  flow.send();
  expect(flow.get().kind).toBe('sending');
  await flush();
  expect(posts).toEqual([{ path: '/api/workflows/alpha/operator/text', json: { text: 'hello from the machine' }, unlock: false }]);
  expect(flow.get()).toEqual({ kind: 'idle', notice: null });
});

test('happy path on the phone: nothing is recorded to a file or uploaded', async () => {
  const { flow, deps, recorder, recognizer, posts } = setup({ mode: () => 'phone', language: () => 'en-US' });
  flow.tap(op);
  await flush();
  expect(deps.phone).toHaveBeenCalledWith('en-US');
  expect(recognizer.start).toHaveBeenCalled();
  expect(flow.get().kind).toBe('recording');
  flow.tap(op);
  await flush();
  expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'ciao dal telefono' });
  expect(recorder.start).not.toHaveBeenCalled();
  expect(deps.transcribe).not.toHaveBeenCalled();
  flow.send();
  await flush();
  expect(posts).toHaveLength(1);
  expect(flow.get().kind).toBe('idle');
});

test('the phone without a recogniser says so and never starts', async () => {
  const { flow, recognizer } = setup({ mode: () => 'phone' });
  recognizer.available.mockResolvedValue(false);
  flow.tap(op);
  await flush();
  expect(recognizer.start).not.toHaveBeenCalled();
  expect(flow.get()).toEqual({ kind: 'error', message: MESSAGES.noRecognizer });
});

test('cancel sends nothing', async () => {
  const { flow, posts } = setup();
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  flow.cancel();
  await flush();
  expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  expect(posts).toEqual([]);
});

test('empty text shows "Nothing was heard" for 3 s, then idle', async () => {
  const { flow, deps, advance, posts } = setup({ transcribe: jest.fn(async () => '   ') });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(flow.get()).toEqual({ kind: 'idle', notice: MESSAGES.nothingHeard });
  expect(deps.remove).toHaveBeenCalled();
  advance(NOTICE_MS - 1);
  expect(flow.get()).toEqual({ kind: 'idle', notice: MESSAGES.nothingHeard });
  advance(1);
  expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  expect(posts).toEqual([]);
});

test('the target captured at start is used even if the workflow changed before send', async () => {
  const { flow, posts } = setup();
  flow.tap(op);
  await flush();
  flow.tap({ kind: 'operator', slug: 'beta' }); // the stop tap comes from a pane now showing beta
  await flush();
  expect(flow.get()).toMatchObject({ kind: 'review', target: op });
  flow.send();
  await flush();
  expect(posts[0].path).toBe('/api/workflows/alpha/operator/text');
});

test('a tap while transcribing or sending is ignored', async () => {
  let finish: (t: string) => void = () => undefined;
  const { flow, recorder } = setup({ transcribe: jest.fn(() => new Promise<string>((r) => (finish = r))) });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(flow.get().kind).toBe('transcribing');
  flow.tap(op);
  flow.tap(op);
  await flush();
  expect(flow.get().kind).toBe('transcribing');
  expect(recorder.start).toHaveBeenCalledTimes(1);
  expect(recorder.stop).toHaveBeenCalledTimes(1);
  finish('done');
  await flush();
  expect(flow.get().kind).toBe('review');
});

test('a second tap while the microphone is still starting is ignored', async () => {
  let open: () => void = () => undefined;
  const { flow, recorder } = setup();
  recorder.start.mockImplementation(() => new Promise<void>((r) => (open = r)));
  flow.tap(op);
  flow.tap(op);
  open();
  await flush();
  expect(recorder.start).toHaveBeenCalledTimes(1);
  expect(recorder.stop).not.toHaveBeenCalled();
  expect(flow.get().kind).toBe('recording');
});

test('recording stops by itself at 5:00 and goes on to transcription', async () => {
  const { flow, recorder, advance } = setup();
  flow.tap(op);
  await flush();
  advance(MAX_RECORDING_MS - 1);
  expect(recorder.stop).not.toHaveBeenCalled();
  advance(1);
  expect(recorder.stop).toHaveBeenCalledTimes(1);
  await flush();
  expect(flow.get().kind).toBe('review');
});

test('a clip over 10 MB is refused before upload and deleted', async () => {
  const { flow, recorder, deps } = setup();
  recorder.stop.mockResolvedValue({ uri: 'file:///big.m4a', size: MAX_CLIP_BYTES + 1 });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(deps.transcribe).not.toHaveBeenCalled();
  expect(deps.remove).toHaveBeenCalledWith('file:///big.m4a');
  expect(flow.get()).toEqual({ kind: 'error', message: 'The clip is too long' });
});

test('the clip is deleted when transcription fails', async () => {
  const { flow, deps } = setup({ transcribe: jest.fn(async () => Promise.reject(new Failure(502))) });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(deps.remove).toHaveBeenCalledWith('file:///clip.m4a');
  expect(flow.get()).toEqual({ kind: 'error', message: 'Could not transcribe' });
});

test.each([
  [409, 'Still working on the last clip'],
  [413, 'The clip is too long'],
  [415, "This phone's recording format was refused"],
  [502, 'Could not transcribe'],
  [504, 'Could not transcribe'],
])('transcription refused with %i says "%s" and the next tap records again', async (status, message) => {
  const { flow, deps, recorder } = setup();
  (deps.transcribe as jest.Mock).mockRejectedValueOnce(new Failure(status));
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(flow.get()).toEqual({ kind: 'error', message });
  flow.tap(op);
  await flush();
  expect(recorder.start).toHaveBeenCalledTimes(2);
  expect(flow.get().kind).toBe('recording');
});

test.each([
  [409, 'the operator is not running', 'The Operator is not running'],
  [413, 'the text is longer than 20000 characters', 'The message is too long'],
  [422, 'the text is empty', 'Nothing to send'],
  [409, 'No desktop tab has this workflow open: open it on the computer and say it again.', 'No desktop tab has this workflow open: open it on the computer and say it again.'],
])('sending refused with %i (%s) keeps the text and says why', async (status, detail, message) => {
  const { flow, deps } = setup();
  (deps.post as jest.Mock).mockRejectedValueOnce(new Failure(status, detail));
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  flow.send();
  await flush();
  expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'hello from the machine', error: message });
  expect(deps.failed).toHaveBeenCalled();
});

test('no network says "Cannot reach TeamAI"', async () => {
  const { flow } = setup({ transcribe: jest.fn(async () => Promise.reject(new TypeError('Network request failed'))) });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  expect(flow.get()).toEqual({ kind: 'error', message: 'Cannot reach TeamAI' });
});

test('a refused microphone says where to allow it and returns to idle', async () => {
  const { flow, recorder } = setup();
  recorder.start.mockRejectedValueOnce(new VoiceError(MESSAGES.micRefused));
  flow.tap(op);
  await flush();
  expect(flow.get()).toEqual({ kind: 'error', message: 'Allow the microphone in the phone\'s settings' });
});

test('a gesture answer shows its status line', async () => {
  const { flow, deps, advance } = setup();
  (deps.post as jest.Mock).mockResolvedValueOnce({ text: 'start gestures', gesture: { action: 'start', status: 'active' } });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  flow.send();
  await flush();
  expect(flow.get()).toEqual({ kind: 'idle', notice: "Gestures on: the computer's camera is tracking" });
  advance(NOTICE_MS);
  expect(flow.get()).toEqual({ kind: 'idle', notice: null });
});

test('a failed gesture answer is an error', async () => {
  const { flow, deps } = setup();
  (deps.post as jest.Mock).mockResolvedValueOnce({ text: 'stop gestures', gesture: { action: 'stop', status: 'unavailable' } });
  flow.tap(op);
  await flush();
  flow.tap(op);
  await flush();
  flow.send();
  await flush();
  expect(flow.get()).toEqual({ kind: 'error', message: 'Gestures may still be on: check the computer' });
});

describe('the super target', () => {
  const sup: Target = { kind: 'super' };
  const toReview = async (flow: ReturnType<typeof setup>['flow']) => {
    flow.tap(sup);
    await flush();
    flow.tap(sup);
    await flush();
  };

  test('sends with the unlock after ensure', async () => {
    const { flow, deps, posts } = setup();
    await toReview(flow);
    flow.send();
    await flush();
    expect(deps.unlock.ensure).toHaveBeenCalledTimes(1);
    expect(deps.unlock.ensure).toHaveBeenCalledWith('to send to Super');
    expect(posts).toEqual([{ path: '/api/super/text', json: { text: 'hello from the machine' }, unlock: true }]);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('a cancelled password sheet keeps the text under review and sends nothing', async () => {
    const { flow, deps, posts } = setup();
    (deps.unlock.ensure as jest.Mock).mockResolvedValueOnce(false);
    await toReview(flow);
    flow.send();
    await flush();
    expect(posts).toEqual([]);
    expect(flow.get()).toEqual({ kind: 'review', target: sup, text: 'hello from the machine' });
  });

  test('shell_locked: the unlock lapsed, asks again and retries once', async () => {
    const { flow, deps, posts } = setup();
    const post = deps.post as jest.Mock;
    post.mockImplementationOnce(async (path: string, json: unknown, opts?: { unlock?: boolean }) => {
      posts.push({ path, json, unlock: !!opts?.unlock });
      throw new Failure(403, 'shell_locked', 'shell_locked');
    });
    await toReview(flow);
    flow.send();
    await flush();
    expect(deps.unlock.lapsed).toHaveBeenCalledTimes(1);
    expect(deps.unlock.ensure).toHaveBeenCalledTimes(2);
    expect(posts).toHaveLength(2);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('shell_locked twice is an error, not a loop', async () => {
    const { flow, deps } = setup();
    (deps.post as jest.Mock).mockRejectedValue(new Failure(403, 'shell_locked', 'shell_locked'));
    await toReview(flow);
    flow.send();
    await flush();
    expect(deps.post).toHaveBeenCalledTimes(2);
    expect(flow.get()).toMatchObject({ kind: 'review', target: sup, error: expect.any(String) });
  });

  test('409 says the super-operator is not running', async () => {
    const { flow, deps } = setup();
    (deps.post as jest.Mock).mockRejectedValueOnce(new Failure(409, 'the super-operator is not running'));
    await toReview(flow);
    flow.send();
    await flush();
    expect(flow.get()).toEqual({ kind: 'review', target: sup, text: 'hello from the machine', error: 'The super-operator is not running' });
  });
});

describe('leaving', () => {
  test('leaving while recording on the machine discards the clip and returns to idle', async () => {
    const { flow, recorder, deps } = setup();
    flow.tap(op);
    await flush();
    flow.leave();
    expect(recorder.discard).toHaveBeenCalled();
    expect(recorder.stop).not.toHaveBeenCalled();
    expect(deps.transcribe).not.toHaveBeenCalled();
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('leaving while recording on the phone aborts recognition', async () => {
    const { flow, recognizer } = setup({ mode: () => 'phone' });
    flow.tap(op);
    await flush();
    flow.leave();
    expect(recognizer.abort).toHaveBeenCalled();
    expect(recognizer.stop).not.toHaveBeenCalled();
    expect(flow.get().kind).toBe('idle');
  });

  test('the 5:00 timer does nothing after leaving', async () => {
    const { flow, recorder, advance } = setup();
    flow.tap(op);
    await flush();
    flow.leave();
    advance(MAX_RECORDING_MS);
    await flush();
    expect(recorder.stop).not.toHaveBeenCalled();
  });

  test('reset drops a review and a start still in progress', async () => {
    let open: () => void = () => undefined;
    const { flow, recorder } = setup();
    recorder.start.mockImplementationOnce(() => new Promise<void>((r) => (open = r)));
    flow.tap(op);
    flow.reset();
    open();
    await flush();
    expect(recorder.discard).toHaveBeenCalled();
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('subscribers hear every change', async () => {
    const { flow } = setup();
    const seen: string[] = [];
    const off = flow.subscribe(() => seen.push(flow.get().kind));
    flow.tap(op);
    await flush();
    off();
    flow.tap(op);
    expect(seen).toEqual(['recording']);
  });
});

test('voiceMessage passes a VoiceError through and capitalises a server sentence', () => {
  expect(voiceMessage(new VoiceError('As is'), 'operator')).toBe('As is');
  expect(voiceMessage(new Failure(502, 'the operator did not accept the message'), 'operator')).toBe(
    'The operator did not accept the message',
  );
});

describe('timeouts', () => {
  const timeout = () => new Failure(408, 'TeamAI did not answer in time', 'timeout');
  const toReview = async (flow: ReturnType<typeof setup>['flow'], target: Target = op) => {
    flow.tap(target);
    await flush();
    flow.tap(target);
    await flush();
  };

  test('a timeout while sending ends in an error that says it may have arrived, after one post', async () => {
    const { flow, deps } = setup();
    (deps.post as jest.Mock).mockRejectedValue(timeout());
    await toReview(flow);
    flow.send();
    await flush();
    expect(deps.post).toHaveBeenCalledTimes(1);
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'hello from the machine', error: MESSAGES.mayHaveArrived });
    expect(MESSAGES.mayHaveArrived).toBe('No answer from TeamAI: it may have arrived. Check the session before sending again.');
  });

  test('a timeout sending to Super is not retried either', async () => {
    const { flow, deps } = setup();
    (deps.post as jest.Mock).mockRejectedValue(timeout());
    await toReview(flow, { kind: 'super' });
    flow.send();
    await flush();
    expect(deps.post).toHaveBeenCalledTimes(1);
    expect(deps.unlock.lapsed).not.toHaveBeenCalled();
    expect(flow.get()).toEqual({ kind: 'review', target: { kind: 'super' }, text: 'hello from the machine', error: MESSAGES.mayHaveArrived });
  });

  test('a double send posts once', async () => {
    let answer: (v: unknown) => void = () => undefined;
    const { flow, deps } = setup();
    (deps.post as jest.Mock).mockImplementationOnce(() => new Promise((r) => (answer = r)));
    await toReview(flow);
    flow.send();
    flow.send();
    await flush();
    flow.send();
    answer({});
    await flush();
    flow.send();
    await flush();
    expect(deps.post).toHaveBeenCalledTimes(1);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('a timeout while transcribing ends in an error and the clip is deleted', async () => {
    const { flow, deps } = setup({ transcribe: jest.fn(async () => Promise.reject(timeout())) });
    await toReview(flow);
    expect(deps.transcribe).toHaveBeenCalledTimes(1);
    expect(deps.remove).toHaveBeenCalledWith('file:///clip.m4a');
    expect(flow.get()).toEqual({ kind: 'error', message: 'TeamAI did not answer in time' });
  });
});

describe('on-phone recognition that ends by itself', () => {
  test('the flow stops and keeps the text heard so far', async () => {
    const { flow, recognizer, endByItself } = setup({ mode: () => 'phone' });
    recognizer.stop.mockResolvedValue('heard so far');
    flow.tap(op);
    await flush();
    expect(flow.get().kind).toBe('recording');
    endByItself();
    await flush();
    expect(recognizer.stop).toHaveBeenCalledTimes(1);
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'heard so far' });
  });

  test("a recogniser error during recording shows at once", async () => {
    const { flow, recognizer, endByItself } = setup({ mode: () => 'phone' });
    recognizer.stop.mockRejectedValue(new VoiceError(MESSAGES.micRefused));
    flow.tap(op);
    await flush();
    endByItself();
    await flush();
    expect(flow.get()).toEqual({ kind: 'error', message: MESSAGES.micRefused });
  });

  test('an end after the owner stopped, left or cancelled does nothing', async () => {
    const { flow, recognizer, endByItself } = setup({ mode: () => 'phone' });
    flow.tap(op);
    await flush();
    flow.tap(op);
    await flush();
    endByItself();
    await flush();
    expect(recognizer.stop).toHaveBeenCalledTimes(1);
    expect(flow.get().kind).toBe('review');
    flow.cancel();
    flow.tap(op);
    await flush();
    flow.leave();
    endByItself();
    await flush();
    expect(recognizer.stop).toHaveBeenCalledTimes(1);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });
});

describe('the error line', () => {
  const failing = () => setup({ transcribe: jest.fn(async () => Promise.reject(new Failure(502))) });
  const toError = async (flow: ReturnType<typeof setup>['flow']) => {
    flow.tap(op);
    await flush();
    flow.tap(op);
    await flush();
  };

  test('goes by itself after 8 s', async () => {
    const { flow, advance } = failing();
    await toError(flow);
    expect(flow.get().kind).toBe('error');
    advance(ERROR_MS - 1);
    expect(flow.get().kind).toBe('error');
    advance(1);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('a tap dismisses it, and dismiss does nothing in other states', async () => {
    const { flow, advance } = failing();
    await toError(flow);
    flow.dismiss();
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
    advance(ERROR_MS);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
    flow.tap(op);
    await flush();
    flow.dismiss();
    expect(flow.get().kind).toBe('recording');
  });

  test('a new recording started from the error is not ended by the old timer', async () => {
    const { flow, advance } = failing();
    await toError(flow);
    flow.tap(op);
    await flush();
    advance(ERROR_MS);
    expect(flow.get().kind).toBe('recording');
  });
});

describe('voiceMessage without an answer', () => {
  class FetchError extends Error {}
  it('says TeamAI cannot be reached when the clip could not be sent, whatever the error class', () => {
    expect(voiceMessage(new FetchError('fetch failed: Network request failed'), 'transcribe')).toBe('Cannot reach TeamAI');
    expect(voiceMessage(new TypeError('Network request failed'), 'transcribe')).toBe('Cannot reach TeamAI');
  });
  it.each(['operator', 'super'] as const)('says the text may have arrived when sending to the %s got no answer', (stage) => {
    expect(voiceMessage(new FetchError('fetch failed: connection lost'), stage)).toBe(MESSAGES.mayHaveArrived);
    expect(voiceMessage(new TypeError('Network request failed'), stage)).toBe(MESSAGES.mayHaveArrived);
  });
  it('keeps a recording failure as its own sentence', () => {
    expect(voiceMessage(new Error('the recorder stopped'), 'record')).toBe('The recorder stopped');
  });
});

test('an answer goes to the waiting node, and a refusal keeps the text with its reason', async () => {
  const { flow, deps, posts } = setup();
  const card: Target = { kind: 'answer', key: 'k', name: 'Ask', json: false };
  flow.tap(card);
  await flush();
  flow.tap(card);
  await flush();
  (deps.answer as jest.Mock).mockRejectedValueOnce(new VoiceError(MESSAGES.noLongerWaiting));
  flow.send();
  await flush();
  expect(flow.get()).toEqual({ kind: 'review', target: card, text: 'hello from the machine', error: MESSAGES.noLongerWaiting });
  flow.send();
  await flush();
  expect(deps.answer).toHaveBeenLastCalledWith(card, 'hello from the machine');
  expect(posts).toEqual([]);
  expect(flow.get()).toEqual({ kind: 'idle', notice: null });
});

describe('typing', () => {
  const beta: Target = { kind: 'operator', slug: 'beta' };

  test('typed text is sent without recording, trimmed', async () => {
    const { flow, posts, recorder } = setup();
    flow.edit('what is', op);
    flow.edit('what is left?\n', op);
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'what is left?\n' });
    flow.send();
    await flush();
    expect(posts).toEqual([{ path: '/api/workflows/alpha/operator/text', json: { text: 'what is left?' }, unlock: false }]);
    expect(recorder.start).not.toHaveBeenCalled();
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
  });

  test('a draft keeps the target it was started for; emptied, the next one takes the new target', () => {
    const { flow } = setup();
    flow.edit('a', op);
    flow.edit('ab', beta);
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'ab' });
    flow.edit('', beta);
    expect(flow.get()).toEqual({ kind: 'idle', notice: null });
    flow.edit('c', beta);
    expect(flow.get()).toEqual({ kind: 'review', target: beta, text: 'c' });
  });

  test('the heard text can be corrected before it is sent', async () => {
    const { flow, posts } = setup();
    flow.tap(op);
    await flush();
    flow.edit('typed while recording', op);
    expect(flow.get().kind).toBe('recording');
    flow.tap(op);
    flow.edit('typed while transcribing', op);
    await flush();
    flow.edit('hello from the machine, please', op);
    flow.send();
    await flush();
    expect(posts[0].json).toEqual({ text: 'hello from the machine, please' });
  });

  test('blank text or no target sends nothing', async () => {
    const { flow, posts } = setup();
    flow.edit('lost', null);
    expect(flow.get().kind).toBe('idle');
    flow.edit(' \n', op);
    flow.send();
    await flush();
    expect(posts).toEqual([]);
    expect(flow.get().kind).toBe('review');
  });

  test('nothing is typed while the microphone is opening', async () => {
    const { flow } = setup();
    flow.tap(op);
    flow.edit('x', op);
    expect(flow.get().kind).toBe('idle');
    await flush();
    expect(flow.get().kind).toBe('recording');
  });

  test('typing over an error or a notice is not ended by its timer', async () => {
    const { flow, advance } = setup({ transcribe: jest.fn(async () => Promise.reject(new Failure(502))) });
    flow.tap(op);
    await flush();
    flow.tap(op);
    await flush();
    expect(flow.get().kind).toBe('error');
    flow.edit('typed instead', op);
    advance(ERROR_MS);
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'typed instead' });
  });

  test("a refused send's reason goes on a tap or an edit, and the text can be sent again", async () => {
    const { flow, deps, posts } = setup();
    (deps.post as jest.Mock).mockRejectedValueOnce(new Failure(409, 'the operator is not running'));
    flow.edit('hi', op);
    flow.send();
    await flush();
    expect(flow.get()).toMatchObject({ text: 'hi', error: MESSAGES.operatorNotRunning });
    flow.dismiss();
    expect(flow.get()).toEqual({ kind: 'review', target: op, text: 'hi' });
    flow.send();
    await flush();
    expect(posts).toHaveLength(1);
    expect(flow.get().kind).toBe('idle');
  });
});
