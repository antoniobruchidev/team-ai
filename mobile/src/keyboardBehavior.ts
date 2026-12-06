/** How the unlock sheet makes room for the keyboard: iPhone pads, Android resizes the window itself. */
export function keyboardBehavior(os: string): 'padding' | undefined {
  return os === 'ios' ? 'padding' : undefined;
}
