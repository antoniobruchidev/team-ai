import { resetStores } from './reset';
import { useUi } from './ui';

jest.mock('expo-secure-store', () => ({
  getItemAsync: jest.fn(async () => null),
  setItemAsync: jest.fn(async () => undefined),
  deleteItemAsync: jest.fn(async () => undefined),
}));

const view = () => useUi.getState().view;
afterEach(() => resetStores());

it('both panes open on the conversation', () => {
  expect(view()).toEqual({ operator: 'conversation', super: 'conversation' });
});

it('setting one pane leaves the other', () => {
  useUi.getState().setView('operator', 'terminal');
  expect(view()).toEqual({ operator: 'terminal', super: 'conversation' });
  useUi.getState().setView('super', 'terminal');
  useUi.getState().setView('operator', 'conversation');
  expect(view()).toEqual({ operator: 'conversation', super: 'terminal' });
});

it('sign-out puts both back', async () => {
  useUi.getState().setView('operator', 'terminal');
  useUi.getState().setView('super', 'terminal');
  await resetStores();
  expect(view()).toEqual({ operator: 'conversation', super: 'conversation' });
});
