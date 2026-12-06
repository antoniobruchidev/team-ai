import { colors } from './theme';

/** The Super chip: red when the super-operator is stopped, amber when it runs with the dogs out,
 * green when it runs. The icon is white while its pane is open, else dark enough to read on the chip. */
export function superColor(
  s: { running: boolean; dogs: boolean },
  paneOpen: boolean,
): { chip: string; icon: string } {
  const chip = !s.running ? colors.superRed : s.dogs ? colors.superAmber : colors.superGreen;
  return { chip, icon: paneOpen ? '#ffffff' : colors.bg };
}
