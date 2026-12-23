// What a taker is told about written answers that have no mark yet, and how the open results
// page learns of new marks without a reload (ADR 0031).
//
// The server decides each answer's status from what marking has stored; this file only words
// it, and asks again. Asking is a read: the server never starts marking because a page asked.

import { ApiError, isSessionExpired } from './api.ts';
import { writtenAnswers } from './score.ts';
import type { Marking, MarkingStatus, MarkingUnavailable, Results, SubjectiveResult, WrittenMark } from './types.ts';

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
      .map(({ id: qid, points, awarded_points, evaluation, marking_status, feedback }) =>
        ({ id: qid, points, awarded_points, evaluation, marking_status, feedback })),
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
      const { points, awarded_points, evaluation, marking_status, feedback } = now;
      return { ...q, points, awarded_points, evaluation, marking_status, feedback };
    }),
  };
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
    marking.answers.map((a) => [a.id, a.evaluation, statusOf(a), a.awarded_points, a.feedback]),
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
