# 34. The evaluator's whole feedback is stored, in a second column, and long feedback opens and closes on the results page

Status: Accepted. Amends [ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md) (the feedback shown is no longer capped at 300 characters)
Date: 2026-12-25

## Context

The owner, reading a results page on a desktop: "why is the AI feedback message getting
cut? shouldn't it be 'show this much' and then 'expand to know full', close to view less.
that typical toggle that almost every read friendly app gives." The block ended "…the
claim that servers must share a database is…".

The text was cut before it was saved, so there was nothing a toggle could open:

- `rubric.clean_feedback` cut the evaluator's feedback to `FEEDBACK_MAX = 300` characters,
  at a word, with an ellipsis. The prompt asks for "at most two sentences and under 300
  characters" and a real model does write more.
- The column it is saved in, `attempt_text_marks.feedback` (migration 0009), carries
  `CHECK (length(feedback) <= 400)`.

SQLite, and so D1, cannot drop or widen a column's CHECK without rebuilding the table.
`attempt_text_marks` holds every mark ever given, and it is not rebuilt for this.

## Decision

### The whole text is stored, in a second column

Migration `0017_whole_feedback.sql` adds one column, `attempt_text_marks.feedback_full
TEXT`, and changes nothing that exists.

| The feedback is | `feedback` holds | `feedback_full` holds |
|---|---|---|
| 400 characters or fewer | all of it, as before | `NULL` |
| longer | its sentences up to the last one that ends within 400 characters | all of it |

A reader takes `COALESCE(feedback_full, feedback)`: there is one read of a mark's feedback
(`D1AttemptRepository.with_marks`), and the results and the open page's marking reads both
go through it. `save_mark` stays the only writer and writes both columns in its one
statement (`d1/evaluations._feedback_columns`).

`feedback` is kept filled, and never left empty for a long mark, for two reasons. Its CHECK
must hold or the statement that saves the mark fails. And it is what a Worker from before
this change reads: after a rollback every mark still shows feedback, whole when it fits and
as whole sentences when it does not.

`feedback_full` has no CHECK on its length, on purpose: a length nobody expected must
never fail the save of a mark.

### Nothing is cut mid-sentence, and the cap is a safety cap

`clean_feedback` still makes the text plain and single-spaced. It no longer shortens a
real reply. `FEEDBACK_MAX` is now 20,000 characters: the prompt asks for 300, a real reply
runs to a few hundred, and the call's output cap (2,600 tokens, thinking included) ends a
reply at roughly half of that. Text past it is shortened by `rubric.shorten`, which keeps
whole sentences up to the last one that ends within the limit and only cuts at a word, with
an ellipsis, when not even the first sentence fits. The same function makes the copy in
`feedback`. In every case the verdict is kept and the mark is saved: an overlong reply
costs the answer nothing.

### Hidden answers

`hide_answer_terms` runs on the whole cleaned text, as it did, before anything is stored.
Until now a cut at 300 characters could also happen to remove a sentence that named the
hidden answer; nothing is cut now, so the check is the only guard, and it reads every
sentence. The copy in `feedback` is made from the checked text, so neither column holds a
dropped sentence.

### The results page

`Feedback.tsx` shows a marked answer's feedback. Long feedback shows its first lines,
ending in an ellipsis, with **Show more** under it; opened, it shows everything with
**Show less**. Short feedback shows no control.

- **Long is measured, not counted.** The component compares the height of the whole text
  as laid out with the height of the lines shown (`lib/clamp.isLong`), before the first
  paint and again whenever the text's box changes (a `ResizeObserver`: the window, a
  rotation, a late font). So a phone and a desktop each decide for themselves, and the
  same text can have the control on one and not on the other.
- **4 lines on a desktop, 6 on a phone** (`--lines` in `globals.css`, the one place the
  number is set; the component reads it). A phone's line holds about half as much, and 4
  lines there would put the control on most two-sentence feedback.
- **Text one line over is shown whole.** The control takes a line itself, so opening would
  reveal a single line.
- **A measurement that cannot be read shows everything.** The text is shortened only once
  it has been measured as long, so text is never hidden without a control to open it.
- **The control is a real `<button>`**, operable by keyboard, with `aria-expanded` and
  `aria-controls` naming the text. The whole text stays in the page when shortened, so a
  screen reader reads all of it either way. On a phone the button is 44 px tall.
- Closing a text longer than the screen keeps the button on screen.

The page asks for nothing new: the whole text arrives in the results it already reads.

## Consequences

- A mark saved from now on keeps all of the evaluator's feedback.
- **Feedback that was saved cut stays cut.** Its missing text was never stored, and no
  answer is marked again to recover it.
- A results response can be larger. A reply at the safety cap is 20,000 characters; a
  real one is a few hundred.
- The prompt still asks for under 300 characters. Asking for more, or for less, is a change
  to the rubric and its cost, and is not made here.
- The open page's read every 5 seconds (`GET /attempts/{id}/marking`) carries each marked
  answer's whole feedback, as it carried the cut one.

### Rollback

Redeploy the previous Worker. It names every column it reads and writes and never
`feedback_full`. It shows `feedback`: the whole text for every mark that fits 400
characters, and the sentences that fit for a longer one. A mark it saves leaves
`feedback_full` `NULL`, which the newer Worker reads as "the whole text is in `feedback`".
The column can stay in place, unused. Nothing has to be undone in D1. The frontend rolls
back with its own deploy; the older page shows whatever text it is sent, whole, with no
control.

## Alternatives rejected

- **Rebuild `attempt_text_marks` without the CHECK.** It would copy and replace every mark
  ever given to change one constraint. Refused outright.
- **Leave `feedback` `NULL` for a long mark.** A rollback would then show no feedback at
  all for those marks.
- **Always write both columns.** It would store every short feedback twice for nothing.
- **A toggle only.** There would be nothing to open: the rest of the reply was never
  stored.
- **Decide "long" by a count of characters.** A count that suits a desktop is wrong on a
  phone, and the other way round.

## Evidence

Every evaluator in these tests is a stand-in (`FakeEvaluator`); no test calls a model.

- `backend/test/test_evaluation.py`: a reply of 568 characters is stored whole and reaches
  the results and the marking read (the regression: it ended "…matched…" at 300 before);
  feedback that fits is stored in the first column alone; with answers hidden, sentences
  naming the hidden answer past the 300th and 400th character are dropped from both
  columns; replies of 700,000 and 500,000 characters keep their mark and are stored
  within the cap.
- `backend/test/test_migration.py` (`WholeFeedbackMigrationTest`): 0017 is one added
  column and changes no row; a mark saved before it reads as it did; the first column
  still refuses 401 characters and the new one takes 500,000; the statements of the
  Worker from before it still read and write marks.
- `frontend/lib/clamp.test.ts`: the measuring rule.
- `frontend/shell-contract/overflow.test.mjs`: in headless Chrome through the real
  site-shell, on a phone and a desktop in both themes: long feedback shows 6 or 4 lines
  with "Show more", opens from the keyboard to all of it with "Show less" and the focus
  kept, closes again; short feedback has no control; a middling one has the control on the
  phone only; the page stays exactly as wide as the screen in both states.
- Looked at in Chrome against a local stack (the real backend over SQLite, a stand-in
  evaluator, the built export through site-shell), at 390 px and 1280 px in both themes.

## What is not covered

- No real model was called, so how long a real reply is today is known only from the
  owner's screenshot.
- Safari and Firefox were not run. The shortening uses `-webkit-line-clamp`, which both
  support; if one did not, the text would show whole with a control that changes nothing.
