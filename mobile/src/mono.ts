import { Platform } from 'react-native';

// Not in theme.ts: that file is bundled into the terminal's web page, which must not pull in react-native.

/** The monospace font: Menlo on iPhone, the system's monospace on Android. */
export const monoFont = (os: string): string => (os === 'ios' ? 'Menlo' : 'monospace');

export const MONO = monoFont(Platform.OS);
