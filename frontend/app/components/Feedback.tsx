'use client';

import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { isLong } from '../../lib/clamp';

/**
 * The AI evaluator's feedback on a written answer, on results: plain text, exactly as stored.
 *
 * Long feedback shows its first lines with "Show more" under it; opened, it shows everything with
 * "Show less". Short feedback shows no control. "Long" is measured, at the reader's own width and
 * font (`isLong`), and measured again when either changes, so a phone and a desktop each decide for
 * themselves. How many lines the shortened text shows is the stylesheet's (`--lines`).
 *
 * The control is a real button that names the text it opens (`aria-controls`) and says whether it
 * is open (`aria-expanded`). The whole text stays in the page when shortened, so a screen reader
 * reads all of it either way.
 */
export default function Feedback({ text }: { text: string }) {
  const id = useId();
  const body = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const [long, setLong] = useState(false);
  const [open, setOpen] = useState(false);

  // Before the first paint, and whenever the text's box changes (the window, the font, the
  // text): is the whole text taller than the lines the shortened text shows?
  useLayoutEffect(() => {
    const el = body.current;
    if (!el) return;
    const measure = () => {
      const style = getComputedStyle(el);
      setLong(isLong(el.scrollHeight, parseFloat(style.lineHeight), parseInt(style.getPropertyValue('--lines'), 10)));
    };
    measure();
    const watching = new ResizeObserver(measure);
    watching.observe(el);
    return () => watching.disconnect();
  }, [text]);

  // Closing a text longer than the screen would leave the reader below it, looking at another
  // question: keep the control, where they just pressed, on screen.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !open) toggle.current?.scrollIntoView({ block: 'nearest' });
    wasOpen.current = open;
  }, [open]);

  return (
    <div className="answer-block feedback">
      <span className="mc lab">Feedback · AI evaluator</span>
      <div id={id} ref={body} className={long && !open ? 'typed clamped' : 'typed'}>{text}</div>
      {long && (
        <button ref={toggle} type="button" className="more" aria-expanded={open} aria-controls={id}
                onClick={() => setOpen((was) => !was)}>
          {open ? 'Show less' : 'Show more'}
        </button>
      )}
    </div>
  );
}
