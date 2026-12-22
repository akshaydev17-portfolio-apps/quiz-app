# 0025. The edit tools send the one save route in four shapes; a question edit is checked by its version, and a new question waits for the guide

**Status:** Accepted · 2026-12-22

## Context

The quiz MCP server could read a set, upload a quiz file as a new draft, publish or
archive a set and make it public or private
([ADR 0012](0012-authoring-moves-from-two-skills-to-an-mcp-server.md)). It could not
change what a set holds. The owner asked for that: rename a quiz, change its time limit,
delete a question, and alter one (replace it with a written question or a choice one,
correct which options are right, add options, delete options, change a written answer).
Adding a question was accepted into the list later.

The owner's decisions that shape this step:

- Renaming means the title. Topics and subtopics are not renamed.
- "Replace the marking scheme" was withdrawn. No tool or feature changes how a question
  is marked.
- Per-question saving came first, so that two people editing different questions of one
  quiz both succeed, and a second save to the same question is refused with nothing
  written. [ADR 0024](0024-a-question-has-a-version-and-a-save-carries-only-what-changed.md)
  built it: a `version` per question and `PATCH /quiz/api/admin/sets/{id}`, which carries
  only what changed. The web editor already saves that way.
- Both quiz skills retire and the server serves the writing craft. Under that choice a
  tool that puts quiz content into the app is refused until `quiz_authoring_guide` has
  been called in the session (ADR 0012, *The guide gate*).
- An answer key corrected after attempts were taken does not re-mark them.

ADR 0024 listed which request each tool would use and said no further backend work was
needed. That held for the saves. One read-only field was added to the admin read of a set,
because the design has `set_time_limit` say how many attempts are open
([below](#the-admin-read-says-how-many-attempts-are-open)).

The design report set aside ADR 0017 for "rename means the title" and ADR 0020 for
"corrections do not re-mark attempts already taken". Both are recorded here instead,
since each is one line of what these tools do.

## Decision

### Nine tools, one route, four shapes of body

Every tool reads the set (`GET /quiz/api/admin/sets/{id}`) and then sends one
`PATCH /quiz/api/admin/sets/{id}`.

| Tool | Body of the `PATCH` | Checked against |
|---|---|---|
| `rename_quiz` | `{revision, settings: {title}}`; `title` is a text, or `null` to clear it | the set's revision |
| `set_time_limit` | `{revision, settings: {time_limit_minutes}}`; whole minutes from 1, or `null` for untimed | the set's revision |
| `add_question` | `{revision, add: [{question}]}` | the set's revision |
| `delete_question` | `{revision, delete: [position]}` | the set's revision |
| `replace_question` | `{questions: [{position, version, question}]}` | that question's version |
| `set_correct_options` | the same, with the question as read and its options' `correct` changed | that question's version |
| `add_options` | the same, with the new options after the ones it has, or from the place `at` names | that question's version |
| `delete_options` | the same, without the options named | that question's version |
| `set_written_answer` | the same, with a new `model_answer` | that question's version |

A body for one question carries no `revision`, which is what lets two edits to different
questions both land (ADR 0024). `get_question` now returns the question's `version`, and
each of the five tools takes it as an argument that cannot be left out. A tool that
changes the quiz as a whole takes the set's `revision`, as `set_status` and
`set_visibility` do ([ADR 0015](0015-a-set-edit-commits-whole-or-not-at-all.md)).

The tool compares the number it was given with what it read, and refuses before sending
when they differ. The app makes the same check inside the save, and that one decides: a
save that lands between the tool's read and its own save is refused by the app with
`409` (`stale_questions` or `stale_revision`) and nothing is written. Both refusals tell
the model to read again and to check the change is still wanted.

### Which revision may be sent

A revision vouches for an outline only when nobody can have changed the set between the
two. That is true of the revision `get_quiz` shows with its outline, and of one returned
by a change that itself took a revision, since that change was refused unless the set was
still as read. Those are the only revisions to send.

It is not true of a revision returned by `get_question` or by an edit to one question.
Neither checks the set's revision, so a question may have been deleted elsewhere since the
outline was read, and the number they return is current all the same. Sent to
`delete_question` with a position from the old outline, it would pass the check and delete
a different question. So `get_quiz` is read again before `delete_question`, and before any
change that relies on positions. The app cannot tell the two cases apart, so the rule is
in the `revision` argument's description, in the descriptions of `delete_question`,
`get_question` and the five one-question edits, and in the server's instructions.

The revision `upload_quiz` returns came from no such change either, so `get_quiz` is read
before the first change to an uploaded set. This narrows ADR 0012, which had `set_status`
take the revision the upload returned.

### The admin read says how many attempts are open

`GET /quiz/api/admin/sets/{id}` gains `open_attempt_count`, beside `attempt_count`. It is
the attempts on the set that are in progress and not past their deadline, by the server's
clock at the read:

- an **untimed** attempt has no deadline, so it is open until it is submitted;
- a **paused** attempt is open whatever its deadline, because its clock is frozen;
- an attempt **at or past its deadline** is not open, even while its row still says in
  progress: a row is closed only when its solver next reads it. The few seconds of grace a
  late answer is given do not make it open.

The field needs no migration and changes no other field or route. An app that does not
send it is an older one, and the tools then give the total and say that the app does not
say how many are still open.

### How a question edit is sent

The four tools for one existing question read it and send the whole question back,
because the route replaces a question whole. The question never passes through the
model: the tool takes positions of options, or the new text only.

### The allowlist grows by one method and one address

`client.METHODS` gains `PATCH`, and `client.ROUTES` gains `PATCH /admin/sets/{id}`.
Nothing else is added: no `PUT`, no `DELETE`, no other address. (The one `DELETE`, of a
set, came with `delete_quiz`: [ADR 0021](0021-a-set-is-deleted-by-its-exact-name-after-its-export-is-on-disk.md).)

The save route takes any setting of a set, including visibility. The client does not:
`client.save_settings` sends `title` and `time_limit_minutes` and refuses any other
name before anything is sent. The other three shapes are built by `save_question`,
`add_question` and `delete_question`, each of which takes one question or one position.
So the server cannot change a set's visibility, topic or scoring through this route,
whatever a tool passes.

### The guide gate now holds three tools that exist

`replace_question` and `add_question` put a new question's content into the app. They
were already named in `guide.GUIDE_FIRST`, so registering them was enough to gate them:
each is refused, before the question is looked at and before any sign-in or request,
until `quiz_authoring_guide` has been called in the session.

The other seven are not gated. `set_written_answer`, `add_options` and
`set_correct_options` change content, but each changes a part of a question that is
already in the app, and the owner's rule names the tools that put new question content
in. This is a reading of that rule, not something the owner said in those words.

### A question is validated before any request

`replace_question` and `add_question` check the question with the plugin's copy of the
app's validator ([ADR 0023](0023-one-validator-copy-in-the-plugin-held-to-the-backends.md))
and refuse with every error when it fails. The four option and answer tools check the
question they are about to send the same way, so deleting options down to one, or
deleting every correct option, is refused with the app's own reason and nothing is
sent. The question is sent as given, so a field only a later app knows still reaches
the app, whose validator decides.

### What a tool returns

No tool returns a question's text. Each returns the set's name, status, visibility,
`signed_out_visitors_see` and new `revision`, and:

- for a question: its position, new `version`, and its outline row before and after
  (kind, the start of the prompt, option count, correct count);
- the spread of correct counts across the set before and after;
- `attempts`: how many attempts have been started on the set, how many are still open, and
  that each keeps its paper and is not re-marked;
- `changed_meanwhile`, when another save landed between the tool's read and its own:
  the edit was saved, and the counts are of the set as the tool read it.

### What the tools do not do

- **No position for a new question.** `add_question` adds at the end, which is all the
  save route's `add` does (ADR 0024). A question in the middle, or a reorder, needs the
  whole-set edit, which no tool sends. A new option can be placed: `add_options` takes
  an optional `at`, since the options travel inside the one question it saves.
- **No key points tool.** `set_written_answer` changes the model answer only. Key points
  travel through `replace_question`.
- **No marking scheme.** Every written question is marked out of 4
  ([ADR 0010](0010-subjective-answers-are-marked-by-an-evaluator.md)).
- **No re-marking.** See below.

## Consequences

- **A corrected answer key does not re-mark attempts.** An attempt owns the paper it
  started with ([ADR 0005](0005-attempt-owns-an-immutable-paper.md)): its questions, its
  key, its name and its deadline. A finished attempt keeps its score, and one in
  progress is marked against the key it started with. `set_correct_options` says so in
  its description, and every edit's answer says how many attempts the set has.
- **`set_time_limit` says how many attempts are open and unaffected**, and so does every
  other edit, from the app's `open_attempt_count`. It is the count at the tool's read: an
  attempt started or submitted a moment later is not in it.
- **A session that mixes one-question edits with a delete reads `get_quiz` once more.**
  That is the cost of the rule on which revision may be sent.
- **An edit to a published set is live at once for signed-in solvers**, who meet it in
  the next attempt they start. A signed-out visitor of a public set may see the old
  copy for up to a minute, because the public routes are cached for 60 seconds
  (`PUBLIC_CACHE` in `backend/quiz_app/api.py`). The descriptions say "within a minute"
  for those visitors.
- **Deleting a question gives every later question a new version**, since each moved
  (ADR 0024). A tool holding a version read at an old position is refused rather than
  writing to the wrong question. The answer of `delete_question` says which questions
  moved.
- **Each edit is a write the admin page sees as a change.** A person with the set open
  in the editor, with a change of their own to a question a tool edited, is refused on
  save and told to reload.
- **The live test makes two of these edits**, each to the value the set already has:
  `set_time_limit` and `set_correct_options`, on its own private draft under the test
  topic. They cover both kinds of save. The other seven are refused by the live guard
  and are tested offline.
- The server's instructions grew by one paragraph and are 4,081 characters, under the
  4,096 a harness shows.
- **This change is released as `quiz-tools` 0.6.0.** The owner decided the plugin is
  released with every batch of tools, as graph-notes is
  ([ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md)). An installed
  copy gets the tools by updating the plugin.

## Alternatives rejected

- **One `edit_question` tool taking a patch.** Fewer tools, but the model would have to
  build a question body, which puts the text through it and makes a wrong field easy.
  Nine narrow tools each take only what they change.
- **Per-question tools taking the set's revision.** Simpler to explain, one number for
  everything. It would bring back the collision ADR 0024 removed: an edit to question 3
  refused because someone saved question 7.
- **Making `version` optional and reading it inside the tool.** The tool would then
  overwrite whatever is there, including a change made since the model last looked.
  The number the model read is the only evidence of what it thinks it is changing.
- **Letting the client send any setting through the save route.** A later settings tool
  may need it; until one is built, a wider client is a way to make a set public that no
  tool's description mentions.
- **Gating all nine tools on the guide.** A rename or a time limit has nothing to do
  with the writing craft, and a gate that fires for unrelated work teaches the model to
  call the guide as a ritual.
