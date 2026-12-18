import {
  ATTRIBUTION_TEXT,
  ATTRIBUTION_URL,
  LANGUAGES,
  SHELL_IDLE_LINE,
  SIGN_OUT_QUESTION,
  deviceLine,
  hostOf,
  normaliseTvAddress,
  TV_ADDRESS_LINE,
  showLanguagePicker,
  shellLine,
  signOut,
  transcriptionChoices,
  transcriptionNote,
  versionLine,
} from './settings';

describe('hostOf', () => {
  it('keeps the host and port, nothing else', () => {
    expect(hostOf('https://100.64.0.1:7443')).toBe('100.64.0.1:7443');
    expect(hostOf('https://100.64.0.1')).toBe('100.64.0.1');
    expect(hostOf('https://[fd7a::1]:7443')).toBe('[fd7a::1]:7443');
  });
  it('never returns a token, a path or a query', () => {
    expect(hostOf('https://100.64.0.1/login?token=secret')).toBe('100.64.0.1');
    expect(hostOf('https://user:pw@100.64.0.1/x')).toBe('100.64.0.1');
  });
  it('says so when there is no address', () => {
    expect(hostOf(null)).toBe('Not signed in');
    expect(hostOf('not a url')).toBe('Unknown address');
  });
});

describe('deviceLine', () => {
  it('names the device state without the id', () => {
    expect(deviceLine('d-123')).toBe('This phone is registered as a device on this server.');
    expect(deviceLine('d-123')).not.toContain('d-123');
    expect(deviceLine(null)).toBe('This server does not ask for device approval.');
  });
});

describe('transcription', () => {
  it('has the two choices, the phone one disabled without a recogniser', () => {
    expect(transcriptionChoices(true)).toEqual([
      { value: 'machine', label: 'On my machine', disabled: false },
      { value: 'phone', label: 'On this phone', disabled: false },
    ]);
    expect(transcriptionChoices(false)[1]).toMatchObject({ value: 'phone', disabled: true });
    expect(transcriptionChoices(null)[1]).toMatchObject({ value: 'phone', disabled: false });
  });
  it('says honestly where the audio goes', () => {
    expect(transcriptionNote('machine', true)).toBe('Your recording goes to your TeamAI and is turned into text there.');
    expect(transcriptionNote('phone', true)).toBe(
      "Your phone's own speech service turns your voice into text. Apple or Google may process the audio on their servers. Nothing goes to TeamAI until you press Send.",
    );
    expect(transcriptionNote('machine', false)).toBe('This phone has no speech recognition: use On my machine.');
    expect(transcriptionNote('phone', false)).toBe('This phone has no speech recognition: use On my machine.');
  });
  it('lists Italian then English', () => {
    expect(LANGUAGES.map((l) => l.value)).toEqual(['it-IT', 'en-US']);
  });
});

describe('showLanguagePicker', () => {
  it('shows only for On this phone with a recogniser', () => {
    expect(showLanguagePicker('phone', true)).toBe(true);
    expect(showLanguagePicker('phone', null)).toBe(true);
  });
  it('hides for On my machine and without a recogniser', () => {
    expect(showLanguagePicker('machine', true)).toBe(false);
    expect(showLanguagePicker('phone', false)).toBe(false);
    expect(showLanguagePicker('machine', false)).toBe(false);
  });
});

describe('shell and about', () => {
  it('shows the lock state', () => {
    expect(shellLine(true)).toBe('Unlocked');
    expect(shellLine(false)).toBe('Locked');
    expect(SHELL_IDLE_LINE).toBe('The shell password is asked again after 10 idle minutes.');
  });
  it('carries the author attribution as a link', () => {
    expect(ATTRIBUTION_TEXT).toBe('Built on TeamAI by Antonio Bruchi');
    expect(ATTRIBUTION_URL).toBe('https://antoniobruchi.dev');
  });
  it('names the version', () => {
    expect(versionLine('0.1.0')).toBe('Version 0.1.0');
    expect(versionLine(undefined)).toBe('Version unknown');
  });
  it('asks before signing out', () => {
    expect(SIGN_OUT_QUESTION).toBe('Sign out of this server?');
  });
});

describe('signOut', () => {
  it('drops the push token, then ends the unlock on the server, then forgets the session, whatever fails', async () => {
    const order: string[] = [];
    const deps = (fail: 'none' | 'token' | 'lock') => ({
      removeToken: async () => {
        order.push('removeToken');
        if (fail === 'token') throw new Error('down');
      },
      lock: async () => {
        order.push('lock');
        if (fail === 'lock') throw new Error('down');
      },
      clear: async () => void order.push('clear'),
    });
    await signOut(deps('none'));
    expect(order).toEqual(['removeToken', 'lock', 'clear']);
    for (const fail of ['token', 'lock'] as const) {
      order.length = 0;
      await signOut(deps(fail));
      expect(order).toEqual(['removeToken', 'lock', 'clear']);
    }
  });
});

describe('normaliseTvAddress', () => {
  it('trims, drops a trailing slash and keeps https', () => {
    expect(normaliseTvAddress('  https://tv.example.com/ ')).toBe('https://tv.example.com');
    expect(normaliseTvAddress('https://tv.example.com:7443')).toBe('https://tv.example.com:7443');
  });
  it('gives a bare host https://', () => {
    expect(normaliseTvAddress('tv.example.com')).toBe('https://tv.example.com');
    expect(normaliseTvAddress('tv.example.com:7443/')).toBe('https://tv.example.com:7443');
  });
  it('is null for empty, http and anything that is not just a host', () => {
    expect(normaliseTvAddress('')).toBeNull();
    expect(normaliseTvAddress('   ')).toBeNull();
    expect(normaliseTvAddress('http://tv.example.com')).toBeNull();
    expect(normaliseTvAddress('https://tv.example.com/path')).toBeNull();
    expect(normaliseTvAddress('https://user@tv.example.com')).toBeNull();
    expect(normaliseTvAddress('ftp://tv.example.com')).toBeNull();
  });
  it('says what the field is for', () => {
    expect(TV_ADDRESS_LINE).toBe('Leave empty unless your TV can reach TeamAI over HTTPS.');
  });
});
