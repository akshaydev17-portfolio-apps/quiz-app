# 32. An answer that couldn't be marked can be set to be marked again: by its taker five times a day, by an admin without a limit, in one guarded write

Status: Accepted. Amends [ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md) ("Couldn't be marked": the admin's re-run is no longer the only way back) and [ADR 0031](0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md) (the results page and History offer a retry, and History's score cell has two lines)
Date: 2026-12-23

## Context

This is item 3 of the owner's plan for AI marking. Items 1, 2 and 4 are live
([ADR 0029](0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md),
[ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md),
[ADR 0031](0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md)).
After item 2, an answer the evaluator gives up on (three replies that are no verdict, or
six calls lost) is stored as a waiting answer with `failed_at` set and reads *Couldn't be
marked*. Background marking skips it. The only way back was the admin's "Re-run awaiting
evaluations", which takes every waiting answer at once and that only the admin can press.

Given with the go-ahead:

1. Takers get "Retry marking" on each question that shows "Couldn't be marked", and in
   History for an attempt that has such answers.
2. 5 tries per question per day for a taker, enforced on the server. Show tries left, and
   say plainly when they are used up and when they return.
3. Admin gets a list of all answers that could not be marked, across takers, with a retry
   and no daily limit.
4. Never on an already marked answer: checked on the server at save time, not only by
   hiding the button. Two clicks, two tabs, or a click while the background run holds the
   answer cause one call and one mark, and the score is re-totalled the way item 1 does it.
5. A retry goes through the marking of items 1 and 2: same slots, waits, monthly cap and
   daily limits. It returns at once; the page shows "Being marked" and updates by itself
   as in item 4. A retry that cannot run now (paused, limit reached, not set up) says so
   and does not use up a try.
6. A taker can retry only their own answers.

Decided on 2026-12-23, where the plan left a choice:

- **History's "Retry marking" is a button that retries.** One press retries every answer
  of the attempt that can be retried now, one try each, and opens that attempt's results,
  where each answer shows its own status, tries and refusal.
- **A day is the UTC day.** The time the tries return is shown in the reader's own time.
- **An admin's retry is always accepted** and says how marking stands.
- **An answer too long to send has no button**, and says "This answer is too long to be
  marked."

Added the same day, after the phone layout follow-up (PR 47) merged: History at 1280 px
showed one long score line ("−13.5 / 24 so far · 2 awaiting · 1 couldn't be marked") that
pushed the score column off the right edge. This change touches that cell, so it fixes it.

## Decision

### A retry is one conditional write, and nothing else

A retry writes the answer's own row in `attempt_text_marks` and no other row: no mark, no
attempt, no ledger row.

| Field | After a retry | Why |
|---|---|---|
| `failed_at` | `NULL` | The answer is a waiting answer again, so item 2's runs take it. |
| `bad_replies`, `lost_calls` | `0` | Item 2's full count again, as the admin's re-run gives. |
| `next_try_at` | `NULL` | Due now (migration 0014). |
| `reason` | `retry requested` | The admin's queue shows why it waits. Takers never get this text. |
| `retry_day`, `retry_count` (new) | today, and one more | The taker's count for the day. An admin's retry writes neither. |
| `status`, `awarded`, `level`, `feedback`, `tries`, `cut_offs`, `claim` | unchanged | `status` stays `awaiting`. No award is written. |

The `UPDATE` (`D1EvaluationRepository.retry`) matches only when all of these hold:

- the row is this attempt's and this question's;
- `status = 'awaiting'`, `failed_at IS NOT NULL` and `claim IS NULL`: it "couldn't be
  marked" and no run holds it;
- for a taker: the attempt is the caller's and is finished, and `retry_day` is not today
  or `retry_count < 5`.

It ends in `RETURNING`, so the request knows whether its own statement changed the row.
The owner, the state and the day's count are all in that statement's `WHERE`, so the
check and the write are one step. The count is raised in the same statement: a try is
exactly a row this `UPDATE` changed. A retry of several answers (History) sends one such
statement per answer in one batch, and each answer is decided by its own.

Anything else is a refusal that changes nothing. The words the server gives for it:

| Refusal | When |
|---|---|
| `not_set_up`, `paused`, `limit_reached` | Marking could not take a call for this answer now. Takers only. |
| `too_long` | The answer with its question is over the size a call may have. Nothing can change that. |
| `none_left` | The taker's five retries of this answer today are used. |
| `not_needed` | The answer is marked, already waiting, or held by a run. |

Another person's attempt, and an attempt that does not exist, answer `404 attempt not
found` with the same body: a taker learns nothing about an attempt that is not theirs.

### "Cannot run now" is decided before the write

Before the write, a taker's retry asks whether marking could take a call for the answer
now, with the read item 4 uses (`marking_now`: entries, keys, the month's spend, today's
count, pauses; no model call, no write). If the answer is not set up, paused or limit
reached, the retry is refused, nothing is written and no try is used.

One thing is judged differently from item 4's statuses. A key marked out of credit or
refused gets a test call once an hour, made with a waiting answer (ADR 0030), and when
every unmarked answer "couldn't be marked" nothing is waiting to make it. So a retry judges
a marked key as a run does (`unusable_now`): until the test is due it is refused as
`paused` and uses no try; once it is due it is accepted, uses a try, and the head start
makes the test call with that answer. If the key works, the answer is marked and the key's
mark is cleared. If it is still refused, the answer waits, reads *Marking paused*, and is
marked when the key works; that refusal does not count towards "couldn't be marked". This
is the one case where a try is used by rule on an answer that may end in waiting. History's
retry and what an admin's retry says it waits for follow the same rule. The statuses and
the start page's notice do not: they say paused until the key has worked.

This read and the write are two steps. If marking stops in the moment between them, the
try is used and the answer waits like any other waiting answer; item 2 marks it when
marking resumes. Closing that gap would mean copying marking's routing into SQL. It is
left open.

### Marking is item 2's, unchanged

A retried answer is an ordinary waiting answer that is due. After the write succeeds, the
request hands the head start a submit uses (`EvaluationService.evaluate` for that attempt)
to `ctx.waitUntil` and responds. No provider is called inside the request. If the runtime
drops the hand-off, the every-minute sweep takes the answer.

So a retry runs under the same five slots per model endpoint, the same waits and pauses,
the monthly cap and the daily limits. An answer that fails again takes item 2's waits and
reads "couldn't be marked" again after three replies that are no verdict; it can be
retried while tries remain. A mark is saved only under a run's claim while the row still
awaits, and the save re-totals the score from the stored rows (ADR 0029).

### Why two clicks, two tabs or a click during a run give one call and one mark

- D1 runs one statement at a time. The first retry clears `failed_at`; the second
  `UPDATE` then matches no row, is refused as `not_needed`, uses no try and starts no head
  start.
- After the first retry the answer is due. A run sends it only after claiming its row,
  one holder at a time (ADR 0030).
- A run holds a "couldn't be marked" answer only through the admin's re-run, which clears
  `failed_at` as it claims. A click then finds `failed_at` empty and is refused.
  Background runs never claim a failed answer.
- A mark being saved means the answer is claimed, so a racing retry is refused. A retry
  that lands first is followed by one claim and one save.

### Five a day, by the UTC day

Two columns on `attempt_text_marks` (migration 0015): `retry_day` (a UTC day) and
`retry_count`. The count is per answer, not per attempt or per person. On another day the
stored count means nothing: the first retry of a new day sets it to 1. Tries return at the
next 00:00 UTC; the server gives that moment (`back_at`) and the page shows it in the
reader's own time (05:30 in India).

The UTC day is the day the daily marking limits already roll over on. A rolling 24 hours
would need a row per click.

An admin's retry from the admin list has no limit and writes neither column. An admin
retrying their own answer on their own results page is a taker there, with five a day.

Spend: each accepted retry allows item 2's bound again, at most 8 calls counted on the
answer, so at most 40 calls a day for one answer through its taker, each under the cap,
the daily limits and the slots.

### The routes

| Route | For | Answers |
|---|---|---|
| `POST /attempts/{id}/answers/{questionId}/retry-marking` | the attempt's taker | `200` `{waiting_again, refused, marking}` |
| `POST /attempts/{id}/retry-marking` | the attempt's taker (History) | the same, for every answer of the attempt that could be retried |
| `POST /admin/attempts/{id}/answers/{questionId}/retry-marking` | admins (`403 admin only` otherwise) | the evaluators page, plus `retry: {refused, waits_for}` |

A taker's retry answers `200` whether it was accepted or refused: `waiting_again` lists
the answers now waiting, `refused` gives the word for each one that was not, and `marking`
is what `GET /attempts/{id}/marking` returns, so the page continues from the response
without another read. `409` while the attempt is in progress; `404 answer not found` for
a question that is not a written answer of the attempt.

A taker's reads gain `ask_again: {left, per_day, back_at, too_long}` on an answer that
couldn't be marked, and History's rows gain `ask_again_count`: how many of the attempt's
answers a retry can be asked for now. Whether History shows the button comes from that
number, not from the count of failed answers. The field names avoid the admin's words:
the test that searches every taker read for them is unchanged, and it now reads the retry
responses too.

### What the taker sees

On the results page, under an answer that reads *Couldn't be marked*:

| Case | Words |
|---|---|
| Button | **Retry marking**, with `5 tries left today` or `1 try left today` beside it |
| After a click that worked | The badge becomes *Being marked*, and item 4's poll resumes |
| Used up | `All 5 tries for this answer are used for today. You can retry from Thu 05:30.` No button. |
| Too long | `This answer is too long to be marked.` No button. |
| Refused, not set up | `AI marking isn’t set up yet, so this answer can’t be retried now. No try was used.` |
| Refused, paused | `AI marking is paused for now, so this answer can’t be retried now. No try was used.` |
| Refused, limit reached | `The limit on AI marking has been reached for now, so this answer can’t be retried now. No try was used.` |
| Refused, no longer failed | `This answer no longer needs a retry. No try was used.` |
| The request failed | `The retry could not be sent. Check your connection and try again.` |

The poll of ADR 0031 stops when nothing is left to wait for, which includes a page whose
answers all couldn't be marked. A retry starts it again from the retry's own response,
with no reload.

In History, a row whose attempt has an answer that can be retried now shows **Retry
marking** under its score. One press sends one request for the attempt and opens its
results. What was refused is handed to that page (session storage, read once), so each
answer says there what happened to it. The button is disabled while the request is out, so
a double press sends one request; two requests give one retry per answer in any case.

### History's score cell

The score is on the first line. Under it, smaller, are the counts of written answers
without a mark, each an unbreakable phrase (`2 awaiting ·`, `1 couldn’t be marked`), so a
narrow cell breaks between two counts and never inside one. Then the retry button.

The page is at most 845 px wide. With the counts allowed to break between them, the score
column is as wide as the score line and the quiz name column keeps 38% (321 px). Holding
both counts on one line would take 80 px of that from the name, and ordinary names would
wrap; so on a desktop two counts are on two lines.

The table becomes a block per attempt up to 768 px (it was 640 px): between those widths
the five columns need more than the page has.

On a phone, a result's option keeps the row for its text. The "your pick" tag is under the
text, in line with it, instead of in a column beside it.

### What the admin sees

A section "Couldn’t be marked" on the AI evaluators page lists each such answer, newest
first, 200 at most with the total above: the quiz and question number, the start of the
prompt, the taker's name and email, when it was given up on, the stored reason and the
calls made for it, and **Retry marking**.

An admin's retry is the same write without the taker's conditions. It is accepted while
marking cannot run: the answer leaves the list and item 2 marks it once the key, cap or
pause is fixed. The page says `Set to be marked again.`, with `Marking cannot take it now
(<status>); it is marked when that clears.` when that is so. A retry of an answer too long
to send is refused and says so.

An admin's retry goes through marking as any waiting answer does, the daily limits
included. "Re-run awaiting evaluations" stays the one action that skips the daily limits.

### The migration

`0015_retry_marking.sql` adds `retry_day TEXT` and `retry_count INTEGER NOT NULL DEFAULT 0
CHECK (retry_count >= 0)` to `attempt_text_marks`. Nothing is dropped or rewritten. No
index is added: the admin's list reads the rows with status `awaiting` through the index
of migration 0009.

Rollback is a redeploy of the previous Worker. It names every column it writes and reads
neither new one, so the columns can stay.

### What does not change

How and when marking runs, what a call's result does, the five statuses and their words,
the read the open page repeats, the admin's re-run, and every stored mark. An answer an
earlier version flagged and scored 0 is not offered a retry. A marked answer is never
marked again.

## Consequences

- A taker with a "couldn't be marked" answer no longer waits for the admin.
- A retry costs model calls the taker chooses to cause: at most 40 a day for one answer,
  inside the cap and the daily limits.
- One more subrequest-bounded request. Measured against the Workers Free plan's 50: a
  History retry with its head start uses up to 42 (ten calls, the sweep marks the rest),
  one answer's retry 13, an admin's retry with the page it answers with 19, a refusal 5.
- The narrow gap between "can marking run" and the write can cost a try without a call
  being made at once. The answer is still marked when marking resumes.
- An answer too long to send stays "couldn't be marked" for good. Nothing offers to change
  it.
- On a desktop, two counts in History take two lines.

## Alternatives rejected

- **A link in History to the results page, instead of a button.** Proposed, and not
  chosen: the owner wanted one press to retry.
- **A rolling 24 hours, or the owner's local day.** A row per click, or one time zone for
  every taker.
- **Refusing an admin's retry while marking cannot run.** The admin would have to come
  back and press again after fixing the cause.
- **A button on an answer too long to send.** Each press would use a try and fail again
  within the second.
- **Checking the state in the request and then writing.** Two tabs would both pass the
  check. The condition is in the statement that writes.
- **A table of retries.** Nothing reads a history of clicks; a count for the day is all
  the rule needs.
- **Both counts on one line in History at desktop widths.** See "History's score cell".

## Evidence

No provider was called by any test or check, and the owner's key and entry were not used,
read or changed. Every model here is a stand-in, named as one where it is defined.

- `backend/test/test_marking_retry.py` (33 tests): the real `Api` in-process over a real
  SQLite database with every migration, and a stand-in endpoint in place of the model.
  One call and one mark under two retries that both read the answer as failed, under a
  second click while the first call is out, under a retry while an admin's re-run holds
  the answer, and under a retry whose write lands while a run is marking or has marked.
  From separate connections at the same moment: two tabs and History; retries, a sweep
  and an admin's re-run. A marked answer and one already waiting refuse and are untouched.
  Another taker's answer refuses like one that does not exist. The sixth retry of a day
  refuses, and the count returns at the next UTC day, the moment the server states.
  Paused, cap reached and not set up refuse with no row changed and no call. With the one
  key marked by Check now and nothing waiting, a retry is refused until the hourly test is
  due, then makes that one call: marked if the key works, waiting if not. The person's
  daily limit and a cap with room for one call still bind a retry. The score after a
  retried mark is the sum of the stored rows. An admin's retry has no count, leaves the
  taker's alone, is accepted while marking cannot run, and is refused to others. History:
  one press retries what can be and leaves the rest; a double press gives one retry per
  answer. The subrequest counts above.
- `backend/test/test_migration.py`: 0015 adds two columns and nothing else, changes no
  row, and the previous Worker's statements still work over it; an answer given up on
  before the migration can be retried with a full count.
- Every retry response a test receives is searched for the admin's words (a stored
  reason, a provider or model name, a column of the marks table, "retry", "tries"), as
  `backend/test/test_marking_status.py` does for the taker's reads; none holds any.
- `frontend/lib/marking.test.ts`, `frontend/lib/score.test.ts`: the words, the return time
  in the reader's time zone, the refusals handed from History to the results page, the
  poll resuming from a retry's response, and History's score in a line and counts.
- `frontend/shell-contract/overflow.test.mjs`, in headless Chrome over the built pages
  composed by the real site-shell, the API answered from fixtures: a click shows *Being
  marked* and the mark arrives with the document not reloaded; History's button sends one
  request on a double press and opens results that say what was refused; the admin's list
  and its retry; History from 320 px to 1280 px at eight widths has no sideways scroll,
  the score on one line, each count whole and under it, then the retry, and at desktop
  widths a long quiz name on two lines; on a phone an option's tag is under its text.
- On wrangler's local D1 (wrangler 4.152.0, no account), the statement as the repository
  sends it: the first run returned the answer's row, the same statement again returned no
  row, and the row then held `retry_count` 1.
- By hand, once, on a builder's machine, in headless Chrome at 1280 px and at 390 px: the
  real `Api` over a scratch SQLite file, behind the frontend Worker and the real
  site-shell in local `wrangler dev`, with a scripted stand-in for the model and a clock
  that could be moved on. Not a model; no provider was called. Each state was reached by
  submits, retries and sweeps, except the too-long answer, whose stored model answer was
  lengthened by one statement. Seen: *Retry marking* with "5 tries left today"; a click
  turning the answer to *Being marked* and, seconds later, to *AI-marked · 3/4*, in the
  same document (one navigation; one `POST`, then `GET …/marking`); the three refusals,
  each with "No try was used" and the count unchanged; "1 try left today", then "All 5
  tries for this answer are used for today. You can retry from Thu 05:30."; the too-long
  sentence with no button; History's button opening the results with two answers *Being
  marked* and then marked; the admin's list, a retry of the too-long answer refused and a
  retry of an answer with no taker tries left accepted and marked. A non-admin got `403`
  from the admin route and another taker `404`. No page was wider than its window.

## What is not covered

- **Live marking is still not proven, by items 1, 2, 4 or this one.** Nothing here called
  a real provider. That a real model marks a retried answer on the live app stays unproven
  until a real submit has run.
- **The deployed runtime.** The tests run the Worker's code in CPython against SQLite.
  The retry statement was run on wrangler's local D1 by hand, not from the Worker in
  workerd, and never on the live D1.
- **The gap between the check and the write** (above) is described, not closed.
- **A long unbroken string in a model answer** runs past the page's right edge on a
  desktop results page. Seen with the 120,001-character test value; not changed here.
- **Item 5 of the plan is not built:** alerts by email and banner. Marking quality,
  re-marking a marked answer and the answers an earlier version flagged are untouched.
