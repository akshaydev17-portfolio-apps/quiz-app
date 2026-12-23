# 30. Marking runs in the background and recovers by itself: a head start after submit, and a sweep every minute

Status: Accepted. Amends [ADR 0029](0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md) (marking no longer runs inside the submit request, and "retry" now has rules), [ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md) (an answer the evaluator cannot mark is no longer scored 0) and [ADR 0028](0028-the-test-alert-its-trigger-and-its-admin-panel-are-removed-and-the-sending-code-stays.md) (the Worker has a scheduled job again)
Date: 2026-12-23

## Context

This is item 2 of the owner's plan for AI marking:

> Recovery: starts on submit and picks up all waiting answers when a key/model/cap is
> added or fixed; continues with the tab closed. 429 (honour retry-after, pause the whole
> endpoint), outage, timeout: wait and retry with growing waits. Key refused or no credit:
> next configured model, else pause and resume once fixed. Unusable AI reply: 3 tries,
> then "Couldn't be marked", never a permanent 0.

Item 1 ([ADR 0029](0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md))
left marking inside two requests: the taker's submit, which waited for it, and the
admin's re-run. One submit could mark about 10 written answers; the rest of a longer
attempt waited for an admin to click. Nothing retried. A reply that could not be used was
scored 0 and flagged.

Decided with this item: submit returns as soon as the answers are saved; an attempt of
more than 10 written answers finishes with nobody clicking (the owner's own example has
11); the app must run on the Workers Free plan; and because the live app now has a key
and one entry with a monthly cap, every retry is bounded, respects that cap and the cap
of 5 calls per model endpoint, and never loops on a failure that will not go away.

The owner also decided that recovery needs no recurring manual step: a key that was out
of credit is tried again without a click, and a provider that fails for longer than a
day is still tried, more slowly, for as long as answers wait.

## Decision

### Two background runs over the same rows

No request waits for a model any more. Marking is done by runs, of three kinds, which all
use item 1's per-answer claim, ledger and cap of calls in flight:

- **The head start.** A submit saves the answers, closes the attempt and responds. The
  same invocation then marks that attempt's answers, handed to the runtime with
  `ctx.waitUntil`. The runtime cancels such work 30 seconds after the response, so the
  head start starts no call later than 8 seconds in. If the runtime refuses the hand-off,
  the work is dropped and the sweep does it.
- **The sweep.** A cron trigger, `* * * * *`, calls the Worker's `scheduled` handler every
  minute. It marks whatever is due, anyone's, the attempt that closed first coming first.
  It is what finishes an attempt longer than a head start has room for, picks up a run
  that was cut off, and resumes when the reason for a wait is gone. With nothing due it
  is one indexed read and nothing else.
- **The admin re-run.** The existing button. It also takes answers that are waiting for a
  later time or "couldn't be marked".

Nothing new is created at Cloudflare: no queue, no Durable Object, no workflow. The state
is in D1, in the rows item 1 added.

Two runs never send the same answer. Each claims its answers row by row before it calls
anything, a mark is saved only under the claim it was made under, and the save re-totals
the score from the stored rows as in ADR 0029. So a sweep, a head start and a re-run may
overlap freely; so may two sweeps (a sweep may still be running when the next begins).

### What one run may do

| Run | Calls at most | Subrequests: calls + everything else | Starts no call after |
| --- | --- | --- | --- |
| Head start | 10 | 30 + 14 (the submit request and the run's own claim, routing read and hand-back) = 44 | 8 s |
| Sweep | 13 | 39 + 4 (is anything due, claim, routing read, hand-back) = 43 | 35 s |
| Admin re-run | 12 | 36 + 6 = 42 | 60 s |

Each call costs three subrequests (reserve, call, save or settle), as in ADR 0029. All
three totals are under the 50 an invocation may make on the Free plan. No limit is
raised: `wrangler.jsonc` sets no `limits`, and item 1's figure of 10 calls per submit is
unchanged. A run claims no more answers than it can pay for and hands back, still
awaiting, every answer it did not mark, with why and with when it may be tried again.

An attempt of 11 written answers: the head start marks 10, the next sweep marks the
eleventh. One of 46: the head start marks 10 and the sweeps 13 a minute, so about three
more minutes, if every call succeeds.

A claim whose run never finished can be taken over after 3 minutes. That is longer than
any run can hold one.

### What a call's result does

| Result | The answer | The endpoint or the key |
| --- | --- | --- |
| A valid verdict | marked | failures over |
| Unusable reply: the model declined, the reply was cut off at `max_tokens`, or it holds no valid verdict | counted as an unusable reply (limit 3) | failures over |
| 429 (rate limit), or 500 to 599 (outage, overload) | waits; nothing is counted on it | endpoint paused for everyone |
| Timeout, no connection, an unreadable body, any other 4xx | counted as a call lost (limit 6) | endpoint paused for everyone |
| Key refused (401, 403) or no credit (402, or the provider's spend-limit 429) | goes to the next entry; nothing is counted on it | key marked |
| No call possible: no entry, every cap reached, a key that cannot be opened, a daily limit | waits; no call is made | none |

A 429 or a 5xx is the provider limiting or failing, so it is never the answer's fault and
never moves it towards "couldn't be marked". A timeout or an unreadable body may have
been billed, or may be caused by the answer itself, so it is counted.

A paused endpoint takes no marking call from any run. Its answers wait for it; they do
not move to the next entry, because that would change which model marks an answer
because of load (ADR 0029 made the same choice for a full endpoint).

### The waits, in numbers

| After | The wait |
| --- | --- |
| An endpoint's failures in a row | 1, 2, 4, 8, 16, 32, then 60 minutes each; never less than the provider's `retry-after` |
| A `retry-after` | honoured as sent, up to 1 hour; a shorter one than the wait above does not shorten it |
| An endpoint failing for 24 hours without one success | 6 hours between calls: four a day |
| An answer's 1st and 2nd unusable reply | 1 minute, 5 minutes |
| An answer's 1st to 5th call lost | 1, 2, 4, 8, 16 minutes, and never less than its endpoint's pause |
| A key marked refused or out of credit | 1 hour, then one test call |
| No call possible | 1 hour, or the next UTC midnight if that is sooner (the day and the month roll over then) |
| Every slot at the endpoint busy | 5 asks, 5 s apart, then the next sweep |

After an endpoint's pause it takes one call at a time until one succeeds. One success
ends the failures and marking is five at a time again. Calls that were already in flight
together when the first of them failed count as one failure, not five.

A marked key takes one test call an hour, made by the first answer that reaches it. If
the call is answered, the mark is cleared and the answers behind it are due at once.
The app cannot see a credit top-up, so this is how marking resumes with nobody touching
it. With no answer waiting, no call is made.

Saving a key, an entry, a cap or the order on the admin page makes every waiting answer
due at once. So does a "Check now" that passes, which also clears the key's mark and the
endpoint's pause. A "Check now" ignores a pause and a mark: it is the admin asking.

### "Couldn't be marked"

An answer reaches this state after 3 unusable replies, after 6 calls lost, or with no
call at all when it is too long to send. Then:

- No award is written. It is never scored 0. Its status in the database stays
  `awaiting`, with the time it was given up on (`failed_at`).
- It counts like a waiting answer: the marks of the other answers stay in the total, and
  the score stays labelled as not final.
- Background marking leaves it alone for good.
- The admin re-run takes it and gives it its full count of tries again.

That it counts like a waiting answer is one rule in one place (`models.score_standing`),
so it is cheap to change.

Nothing writes the old `flagged` state any more. Answers flagged by an earlier version
keep their 0 and their flag.

### What bounds the spend

Every call, first or retry, from any kind of run, goes through the same reservation as
in ADR 0029: one statement that checks the entry's monthly cap, the daily limits, the
cap of 5 calls in flight at the model endpoint, the endpoint's pause and the key's mark,
and writes the ledger row only if all of them allow it. There is no other path to a
model, and nothing calls a model without an answer to mark.

**Calls that can be billed, for one answer: at most 8.** Two unusable replies, five calls
lost, and one more, which either marks it or takes it to a limit. After that background
marking never calls for it again. A click on the admin re-run allows 8 more.

**Calls the provider refuses and does not bill** (429, 5xx, a refused key, no credit) are
not counted on an answer. They are bounded by rate instead:

- At one failing endpoint: the calls in flight together at the first failure (5 at most),
  then one call after each pause. That is at most 28 more in the first 24 hours, then 4 a
  day, and only while an answer is waiting for it.
- At one marked key: the calls in flight together when it was first refused (5 at most),
  then one an hour, and only while an answer is waiting for it.

**What stops a loop.** A failure that never goes away meets one of four ends: the answer
reaches a limit (unusable replies, calls lost); the endpoint's pause grows to an hour and
then to six; the key is marked and tried once an hour; or no call is made at all (cap,
no entry, daily limit) and the answer is looked at once an hour with one database read
and write, no model call. The last two are bounded rates, not a stop: the owner chose
that marking resumes by itself.

At the price the app holds for `claude-haiku-5-5` ($0.10 in and $0.50 out per million
tokens), one call reserves between $0.0017 and $0.0022 against the entry's cap, depending
on the answer's length, and settles to its real token cost, which is lower. An attempt of
11 written answers therefore reserves at most $0.024 when every call succeeds, and at
most 88 billable calls, $0.19, if every answer goes the worst way. The entry's monthly cap
is the ceiling on everything.

### What the taker and the admin see

Item 4 of the plan (new status wording, "27 / 46 marked so far", live updates) is not
built. The existing pages are kept truthful with the smallest change:

- After submit the results page opens at once. Each written answer reads *Awaiting
  evaluation*, the score is labelled *Score so far*, and the note above it now ends
  "Marking carries on by itself; reload this page to see new marks." The page does not
  update by itself.
- An answer that couldn't be marked reads *Couldn't be marked · –/4* with "The AI
  evaluator couldn't mark this answer. It counts nothing towards your score; it was not
  scored 0." The score stays *Score so far*, with "1 written answer couldn't be marked,
  so this is the score so far. Nothing was scored 0 for it."
- History shows, for example, `12 / 20 · 2 awaiting · 1 couldn't be marked`.
- The admin's evaluator page shows a paused entry with its reason and the time the pause
  ends, counts the answers that couldn't be marked beside those awaiting, with reasons,
  and its re-run button takes both.

### The migration

`0014_marking_recovery.sql` only adds: four columns on `attempt_text_marks`
(`next_try_at`, `bad_replies`, `lost_calls`, `failed_at`), the table
`evaluation_endpoints` (one row per model endpoint that has failed: its pause, reason,
failures in a row and since when), and two partial indexes. No existing row is changed.

An answer that was already awaiting has `next_try_at` `NULL`, which means due now. So
answers waiting on the live app are picked up by the first sweeps after the deploy,
under the same caps as any other, with no data rewritten. How many there are was not
looked at.

The deploy applies the migration before it deploys the Worker. The Worker from before
this change keeps working over the migrated schema in between (tested).

## Evidence

### A throwaway Worker on the app's Cloudflare account (2026-12-23)

A Python Worker with no route, no database, no key and no owner data, deployed with the
app's deploy token, watched for 35 minutes and then deleted, with its deletion confirmed:

- A Python `scheduled` handler ran from a `* * * * *` trigger every minute for 29 minutes,
  0.5 to 1.1 s after the minute. The trigger started 6 min 20 s after the deploy.
- One scheduled run lasted 90 s. Two runs overlapped.
- `ctx.waitUntil`, given a Python coroutine, kept working after the response, made
  outbound requests 4, 14 and 24 s later, and was cancelled at 30.0 s. Seen twice.
- A sweep-sized run (13 answers five at a time, 42 subrequests, the real marking request
  built and a reply parsed for each) took 4.5 s and 38 to 119 ms of CPU, six times.

**The account did not behave as a Workers Free account.** With no limit set, 300
subrequests in one invocation all succeeded; a deploy that set a limit of 100 was
accepted and enforced at exactly 100; a run using 2.1 s of CPU ended normally. The
documentation gives 50 subrequests and 10 ms as the Free limits. The plan itself could
not be read (the deploy token may not read billing). That the account has paid limits is
an inference from this behaviour, not a reading of the bill. **Nothing in this design
relies on it:** every budget above is set to the documented Free limits and counted in
tests.

### Cloudflare's and the provider's documentation (read 2026-12-23)

- [Workers limits](https://developers.cloudflare.com/workers/platform/limits/): 50
  subrequests per invocation on Free; 5 cron triggers per account on Free; 10 ms of CPU
  per cron run on Free, with "some built-in flexibility to allow for cases where your
  Worker infrequently runs over the configured limit"; a cron run may last 15 minutes.
- [Context (`waitUntil`)](https://developers.cloudflare.com/workers/runtime-apis/context/):
  "`waitUntil` has a 30-second time limit after invocation end".
- [Cron triggers](https://developers.cloudflare.com/workers/configuration/cron-triggers/):
  a change "may take several minutes (up to 15 minutes) to propagate"; with `triggers`
  absent from the configuration, the deployed triggers "are left in-place".
- [D1 limits](https://developers.cloudflare.com/d1/platform/limits/): 50 queries per
  invocation on Free, and "a `db.batch()` call counts as a single query".
- [API errors](https://platform.claude.com/docs/en/api/errors): a 429 can carry
  `retry-after`; the spend-limit 429 carries none and the code
  `enforced_spend_limit_reached`; 402 is a billing error; 529 is overload.

### One run by hand in local workerd (2026-12-23)

Not part of the suite or of CI. The Worker ran in local workerd (`pywrangler dev`) over
wrangler's local D1, migrations 0001 to 0014 applied by wrangler, with a stand-in
endpoint on the same machine in place of the provider. No provider was called.

- A submit of 11 written answers answered in 0.02 s. With each stand-in call held for
  1 s, 5 answers were marked 1.1 s after the submit and 10 after 2.1 s, never more than 5
  calls open; the eleventh stayed awaiting until one scheduled run marked it. A further
  scheduled run made no call.
- With the stand-in answering 429 and `retry-after: 90`: 5 calls, all refused, the entry
  shown paused for another 87 s, all 7 answers awaiting. A scheduled run and an admin
  re-run during the pause made no call. Once the stand-in answered normally again, the
  first scheduled run after the pause marked all 7, with nothing touched in between.
- With no evaluator set, the answers waited; adding a key and an entry made the next
  scheduled run mark all 11.
- The read that asks whether anything is due used the new index on wrangler's local D1.

## Consequences

- **The first deploy starts spending without a click.** Once the trigger is live, which
  may take up to 15 minutes, any answer already awaiting on the live app is marked by the
  sweeps at real cost, under the entry's cap.
- **The Worker runs every minute, for good.** An idle run is one read of a partial index.
  That is 1,440 invocations and reads a day.
- **A rollback must switch the trigger off.** Reverting the code is not enough if the
  revert drops `triggers` from `wrangler.jsonc`: the deployed trigger would stay. The
  configuration to deploy is `"triggers": {"crons": []}`, as before this change. The
  migration is additive and stays; the earlier Worker runs over it. Answers that
  "couldn't be marked" would then read as awaiting to the earlier code, and its re-run
  would take them.
- **A taker waits for marks instead of for the submit.** The submit is immediate; the
  marks arrive over the next seconds or minutes, and the page must be reloaded to see
  them.
- **An answer can wait a long time and say why.** Each waiting answer carries its reason
  on the admin page: rate limit, provider failing, key refused, cap reached and so on.
  Nothing tells the taker which (item 4) and nothing alerts the owner (item 5).

## Decided where the plan was silent

- The admin re-run retries a "couldn't be marked" answer, with a full count of tries.
- A run that was cut off counts as one call lost on every answer it held, whether or not
  the call had been sent. It cannot be known which were sent, and a count is what keeps
  a run that always dies from repeating without end.
- A `retry-after` longer than an hour is treated as an hour.
- An answer too long to send is "couldn't be marked" at once, with no call.
- A sweep's calls are recorded in the ledger with the trigger `submit`: a call the
  taker's submit caused, made after the response. The ledger allows three triggers and
  the migration does not change it.
- A sweep has no signed-in user, so the per-person daily limit exempts admins by their
  email, from the same list the app already uses.
- The local development server runs the sweep on a thread, once a minute, so local runs
  behave like the deployed app (`SWEEP_SECONDS`, 0 to switch it off).

## Alternatives rejected

- **`ctx.waitUntil` alone.** It ends 30 seconds after the response, and nothing would
  pick up what it left: the eleventh answer, a cut-off run, a key fixed tomorrow.
- **The sweep alone.** It works, but every taker would wait up to a minute for the first
  mark. The head start costs nothing more and marks most attempts within seconds.
- **Queues.** A message is kept 24 hours on the Free plan. An answer waiting two days for
  a fixed key would have lost its message, so a sweep would be needed anyway; the queue
  would add a resource and remove nothing.
- **A Durable Object with an alarm.** State would be split between D1 and the object, and
  a rollback would need a second migration to delete the class. It would still have to
  poll for "the key was fixed".
- **Workflows.** The most moving parts and the least proven in a Python Worker. Instance
  state is kept 3 days on the Free plan, so a longer wait again needs a sweep.
- **Raising the Worker's limits** (`limits.subrequests`). The account accepted it in the
  probe, which is how the plan finding was made. The app must run on the Free plan, so
  the budget stays at the documented 50.
- **Passing a rate-limited or failing endpoint's answers to the next entry.** It would
  quietly change which model marks an answer because of load, and spend from a second
  entry's cap for a fault that passes by itself.
- **Scoring 0 after the last try.** The plan says never a permanent 0.
- **Stopping for good after a day of failures, or waiting for a click after a refused
  key.** Both were proposed and both were turned down by the owner: marking recovers by
  itself.
- **`INDEXED BY` on the due check.** It would make the statement fail outright if the
  index were ever missing. The index leads with `status` instead, so the planner chooses
  it; a test reads the plan.

## What is not covered

- **Live marking is not proven, by this item or by item 1.** Nothing in this change
  called a real provider, from a test, from CI or from a builder's machine, and the
  owner's key and entry were not used, read or changed. Every test uses a stand-in in
  place of the model, named as one where it is defined. The live log's only real marking
  ran on the code from before item 1. Marking on the live app stays unproven until a
  real submit has run there.
- **The deployed runtime.** The tests run the Worker's own code in CPython against
  SQLite: the real backend, in process, over a real database, on one connection and, for
  the race between a sweep and a re-run, on separate connections to one file. They do not
  run in workerd or against D1. The hand run above did, locally, once; it is not
  repeated by CI.
- **The real trigger.** The app's own `scheduled` handler has not run from a real cron
  trigger. The probe's did, for 29 minutes; delivery over days was not watched, and the
  documentation states no guarantee.
- **Real provider errors.** The 429, the `retry-after` header, the spend-limit code, 402,
  401, 529 and a timeout are scripted by the stand-in from the provider's documentation.
  None was seen from the provider.
- **The Free plan's limits under enforcement.** The subrequest budgets are counted in
  tests and were not run under a limit of 50, because the account does not enforce one.
  CPU is the open one: the probe's sweep-sized runs used 38 to 119 ms, over the Free
  plan's 10 ms. The limits page allows infrequent overruns; a sweep every minute while
  answers wait may not be infrequent. If the runtime ended marking sweeps for CPU,
  answers would be held by runs that never finish and end "couldn't be marked", with the
  reason `marking run cut off`, after six of them. Never a 0.
- **A call that outlives its abort**, as in ADR 0029.
- **Items 3, 4 and 5 of the plan are not built:** a "Retry marking" button for takers and
  an admin list of failed answers (3); new status wording, "27 / 46 marked so far" and
  live updates (4); alerts by email and banner (5). Marking quality is untouched.
