/**
 * What the admin editor sends when it saves: only what was changed on the page
 * (`PATCH /quiz/api/admin/sets/{id}`, ADR 0024).
 *
 * Each question carries a version. A save names every question it replaces with the
 * version this page read for it, and is refused, with nothing written, only when one of
 * those questions was written or moved somewhere else in the meantime. So two people who
 * edit different questions of one quiz both save.
 *
 * The quiz's own fields (title, time limit, …) and its list of questions (adding and
 * removing) change the whole quiz: a save that carries any of them also sends the
 * quiz's `revision`, and is refused when anything at all was written to the quiz since.
 */

import type { AdminQuestion } from './types';

/** A question in its import shape, as the editor reads it and sends it. */
export type QuestionPayload = AdminQuestion;

/** Where a question on the page came from: its place and version when the page read it. */
export type Origin = {
  /** Counted from 1, as the server counts. */
  position: number;
  version: number;
  /** `fingerprint` of the question as it was read, to tell whether it was changed here. */
  saved: string;
};

/** A question as the page holds it; `origin` is null for one added on this page. */
export type EditedQuestion = { origin: Origin | null; removed: boolean; payload: QuestionPayload };

/** The quiz's own fields, as the editor sends them. */
export type SettingsPayload = Record<string, string | number | boolean | null>;

export type SetChanges = {
  /** The quiz's revision as read: sent only with `settings`, `delete` or `add`. */
  revision?: number;
  settings?: SettingsPayload;
  questions?: { position: number; version: number; question: QuestionPayload }[];
  /** Positions, as read, of the questions removed on this page. */
  delete?: number[];
  /** The questions added on this page, in order; each goes at the end. */
  add?: { question: QuestionPayload }[];
};

/** A question's content as one string, so two can be compared. */
export const fingerprint = (question: QuestionPayload) => JSON.stringify(question);

/**
 * The save for a page that read the quiz at `revision` with `savedSettings`, and now
 * holds `settings` and `questions`. `null` when nothing was changed, so there is nothing
 * to send.
 */
export function changesOf(
  revision: number,
  savedSettings: SettingsPayload,
  settings: SettingsPayload,
  questions: EditedQuestion[],
): SetChanges | null {
  const changed: SettingsPayload = {};
  for (const [name, value] of Object.entries(settings)) {
    if (savedSettings[name] !== value) changed[name] = value;
  }
  const edits: NonNullable<SetChanges['questions']> = [];
  const removed: number[] = [];
  const added: NonNullable<SetChanges['add']> = [];
  for (const q of questions) {
    if (!q.origin) {
      // Added here and removed again before saving: it was never part of the quiz.
      if (!q.removed) added.push({ question: q.payload });
    } else if (q.removed) {
      removed.push(q.origin.position);
    } else if (fingerprint(q.payload) !== q.origin.saved) {
      edits.push({ position: q.origin.position, version: q.origin.version, question: q.payload });
    }
  }
  const wholeQuiz = Object.keys(changed).length > 0 || removed.length > 0 || added.length > 0;
  if (!wholeQuiz && edits.length === 0) return null;
  return {
    ...(wholeQuiz ? { revision } : {}),
    ...(Object.keys(changed).length ? { settings: changed } : {}),
    ...(edits.length ? { questions: edits } : {}),
    ...(removed.length ? { delete: removed } : {}),
    ...(added.length ? { add: added } : {}),
  };
}

/** "question 3", "questions 3 and 8", "questions 3, 8 and 9". */
export function questionList(positions: number[]): string {
  const sorted = [...positions].sort((a, b) => a - b);
  if (sorted.length === 1) return `question ${sorted[0]}`;
  return `questions ${sorted.slice(0, -1).join(', ')} and ${sorted[sorted.length - 1]}`;
}
