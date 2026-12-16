// Shared by every module registry, so a fresh import after resetModules reads what was saved.
const mockStore = new Map<string, string>();
jest.mock('expo-secure-store', () => ({
  getItemAsync: async (k: string) => mockStore.get(k) ?? null,
  setItemAsync: async (k: string, v: string) => void mockStore.set(k, v),
  deleteItemAsync: async (k: string) => void mockStore.delete(k),
}));

const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};

// require, not import(): a fresh copy of the module after resetModules, without ESM flags.
const load = (): typeof import('./prefs') => require('./prefs');

beforeEach(() => {
  jest.resetModules();
  mockStore.clear();
});

test('defaults: on the machine, Italian', async () => {
  const { usePrefs, loadPrefs } = load();
  await loadPrefs();
  expect(usePrefs.getState()).toMatchObject({ transcribeOn: 'machine', phoneLanguage: 'it-IT' });
});

test('a change is saved and read back by a fresh start', async () => {
  const first = load();
  await first.usePrefs.getState().set({ transcribeOn: 'phone', phoneLanguage: 'en-US' });
  expect(first.usePrefs.getState()).toMatchObject({ transcribeOn: 'phone', phoneLanguage: 'en-US' });
  jest.resetModules();
  const second = load();
  await second.loadPrefs();
  await flush();
  expect(second.usePrefs.getState()).toMatchObject({ transcribeOn: 'phone', phoneLanguage: 'en-US' });
});

test('a damaged or unknown stored value falls back to the defaults', async () => {
  mockStore.set('teamai.prefs', JSON.stringify({ transcribeOn: 'cloud', phoneLanguage: 42 }));
  const { usePrefs, loadPrefs } = load();
  await loadPrefs();
  expect(usePrefs.getState()).toMatchObject({ transcribeOn: 'machine', phoneLanguage: 'it-IT' });
  mockStore.set('teamai.prefs', '{not json');
  await loadPrefs();
  expect(usePrefs.getState()).toMatchObject({ transcribeOn: 'machine', phoneLanguage: 'it-IT' });
});

test('a load that finishes after a change does not undo the change', async () => {
  const { usePrefs, loadPrefs } = load();
  const loading = loadPrefs();
  await usePrefs.getState().set({ transcribeOn: 'phone' });
  await loading;
  expect(usePrefs.getState().transcribeOn).toBe('phone');
});

test('the TV address defaults to none and is saved and read back', async () => {
  const first = load();
  await first.loadPrefs();
  expect(first.usePrefs.getState().tvAddress).toBeNull();
  await first.usePrefs.getState().set({ tvAddress: 'https://tv.example.com' });
  jest.resetModules();
  const second = load();
  await second.loadPrefs();
  await flush();
  expect(second.usePrefs.getState().tvAddress).toBe('https://tv.example.com');
});
