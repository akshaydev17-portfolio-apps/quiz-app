# 18. A move takes its topic and subtopic from the caller, creates what is missing, and renumbers only the set it moves

Status: Accepted
Date: 2026-12-22

## Context

A set sits under a **topic**, which is required, and optionally under a **subtopic** of
that topic; a set with no subtopic spans the whole topic. Both are found by slug. A
subtopic belongs to exactly one topic (`UNIQUE(topic_id, slug)` and a composite foreign
key from `quiz_sets`), so a set that changes topic cannot keep its subtopic row.

Until now the only way to choose either was the import: `POST /admin/sets` finds the
topic and subtopic by slug or creates them. The editor's `PUT /admin/sets/{id}` takes
neither, so a set uploaded under the wrong topic could only be deleted and uploaded
again, which loses its id and unlinks its attempts (ADR 0007).

The owner asked for a tool that moves a quiz ("retopic-ize the quiz: it has two levels
of topic assignment, right?"), and on how it should choose the destination said: "no,
the mcp user should be able to decide both of the topic, subtopic". The rest of what a
move does was recommended by the design report and accepted with it: the moved set
takes the next free number where it lands, the sets it leaves are not renumbered, past
attempts keep the names they were taken under, and a topic left empty stays.

Facts this decision rests on, each read in the code:

- Topics and subtopics are `ON DELETE RESTRICT` and no route deletes or renames one.
  A row made by mistake is permanent short of a hand-written migration.
- An import that names an existing slug keeps the name the app has for it
  (`ON CONFLICT(slug) DO NOTHING`).
- The catalogues are built from sets, so a topic with no published set is not listed
  to solvers or visitors. Nothing listed an empty topic to anyone.
- An attempt copies `topic_name`, `subtopic_name`, `difficulty`, `style`, `seq` and
  `title` into its own row when it starts (ADR 0005). History, the open session and the
  results are served from that row, never from the live set.
- A set's number, `seq`, is unique within (topic, subtopic, difficulty, style) by the
  index `uq_quiz_sets_bucket_seq` (ADR 0016).
- Every admin write to a set raises its `revision`, and ADR 0015 already ruled that a
  move, when built, "must raise the revision and take the same check".

## Decision

### The route

`POST /quiz/api/admin/sets/{id}/topic`, admin only, with the body

```json
{"topic": {"slug": "raft", "name": "Raft"},
 "subtopic": {"slug": "logs", "name": "Log replication"},
 "revision": 3}
```

- **Both levels come from the caller.** `topic` is required. `subtopic` is required as
  a key and is either an object or `null`, which means no subtopic: the set spans the
  whole topic. Leaving the key out is refused (`422`) and is not read as "keep the
  subtopic it has", because a subtopic belongs to one topic and "keep" has no meaning
  once the topic changes.
- **Each is found by slug or created**, exactly as the import does it. The slug and
  name rules are the import's own (`parse_placement` reuses its parser). A slug the app
  already has keeps the app's name; the name sent is ignored for it. A subtopic slug is
  looked up under the destination topic, so the same slug under another topic is
  another subtopic.
- **The set takes the next number in the group it joins**: one past the highest `seq`
  among the sets of its own difficulty and style under the destination topic and
  subtopic (ADR 0016). The number is taken in the statement that moves the set, not
  read first.
- **Nothing it leaves is touched.** The sets left behind keep their numbers, so the
  group keeps a gap. A topic or subtopic left with no set stays, with its slug and
  name. No other set's row is written.
- **`revision` is required, checked and raised.** The write is refused with `409` and
  `stale_revision` when the set is no longer at the revision sent, and nothing is
  written. An accepted move raises the revision by one and answers with the new one.
  On the older routes the revision is optional, for clients that predate it; this
  route has no such client, so a move without one is `422`.
- **It is one batch, so it lands whole or not at all** (ADR 0015). In order: raise the
  revision under the check; insert the topic unless the slug exists; insert the
  subtopic, if one is named, unless it exists; move the set and give it its number.
  A stale revision fails the first statement, so a refused move creates no topic. The
  two inserts select from the set's own row, so a move of a set that has just been
  deleted creates nothing either, and is `404`.
- **It changes where the set is and nothing else of it.** Questions, options, title,
  settings, status and visibility are not written. The set's derived name changes
  with its subtopic and number when it has no typed title.
- **No question's version changes.** In ADR 0024's terms a move is a change to the
  whole quiz, like publish, archive and visibility: it is checked against the set's
  revision and raises it, and it writes no question and moves none within the set, so
  each question keeps the version it had. Three things follow. A save of one question
  that was read before a move still lands after it, because it names the question's
  version and no revision. A move read before anyone's save of a question is refused,
  because that save raised the set's revision. And a change to the whole quiz (its
  settings, a question added or deleted, a whole-set edit) read before a move is
  refused by the revision, as it is after any other write.

The answer is `200` with
`{id, name, revision, topic, topic_slug, subtopic, subtopic_slug, seq, moved,
topic_created, subtopic_created}`: where the set is now by name and by slug, its
number, whether its place changed, and whether this call made a new topic or subtopic.
`topic_created` and `subtopic_created` come from the inserts themselves
(`RETURNING id`), so they are exact, not inferred from a read before the write.

If the number the set takes is taken all the same, the answer is `409` with an error
saying nothing was moved, and nothing is, as in ADR 0016. Two ordinary requests cannot
reach it.

### A move to where the set already is

It is **accepted**: `200`, `moved: false`, the set keeps its number, nothing is
created, and its revision goes up by one. "The same place" is decided by slug (the
same topic, and the same subtopic or none), whatever names are sent.

- It keeps its number because ADR 0016 already says a set that keeps its group keeps
  its number. Taking the next number would rename a quiz that went nowhere.
- It raises the revision because ADR 0015 says every accepted write does, "even when
  it changes nothing, such as publishing a set that is already published", so that
  "every accepted write is a new revision" is a rule a client can rely on without
  knowing what counts as a change. A move that is sometimes a write and sometimes not
  would be the one exception.
- It is not refused because the caller asked for the set to be under a place and it
  is. A refusal would make a retry after a lost answer fail, and would make the tool
  explain an error for a request that was satisfied.

The two alternatives are under *Alternatives rejected*.

### The topics read

`GET /quiz/api/admin/topics`, admin only:

```json
{"topics": [{"slug": "rag", "name": "RAG", "set_count": 4,
             "subtopics": [{"slug": "embeddings", "name": "Embeddings", "set_count": 3}]}]}
```

Every topic and subtopic, in display order (`position`, then the order they were
made), **including one no set is under**, with a count of 0. Counts are of sets in any
status. `set_count` on a topic includes the sets under its subtopics. This route is
the first read that returns slugs for every topic, and the only one that shows an empty
topic, which is what a caller needs to reuse a slug instead of making a near-duplicate.

### The tools

The MCP server (ADR 0012) gains one read and one write, and its allowlist grows by
exactly these two addresses:

| Method and address | Tool |
|---|---|
| `GET /quiz/api/admin/topics` | `list_topics` |
| `POST /quiz/api/admin/sets/{id}/topic` | `move_quiz` |

- `list_topics` is marked read-only. `move_quiz` is marked as changing a set that
  exists (`destructiveHint`), like `set_status` and `set_visibility`.
- `move_quiz` takes `set_id`, `topic`, `subtopic` and `revision`, all required;
  `subtopic` is an object or `null`. A topic or subtopic is `{slug, name}` and nothing
  else. A place the app would refuse is refused first by the plugin's copy of the
  app's own rules (ADR 0023), before any request and before any sign-in.
- Like the other tools that change a set, it reads the set first and stops if it is
  not at the revision sent; the app makes the same check inside the write.
- It returns where the set is now (name, topic and subtopic by name and slug, number,
  revision) from the app's own answer, with what it was before (`name_was`,
  `topic_was`, `subtopic_was`, `seq_was`), `moved`, `topic_created`,
  `subtopic_created`, and the status, visibility and `signed_out_visitors_see` the
  other writing tools return. When a slug existed and the name sent differs from the
  app's, `names_kept` says the app's name was kept, so a model does not report a
  rename that did not happen.
- **Its description tells the model to call `list_topics` first and reuse a slug it
  shows**, never to make a near-duplicate of an existing one, to create one only when
  the person asked for a new one, and that a new slug makes a topic or subtopic that
  nothing can delete or rename. The server's instructions say the same in one
  sentence.
- Against an app older than this step, both tools say the app cannot do this yet.

The live test (opt-in, the owner's to run) lists the topics and moves its own private
draft only to the test topic with no subtopic, which is where that draft already is.
The guard refuses any other destination, because a real move would leave a topic or
subtopic on the live app that nothing can remove. Real moves are tested offline.

## Consequences

**What the new route can change on the live app.** For an admin, and only an admin:
any set, in any status, published and public ones included, can be put under any topic
and subtopic. That changes where the set is listed to signed-in solvers at once, and
to visitors who are not signed in within a minute (the public catalogue is served with
`max-age=60`). It changes the set's name and number when the set has no typed title.
It can add a row to `topics` and a row to `subtopics`, which nothing deletes. It raises
the set's revision, which refuses an editor that read the set before the move. It
cannot change a question, an option, an answer key, a title, a setting, a status or a
visibility; it writes no other set; it writes no attempt.

- **A mistyped slug makes a permanent topic.** This is the cost of letting the caller
  create. It is the same cost the import already has. What limits it: the tool tells
  the model to list first and reuse, the answer says `topic_created` or
  `subtopic_created` so a creation is never silent, and an empty topic is not listed
  to solvers or visitors. Moving the set again does not remove the stray row. Deleting
  or renaming a topic is not built.
- **Attempts are unaffected.** An attempt finished or still open keeps the topic,
  subtopic, number and name it was started under, and an attempt started after the
  move carries the new ones. A test compares every column of every attempt row and
  every paper row before and after a move, and what history, the open session and the
  results serve.
- **A solver's history can show a topic the quiz is no longer under.** That is the
  intent of ADR 0005: history is a record of what was taken.
- **Gaps in numbering are permanent in the middle of a group** and reusable at its
  top, as ADR 0016 already says. Moving a set away and back gives it a new number.
- **An emptied topic keeps its slug and its name.** A later import or move that names
  the slug gets the old name, whatever name it sends.
- **The editor on the admin page cannot move a set.** No web UI is built for this. An
  editor open on a set when it is moved is refused its save by the revision check and
  told the set has changed.
- No migration. Nothing in the schema changes, and nothing is written to `questions`.

### What has been measured, and where

| Where | What was run | Result |
|---|---|---|
| SQLite stand-in (`backend/test/test_move.py`, in CI) | A move to a new and to an existing topic; a new and an existing subtopic; no subtopic, both ways; the same subtopic slug under another topic; numbering with gaps and per difficulty and style; the sets left behind; an emptied topic; the same place; a stale and an ahead revision; two moves with one revision; no revision; every malformed body; a solver and no identity; a missing set and a set deleted first; a failure at each statement of the batch; the number clash, forced by a trigger; attempts open and finished; the solver and public catalogues; the topics read; the questions' versions across a move, and a move against a save of one question in both orders | 57 tests pass. Every refused or failed move leaves every row of every table as it was, new topic included |
| The MCP tools over the real API on the same stand-in (`tools/server/tests`, in CI) | `list_topics` and `move_quiz` through a real MCP client session and over stdio: the same cases as seen by a model, what is sent, what is refused before any request, a write landing between the tool's read and its move, an older app, the allowlist, the live test's guard and a rehearsal of the live run | 519 pass; the 2 skipped are the live tests |
| Local D1 in `workerd`, through the real Python Worker (`pywrangler dev`, wrangler 4.176.2, by hand, not in CI) | Migrations 0001 to 0011 on a new database; the topics read; a move to a new topic and subtopic, to existing ones, to no subtopic, to the same place and into a group with a gap; a stale move naming a new topic; 8 moves of one set sent at once with one revision, each naming a different new topic; an attempt open across a move; the missing revision, missing subtopic and missing set; the questions' versions across a move, a save of one question read before a move, and a move read before that save; and, before migration 0011 was merged in, the number clash forced by a trigger | All 22 checks pass. Exactly one of the 8 moved and 7 got `409`, and only the winner's topic exists; the stale move and the clash created no topic; the clash is `409` with the set unchanged; one move is about 7 ms |
| Production D1 | Nothing | Not run. Nothing was written to the live app. That it behaves the same rests on local D1 being the same SQLite engine behind the same binding, and on the batch semantics ADR 0015 already relies on |

There is one SQL implementation of the repositories, the D1 one, run against the
SQLite stand-in in tests and against D1 in the Worker. The stand-in and the local D1
are the two databases it has been run on for this change.

## Alternatives rejected

- **Allow a move only onto a topic and subtopic that already exist.** It makes a
  mistyped slug an error instead of a new row, which is its one real advantage. The
  owner chose the other way: the caller decides both, new or existing. The import can
  already create both, so the restriction would only have sent people to re-upload.
- **Take the destination by id.** An id says nothing to a person or a model and cannot
  create. The slug is what a quiz file already names a topic by.
- **A separate route that creates a topic, and a move that only accepts existing
  ones.** Two calls where one can fail after the other, and a topic created for a move
  that is then refused. In one batch, a refused move creates nothing.
- **Let the editor's `PUT` take a topic.** That route replaces a set's settings and
  all its questions; a move would resend every question to change two ids, and an
  older client that sends a topic today, which is ignored, would start moving sets.
- **Read "subtopic left out" as "no subtopic", or as "keep it".** The first makes
  forgetting an argument move a set out of its subtopic. The second is undefined when
  the topic changes. Requiring the key costs the caller one `null`.
- **Renumber the sets left behind**, or fill a gap in the destination. Both rename
  other quizzes because one was moved, and filling a gap hands out a number that
  finished attempts show under another set's name (ADR 0016).
- **Delete a topic or subtopic the move empties.** Attempts hold their own copy of
  the names, so they would not be harmed. It is rejected because a move back, or the
  next upload, would then recreate the row with whatever name it happened to send and
  a new position, and because removing topics is a decision of its own that the owner
  has not asked for.
- **The same place is a no-op that does not raise the revision.** It is the reading
  that looks most natural, and it would make this the only accepted write that leaves
  the revision alone. The route would have to decide "same place" before or inside the
  guard, and a client could no longer take "the write was accepted" to mean "the
  revision I hold is now one behind".
- **The same place is refused.** It turns a satisfied request into an error, and a
  retry after a lost answer into a failure.
- **Make the revision optional here as on the older routes.** It is optional there
  for clients written before it existed. An unchecked move of a set someone else is
  editing is exactly the write ADR 0015 exists to refuse.
- **Rewrite the topic names on past attempts.** It would change a record of what a
  solver took (ADR 0005).
