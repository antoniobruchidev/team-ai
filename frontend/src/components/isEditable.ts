/** True when a key event comes from somewhere that owns its keys: a text field, an editor, the terminal or a floating window. */
export const isEditable = (t: EventTarget | null) =>
  t instanceof HTMLElement &&
  (t.isContentEditable ||
    ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) ||
    !!t.closest('.monaco-editor') ||
    !!t.closest('.termpane') ||
    !!t.closest('.fw'))
