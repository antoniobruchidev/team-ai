import { firstTime, projectId, pushAvailable, shouldShow, tapTarget } from './push';

describe('projectId', () => {
  it('reads extra.eas.projectId', () => {
    expect(projectId({ eas: { projectId: 'p' } })).toBe('p');
    expect(projectId({})).toBeNull();
    expect(projectId(undefined)).toBeNull();
    expect(projectId({ eas: { projectId: '' } })).toBeNull();
  });
});

describe('pushAvailable', () => {
  it('needs a project id and a phone platform', () => {
    expect(pushAvailable({ eas: { projectId: 'p' } }, 'android')).toBe(true);
    expect(pushAvailable({ eas: { projectId: 'p' } }, 'ios')).toBe(true);
    expect(pushAvailable({ eas: { projectId: 'p' } }, 'web')).toBe(false);
    expect(pushAvailable({}, 'android')).toBe(false);
  });
});

describe('tapTarget', () => {
  it('needs string slug, run_id and node_id', () => {
    expect(tapTarget({ slug: 'wf', run_id: 'r', node_id: 'n' })).toEqual({ slug: 'wf', runId: 'r', nodeId: 'n' });
    expect(tapTarget({ slug: 1 })).toBeNull();
    expect(tapTarget({ slug: 'wf', run_id: 'r' })).toBeNull();
    expect(tapTarget(null)).toBeNull();
  });
});

describe('shouldShow', () => {
  it('hides only while the app is active on that workflow', () => {
    expect(shouldShow({ slug: 'wf' }, true, 'wf')).toBe(false);
    expect(shouldShow({ slug: 'wf' }, false, 'wf')).toBe(true);
    expect(shouldShow({ slug: 'other' }, true, 'wf')).toBe(true);
  });
});

describe('firstTime', () => {
  it('is true once per id', () => {
    const seen = new Set<string>();
    expect(firstTime(seen, 'a')).toBe(true);
    expect(firstTime(seen, 'a')).toBe(false);
    expect(firstTime(seen, 'b')).toBe(true);
  });
});
