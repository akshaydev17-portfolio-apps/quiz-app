/**
 * Whether a block of text is long enough to be shown shortened, with a control that opens it.
 *
 * `fullHeight` is the height of the whole text as laid out at the reader's width, `lineHeight` the
 * height of one of its lines (both in pixels, as the browser measured them), and `lines` how many
 * lines the shortened text shows. So the answer follows the reader's screen and font, never a
 * count of characters.
 *
 * The control takes a line itself, so text only one line over is shown whole: opening it would
 * reveal a single line. A measurement that cannot be read (no line height, no line count) says
 * "not long", which shows the whole text and no control: text is never hidden without a way to
 * open it.
 */
export function isLong(fullHeight: number, lineHeight: number, lines: number): boolean {
  if (!(fullHeight > 0) || !(lineHeight > 0) || !(lines > 0)) return false;
  // Half a line of tolerance: a browser reports heights rounded to whole pixels.
  return fullHeight > (lines + 1.5) * lineHeight;
}
