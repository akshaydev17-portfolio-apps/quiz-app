# 0024. A question has a version, and a save carries only what changed

**Status:** Accepted · 2026-12-22

## Context

ADR 0015 gave every set a `revision` that each admin write raises by one, and made a
write that sends back an older revision fail with `409` and store nothing. The only way
to change a question was the whole-set edit, `PUT /admin/sets/{id}`, which sends every
setting and every question.

So two people editing one quiz collided whatever they touched. One fixes a typo in
question 3 and saves; the other, who opened the quiz a minute earlier and changed only
question 8, is refused and has to reload and type the change again. ADR 0015 recorded
this as the price of one number for the whole set. The quiz MCP server's next tools
(replace a question, fix its correct options, add or delete an option, change a written
model answer, add or delete a question) each change one question, and with the whole-set
edit each would have sent the other questions back as it read them and collided the same
way.

The owner asked for per-question versions and saves, built with those tools, with the
web editor changed to send only changed questions at the same time. The meaning relayed
with it: two people editing different questions of one quiz both succeed; two saves to
the same question still get the stale refusal with nothing written; changes that affect
the whole quiz (adding, deleting or reordering questions, title, time limit, visibility,
topic, status) keep the quiz-level revision check.

## Decision

### One number per question

Migration `0011_question_version.sql` adds `questions.version INTEGER NOT NULL DEFAULT 1`.

**A question's version is the revision of its set at the write that last wrote or moved
the question.** No second counter exists. Every write to a set already raises the set's
revision in the first statement of its batch; the statements after it in that batch stamp
the questions they write with that new number. Two things follow:

- a version never repeats for a place in a set, because a revision never does;
- a version is never above its set's revision.

The admin read `GET /admin/sets/{id}` returns the versions as `question_versions`, a list
beside `questions` in the questions' order. They are not put inside each question: a
question in that answer is in its import shape, which the editor, the export files and
the MCP server send straight back and compare whole.

### One route for a save of what changed

`PATCH /quiz/api/admin/sets/{id}`, admin only, under the existing prefix. Every part of
the body is optional and at least one of the four is required:

```json
{
  "revision": 7,
  "settings": {"title": "New title", "time_limit_minutes": 20},
  "questions": [{"position": 3, "version": 5, "question": { … import shape … }}],
  "delete": [2],
  "add": [{"question": { … }}]
}
```

- `questions` replaces each question named, in place. `position` counts from 1 as the
  read listed it, and `version` is the one read for it; both are required.
- `settings` changes only the fields it names (`title`, `description`, `difficulty`,
  `style`, `time_limit_minutes`, `scoring_policy`, `max_attempts`, `shuffle_questions`,
  `shuffle_options`, `reveal_answers`, `visibility`). A field left out is not touched,
  which the whole-set edit cannot do: there a field left out goes back to its default.
- `delete` lists positions as read. `add` only appends: each question goes at the end, in
  the order listed. An add that carries a `position` is refused with `422`, as any field
  this body does not have is. Putting a question in the middle goes through the whole-set
  `PUT` with the revision, as reordering does.
- `revision` is **required** with `settings`, `delete` or `add`, and is checked whenever
  it is sent. A save of `questions` alone leaves it out.

A question is held to the import's rules by the import's own parser, and a setting by the
import's own field checks, so nothing can be saved here that an import would refuse.
Every problem in a body is reported at once, as `422`.

It answers `200` with `{id, name, revision, questions: [{position, version}]}`: every
question the save wrote or moved, where it now is, at its new version (which is the new
revision). Refusals:

| Answer | When | Written |
|---|---|---|
| `409` `{"code": "stale_questions", "questions": [3, 8]}` | a question named in `questions` is not at the version sent: it was written since, has moved, or is gone | nothing |
| `409` `{"code": "stale_revision"}` | a `revision` was sent and the set is no longer at it | nothing |
| `409` with no code | a change of difficulty or style found its number taken (ADR 0016) | nothing |
| `422` | the body is not a valid change | nothing |
| `404` | no such set | nothing |

### How the two numbers interact

| Write | Checks | Set revision | Question versions |
|---|---|---|---|
| per-question save (`questions` only) | each named question's version | +1 | the named questions take the new revision; the rest keep theirs |
| save with `settings` | the set's revision | +1 | none change |
| save with `delete` | the set's revision | +1 | every question after a deleted one takes the new revision |
| save with `add` | the set's revision | +1 | the added questions take the new revision; the rest keep theirs |
| whole-set edit (`PUT`) | the set's revision, if sent | +1 | every question takes the new revision |
| publish, archive, visibility | the set's revision, if sent | +1 | none change |
| move to a topic and subtopic (ADR 0018) | the set's revision, which it requires | +1 | none change |

The rule in one sentence: **a per-question save is checked only against the versions of
the questions it names, raises the set's revision by one, and stamps that revision on the
questions it wrote; every other write is checked against the set's revision as before.**

Why a per-question save raises the set's revision instead of leaving it alone:

- **Old tabs and old clients stay safe.** A page or tool that still saves the whole set
  sends every question back as it read them. If a per-question save did not raise the
  revision, that whole-set save would pass its check and silently put the old text back
  over the question someone just fixed. Raising it makes that save a `409`.
- **The version costs nothing extra.** The new revision is the stamp, so there is one
  counter, one column, and no way for the two to drift apart.
- **A read that a save lands in the middle of is still safe.** The admin read takes the
  set row and the questions in two queries. Whichever way a save falls between them, the
  caller ends up holding either the old version of a changed question (its save is
  refused) or the new content with the new version (its save is right).

What it costs: the revision is still one number raised by every write, so **a save that
needs the revision is refused after anyone's per-question save**. A person who opened the
quiz, renamed it, and saves after someone else fixed a typo in question 3 is refused and
reloads. That is the owner's rule for whole-quiz changes, kept as asked; it is narrower
than it sounds, because the editor sends the revision only when a setting or the list of
questions changed, and a change to settings does not refuse later per-question saves.

### Adding and deleting against concurrent per-question saves

A save names a question by its position, so a question that moves must stop answering to
the version read at its old place. Every question whose position changes is therefore
stamped, in the same batch that moved it.

- **Editing question 8 while someone deletes question 8:** refused. The question that is
  now eighth is the old ninth, restamped; if the set now has seven, there is no eighth.
- **Editing question 8 while someone deletes question 2:** refused. Question 8 is now
  question 7, and position 8 holds what was question 9. Saving would have overwritten the
  wrong question. The editor reads again and finds its question at 7.
- **Editing question 1 while someone deletes question 2:** saved. Question 1 did not move.
- **Editing any question while someone adds one:** saved. The new one goes at the
  end, so nothing moved.
- **Deleting or adding from a read older than any write to the set:** refused by the
  revision, so a delete can never land on a list that has shifted under it.

Naming questions by a permanent id instead would let the second case save. It is rejected
below.

### The batch

A save is one `db.batch()`, so ADR 0015's all-or-nothing holds for it unchanged:

1. the set row: its settings if any were named, the revision guard if a revision was
   sent, and the raise. With a change of difficulty or style it also takes the next
   number in the new group, in the same statement, exactly as ADR 0016 has the whole-set
   edit do;
2. one guard per question replaced:
   `UPDATE quiz_sets SET revision = CASE WHEN EXISTS (question at this position and
   version) THEN revision END WHERE id = ?`. It is the revision guard's trick pointed at
   a question: when the question is not there at that version the `CASE` yields NULL,
   the column's `NOT NULL` refuses it, and D1 rolls back the batch;
3. the replacements, in place: one `UPDATE` of the question's row, one `DELETE` of its
   options, one `INSERT` per option. A question not named keeps its row, its id and its
   version;
4. the deletes, last first, each followed by the shift that closes its gap;
5. the adds, in the order listed, at the end.

The check is made by the write itself. Of two saves that read one question at the same
version, whichever runs second finds the version already raised and fails at step 2,
before any of its own writes. A shift goes through negative positions in two statements,
because `UNIQUE (set_id, position)` is checked row by row and moving rows straight onto
each other's places could fail part-way.

After a refusal one more read tells which kind it was (the set is gone, its revision
moved, or which questions changed). That read only words the answer; the refusal was
made by the batch, and a version never goes back.

### What the whole-set edit keeps doing

`PUT /admin/sets/{id}` is unchanged for its callers: same body, same answers, the
revision still optional. It now stamps every question it writes with the revision it
made, including when the content is identical and when it sent no revision. So after a
whole-set edit from any client, every per-question save read before it is refused.

### The web editor

The editor remembers, for each question, the position and version it read and what the
question would send unchanged. Save sends one `PATCH` with:

- the questions whose content differs from what was read, each with its version;
- the positions of questions removed on the page, and the questions added on it (at the
  end, where the page shows them);
- only the settings that differ from what was read;
- the revision only when a setting, a removal or an addition is present.

Nothing changed means nothing is sent. On `409 stale_questions` it names the questions
("Question 5 was changed somewhere else after you opened this page, so nothing here was
saved…"), marks each on the page, and keeps everything typed; nothing is overwritten. On
`409 stale_revision` it shows the existing "changed somewhere else" message. As before
(ADR 0015) it does not merge: the page is reloaded and the change made again.

This is the editor's only way to save. It needs the versions in the read and the `PATCH`
route, so it cannot save against a Worker that has neither (see *Rollback* below).

### Which MCP tool will use which request

No tool is built here; they follow in the next change and need no further backend work.

| Tool | Request |
|---|---|
| replace a question (including changing its kind) | `PATCH {questions: [{position, version, question}]}` |
| fix which options are correct, add an option, delete an option | the same: read the question, change its `options`, send it back with its version |
| change a written question's model answer or key points | the same |
| `add_question` | `PATCH {revision, add: [{question}]}` |
| `delete_question` | `PATCH {revision, delete: [position]}` |
| rename, time limit and the other settings | `PATCH {revision, settings: {…}}` |
| status, visibility | the existing `/publish`, `/archive`, `/visibility` routes |
| reorder questions, or put a new one in the middle | the whole-set `PUT` with the revision |

`version` for position *n* is `question_versions[n - 1]` of the admin read.

## Consequences

### The migration, and what it does to live data

One statement: `ALTER TABLE questions ADD COLUMN version INTEGER NOT NULL DEFAULT 1`.

- Every existing question reads as version 1. SQLite adds a column with a constant
  default by changing the table's definition; no row of `questions` is rewritten, no
  other table or index is touched, and no existing value changes.
- CI applies it in the existing order: tests, the Access check, migrations, the Worker,
  the frontend.
- **If the deploy stops after the migration and before the Worker**, the previous Worker
  runs against the new column. It names its columns on every insert and never selects
  `*` from `questions`, so it works as before, and the questions it writes take the
  default 1. Checked two ways: the previous Worker's whole backend test suite passes on
  a schema with 0011 added (all but its two tests that assert 0010 is the last change to
  the schema), and the previous Worker was run by hand against migrated local D1, where
  it read, edited, refused a stale edit, published and imported as before (below).
- **Rollback:** deploy the previous Worker and the previous frontend together. This
  editor cannot save against a Worker that has no `PATCH` route, so rolling back the
  Worker alone leaves the editor unable to save. The column can stay. To remove it as
  well, `ALTER TABLE questions DROP COLUMN version` once nothing that reads it is
  deployed; the column is in no index, key or constraint. Dropping it loses only the
  versions.
- **A hole after a rollback, stated plainly.** A previous Worker writes questions at
  version 1 whatever the set's revision. If this change is deployed, rolled back, and
  deployed again, a page that read a never-edited question at version 1 *before* the
  rollback and was left open could, after the redeploy, save over an edit the previous
  Worker made to that question in between. It needs an editor tab open across two
  deploys. Before redeploying after a rollback, either have open editors reload or run
  `UPDATE questions SET version = (SELECT revision FROM quiz_sets WHERE id = set_id)`,
  which restamps everything. A plain deploy that stops between the migration and the
  Worker cannot reach it, because no client that sends versions exists yet. Reversing
  migration 0010 has the same kind of hole for revisions.

### Others

- Two editors of different questions both save. Two editors of one question: the second
  is told which question, and nothing of its save is stored, including the other
  questions in the same save.
- A per-question save of *k* questions is `1 + k` statements plus one `UPDATE`, one
  `DELETE` and the option inserts per question, instead of the whole set's. One question
  of a 500-question set saved in 0.01 s on local D1.
- A delete stamps every question after it, so it refuses saves from older reads to all of
  them. That is the price of naming questions by position.
- A position the set has not got is answered as stale (`409`), not as a bad request: to
  the save, a question that was deleted and one that never existed look the same.
- The revision goes up on every per-question save, so the admin list's revision and the
  `updated_at` time keep meaning "the last write of any kind".
- Attempts are untouched (ADR 0005): each keeps the paper it was served, and taking a
  quiz moves neither number.
- The editor still does not merge, and a settings save is still refused after any other
  write to the set.
- `backend/quiz_app/validation.py` is not changed. The plugin holds a copy of it (ADR
  0023) and nothing there edits a set in place, so the body of this route is parsed in
  its own module, `set_changes.py`, which calls the validator's own functions.

### Measured, and where

| Where | What | Result |
|---|---|---|
| `backend/test/test_question_saves.py` (in CI, SQLite through the same SQL the Worker runs) | the interleavings above, each as a test: different questions, same question, saves sent at once, whole-set edit before and after a per-question save, settings and status changes in between, a read with a save landing mid-way, each delete and add case, a failure injected at every statement of a save, two writers at the repository | pass |
| `backend/test/test_migration.py` (in CI) | 0011 against a seeded database: one column added and nothing else changed; the previous Worker's statements run against it | pass |
| `frontend/lib/setChanges.test.ts`, `frontend/lib/api.test.ts` (in CI) | what the editor sends for each kind of change; the stale-question answer | pass |
| Local D1 in `workerd`, through the real Python Worker (`pywrangler dev`, wrangler 4.152.0, by hand, not in CI) | migrations 0001 to 0010, two sets made by the previous Worker, then 0011; the previous Worker on the migrated database; then this Worker: the two-editor cases, 8 saves sent at once to 8 questions and to 1 question, a whole-set edit and a per-question save sent at once, delete, add, settings, group change, an unrevisioned whole-set edit then a stale per-question save, a save whose last option insert a trigger refuses, 500-question saves | the previous Worker read both sets byte for byte as before and saved, refused and imported as before; all 8 saves to different questions landed (revision +8); of 8 to one question exactly 1 landed and 7 got `409` naming it; exactly one of the whole-set edit and the per-question save landed; the failed save left the set exactly as it was; 500 questions in one save (2,499 statements) in 0.64 s; a delete of question 1 of 500 in 0.02 s |
| A real browser, two tabs, against `local_server.py` and `next dev` (by hand) | tab A saves question 3, tab B (opened before) saves question 8; tab A saves question 5, tab B (opened before) saves questions 5 and 6; a rename, removal, addition and edit in one save; a time-limit save from a tab opened before that | both saved, each as a `PATCH` carrying one question; tab B refused, told "Question 5 was changed somewhere else…", question 5 marked, both texts still on the page, nothing stored; one `PATCH` with `revision`, `settings`, `questions`, `delete`, `add`; refused with the "changed somewhere else" message |

Nothing was run against production D1 or the live app. The repository has one SQL
implementation (the D1 repositories), run on SQLite in tests and local development and on
D1 in the Worker; there are no other database implementations to cover.

### Alternatives rejected

- **A permanent id per question, sent instead of the position.** Question ids exist, but
  a whole-set edit deletes every question and inserts new ones, so every id changes on
  each such edit; stable ids would mean rewriting that edit to diff rows, or a second id
  column that survives it. With that, editing question 8 while question 2 is deleted
  could save. It would also put an id inside each question of the admin read, which the
  tools and export files send back and compare whole. Not worth it for the one case; the
  refusal there costs a reload.
- **A per-question save that leaves the set's revision alone.** Then a settings save
  would survive someone else's per-question save. But a whole-set edit from an older read
  (an old tab, a tool not yet moved to this route) would pass
  its check and overwrite the question, which is the exact loss ADR 0015 was written to
  stop.
- **A second counter on the set for per-question saves.** It would let settings saves
  survive too, at the price of two numbers on every admin read and write, and of teaching
  every existing client which one to send. The one-number rule is the owner's.
- **A separate counter per question, raised by one.** A version would then repeat: delete
  question 3, add a new question 3 at version 1, and a save read before both would pass.
  Stamping with the revision cannot repeat.
- **A trigger that stamps the version on any insert**, to close the rollback hole. It
  would be the schema's first trigger, hide a write rule in the database, and change what
  the previous Worker's writes do. The hole needs a rollback and a tab held open across
  it, and has a one-line remedy.
- **Versions inside each question of the admin read.** Breaks every caller that sends a
  question back as read, and the tools' exact comparison of what they read with what
  they wrote.
- **Routes per question** (`PUT /admin/sets/{id}/questions/{n}`, `DELETE …/{n}`,
  `POST …/questions`). The editor's Save changes several things at once and must stay
  all-or-nothing; one body in one batch does that, and several routes could not.
- **A `position` on an add.** Nobody asked for a new question in the middle, and it would
  move the questions after it, so one more kind of save would refuse other editors'
  question saves. The whole-set `PUT` covers it.
- **Leave add and delete to the whole-set edit.** It works, but a tool that deletes one
  question would send every other question back as it read them, with the collision this
  change removes.
