# 0015. A set edit commits whole or not at all, and a write that read an older revision is refused

**Status:** Accepted · 2026-12-22 · amended 2026-12-22 with [the revision guard](#amendment-the-revision-guard)

## Context

`PUT /admin/sets/{id}` replaces a set's settings and all of its questions. It is what
the admin editor saves through, and the owner has approved building authoring tools
that will edit a question by reading the set, changing one question and writing the
whole set back through this same route.

The route wrote in separate database calls: update the set row, delete every question,
then, for each question, insert it and read its id back, and insert its options. For a
set of N choice questions that is 2N + 2 calls: over a hundred for a typical live set
(the 34 public sets hold 12 to 65 questions, half of them more than 52). Nothing joined
them. A failure part-way left whatever had been written so
far. Run against the SQLite stand-in with the second question's option insert made to
fail, a three-question set came back with its new title, two questions, and a choice
question with no options, which the validator would never accept. Import and clone
remove their half-built draft when this happens. An edit cannot: by then it has deleted
the original. The set may be published, so solvers would be served the half-written
one.

D1 has no interactive transaction. Its unit of atomicity is `db.batch()`: the
statements run in order in one transaction and commit together, and if one fails none
of them takes effect. A batch cannot read a value back between statements, so the
read-the-new-id step in the middle of the old write is what kept it from being one.

## Decision

**An edit is one batch.** The repository sends, in this order:

1. one `UPDATE` of the set row (settings, `updated_at`, the number, see ADR 0016, and
   the revision, see the amendment below);
2. one `DELETE` of the set's questions (their options cascade);
3. one `INSERT` per question, which takes its `set_id` from the set's own row;
4. one `INSERT` per option, which finds its question by `(set_id, position)`, the row
   an earlier statement of the same batch inserted.

No id is read back, so nothing has to happen between statements. It is the shape the
app already uses to write an attempt's paper when the attempt starts (ADR 0005).

- **A failure at any statement leaves the set exactly as it was**: title, settings,
  questions, options and their ids. The caller gets the error and can save again.
- **Making the edit one batch does not change the request or the response.** The
  amendment below adds a `revision` to both.
- **An edit of a set that was deleted in the meantime writes nothing** and answers
  404. A question insert selects from the set's row, so with no row it inserts nothing
  instead of failing a foreign key.
- Import and clone still write in several calls and clean up their draft on failure.
  The amendment below changes how delete, publish, archive and visibility write.

### How large a set the batch is good for

The batch holds 2 + questions + options statements: 330 for the largest public set on
the live site, which has 65 questions and 263 options (read from the public catalogue
on 2026-12-22; private and draft sets cannot be read without signing in).

Cloudflare's D1 limits, read on 2026-12-22 (D1 "Limits" and the `batch()` reference):
the per-query limits apply to each statement in a batch (100 KB of SQL text, 100 bound
parameters, 2 MB for one string or row); the 30-second query duration applies to the
whole batch; a batch counts as one query against the queries-per-invocation limit
(1,000 on the paid plan, 50 on the free one). Neither page gives a limit on the number
of statements in a batch or on a batch's total size.

Against those: every statement here is a fixed text of under 1 KB with at most 19 bound
parameters, and the question text travels as bound values, so no limit is approached as
a set grows except the 30 seconds for the batch. A single prompt, option or model
answer over 2 MB is refused, as it was before.

What has been measured, and where:

| Where | What was run | Result |
|---|---|---|
| SQLite stand-in (`backend/test`, in CI) | A failure injected at every statement of an edit in turn; the option insert the report failed; an edit of a deleted set | The set is unchanged every time |
| Local D1 in `workerd`, through the real Python Worker (`pywrangler dev`, by hand, not in CI) | An edit whose last option insert is failed by a trigger; edits of 65, 500 and 2,000 questions | 500 and the set unchanged; 327 statements in 0.08 s, 2,502 in 0.9 s, 10,002 in 9 s, each stored whole |
| Production D1 | Nothing | Not run. That it behaves the same rests on Cloudflare's documented batch semantics, and on the attempt-start batch, which has the same shape, is one statement smaller for the same set, and is what the live app runs each time a quiz is started |

So the batch is good for every public live set with a wide margin, and for sets of
several hundred questions on the local measurement. The ceiling is the 30 seconds for the
batch, not a statement count, and it has not been measured on production D1.

## Consequences

- A published set can no longer be left half-written by a failed edit.
- An edit is one query against D1 instead of 2N + 2, so it uses one unit of the
  per-invocation query budget where a typical live set used over a hundred.
- Question and option ids are still replaced on every edit, as before. Anything that
  addresses a question across edits must use its position, not its id.
- An edit still does not re-mark or rewrite any attempt: attempts read their own paper
  (ADR 0005).
- Two editors who each read a set and write it back overwrote each other silently
  when this was first written. The amendment below closes that.
- The stand-in's `batch()` and D1's are different code. The tests prove the
  repository sends one batch and that the stand-in rolls it back; the local D1 run is
  the evidence that D1's own batch does.

## Alternatives rejected

- **Keep the separate calls and undo on failure**, as import and clone do. The undo
  for an edit is to put the old questions back, which is another multi-call write that
  can fail the same way.
- **Insert the new questions beside the old ones, then delete the old.** Fewer ways to
  lose data, but still several calls, with a window in which solvers are served both
  sets of questions, and positions that have to be shifted and shifted back.
- **One statement per question, carrying its options as JSON** (`json_each`), for
  2 + 2N statements instead of 2 + N + options. It would add the JSON functions to SQL
  that uses none today, on both D1 and the stand-in's SQLite build, to stay under a
  statement count that Cloudflare does not limit. Worth revisiting only if batch size
  becomes the constraint.
- **Per-question routes with stable ids.** A larger change to the API and the editor.
  The owner took the recommendation that question edits go through the whole-set route
  once it is atomic.
- **A new version of the set on every edit, with a pointer to the current one.** A
  schema change for a history nobody asked for; attempts already keep their own copy.

---

## Amendment: the revision guard

**Added:** 2026-12-22

### Context

Making an edit atomic did not stop two editors undoing each other. Each reads the set,
changes its own copy and writes the whole set back; the second write replaces
everything the first one stored. The admin read gave nothing to tell two versions of a
set apart: no version and no `updated_at`.

Run against the code as it was, over the SQLite stand-in: two editors read the same
set, the first saved a new title, the second saved its older copy with one question
dropped. Both got `200`. The set came back with no title and one question. The first
editor's save was gone and nobody was told.

The owner has approved authoring tools that edit one question by reading the set,
changing that question and writing the whole set back. Without a guard, such a tool
and the admin editor would do exactly this to each other.

### Decision

**Every set has a `revision`.** It is an integer column on `quiz_sets`, added by
migration `0010_set_revision.sql`. A new set is at 1, and so is every set that existed
before the migration. Every admin write to a set raises it by one.

**The admin reads return it.** `GET /admin/sets` gives each set's `revision`, and
`GET /admin/sets/{id}` gives the set's. Every write to a set answers with the revision
that write made.

**A write may name the revision it read**, as `"revision"` in its JSON body. If the set
is no longer at that revision the answer is `409` with
`{"error": …, "code": "stale_revision"}`, and nothing is written. The caller reads the
set again and redoes its change. `code` is there so a client can tell this refusal from
the other `409` an edit can get (ADR 0016) without reading the message. A revision
that is not a positive whole number is `422`, and so is a body that is there but is not
a JSON object: a caller that meant to be checked is never let through unchecked.

**The check is made by the write, not before it.** The statement that writes the set
row also sets

```sql
revision = CASE WHEN ? IS NULL OR revision = ? THEN revision + 1 END
```

with the revision the caller sent bound twice. When the set is still at that revision,
it goes up by one. When it is not, the `CASE` has no branch and yields `NULL`, the
column is `NOT NULL`, and the database refuses the statement. In an edit that statement
is the first of the batch, so the batch ends there and nothing of the set has been
touched. There is no read of the revision followed by a separate write, so there is no
gap for a second writer: of two writes that read the same revision, whichever runs
second finds the number already raised and is refused.

**The check is optional for now.** A write that names no revision is not checked, and
still raises the revision. The admin page and the upload script that are deployed and
installed today send none and keep working unchanged against the new backend. Because
an unchecked write still raises the revision, a writer that does check is never fooled
by one that does not. The admin editor sends its revision from this change on. Making
the check required is a later decision, for when every client sends one.

**Which writes raise the revision, and which are checked:**

| Write | Raises the revision | Checks a revision it is sent |
|---|---|---|
| `PUT /admin/sets/{id}` (edit) | yes, by one, in the edit's batch | yes |
| `POST /admin/sets/{id}/publish` | yes, by one | yes |
| `POST /admin/sets/{id}/archive` | yes, by one | yes |
| `POST /admin/sets/{id}/visibility` | yes, by one | yes |
| `DELETE /admin/sets/{id}` | the set is gone | yes: the guard and the delete are one batch |
| `POST /admin/sets` (import) | no: it makes a new set, at 1 | nothing to check |
| `POST /admin/sets/{id}/clone` | no: the copy is a new set at 1, and the source is not written | no |

A write raises the revision even when it changes nothing, such as publishing a set that
is already published. An edit with the same content still replaces every question and
option row, and "every accepted write is a new revision" is a rule a client can rely on
without knowing what counts as a change.

What does not raise it, on purpose:

- **Taking the quiz.** Starting or finishing an attempt changes the `attempt_count`
  the detail returns and nothing an author wrote. If it raised the revision, a solver
  starting a quiz would refuse an author's save.
- **The evaluator pages**, which do not touch sets.

Two rules for later work follow from "the revision is the version of what the admin
reads return for a set":

- A route that moves a set to another topic or subtopic, when it is built, must raise
  the revision and take the same check. (It is built, and does both: ADR 0018.)
- A migration that rewrites the content of existing sets, as 0006 to 0008 did, must
  raise the revision of the sets it touches.

**The revision a write answers with is the one it made.** The update returns it
(`RETURNING revision`), and that is what goes in the response, not a value read back
afterwards. Read back, it could be the revision of a later write, and a caller holding
that number beside content it never saw would overwrite that later write unrefused.

**The detail reads the revision before the questions.** It is two reads. A write that
lands between them leaves the caller with the older revision beside the newer
questions, and its next write is refused. The other order would leave it with the
newer revision beside the older questions, and its next write would pass.

**A delete sends its revision in a body.** `DELETE` had none; the Worker now reads a
body on `DELETE` as it does on `POST`, `PUT` and `PATCH`. A delete with no body is
unchecked, as before.

**The admin reads gained four more fields**, all additions: the detail returns
`attempt_count` (so a tool can say "this set has N attempts" without a second call)
and `topic_slug` and `subtopic_slug` (an import names its topic and subtopic by slug,
so with them what the detail returns can be written out and imported again as
written), and the list returns each set's `subtopic` name. No existing field changed
its name or its shape.

### The migration

`ALTER TABLE quiz_sets ADD COLUMN revision INTEGER NOT NULL DEFAULT 1`. One statement.

- **What it does to live data:** every existing set reads as revision 1. SQLite adds a
  column with a constant default by changing the table's definition; it does not
  rewrite the rows of `quiz_sets`, and no other table is touched. Questions, options,
  attempts and their papers are not read or written.
- **Order:** CI applies migrations before it deploys the Worker, as it always has, so
  the Worker that reads the column never runs before the column exists.
- **If the deploy stops between the two:** the old Worker runs against the new column.
  It names its columns in every insert and update and never names this one, so it
  keeps working; new sets take the default and no revision moves until the new Worker
  is deployed. Running the workflow again applies nothing (the migration is recorded)
  and deploys the Worker.
- **Reversing it:** deploy the previous Worker first, then
  `ALTER TABLE quiz_sets DROP COLUMN revision`. No index, view or trigger names the
  column. The revisions are lost and nothing else is. A Worker from this change must
  not run without the column: every admin read selects it.

### What has been measured, and where

| Where | What was run | Result |
|---|---|---|
| SQLite stand-in (`backend/test`, in CI) | The lost update, as a test that failed before the change; two writers with one revision, straight at the repository; a stale edit with the second statement of the batch rigged to fail; a failed edit and its revision; a write landing between the two reads of the detail; every write, stale and current; the migration over a seeded database | The second writer is refused and the set is unchanged every time |
| Local D1 in `workerd`, through the real Python Worker (`pywrangler dev`, wrangler 4.176.2, by hand, not in CI) | Migrations 0001 to 0009, two seeded sets, then 0010; the two-editor sequence; 8 saves sent at once with one revision; publish, archive, visibility and delete, stale and current, the delete with its revision in a `DELETE` body; guarded edits of 65 and 500 questions; a guarded edit whose last option insert a trigger refuses | Existing sets read as 1 with every other row as it was; `409` and the set unchanged for every stale write; exactly one of the 8 saved and 7 got `409`; 327 statements in 0.06 s and 2,502 in 0.7 s; the failed edit left the revision where it was, and the same revision then saved |
| Production D1 | Nothing | Not run. The migration, the guard and the `DELETE` body have not been exercised on Cloudflare's network. That they behave the same rests on local D1 being the same SQLite engine behind the same binding, and on the batch semantics this ADR already relies on |

### Consequences

- Two editors who read the same set can no longer both save. The second is told, and
  has to read the set again.
- The admin editor does not merge. When its save is refused it says the set was
  changed elsewhere and that saving again from that page will be refused too; what was
  typed stays on screen to be copied out, and the page has to be reloaded. A "load the
  current version and keep my changes" flow is not built.
- A change of status or visibility elsewhere refuses a save from an editor opened
  before it, although an edit does not write the status. This is the price of one rule
  for every write. For visibility it is also correct: an edit sends `visibility` and
  would otherwise undo a change made in between.
- The publish, archive, visibility, clone and delete buttons on the admin list send no
  revision, so they are unchecked, as they were.
- The revision is one number for the whole set. Two tools that change different
  questions of one set still conflict, and the second reads again. That fits a write
  that always sends the whole set. (ADR 0024 later gave each question a version and
  added a save that sends only the questions changed, so those two no longer conflict;
  the whole-set edit and its revision check are as described here.)
- The revision is not a history. Nothing can read an older revision of a set.
- A refusal is recognised by the database's message naming the `NOT NULL` column, as
  ADR 0016 recognises its index by name. If a future D1 worded it differently, a stale
  write would surface as an unhandled error instead of a `409`; it would still write
  nothing.

### Alternatives rejected

- **Reuse `updated_at` as the version.** No migration, and the column is already
  stamped on every one of these writes. But it is the server's clock in milliseconds:
  two writes in the same millisecond carry the same value, so the second of them could
  be overwritten by a caller that read the first and is still considered current. A
  clock can also step backwards. And a compare of timestamps gives a caller nothing it
  can read ("the set is at 1766345678123"). A counter cannot repeat and says what it
  is. The owner took the recommendation of a new integer column.
- **An `If-Match` header with an ETag.** The usual HTTP shape for this. The router is a
  pure function of method, path, body and identity and takes no headers, and both
  clients already send a JSON body. The same column could back a header later.
- **Check in the service: read the revision, compare, then write.** Two requests can
  both read the same revision and both pass before either writes. The guard has to be
  in the write.
- **Guard every statement of the batch with `WHERE revision = ?`** instead of failing
  the first. Once the first statement has raised the revision the later ones must
  compare against one more than the caller sent, and a set that was already one ahead
  satisfies that too: its row would be left alone while its questions were replaced.
- **Raise the revision only on edits.** Fewer refusals, but an edit sends `visibility`
  and would silently undo a visibility change made between its read and its write, and
  a tool that exports a set and then deletes it could not tell that the set had been
  published in between.
- **Require the revision on every write from the start.** It would refuse the admin
  editor between the API deploy and the frontend deploy, and the installed upload
  script's publish, which sends an empty body, for as long as the old plugin is in use.
