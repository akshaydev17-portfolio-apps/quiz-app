// The banner a taker is shown when one of their quizzes has a marking problem that the app has
// told them about (ADR 0033): marking stopped before it finished the quiz, or an answer of it
// couldn't be marked.
//
// The server decides which alerts are shown and to whom; this file only words them. An alert is
// shown while its problem stands and it has not been dismissed, so a banner goes away by itself.

import type { MarkingAlert } from './types.ts';

/** The banner's label: the same two words the email carries above its heading. */
export const ALERT_LABEL: Record<MarkingAlert['kind'], string> = {
  paused: 'Marking paused',
  could_not_be_marked: 'Couldn’t be marked',
};

/** The link to the quiz's results, and the button that puts the banner away. */
export const ALERT_LINK = 'See your results';
export const ALERT_DISMISS = 'Dismiss';

/** How often a page that shows a banner asks whether its problem is over. */
export const ALERT_RECHECK_MS = 60_000;

/** How many more times it asks once it shows none, in case the banner belongs back. */
export const ALERT_EMPTY_RECHECKS = 5;

/**
 * What a banner says, in two parts so the quiz's name can be set apart: how many answers of
 * which quiz, then what becomes of them. The same as the email says, in fewer words.
 */
export function alertText(alert: MarkingAlert): { before: string; quiz: string; after: string } {
  const n = alert.answers;
  const before = `${n} of your answers in `;
  if (alert.kind === 'paused') {
    return {
      before,
      quiz: alert.quiz,
      after: ` ${n === 1 ? 'isn’t' : 'aren’t'} marked yet. Your answers are saved, and they’ll be marked automatically when marking resumes.`,
    };
  }
  return {
    before,
    quiz: alert.quiz,
    after: ' couldn’t be marked. Your answers are saved, and you can retry marking from your results where that’s possible.',
  };
}

/**
 * The banners a page shows, of those the server lists. A quiz's own results page leaves out the
 * banners about that quiz (`open`): the note under its title already says what they would.
 * Banners about the reader's other quizzes stay.
 */
export function alertsShown(alerts: MarkingAlert[], open?: string | null): MarkingAlert[] {
  return open ? alerts.filter((alert) => alert.attempt_id !== open) : alerts;
}

/** Where a banner's link leads: the results of the quiz it is about. */
export function alertHref(alert: Pick<MarkingAlert, 'attempt_id'>): string {
  return `/results?attempt=${encodeURIComponent(alert.attempt_id)}`;
}

/** One banner among those shown: an alert is one quiz and one kind of problem. */
export function alertKey(alert: Pick<MarkingAlert, 'attempt_id' | 'kind'>): string {
  return `${alert.attempt_id}:${alert.kind}`;
}
