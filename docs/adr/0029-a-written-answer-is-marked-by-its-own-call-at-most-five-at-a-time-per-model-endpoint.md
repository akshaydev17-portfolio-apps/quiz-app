# 29. A written answer is marked by its own model call, at most five at a time per model endpoint

Status: Accepted (amended 2026-12-23 by [ADR 0030](0030-marking-runs-in-the-background-and-recovers-by-itself.md)). Replaces the one bundled call of [ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md); amends [ADR 0011](0011-evaluator-keys-are-entered-on-the-admin-page-and-sealed.md)
Date: 2026-12-23

Amended: marking no longer runs inside the submit request. A submit responds once the
answers are saved; its answers are marked after the response and by a sweep every
minute, which also finishes an attempt of more than 10 written answers with nobody
clicking. Failures are retried by rule, a failing endpoint is paused for everyone
instead of its answers being passed down the list, a reply that cannot be used is tried
3 times and then "couldn't be marked" instead of scored 0 and flagged, and a claim left
by a cut-off run is taken over by any run, after 3 minutes the first time. Where the text below says
otherwise ("What one request can do", "What is unchanged, and what 'retry' means today",
the flagged state) it is the record as it was decided; ADR 0030 says what exists now.
One call per answer, the cap of five in flight held by the ledger, the saving
transaction and the re-total are unchanged.

## Context

[ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md) sent all of an
attempt's written answers to the model in one call, up to 20 answers, and stored every
verdict of that call in one transaction. The owner calls the bundling a bug: one bad or
slow answer holds up or loses the marks of all the others, and one reply has to be right
about every answer at once.

This is item 1 of five in the owner's plan for AI marking, and only item 1: each written
answer gets its own model call, at most 5 calls run at a time per model endpoint across
every quiz and taker, retries included, and each answer has its own claim, status, retry
count and mark. Saving a mark re-totals the score from the stored rows in the same
transaction, and that save is the only writer of a written mark.

Three facts about where the app runs shaped the mechanism:

- **Marking runs inside the request.** The model is called from `POST
  /attempts/{id}/submit` and from the admin's "Re-run awaiting evaluations", and nowhere
  else ([ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md)). That does not
  change here.
- **Every request is its own Worker invocation**, possibly in another isolate. Nothing
  held in memory is shared between two of them, so a cap that has to hold across all
  attempts and takers cannot live in the Worker's memory. The one thing every invocation
  shares is the D1 database.
- **The Workers Free plan gives one invocation 50 subrequests and 6 open connections**
  ([Workers limits](https://developers.cloudflare.com/workers/platform/limits/)). A D1
  query is a subrequest, and a `db.batch()` of any length counts as one
  ([D1 limits](https://developers.cloudflare.com/d1/platform/limits/)). One bundled call
  fitted easily; twenty separate calls, each with its own reads and writes, would not.

No evaluator key or model is set on the live app when this is written.

## Decision

### One call per answer

A request sends each written answer in its own call (`rubric.build_request(item, …)`):
one item, under the one id `Q1`, with the output allowance (`MAX_OUTPUT_TOKENS`, 2,600)
and the time limit (`TIMEOUT_S`, 17.5 s) that the bundled call allowed for a single
answer. The instructions the model is given (`rubric.SYSTEM_PROMPT`) are unchanged, word
for word, so the rubric stays `rubric-v3`: this change is about how answers are sent, not
how they are judged.

Each answer is handled on its own row of `attempt_text_marks`:

| per answer | where |
|---|---|
| claim | `claim`, `claimed_at`: a request stamps the answers it takes; another request leaves them alone |
| status | `status`: `blank`, `awaiting`, `marked`, `flagged`, as before |
| retries | `tries` (new): model calls made for this answer, counted when a call is reserved |
| mark | `awarded`, `level`, `feedback`, `provider`, `model`, `marked_at`, as before |

A failed call leaves only its own answer awaiting, and an unusable reply flags only its
own answer.

### The cap: the ledger row is the slot

Every model call already has a row in the app's ledger, `evaluation_calls`, inserted
before the call (the reservation) and completed after it (the settlement). A row with no
outcome yet is a call in flight. The cap counts those:

- A call is reserved by one conditional `INSERT`. It inserts only while **fewer than 5
  rows of the same model endpoint have no outcome** and were created within the last 60
  seconds (`evaluation.SLOT_LIMIT`, `SLOT_LEASE_MS`), and while the entry's monthly cap
  and the daily quotas allow it, exactly as before. Count and insert are one statement,
  and D1 runs one statement at a time, so two requests asking at once cannot both take
  the fifth slot.
- Settling the call frees the slot: by the transaction that saves the mark, or, when the
  call failed, by the settlement alone. **A failed call frees its slot** the same way a
  good one does.
- **A request that is cut off** (the Worker killed, the invocation out of time) leaves
  its row unsettled. That row stops counting 60 seconds after it was made. No call is
  still open by then: a call is aborted at 17.5 s. Nothing has to run for the slot to
  come back, and the row itself is never changed, so the spend it reserved still counts
  against the entry's cap as it always did.
- **Retries are counted because they are rows too.** A call passed down the list after a
  failure, and a later submit or re-run trying the answer again, each reserve their own
  row at their own endpoint.
- **"Check now" takes a slot too.** The admin's probe of a key goes through the same
  reservation. When all five are busy it is not sent, and the page says so.
- **A model endpoint** is the model and the URL its calls are sent to
  (`evaluators.model_endpoint`):
  `claude-haiku-5-5@https://api.anthropic.com/v1/messages`. It is stored on the row
  (`endpoint`). It is built from the URL and not from what was typed on the admin page, so
  two keys that reach one URL and model share one five even when their Foundry endpoint
  was entered in different forms (with or without `/v1/messages`, or in other letter case).

The slot is held from just before the request leaves to just after the reply is stored,
so the rows in flight are never fewer than the calls actually open: the cap can be
stricter than five for a moment, never looser.

### Slots refill

- **Inside one request**, at most five answers are being marked at a time
  (`LOCAL_CALLS`); as one finishes the next starts. The sixth is not started before
  that, and a finished answer has already settled its call, so an attempt never competes
  with itself for slots.
- **Across requests**, an answer that finds its endpoint full waits five seconds and asks
  again, up to five times in all (`SLOT_WAIT_S`, `SLOT_TRIES`): about 20 seconds, longer
  than the 17.5 s one call may run. It takes a slot at the first ask that finds one free.
  If none does, the answer stays awaiting with the reason
  `all 5 marking slots busy`, and is marked by the next submit of its attempt or the next
  re-run. A full endpoint is not a failure, so the answer is not passed down the list to
  another model.

### Saving a mark

`D1EvaluationRepository.save_mark` is the only statement in the backend that writes a
written mark. One transaction:

1. settles the call's ledger row (which frees the slot);
2. writes the mark, only while the saving request's claim still holds the answer and it
   still awaits;
3. sets the attempt's `score` to the sum of its stored rows: every `attempt_results`
   award plus every `attempt_text_marks` award.

The total is computed from the rows and never added to. Marks of one attempt that finish
at the same moment, in any order, therefore leave a score equal to the sum of what is
stored, and a save that lost its claim writes nothing and still leaves the total right.
The bundled write (`record`) is removed. The only other statement that writes `score` is
the one that closes the attempt, before any answer is marked.

### What one request can do

Each call costs a request three subrequests: the reservation, the call, the save. A
submit keeps 30 for calls (10 calls) and a re-run 36 (12 calls)
(`SUBMIT_SUBREQUESTS`, `RERUN_SUBREQUESTS`). The rest of a submit makes at most 15 and
the rest of a re-run 6, which leaves 5 spare under the 50. A request claims only as many
answers as that pays for. The others are not claimed and stay awaiting, untouched. A run
that fails part-way (a D1 error, say) hands back every answer it claimed and has not
marked.

When the list has several entries, an answer starts only while the request has room for
its whole walk down the list, as far as the first entry this request has seen answer.
Otherwise answers marked side by side could spend the room on calls to entries that are
failing and none would reach one that works.

A re-run now takes the 12 answers whose attempts closed first, whichever attempts they
belong to, where it used to take 5 attempts.

### What is unchanged, and what "retry" means today

Nothing is retried automatically, as before. Per answer:

- A call refused for credit, refused for its key, failed with another HTTP error, or cut
  off before the reply finished is passed to the next entry in the admin's list.
- A timeout, or any failure after which it is unknown whether the provider billed, ends
  that answer's walk. The answer stays awaiting with its reason.
- An answer left awaiting is tried again by the next submit of its attempt or by an
  admin re-run. `tries` counts every call made for it.
- A claim whose request was cut off is taken over only by an admin re-run, after 10
  minutes.
- The daily quotas still count attempts, one unit each however many calls they take.
  The monthly caps, the key marks, the ledger's settlement and the admin-only rule on
  everything about providers and money are as [ADR 0011](0011-evaluator-keys-are-entered-on-the-admin-page-and-sealed.md) left them.

### The migration

`0013_per_question_marking.sql` adds two columns and one index, and drops or rewrites
nothing: `attempt_text_marks.tries` (0 on every existing row), `evaluation_calls.endpoint`
(NULL on every existing row), and a partial index over the calls in flight. An unsettled
row from before the migration has no endpoint and holds no slot.

**Rollback:** redeploy the previous Worker. It names every column it writes and reads
neither of the new ones, so it runs against the migrated database as it did before; the
columns and the index stay, unused. Nothing has to be undone in D1.

## Consequences

- **A slow or broken answer no longer holds the others.** Each is marked, flagged or
  left awaiting on its own, and the score follows each save.
- **Submit still waits for marking.** As before this change, the submit response comes
  back only when the request has finished marking, so the taker waits for it. With no
  other taker's calls at the endpoint and one model answering, that is one wave of calls
  for up to five written answers and about two waves for six to ten: at most about 35 s at
  17.5 s a call, and usually far less. It is longer when other takers' calls hold the
  slots, because an answer may first wait up to about 20 s for one, or when calls are
  passed down the list. Item 2 of the plan changes this: submit will return once the
  answers are saved, and marking will continue without the taker's request.
- **A submit marks at most 10 written answers and a re-run 12**, where one bundled call
  took up to 20. An attempt with more than 10 typed written answers shows the rest as
  "awaiting evaluation" after submit. They stay saved and waiting, are never scored 0,
  and are marked by the admin's "Re-run awaiting evaluations"; until then the score is
  provisional. The solver's pages offer no second submit. The authoring guide asks for
  about a fifth of a set's questions to be written (2 in 10), so this is rare.
- **Under load, some answers can be left awaiting that the bundled call would have
  marked.** Nothing capped the calls before. Now the answers beyond five wait for a slot,
  and one that gets none in about 20 seconds shows "awaiting evaluation" until an admin
  re-run. Each time an answer asks again it spends one of the request's subrequests, so a
  request with five or more answers held up for the whole wait cannot pay for all of
  their calls and leaves some awaiting too. It takes more than five written answers in
  flight from several takers at once, on slow calls, to see this. Marking that picks such
  answers up on its own is item 2.
- **Each call carries the rubric.** The instructions are sent once per answer instead of
  once per attempt, so input tokens per attempt rise with the number of written answers.
- **The solver's pages read as before.** An answer is shown as awaiting, marked or
  flagged, per answer, and the score was already shown as provisional while any answer
  waits. Marks of one attempt may now arrive at different times.
- **The admin page says a re-run marks up to 12 answers per click**, and "Check now" can
  answer that the endpoint is busy.
- **Two keys for one endpoint and model are capped together.** That is the stricter
  reading of "per model endpoint"; separate accounts at one provider would each have
  their own provider-side limit, and this does not use the extra.

## Decided where the plan was silent

The first two change what the owner sees (Consequences, above), so the owner was asked
and decided them:

- 10 written answers per submit, from the Free plan's 50 subrequests, accepted for item 1
  only. The rest wait for the admin re-run.
- About 20 seconds of waiting for a slot: five tries, five seconds apart.

The rest were decided here and noted:

- 12 answers per re-run, from the same 50 subrequests.
- The 60-second lease.
- A full endpoint leaves the answer awaiting; it does not fall to the next model.
- Two keys that reach the same URL and model share the five.
- "Check now" counts toward the five.
- A re-run orders by answer, the attempt that closed first coming first.

## Alternatives rejected

- **A cap in the Worker's memory alone** (a semaphore). It holds inside one request and
  nowhere else: two takers submitting together would each get five.
- **A separate table of slots.** It works, but costs each call two more subrequests (take
  and give back) out of 50, and the ledger already has exactly one row per call with a
  "not finished" state.
- **A Durable Object as the gatekeeper.** It is the platform's tool for one shared
  counter, and it would add a binding, a class and a deploy migration for something one
  SQL statement already does against the database every call writes to anyway.
- **Queues, or marking after the response (`ctx.waitUntil`).** Both move marking out of
  the request. That is item 2 of the plan (marking that continues with the tab closed),
  not this one.
- **A cap per list entry, or per key.** Two entries or two keys for the same model would
  double the calls at one endpoint.
- **Adding each award to the score** (`score = score + ?`). It is right only if every
  save runs exactly once; totalling the rows is right however many times it runs.
- **One transaction for all the marks of a request.** That is the bundling again: one
  failure would hold back the rest.
- **Passing an answer to the next model when the endpoint is full.** It would quietly
  change which model marks an answer because of load.

## What is not covered

- **Live marking is not proven.** No evaluator key or model is set on the live app, and
  nothing in this change called a real provider. Every test uses a stand-in in place of
  the model (`StandInEndpoint` and `FakeEvaluator`, named as stand-ins where they are
  defined). Marking on the live app stays unproven until a real key has marked a real
  answer there.
- **Items 2 to 5 of the plan are not built:** marking that starts on submit and resumes
  on its own, continues with the tab closed, waits after a 429, an outage or a timeout,
  falls to the next model by policy and gives up as "Couldn't be marked" after 3 unusable
  replies (2); a "Retry marking" button and an admin list of failed answers (3); new
  status wording and a "27 / 46 marked so far" score (4); alerts by email and banner (5).
  `tries` is counted here and nothing acts on it yet.
- **What the tests cannot show about D1 and the Workers runtime.** The tests run the
  Worker's own code and SQL in CPython against SQLite: on one connection for marks that
  finish together inside a request, and on separate connections to one database file,
  released at the same instant, for separate requests. They do not run against D1 or
  inside workerd.

  One run by hand, on 2026-12-23, did: the Worker in local workerd (`pywrangler dev`)
  over wrangler's local D1, with migrations 0001 to 0013 applied by wrangler, and a
  stand-in endpoint on the same machine that held each call for 1.5 s. One submit of 8
  written answers took 3.1 s with 5 calls open at its peak and all 8 marked. Three
  submits of 6 written answers at the same moment never had more than 5 calls open
  between them; 15 of the 18 answers were marked, 3 were left awaiting (`all 5 marking
  slots busy`, `not reached in this request`), and a re-run marked those. The wait for a
  slot was then one second, not five, and the run was not repeated after that changed.
  Every score equalled the sum of its awards. That run is not part of the suite or of CI,
  and local D1 is wrangler's emulation, not Cloudflare's service.

  Taken from Cloudflare's documentation and not exercised against the real service:
  - that a D1 database "is inherently single-threaded, and processes queries one at a
    time" ([D1 limits](https://developers.cloudflare.com/d1/platform/limits/)) and runs a
    `batch()` "in order in one SQLite transaction"
    ([D1 Database](https://developers.cloudflare.com/d1/worker-api/d1-database/)), which
    is what makes the conditional `INSERT` a cap and the save a re-total;
  - that the deployed Python Workers runtime runs the five calls of a request side by
    side (`asyncio.wait` over `fetch`) and that `asyncio.sleep` waits there, as local
    workerd did in the run above;
  - the 50-subrequest and 6-connection limits themselves: the tests count what a request
    sends to the database and to the model (`SubrequestBudgetTest`) and do not run under
    the platform's enforcement. The count leaves out reading the caller's identity from
    Access (`ctx.access.getIdentity()`, tried at most twice), which may be a subrequest;
    the 5 spare are for that.
- **A call that outlives its abort.** The lease assumes a call ends within 17.5 s. If a
  call were ever still open after 60 s, its slot would be counted free while it ran.
- **The provider's own rate limit.** Five at a time is the app's cap. A provider that
  answers 429 below that is treated as any HTTP error today; waiting on it is item 2.
- **Marking quality** (the discarded analysis, key points not shown, short feedback, no
  second check) is untouched.
