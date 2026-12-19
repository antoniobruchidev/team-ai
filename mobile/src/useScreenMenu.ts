import { useEffect, useRef, useState } from 'react';
import { menuQuestion, parseMenu, type MenuChoice } from '@/menu';
import { sameMenu, shownMenu } from '@/operatorPane';

const UNLOCK_MS = 1500;

/** The menu on a terminal's screen, as choice buttons: feed `onScreen` and `onUp` to TerminalView, show
 * `offered`. Only a screen read since the feed last came up counts: what was asked before may have been
 * answered meanwhile, and a tap would answer whatever is asked now. An answered menu is hidden for a short
 * while only (the same question can be asked twice). `question` is what `offered` asks: null when nothing
 * is offered, or when the question could not be read (the caller must then say so). `changedAt` is when
 * the screen's text last changed, 0 before the first; the same text drawn again is no change. */
export function useScreenMenu(a: { hasMenus: boolean; running: boolean; unreachable: boolean }) {
  const [menu, setMenu] = useState<MenuChoice[] | null>(null);
  const [question, setQuestion] = useState<string | null>(null);
  const [changedAt, setChangedAt] = useState(0);
  const [answered, setAnswered] = useState<MenuChoice[] | null>(null);

  useEffect(() => {
    if (!answered) return;
    const id = setTimeout(() => setAnswered(null), UNLOCK_MS);
    return () => clearTimeout(id);
  }, [answered]);

  const shownText = useRef('');
  useEffect(() => {
    if (a.running) return;
    shownText.current = ''; // the next session's stillness is not counted from this one's screen
    setChangedAt(0);
  }, [a.running]);

  const up = useRef(false);
  const onScreen = useRef((lines: string[], wrapped?: number[]) => {
    if (!up.current) return;
    const text = lines.join('\n').trimEnd();
    // A terminal opened afresh is blank first: that is not a change either.
    if (text && text !== shownText.current) {
      shownText.current = text;
      setChangedAt(Date.now());
    }
    const next = parseMenu(lines);
    setMenu((old) => (sameMenu(old, next) ? old : next));
    setQuestion(menuQuestion(lines, wrapped));
    if (!next) setAnswered(null);
  }).current;
  const onUp = useRef((now: boolean) => {
    up.current = now;
    setMenu(null);
    setQuestion(null);
  }).current;

  const offered = shownMenu({ menu, answered, ...a });
  return { offered, question: offered ? question : null, changedAt, onScreen, onUp, answer: setAnswered };
}
