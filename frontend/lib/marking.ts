// What a taker is told about written answers that have no mark yet, and how the open results
// page learns of new marks without a reload (ADR 0031).
//
// The server decides each answer's status from what marking has stored; this file only words
// it, and asks again. Asking is a read: the server never starts marking because a page asked.

import { ApiError, isSessionExpired } from './api.ts';
import { writtenAnswers } from './score.ts';
import type {
  AskAgain,
  Marking,
  MarkingStatus,
  MarkingUnavailable,
  Results,
  RetryRefusal,
  SubjectiveResult,
  WrittenMark,
} from './types.ts';

/** The badge an answer without a mark carries, before its "· –/4". */
export const STATUS_BADGE: Record<MarkingStatus, string> = {
  being_marked: 'Being marked',
  not_set_up: 'AI marking not set up',
  paused: 'Marking paused',
  limit_reached: 'Marking limit reached',
  could_not_be_marked: 'Couldn’t be marked',
};

/** The sentence under such an answer. */
export const STATUS_NOTE: Record<MarkingStatus, string> = {
  being_marked: 'The AI evaluator is marking this answer. Its marks are added to your score when it is done.',
  not_set_up: 'AI marking isn’t set up yet. Your answer is saved and will be marked once it is.',
  paused: 'AI marking is paused for now. Your answer is saved and will be marked when marking resumes.',
  limit_reached:
    'The limit on AI marking has been reached for now. Your answer is saved and will be marked once there is room again.',
  could_not_be_marked: 'The AI evaluator couldn’t mark this answer, so no marks have been added for it.',
};

const UNAVAILABLE_LEAD: Record<MarkingUnavailable, string> = {
  not_set_up: 'AI marking isn’t set up yet.',
  paused: 'AI marking is paused at the moment.',
  limit_reached: 'The limit on AI marking has been reached for now.',
};

/**
 * The start page's notice when a quiz has written questions and AI marking is not available
 * right now. It informs; starting is never blocked.
 */
export function startWarning(unavailable: MarkingUnavailable): string {
  return `${UNAVAILABLE_LEAD[unavailable]} You can still take this quiz: your written answers will be saved and marked later.`;
}

/**
 * Where an answer without a mark is, or `null` for one that has a mark (or is blank, flagged or
 * from before written answers were marked). The server names it; an answer from a server that
 * does not yet (the minute of a deploy) reads by its evaluation alone.
 */
export function statusOf(mark: Pick<WrittenMark, 'evaluation' | 'marking_status'>): MarkingStatus | null {
  if (mark.evaluation === 'unmarked') return 'could_not_be_marked';
  if (mark.evaluation !== 'awaiting') return null;
  return mark.marking_status ?? 'being_marked';
}

/** The order the note above the score speaks in. */
const NOTE_ORDER: MarkingStatus[] = ['being_marked', 'not_set_up', 'paused', 'limit_reached', 'could_not_be_marked'];

function noteSentence(status: MarkingStatus, n: number): string {
  const answers = writtenAnswers(n);
  const waiting = `${answers} ${n === 1 ? 'is' : 'are'} waiting`;
  switch (status) {
    case 'being_marked':
      return `${answers} ${n === 1 ? 'is' : 'are'} being marked.`;
    case 'not_set_up':
      return `${waiting}: AI marking isn’t set up yet.`;
    case 'paused':
      return `${waiting}: AI marking is paused.`;
    case 'limit_reached':
      return `${waiting}: the limit on AI marking has been reached.`;
    case 'could_not_be_marked':
      return `${answers} couldn’t be marked.`;
  }
}

/**
 * The note above the score: one short sentence per status the attempt's written answers are in,
 * saying how many. Empty when every answer has its mark.
 */
export function markingNote(marks: Pick<WrittenMark, 'evaluation' | 'marking_status'>[]): string[] {
  const counts = new Map<MarkingStatus, number>();
  for (const mark of marks) {
    const status = statusOf(mark);
    if (status) counts.set(status, (counts.get(status) ?? 0) + 1);
  }
  return NOTE_ORDER.filter((s) => counts.has(s)).map((s) => noteSentence(s, counts.get(s)!));
}

/** The written answers of a results page, in the shape the marking read gives them. */
export function markingOf(results: Results): Marking {
  const { id, score, max_score, awaiting_count, unmarked_count, provisional } = results.attempt;
  return {
    attempt: { id, score, max_score, awaiting_count, unmarked_count, provisional },
    answers: results.questions
      .filter((q): q is SubjectiveResult => q.kind === 'subjective')
      .map(({ id: qid, points, awarded_points, evaluation, marking_status, feedback, ask_again }) =>
        ({ id: qid, points, awarded_points, evaluation, marking_status, feedback, ask_again })),
  };
}

/**
 * The results page's state with a newer reading of the marks laid over it: the score, and each
 * written answer's mark or status. Everything else (the questions, what was typed, the model
 * answers) is kept as it is; an answer the reading does not name is left alone.
 */
export function withMarking(results: Results, marking: Marking): Results {
  const byId = new Map(marking.answers.map((a) => [a.id, a]));
  const { score, max_score, awaiting_count, unmarked_count, provisional } = marking.attempt;
  return {
    ...results,
    attempt: { ...results.attempt, score, max_score, awaiting_count, unmarked_count, provisional },
    questions: results.questions.map((q) => {
      const now = q.kind === 'subjective' ? byId.get(q.id) : undefined;
      if (q.kind !== 'subjective' || !now) return q;
      const { points, awarded_points, evaluation, marking_status, feedback, ask_again } = now;
      return { ...q, points, awarded_points, evaluation, marking_status, feedback, ask_again };
    }),
  };
}

// -- retry marking (ADR 0032) -------------------------------------------------------------------

/** The button on an answer that couldn't be marked, and in the History row of an attempt with one. */
export const RETRY_LABEL = 'Retry marking';
/** Under an answer too long to send to the evaluator: it has no button. */
export const TOO_LONG_NOTE = 'This answer is too long to be marked.';
/** When the request itself did not get through. Nothing is known to have changed. */
export const RETRY_FAILED = 'The retry could not be sent. Check your connection and try again.';

/** "5 tries left today", "1 try left today". */
export function triesLeft(left: number): string {
  return `${left} ${left === 1 ? 'try' : 'tries'} left today`;
}

/**
 * When the tries return, in the reader's own time and words: "Thu 5:30 am" (how the hour is
 * written follows the reader's language). `locale` and `timeZone` are for tests.
 */
export function returnTime(backAt: number, locale?: string, timeZone?: string): string {
  return new Intl.DateTimeFormat(locale, { weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone })
    .format(new Date(backAt));
}

/** Said in place of the button once the day's tries for an answer are used. */
export function usedUp(again: Pick<AskAgain, 'per_day' | 'back_at'>, locale?: string, timeZone?: string): string {
  const all = `All ${again.per_day} tries for this answer are used for today.`;
  return again.back_at === null ? all : `${all} You can retry from ${returnTime(again.back_at, locale, timeZone)}.`;
}

/**
 * What an answer that couldn't be marked offers its taker: the button with the tries left, or a
 * sentence in its place (the tries are used up; the answer is too long). `null` for every other
 * answer, and for one whose server says nothing about retrying (the minute of a deploy).
 */
export type RetryOffer = { button: true; left: string } | { button: false; text: string };
export function retryOffer(
  mark: Pick<WrittenMark, 'evaluation' | 'ask_again'>, locale?: string, timeZone?: string,
): RetryOffer | null {
  const again = mark.ask_again;
  if (mark.evaluation !== 'unmarked' || !again) return null;
  if (again.too_long) return { button: false, text: TOO_LONG_NOTE };
  if (again.left <= 0) return { button: false, text: usedUp(again, locale, timeZone) };
  return { button: true, left: triesLeft(again.left) };
}

const CANNOT_NOW: Record<MarkingUnavailable, string> = {
  not_set_up: 'AI marking isn’t set up yet',
  paused: 'AI marking is paused for now',
  limit_reached: 'The limit on AI marking has been reached for now',
};

/**
 * What is said under an answer whose retry the server refused, or `null` when the answer already
 * says it by itself (its tries are used up, it is too long: `retryOffer`). A refused retry uses
 * no try, and the sentence says so.
 */
export function refusalNote(why: RetryRefusal): string | null {
  switch (why) {
    case 'not_set_up':
    case 'paused':
    case 'limit_reached':
      return `${CANNOT_NOW[why]}, so this answer can’t be retried now. No try was used.`;
    case 'not_needed':
      return 'This answer no longer needs a retry. No try was used.';
    default:                                       // none_left, too_long, and any word not known yet
      return null;
  }
}

/** Does anything of the attempt offer a retry right now? History shows its button only then. */
export function canRetry(attempt: { status: string; ask_again_count?: number }): boolean {
  return attempt.status !== 'in_progress' && (attempt.ask_again_count ?? 0) > 0;
}

/** The little of `Storage` the hand-over below uses. */
type Kept = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
const refusedKey = (attemptId: string) => `quiz.retry-refused.${attemptId}`;

/**
 * History's button retries an attempt's answers and then opens its results. What the server
 * refused goes along (in the tab's own storage), so the results page can say it under each answer.
 * Storage that is full or switched off loses the sentences, never the retry.
 */
export function keepRefusals(store: Kept, attemptId: string, refused: Record<string, RetryRefusal>): void {
  try {
    if (Object.keys(refused).length > 0) store.setItem(refusedKey(attemptId), JSON.stringify(refused));
    else store.removeItem(refusedKey(attemptId));
  } catch {
    // The results page still shows every answer's own status.
  }
}

/** The refusals `keepRefusals` left for this attempt, by question id, read once and removed. */
export function takeRefusals(store: Kept, attemptId: string): Record<string, RetryRefusal> {
  try {
    const kept = store.getItem(refusedKey(attemptId));
    store.removeItem(refusedKey(attemptId));
    const read: unknown = kept ? JSON.parse(kept) : {};
    if (!read || typeof read !== 'object' || Array.isArray(read)) return {};
    return Object.fromEntries(Object.entries(read).filter(([, why]) => typeof why === 'string')) as Record<string, RetryRefusal>;
  } catch {
    return {};
  }
}

/** The sentences to show under the answers of a results page, by question id, for these refusals. */
export function refusalNotes(refused: Record<string, RetryRefusal>): Record<number, string> {
  const notes: Record<number, string> = {};
  for (const [qid, why] of Object.entries(refused)) {
    const note = refusalNote(why);
    if (note) notes[Number(qid)] = note;
  }
  return notes;
}

/** What the admin page says after its retry of one answer. */
export function adminRetryNote(retry: { refused: RetryRefusal | null; waits_for: MarkingUnavailable | null }): string {
  if (retry.refused === 'too_long') return 'Not retried: this answer is too long to send to a model.';
  if (retry.refused) return 'Not retried: this answer is already marked, or is waiting to be.';
  if (retry.waits_for) return `Set to be marked again. Marking cannot take it now (${STATUS_BADGE[retry.waits_for]}); it is marked when that clears.`;
  return 'Set to be marked again.';
}

// -- asking again -----------------------------------------------------------------------------

/** How often the page asks while an answer is being marked and marks are arriving. */
export const FAST_MS = 5_000;
/**
 * How often it asks otherwise: while nothing is being marked (the answers wait for AI marking
 * to be set up, to resume or for a limit), or once being-marked answers have brought no change
 * for `QUIET_AFTER_MS`. Whatever ends such a wait is seen at the next of these, and the pace
 * goes back to `FAST_MS` while marks arrive.
 */
export const SLOW_MS = 60_000;
export const QUIET_AFTER_MS = 5 * 60_000;
/** After failed reads in a row the wait is `FAST_MS` doubled once per failure, up to this. */
export const MAX_BACKOFF_MS = 5 * 60_000;

/**
 * Why the page stopped asking: nothing is left to wait for, the sign-in ended, or the attempt is
 * no longer there to ask about.
 */
export type StopReason = 'done' | 'signed_out' | 'gone';

export type MarkPollerOptions = {
  /** Reads the marking as it stands (`getMarking`). */
  read: () => Promise<Marking>;
  /** Called with every reading that differs from the one before it. */
  onChange: (marking: Marking) => void;
  /** Called once, when the poller stops for good. */
  onStop?: (why: StopReason) => void;
  /** Is the tab in the background? While it is, nothing is asked. */
  hidden: () => boolean;
  now?: () => number;
};

/** Everything of a reading that a taker could see change, as one string. */
function fingerprint(marking: Marking): string {
  const { score, max_score, awaiting_count, unmarked_count, provisional } = marking.attempt;
  return JSON.stringify([
    score, max_score, awaiting_count, unmarked_count, provisional,
    marking.answers.map((a) => [
      a.id, a.evaluation, statusOf(a), a.awarded_points, a.feedback,
      a.ask_again ? [a.ask_again.left, a.ask_again.back_at, a.ask_again.too_long] : null,
    ]),
  ]);
}

const isWaiting = (marking: Marking) => marking.answers.some((a) => a.evaluation === 'awaiting');
const isBeingMarked = (marking: Marking) => marking.answers.some((a) => statusOf(a) === 'being_marked');

/**
 * Keeps an open results page current: asks for the marking again and again, and hands over every
 * reading that differs from the last.
 *
 * - It asks every `FAST_MS` while an answer is being marked and something changed in the last
 *   `QUIET_AFTER_MS`, and every `SLOW_MS` otherwise.
 * - It stops for good when no answer is awaiting any more (each is marked, or could not be), when
 *   the sign-in has ended, and when the server says the attempt is not there. It never reloads
 *   the page.
 * - While the tab is hidden it asks nothing. Call `visibilityChanged()` when that changes: back
 *   in view, it asks at once if its wait has already passed, else after the rest of it.
 * - A read that fails is not shown. The wait doubles with each failure in a row, up to
 *   `MAX_BACKOFF_MS`, and is back to normal after the next read that works.
 */
export class MarkPoller {
  private last: Marking;
  private print: string;
  private changedAt: number;
  private readAt: number;
  private failures = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private reading = false;
  private stopped = false;
  private readonly now: () => number;
  private readonly options: MarkPollerOptions;

  constructor(initial: Marking, options: MarkPollerOptions) {
    this.options = options;
    this.now = options.now ?? Date.now;
    this.last = initial;
    this.print = fingerprint(initial);
    this.changedAt = this.readAt = this.now();
  }

  /** Begin. Stops at once, with `onStop('done')`, when nothing is awaiting. */
  start(): void {
    this.plan();
  }

  /** Stop for good, without `onStop` (the page is going away). */
  stop(): void {
    this.stopped = true;
    clearTimeout(this.timer);
  }

  /** The tab was hidden or came back into view. */
  visibilityChanged(): void {
    if (!this.stopped) this.plan();
  }

  /** Is it still asking (or would be, with the tab in view)? */
  get active(): boolean {
    return !this.stopped;
  }

  /** How long to wait between two reads, as things stand. */
  delay(): number {
    if (this.failures > 0) return Math.min(MAX_BACKOFF_MS, FAST_MS * 2 ** this.failures);
    return isBeingMarked(this.last) && this.now() - this.changedAt < QUIET_AFTER_MS ? FAST_MS : SLOW_MS;
  }

  private finish(why: StopReason): void {
    this.stop();
    this.options.onStop?.(why);
  }

  private plan(): void {
    clearTimeout(this.timer);
    if (this.stopped || this.reading) return;
    if (!isWaiting(this.last)) return this.finish('done');
    if (this.options.hidden()) return;             // asks again once visibilityChanged() says it is back
    const wait = Math.max(0, this.readAt + this.delay() - this.now());
    this.timer = setTimeout(() => void this.ask(), wait);
  }

  private async ask(): Promise<void> {
    if (this.stopped || this.reading || this.options.hidden()) return;
    this.reading = true;
    try {
      const marking = await this.options.read();
      this.failures = 0;
      if (this.stopped) return;
      const print = fingerprint(marking);
      this.last = marking;
      if (print !== this.print) {
        this.print = print;
        this.changedAt = this.now();
        this.options.onChange(marking);
      }
    } catch (error) {
      if (this.stopped) return;
      if (isSessionExpired(error)) return this.finish('signed_out');
      if (error instanceof ApiError && error.status === 404) return this.finish('gone');
      this.failures += 1;
    } finally {
      this.readAt = this.now();
      this.reading = false;
    }
    this.plan();
  }
}
