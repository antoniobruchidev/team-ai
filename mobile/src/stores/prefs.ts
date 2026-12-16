import * as SecureStore from 'expo-secure-store';
import { create } from 'zustand';
import type { Mode, PhoneLanguage } from '@/voice/flow';

export const PREFS_KEY = 'teamai.prefs';

export type Prefs = { transcribeOn: Mode; phoneLanguage: PhoneLanguage; tvAddress: string | null };

const DEFAULTS: Prefs = { transcribeOn: 'machine', phoneLanguage: 'it-IT', tvAddress: null };

interface PrefsState extends Prefs {
  set: (patch: Partial<Prefs>) => Promise<void>;
}

function valid(raw: string | null): Prefs {
  try {
    const v = raw ? (JSON.parse(raw) as Partial<Prefs>) : {};
    return {
      transcribeOn: v.transcribeOn === 'phone' || v.transcribeOn === 'machine' ? v.transcribeOn : DEFAULTS.transcribeOn,
      phoneLanguage: v.phoneLanguage === 'it-IT' || v.phoneLanguage === 'en-US' ? v.phoneLanguage : DEFAULTS.phoneLanguage,
      tvAddress: typeof v.tvAddress === 'string' && v.tvAddress ? v.tvAddress : null,
    };
  } catch {
    return DEFAULTS;
  }
}

/** Bumped by every change, so a load that started before one does not undo it. */
let changes = 0;

/** The app's own settings on this phone. Sign-out keeps them: they are about the phone, not the server. */
export const usePrefs = create<PrefsState>((set, get) => ({
  ...DEFAULTS,
  set: async (patch) => {
    changes += 1;
    set(patch);
    const { transcribeOn, phoneLanguage, tvAddress } = get();
    try {
      await SecureStore.setItemAsync(PREFS_KEY, JSON.stringify({ transcribeOn, phoneLanguage, tvAddress }));
    } catch {
      // kept for this launch only
    }
  },
}));

/** Reads the saved settings (unknown values fall back to the defaults). */
export async function loadPrefs(): Promise<void> {
  const before = changes;
  let raw: string | null = null;
  try {
    raw = await SecureStore.getItemAsync(PREFS_KEY);
  } catch {
    raw = null;
  }
  if (changes === before) usePrefs.setState(valid(raw));
}

void loadPrefs();
