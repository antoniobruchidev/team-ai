import { useEffect, useRef, useState } from 'react';
import { parseMenu, type MenuChoice } from '@/menu';
import { sameMenu, shownMenu } from '@/operatorPane';

const UNLOCK_MS = 1500;

/** The menu on a terminal's screen, as choice buttons: feed `onScreen` to TerminalView, show `offered`.
 * An answered menu is hidden for a short while only (the same question can be asked twice); `reset`
 * forgets both when the terminal is opened afresh. */
export function useScreenMenu(a: { hasMenus: boolean; running: boolean; unreachable: boolean }) {
  const [menu, setMenu] = useState<MenuChoice[] | null>(null);
  const [answered, setAnswered] = useState<MenuChoice[] | null>(null);

  useEffect(() => {
    if (!answered) return;
    const id = setTimeout(() => setAnswered(null), UNLOCK_MS);
    return () => clearTimeout(id);
  }, [answered]);

  const onScreen = useRef((lines: string[]) => {
    const next = parseMenu(lines);
    setMenu((old) => (sameMenu(old, next) ? old : next));
    if (!next) setAnswered(null);
  }).current;
  const reset = useRef(() => {
    setMenu(null);
    setAnswered(null);
  }).current;

  const offered = shownMenu({ menu, answered, ...a });
  return { offered, onScreen, reset, answer: setAnswered };
}
