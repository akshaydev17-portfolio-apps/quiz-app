# 31. A written answer without a mark says which of five statuses it is in, and the open results page asks for new marks with a read that never starts marking

Status: Accepted (amended 2026-12-23 by [ADR 0032](0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)). Amends [ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md) ("What the taker and the admin see": the taker's wording, the score line and the reload)
Date: 2026-12-23

Amended: item 3 of the plan is built. An answer that reads *Couldn't be marked* offers
**Retry marking** on the results page and in History, and a retry starts the page's poll
again. History's score is laid out in two lines: the score, then the counts under it
(`12 / 20 so far`, then `2 awaiting · 1 couldn't be marked`)
([ADR 0032](0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)). The five
statuses, their words and the read the page repeats are unchanged.

## Context

This is item 4 of the owner's plan for AI marking:

> Honest status: marking / not set up / paused / limit reached / couldn't be marked;
> score as "27 / 46 marked so far"; updates as marks arrive; warning before start when
> AI marking is unavailable.

After item 2 ([ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md))
an answer can wait for many reasons: no entry is configured, a key is refused or out of
credit, the monthly cap or a daily limit is reached, the model endpoint is paused after
failures, or it is simply in line. The taker was told none of this. Every waiting answer
read *Awaiting evaluation*, and the page asked to be reloaded to see new marks.

Given with the go-ahead:

1. Each written answer without a mark says which it is, in plain words for the taker:
   being marked, AI marking not set up, marking paused, limit reached, or could not be
   marked. It is based on what item 2 really stores, never on a guess. The taker does not
   see keys, provider errors or account details; those stay on the admin page.
2. The score says how much is marked while anything is unmarked. Marks of unmarked
   answers stay in the total.
3. Marks and score update on the open results page as they arrive, without a reload.
   Reads only: watching the page must never cause an AI call, and it stops asking once
   nothing is left to wait for.
4. A warning before a quiz with written questions is started if AI marking is
   unavailable. It informs, it does not block starting.

Decided on 2026-12-23, where the plan left a choice:

- A refused key and a key out of credit both read *Marking paused*.
- The score counts marks, out of the full maximum, with unmarked answers still in the
  maximum. The words are **"27 / 46 so far"**, not "marked so far", which reads as a count
  of answers. The results page keeps the label *Score so far*.
- No waiting sentence says the answer "counts nothing"; it read as if the answer were
  worth nothing.
- The home page's last-score chip says "so far" too. The wording is the same wherever a
  score shows.
- The start notice names which of the three it is, on Start and on Resume.
- An answer whose call was lost while its model is paused reads *Marking paused*.

## Decision

### Five statuses, decided on the server from what is stored

`GET /attempts/{id}/results` gives each written answer a `marking_status` when it has no
mark (`evaluation` is `awaiting` or `unmarked`), and `null` otherwise. It is one of
`being_marked`, `not_set_up`, `paused`, `limit_reached`, `could_not_be_marked`
(`models.py`). The page words it and decides nothing.

`EvaluationService.taker_statuses` reads it from the answer's stored row
(`attempt_text_marks`), in this order:

1. **`failed_at` is set: `could_not_be_marked`.** Item 2 gave up on it.
2. **It waits for a later time (`next_try_at` is in the future) for a reason about marking
   as a whole: that stored `reason`, through `TAKER_STATUS`.** The reason is what the last
   run wrote when it handed the answer back.
3. **A run holds it: `being_marked`.** The stored claim says that its call is out or about to
   be. A claim counts only while it is younger than the base takeover wait of ADR 0030 (the
   3 minutes of a first claim, `CUT_OFF_WAITS_MS`). An older one was left by a run that was
   cut off, and falls to rule 4.
4. **Otherwise (it waits after a call of its own that was lost or brought no usable reply,
   or it is due): what a run would meet now with this answer**
   (`marking_now`), and `being_marked` when a call could be made.

| Stored reason of an answer that waits (admin's words) | Taker's status |
|---|---|
| provider error (a call lost); invalid reply; model declined; reply cut off (each while tries are left) | what marking as a whole says now: not set up, limit reached or paused when that is the stored state of the entries, keys, caps or endpoint; otherwise being marked |
| no evaluator configured; key storage not set up; key cannot be decrypted; provider not known; key has bad values | not set up |
| monthly cap reached; daily limit per person reached; daily limit for the site reached | limit reached |
| provider rate limit; provider failing; entry refused by provider; marking paused at this model; out of credit at provider; key refused by provider | paused |

"All 5 marking slots busy" and "not reached in this run" are stored on answers that are due
at the next run, so rule 4 covers them. "Too long to evaluate" is stored only with
`failed_at`, so rule 1 does. A reason that is not in the table, one added later included,
falls to rule 4.

The first row of the table is about one answer, not about marking: its wait (up to 16
minutes after a lost call) can outlast the pause that call caused, while its siblings are
marked as usual. So a lost call reads *Marking paused* only while its model really is
paused, and an answer waiting after an unusable reply reads *Marking paused* or *AI marking
not set up* if marking became unavailable meanwhile.

Rule 3 does not ask `marking_now`, because that says whether a *new* call could be made.
The spend it reads already holds the reservation of a call in flight, so near the cap an
answer being marked would read *Marking limit reached*; and when one of five calls in flight
is refused and pauses the model, the other four are still running and may well succeed. The
bound is there because the takeover wait grows to 60 minutes for an answer whose run keeps
being cut off: nothing reads *Being marked* for an hour with nothing running.

A due answer's stored reason is stale by definition: it is due
because something may have changed (an admin saved a key or an entry, a pause ended, a
day began), and an answer not yet tried has no reason at all. `marking_now` is one
batched read of what a run reads (`D1EvaluationRepository.routing`) and applies a run's
own checks in a run's order: no entry with a key is *not set up*; a daily limit reached is
*limit reached*; then each entry in turn is passed over when its key is marked refused or
out of credit (*paused*), when its key cannot be opened (*not set up*) or when its cap
has no room for what a run would reserve for this answer, estimated from its own question
and text (*limit reached*); the first entry left is *paused*
while its model endpoint's pause runs, and otherwise a call could be made. With every
entry passed over, the status is the last one's reason, as a run stores it.

Two choices inside rule 4, both accepted:

- **A marked key reads *paused* even when its hourly test call is due.** The key is still
  marked; saying "being marked" for the minute before the test call would be a guess.
- **An endpoint reads *paused* only while `paused_until` is in the future.** A pause that
  has ended is no pause, though no run has yet cleared the row.

`marking_now` opens the key (decrypts it) only to learn whether it opens. It calls no
provider and returns one of three words or nothing.

### Nothing for admins in a taker's JSON

The taker's field is named `marking_status`, and the start page's `marking_unavailable`,
because `reason`, `provider`, `model` and the rest are names the tests already refuse in
any non-admin response. A test asks every taker read (results, the marking read, the
attempt, history, topics, the set intro, `/me`) in each state and looks for the stored
reason text, the provider and model names, the cap amount, prices, and the stored
columns' names. None is there. The admin page keeps the exact reason.

### The score: "27 / 46 so far"

Nothing changes in how a score is kept: it is the marks given so far, out of the full
maximum, and `provisional` is true while any written answer is awaiting or could not be
marked. What changes is the words:

- Results page: the figure `27 / 46` with the label *Score so far*, and *Score* once
  final.
- History: `27 / 46 so far · 2 awaiting · 1 couldn't be marked`.
- Home page chip: `Last: 27 / 46 so far`. `GET /topics` gives each card's `last` a
  `provisional` flag for this, from one more statement in the read of the last attempts.

An answer that could not be marked keeps the score "so far": its marks are still in the
maximum and no 0 was written for it.

### The words

Badge on the answer, each followed by `· –/4`, and the sentence under it:

| Status | Badge | Sentence |
|---|---|---|
| being marked | *Being marked* | The AI evaluator is marking this answer. Its marks are added to your score when it is done. |
| not set up | *AI marking not set up* | AI marking isn't set up yet. Your answer is saved and will be marked once it is. |
| paused | *Marking paused* | AI marking is paused for now. Your answer is saved and will be marked when marking resumes. |
| limit reached | *Marking limit reached* | The limit on AI marking has been reached for now. Your answer is saved and will be marked once there is room again. |
| could not be marked | *Couldn't be marked* | The AI evaluator couldn't mark this answer, so no marks have been added for it. |

The note above the score has one short sentence per status present: "2 written answers
are being marked. 1 written answer is waiting: AI marking is paused. 1 written answer
couldn't be marked." While the page is still asking it ends "This page updates by itself
as marks arrive." The request to reload is gone.

The status is in the badge's words. All five badges share one muted style, so nothing is
told by colour alone.

"Being marked" covers an answer in line as well as one whose call is in flight. With five
calls at a time and a sweep every minute, an answer in line is marked within minutes, and
a sixth status for the queue would tell the taker nothing they can act on.

### The read the open page repeats

`GET /attempts/{id}/marking` answers the score and each written answer's `points`,
`awarded_points`, `evaluation`, `marking_status` and `feedback`, by question id. It is
`409` for an attempt still open and `404` for somebody else's, like the results.

**It only reads.** Beyond what every signed-in request does, it reads the
attempt, to see whose it is, then the attempt and its marks in one batch and, only while an
answer is under rule 4, the waiting answers with their questions and the one batch of five
reads that `marking_now` needs. It does not start a run, does not
schedule one for after the response, and does not close an attempt whose time ran out
(it uses the read that never expires one). Watching a page therefore cannot spend the
owner's money or a taker's daily limit, however many tabs are open and however long.
Marking is moved only by what item 2 built: the submit's head start and the every-minute
trigger.

Every signed-in request, this one included, sends
`INSERT INTO users … ON CONFLICT(email) DO NOTHING`, which changes no row for a person who
exists. The tests allow that one statement by its text and assert that the database's
count of changed rows does not move.

**The score and the marks are one snapshot.** A mark can be saved between any two reads. Read
apart, the last mark could show as given beside the score from before it, labelled final,
and the page would stop asking on that reading. One batch is one transaction, so a mark is
in both or in neither. The results, the history and the home cards read their scores and
unmarked answers the same way.

The results page lays each new reading over what it shows (`lib/marking.ts`,
`withMarking`): badges, feedback, the note and the score change in place. The questions,
the typed answers and the model answers are read once.

`MarkPoller` decides when to ask:

- every **5 seconds** while an answer is being marked and something changed in the last 5
  minutes;
- every **60 seconds** otherwise: while the answers wait for marking to be set up, to
  resume or for a limit, and when "being marked" has brought no change for 5 minutes. The
  next reading that differs puts it back to 5 seconds, so a page left open through a
  pause picks up the marks when marking resumes and follows them at the fast pace;
- **never while the tab is hidden.** Back in view it asks at once if its wait has already
  passed, and otherwise after the rest of it;
- after a failed read the wait doubles (10 s, 20 s, up to 5 minutes) and is normal again
  after one read that works. A failed read shows nothing;
- it **stops for good** when no answer is awaiting (each is marked, or could not be),
  when the sign-in has ended (the existing "Your sign-in expired. Sign in again" notice
  shows, and the page does not reload itself), and when the attempt is not found;
- it never reloads the page.

A page showing an attempt with one answer being marked makes 12 reads a minute at most,
each a Worker request of a few D1 reads. At the slow pace it is one a minute.

### The warning before a quiz is started

`GET /sets/{id}` carries `marking_unavailable`: `null` when there is no written
question and when a call could be made for this person now, else `not_set_up`, `paused`
or `limit_reached`, from the same `marking_now`. Nothing is typed yet, so it is judged with
the set's own written questions (on Resume, those of the paper already started, whatever the set holds by now), each at
the most a run could reserve for it: the longest answer a taker may type. It is
`limit_reached` when the cap has no room for at least one of them. **The trade-off:** at the
edge of a cap it may warn slightly early, when shorter answers would still be marked; it is
never silent when a call would be refused. The start page shows, under the rules
and above the button:

- "AI marking isn't set up yet. You can still take this quiz: your written answers will
  be saved and marked later."
- "AI marking is paused at the moment. You can still take this quiz: …"
- "The limit on AI marking has been reached for now. You can still take this quiz: …"

It shows before Start and before Resume. The button is never disabled by it and the
start route does not look at it. It is reads only, with no model call. It is a reading of
this moment: marking can become available, or stop being so, while the quiz is taken.

A person at their own daily limit is warned; another person and an admin (who is exempt
from that limit) are not.

### What does not change

No schema change, no migration. No change to when or how marking runs, to what a run
stores, to the admin page, or to marks already given. A page from before this change
reading a newer backend ignores the new fields; a newer page reading an older backend
(the minute of a deploy) finds no `marking_status`, shows *Being marked* for an awaiting
answer, and stops asking when the marking read answers 404.

## Consequences

- A taker sees why an answer waits, in one of five phrases, and sees marks arrive.
- "Marking paused" covers both a provider that is failing for a minute and a key the
  owner has to fix. The taker cannot tell these apart, by decision: the difference is an
  account detail. Until item 5 (alerts) is built, nothing tells the owner either, other
  than the admin page.
- "Being marked" can be shown for an answer that then waits: the status is a reading of
  the stored state when the page asked, and the next reading corrects it.
- The start warning costs two more D1 reads on its route (the set's questions and what
  marking has stored), and the home card one.
- An open results page costs requests for as long as answers wait and the tab is in view:
  at most one a minute once nothing is moving.

## Alternatives rejected

- **Asking for the whole results again.** It re-sends every question, typed answer and
  model answer each time, and that route closes an attempt whose time ran out, which is a
  write.
- **Starting a marking run from the page's request**, so that marks arrive sooner. It
  would let an open tab spend the owner's money, and a run cannot fit inside a read.
- **Server-sent events or a WebSocket.** A Python Worker on the Free plan holds no
  connection open between runs; a poll of a small read does the same with nothing new to
  operate.
- **Deciding the status on the page from the admin's reason text.** The reason would have
  to be sent to the taker, which is what must not happen.
- **Storing the taker's status in a column.** It would be a second copy of what the rows
  already say, wrong from the moment an admin fixes a key. Read at the time of asking, it
  cannot go stale.
- **A status for "in line".** See "The words".

## Evidence

- `backend/test/test_marking_status.py`: the real backend in process over a real SQLite
  database, with a stand-in in place of the model, named as one in the file. Each stored
  cause and its status, before and after the first run; an answer that keeps losing its
  call, while its model is paused and while its siblings are marked; a cap with room for an
  empty call but not for the real one; a mark saved between any two reads of a request; answers a run
  holds, at the edge of the cap, beside a call that paused the model, and after their run
  was cut off; the mix of statuses in one
  attempt; the JSON of every taker read in each state; the score through each mix on all
  four reads; 40 polls with answers due and an entry ready, asserting no row changed, no
  ledger row, no stand-in call and nothing left for after the response; the start warning
  in each unavailable case and its absence otherwise.
- `frontend/lib/marking.test.ts`: the poller with scripted time: the stop rule, the
  hidden tab, the doubling wait, the slow pace and the return to the fast one, including
  after half an hour paused and after a night in a hidden tab.
- `frontend/shell-contract/overflow.test.mjs`: in headless Chrome, the results page with
  an answer in each status, the start page with its notice and the home and history
  pages lay out at exactly 360, 390 and 412 px in both themes; and a mark and its score
  arrive on an open results page with the document not reloaded, after which the page
  asks no more.
- By hand, once, on a builder's machine, in headless Chrome at 1280 px and at 390 px: the
  app's own local server (`backend/local_server.py`, the real `Api` over a scratch SQLite
  file) and `next dev`, with the local stand-in provider scripted from outside the
  repository to reply 429, or a reply that is no verdict, on demand. Not a model, and no
  provider was called. Seen on the results page, History, the home page and the start
  page, each reached by a submit and the every-minute sweep and none by writing rows:
  *AI marking not set up* (no entry), *Marking paused* (a 429 with a 15-minute
  `retry-after`), *Marking limit reached* (a cap with no room), *Being marked* beside
  marked answers, *Couldn't be marked* after three replies that were no verdict, and
  every answer marked. No page was wider than 390 px. One results page left open went
  from *not set up* to *paused* by itself; another showed the marks and the final score
  at its next read after the cap was raised, and asked no more. A third, opened on 12
  paused answers, read once a minute, skipped the read that fell due while its tab was
  reported hidden (the visibility signal was set by script), read at once when it was
  back in view, went to a read every 5 seconds when marking resumed, showed all 12 marks
  and stopped. Each of these was the same document throughout: one navigation, and only
  `GET …/marking` requests. The start notice showed beside Start and beside Resume, and
  Resume opened the quiz.

## What is not covered

- **Live marking is still not proven, by items 1, 2 or this one.** Nothing in this change
  called a real provider, from a test, from CI or from a builder's machine. The owner's
  key and entry were not used, read or changed. Every test uses a stand-in in place of
  the model. That a real model marks an answer on the live app, and that a mark then
  appears on an open results page there, stays unproven until a real submit has run.
- **The statuses on the live app.** None was seen there. With the live app's one entry
  and its cap, *paused* and *limit reached* appear only when the provider fails or a
  limit is really reached; they were produced here by the stand-in and by settings.
- **The deployed runtime.** The tests run the Worker's code in CPython against SQLite,
  not in workerd against D1.
- **Real provider errors**, as in ADR 0030: the failures that lead to *paused* are
  scripted from the provider's documentation.
- **Items 3 and 5 of the plan are not built:** a "Retry marking" button and an admin list
  of failed answers (3); alerts by email and banner (5). Marking quality is untouched.
