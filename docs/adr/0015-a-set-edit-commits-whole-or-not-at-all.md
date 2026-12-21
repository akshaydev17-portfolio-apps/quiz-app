# 0015. A set edit commits whole or not at all

**Status:** Accepted · 2026-12-22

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

1. one `UPDATE` of the set row (settings, `updated_at`, and the number, see ADR 0016);
2. one `DELETE` of the set's questions (their options cascade);
3. one `INSERT` per question, which takes its `set_id` from the set's own row;
4. one `INSERT` per option, which finds its question by `(set_id, position)`, the row
   an earlier statement of the same batch inserted.

No id is read back, so nothing has to happen between statements. It is the shape the
app already uses to write an attempt's paper when the attempt starts (ADR 0005).

- **A failure at any statement leaves the set exactly as it was**: title, settings,
  questions, options and their ids. The caller gets the error and can save again.
- **The request and the response do not change.** The editor sends what it sent and
  gets `{id, name}` back.
- **An edit of a set that was deleted in the meantime writes nothing** and answers
  404. A question insert selects from the set's row, so with no row it inserts nothing
  instead of failing a foreign key.
- Import, clone, delete, publish, archive and visibility are untouched. Import and
  clone still write in several calls and clean up their draft on failure.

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

Against those: every statement here is a fixed text of under 1 KB with at most 17 bound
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
- **Not covered here:** two editors who each read a set and write it back still
  overwrite each other silently. That needs a revision on the set, checked on write.
  It is the next step, and this ADR will be amended with it.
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
