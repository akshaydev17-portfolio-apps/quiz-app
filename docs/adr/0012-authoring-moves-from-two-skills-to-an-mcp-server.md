# 12. Admin authoring moves from two skills to an MCP server in the plugin; both skills retire and the server serves the writing craft

Status: Accepted, amended 2026-12-22 with [the first writes](#amendment-the-first-writes-the-guide-gate-and-the-write-allowlist); the tools that edit a set in place, and what they add to the allowlist and the guide gate, and which revision a change may send, are [ADR 0025](0025-the-edit-tools-send-one-save-route-in-four-shapes.md); the plugin's release with each batch of tools (not held until the last step, as below) is [ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md); both skills, the Gmail entry and the OAuth client were removed at 0.7.0, ahead of the delete step and not after it as below ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md))
Date: 2026-12-22

## Context

The `quiz-tools` plugin authors quizzes with two skills. `quiz-create` writes a quiz-set
JSON and checks it with a script. `quiz-upload` posts it to `/quiz/api/admin/sets` and
publishes it, after logging in by driving a browser and having the agent read the
one-time code out of the uploader's Gmail (ADR 0008).

The owner asked for more than those two operations, and for a different login:

> i want to do away with the two quiz skills and instead fold them into the quiz app mcp
> server as tools. so that the login is handled just like how the graph notes mcp server
> handles the login. and rather than having only these two skills as now tools, i also
> wanna have these: delete question of a quiz; delete quiz; rename quiz; retopic-ize the
> quiz [...]; alter question [...]; change time alloted to the quiz; visibility status of
> quiz

A skill is instructions plus scripts the model runs by hand. Each of the requested edits
would be another script with its own argument parsing and its own login handling, and
the harness could not tell a read from a delete. An MCP server gives each operation a
typed tool the harness can list, describe and ask about before it runs.

`quiz-create` is two kinds of work. Its mechanical check is the validator. Its craft is
instructions for the model, which a server cannot run: thirteen rules for writing
questions, each with its check, a critic pass by a fresh reviewer, the rules for quizzing
code, and a justification written beside every question. Where that craft should live
once the skills go was put to the owner, first with the recommendation to keep one
trimmed skill in the plugin, then with a further option, (a): both skills are retired and
the craft moves into the server, served the way graph-notes serves `about_graphs`. The
owner's answer:

> i want to choose (a).

Two facts shape the tools. A set is large: the median published set is 55 questions and
about 61 KB, roughly 15,000 tokens, so a set passed through the model as a tool argument
or result costs that each way. And the app has no route for a single question: the admin
read returns the whole set, and the edit route replaces it.

## Decision

- **Authoring moves into a local MCP server that ships inside the plugin**, at
  `tools/server/`: Python, FastMCP, over stdio, started by the plugin's `.mcp.json` with
  `uv` from its own `pyproject.toml` and lock file. Each operation is one tool. How it
  signs in is ADR 0013; where the plugin is distributed is ADR 0022.
- **It is built in steps, each its own change.** Reads first, then upload and status,
  then the edits (which wait for the edit route to be made atomic and revision-guarded),
  then moving a set between topics, then delete, then the plugin release that retires
  what the tools replace.
- **The first step is read-only, in code and not only by intent.** It has six tools that
  read the app or a file, `whoami`, `list_quizzes`, `get_quiz`, `get_question`,
  `export_quiz` and `validate_quiz`, and `quiz_authoring_guide`, which sends nothing
  anywhere (below). The server's client holds an allowlist of three addresses (`/quiz/api/me`,
  `/quiz/api/admin/sets`, `/quiz/api/admin/sets/{id}`), every one a `GET`; it refuses
  any other method or address before a session is fetched; and the one function that
  opens a connection can only make a `GET` and takes no body. A later step that adds a
  write has to change all three, visibly; the amendment below is the first to do so.
  The evaluator routes under
  `/quiz/api/admin/evaluators` handle provider API keys and are never in the allowlist.
- **A whole set is never a tool argument or a tool result.** `get_quiz` returns a set's
  settings and an outline: per question its position, kind, the first 80 characters of
  its prompt, and its option and correct counts. `get_question` returns one question in
  full. `export_quiz` writes the set to a file and returns the path and counts.
  `validate_quiz` takes a file's path and returns the validator's verdict, never the
  file's text. `get_quiz` passes on only the fields it names, so a field added to the
  app later cannot carry question text into an outline.
- **Questions are addressed by authored position, counted from 1.** Question ids change
  on every edit and option letters follow a display order that may be shuffled per
  attempt, so neither is a stable address.
- **Tools carry the annotations the graph-notes server uses**: read-only, adding, or
  destructive. `export_quiz` changes nothing in the app but writes a file on the
  person's computer, so it is marked as adding (not read-only, not destructive), as
  graph-notes marks its download; it never overwrites a file, and writes it readable by
  that user only, because it holds an answer key.
- **Nothing is removed in this step.** Both skills, the Gmail MCP entry, the shipped
  OAuth client and the upload scripts stay and keep working, and the plugin's version
  does not change, until the plugin release step.
  [ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md) has since
  changed the last part: the version rises with every batch of tools, starting at
  0.6.0, and the release that retires the skills is a later one of those. That release
  is 0.7.0 ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)): it removed all of them, before the delete step.

### No skill remains: the server serves the craft

Both skills are retired at the plugin release step, which came at 0.7.0
([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)). `quiz-upload` has nothing a tool
cannot do. `quiz-create`'s validator is the `validate_quiz` tool, and its craft is served
by the server in two parts:

- **A guide tool, `quiz_authoring_guide`**, read-only, as graph-notes has `about_graphs`:
  one call returns the whole guidance. It holds the seven steps, the audiences, all
  thirteen rules each with its check, the critic pass by a fresh reviewer, the rules for
  code material, the justification sidecar, the shape of a quiz file and the craft of
  written questions. It is the skill's text in substance, with no rule dropped. What
  changed is the mechanics the tools now own: the validator step calls `validate_quiz`
  where it ran a script, and the harness-specific names (the question tool, the subagent
  tool, the plugin's script folder) are said in plain words. The tool sends nothing to
  the app and needs no sign-in.
- **The server's instructions**, which a harness shows the model before any call, say to
  call the guide before writing or rewriting any quiz or question and to run
  `validate_quiz` before any upload, and carry a short list of the rules that matter
  most. Claude Code shows 4,096 characters of a server's instructions and cuts the rest
  (2,048 before its v2.1.296), so the text is kept under 4,096, with what must be acted
  on inside the first 2,048 and the list of rules after it. Tests hold both. The list
  marks the rules that are for prose only and sends code material to the guide's own
  section, which replaces them.

The tools that write quiz content refuse until the guide has been called in the session.
That was to be built with those tools; the first is `upload_quiz`, and the amendment
below records how the refusal works.

## Consequences

- The harness can list the tools, show what each does and tell a read from a change;
  the first step can be tried against the live app with no way to alter it.
- The server needs `uv` on the machine, and `cloudflared` to sign in (ADR 0013). Its
  environment is built on first start, in the plugin's data folder.
- The server lives in the same repository as the backend, so its tests drive the
  backend's real `Api` over the SQLite stand-in in one process: the admin check, every
  route and every wire shape under test are the app's own.
- The backend step that adds `revision` and `attempt_count` to a set's read has landed
  (the amendment to ADR 0015). The tools pass them on, and leave them out only when an
  older app does not send them, so the server and the backend can be released in either
  order.
- An export is a file the app accepts back as a new set. An import names its topic and
  subtopic by slug, and the admin read sends both slugs, so `export_quiz` writes them
  and reports `upload_ready: true` when the validator finds nothing wrong. An older app
  does not send the slugs: the file then has them null, the tool says so
  (`upload_ready: false`, with the validator's own messages), and a person fills them in
  before uploading. This matters to the later delete step, whose safety rests on an
  export that can be uploaded again.
- The craft is now where every MCP client can reach it. A harness that has summarised a
  long conversation may no longer hold the guide; the instructions' short list is what
  stays in front of the model then.
- The guide is about 21,000 characters, roughly 5,000 tokens, each time it is called.
- The critic pass needs a harness that can start a second agent with its own context.
  That was true of the skill as well; the server cannot supply one.
- Until the plugin release step the guidance exists twice, in the server's guide and in
  the `quiz-create` skill, and a change to one has to be made to the other. Nothing
  tests that they agree; the release step ends it by deleting the skill. It did, at
  0.7.0 ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)): the guide is the only copy.
- The read-only step does not change the plugin's version, so a copy already installed
  at that version keeps running without the server, while a fresh install gets it
  (ADR 0022). Either way the skills work as before.

## Alternatives considered

- **More scripts under the two skills**, one per requested edit. Rejected: no typed
  arguments, no read or destructive marking for the harness to act on, and every script
  repeats the login.
- **A remote MCP endpoint on the Worker.** Rejected with its sign-in, in ADR 0013.
- **Tools that take or return a whole set.** Rejected: about 15,000 tokens each way for
  a median set, on every edit.
- **Marking `export_quiz` read-only**, since it changes nothing in the app. Rejected: a
  harness may run a read-only tool without asking, and this one writes a file wherever
  it is told to.
- **Dropping the craft rules with the skills.** Rejected: they are what makes the sets
  good, and no tool replaces them.

Where the craft lives, besides the guide tool chosen above:

- **One trimmed skill kept in the plugin**, its last steps calling the tools, as
  graph-notes ships a server and a skill together. This was the design report's
  recommendation. Rejected by the owner: one skill would remain, so "do away with the two
  quiz skills" would hold for upload only; the craft would reach only a harness that
  loads the plugin's skills; and a skill being read is nothing a tool can check, so a
  tool that writes could run without it.
- **An MCP prompt.** It would live in the server, but Claude Code shows an MCP prompt as
  a command a person types, and nothing found in its documentation says the model can
  start one by itself. The rules would be missing whenever the person simply asked for a
  quiz.
- **The instructions field alone.** It is always in front of the model, but Claude Code
  cuts it at 4,096 characters and the guidance is about five times that. It carries the
  directive and the short list instead.
- **Skills served by the MCP server.** That would put the skill files behind the server,
  but the design report found it new in Claude Code (v2.1.331) and specific to that
  harness, and it was not checked against FastMCP 4.2.0; and it would still be a skill.
  A tool is something every MCP client can call.

---

## Amendment: the first writes, the guide gate and the write allowlist

**Added:** 2026-12-22

### Context

The read-only step is merged and live, and so are the two backend steps the writes rest
on: an edit commits whole or not at all, and every set has a revision that every admin
write raises and may be checked against (ADR 0015). This is the next step of the build
order: `upload_quiz`, `set_status` and `set_visibility`. `set_status` was not in the
owner's first list; the design report recommended it, since the upload skill already
publishes, and the owner approved it.

All three use routes the app already has and the admin page already calls. Nothing in the
backend changes.

Four facts shape the step:

- The import route makes every new set a draft, and gives it the visibility its file
  names, or `public` when the file names none.
- A set that is both published and public is served to anyone, signed in or not, by
  `GET /quiz/api/public/sets/{id}`; with its `reveal_answers` on, which is the default,
  that includes each option's `correct` flag, the explanations and the model answers.
  So publishing a public set, or making a published set public, publishes its answer
  key.
- A set's status can go from draft to published or archived and between those two, and
  never back to draft. The app has no route for that.
- Uploading can create a topic or a subtopic, and the app has no route that removes one.

### Decision

**The allowlist grows by four writes and nothing else.** The client may now send, beside
its three reads:

| Method and address | For |
|---|---|
| `POST /quiz/api/admin/sets` | `upload_quiz` |
| `POST /quiz/api/admin/sets/{id}/publish` | `set_status` |
| `POST /quiz/api/admin/sets/{id}/archive` | `set_status` |
| `POST /quiz/api/admin/sets/{id}/visibility` | `set_visibility` |

The methods it can send are `GET` and `POST`. The one function that opens a connection
makes a `GET` with no body or a `POST` with one, and refuses anything else before it
connects. No `PUT` and no `DELETE` can leave the server, so it cannot edit a set's
questions or delete a set, and the clone route is not in the list. A test spells the
whole list out, so a route added to the client fails until it is named there. The
evaluator routes are still never reachable, by any method. (Since quiz-tools 0.8.0 one
`DELETE` can leave the server: that of one set, sent by `delete_quiz` alone, with the
set's revision, [ADR 0021](0021-a-set-is-deleted-by-its-exact-name-after-its-export-is-on-disk.md).)

**`upload_quiz` takes a file's path and always makes a draft.** The file is parsed by the
plugin's copy of the app's validator (ADR 0023) first; a file it refuses is reported with
every error and nothing is sent, not even a sign-in. What is sent is what the file holds,
unchanged, as the upload skill's script sends it. An installed plugin can be behind the
app, so the app's own validation has to see every field: one the plugin's copy does not
know reaches the app, which decides on it, and is not dropped without a word. The new set's
status and visibility are what the upload skill's script gives it today: a draft, with
the file's visibility, `public` when the file names none. The tool's description says
so, and says what a public set shows once it is published.

**`upload_quiz` has no `publish` argument.** Publishing is `set_status`, a second call,
with the revision the upload returned. The upload skill's script has a `--publish` flag
and the design report gave the tool one; it is left out because a tool marked as only
adding must not be able to put an answer key in front of the public, because the warning
about that belongs in one place, and because one call that makes two writes can succeed
at the first and fail at the second.

**`set_status` and `set_visibility` need the revision the caller read, and no write goes
unchecked.** `revision` is a required argument, a whole number and nothing that could be
read as one. The tool reads the set first. If the set is not at that revision it stops
there and says to read it again. Otherwise it sends the write with the revision in its
body, and the app makes the same check inside the write (ADR 0015): a write that landed
in between is answered with `409` and `stale_revision`, nothing is written, and the tool
says the same thing. An app old enough to send no revision is not written to at all.

**After a write the tool says what the set is now, and what a visitor who is not signed
in can see of it.** Each of the three tools returns the set's id, name, topic, subtopic,
status, visibility, `reveal_answers`, question count and new revision, never a
question's text, with `signed_out_visitors_see`: nothing, the questions without the key,
or the questions with the key. For the two tools that change a set this is exact, not a
second read that could be of a later revision: the set was read at the revision sent and
the write was accepted at that revision, so the set is what was read plus the one field
the write changed. `upload_quiz` reads the new set back, which also shows the names the
app holds for its topic and subtopic: an import that names a slug the app already has
keeps the app's name for it. If that read fails the upload is still reported, with a
note.

**The warning about answer keys is in three places**: `set_visibility`'s description
(making a published set public publishes its answer key when `reveal_answers` is on),
`set_status`'s and `upload_quiz`'s, and the server's instructions, which tell the model
to tell the person before publishing a public set or making a published one public, and
to use a tool that changes the app only when the person asked for that change.

**Annotations.** `upload_quiz` is marked as adding: it makes a new draft and alters no
set there is. `set_status` and `set_visibility` are marked destructive: each alters a
set that exists, one can expose an answer key, and a set never returns to draft.

### The guide gate

**A tool that puts quiz content into the app is refused until `quiz_authoring_guide` has
been called in the session.** The owner chose to retire both skills and serve the craft
from the server; this is the safeguard that came with that choice, so the guidance cannot
be skipped by accident.

- The server holds one gate (`guide.GuideGate`). Calling the guide opens it.
- The tools it holds are named in one set, `guide.GUIDE_FIRST`: `upload_quiz`, and
  `replace_question` and `add_question`, which are tools of a later step. A tool
  registered under one of those names is gated by the registration itself, with nothing
  to remember in the tool. `set_status` and `set_visibility` put no content in and are
  not gated; nor is any read.
- The refusal comes before anything else the tool would do: before the file is opened,
  before a sign-in, before any request. Its message names the guide, says to call it and
  then call the tool again, and says nothing was sent.
- "The session" is the server process. The server runs over stdio, one process for one
  harness session, so a new session starts a new server that has handed out no guide.

### What a write does when the outcome is not known

A write that gets no answer, a server error, or a success that cannot be read may or may
not have landed. The error then says so, and says to look with `list_quizzes` and
`get_quiz` before sending it again, because an upload sent twice makes two sets. A
refusal the app answered (403, 404, 409, 422) says nothing of the kind: it is known that
nothing was written.

A write answered by the sign-in page is sent once more after a fresh sign-in, as a read
is. That cannot double it: Access answers a request with no session before it reaches
the app, and the app answers `401` before it looks at the route.

### The live test

It stays opt-in and for the owner to run. What it may touch is unchanged in kind: private
drafts under the topic "MCP live test". Its guard now lets two writes through and holds
each to that: `upload_quiz` only for a file in the run's own folder that is itself a
private set under that topic; `set_visibility` only on such a set and only to `private`,
which it already is. The run uploads only when the app has no test set, so runs do not
pile sets up.
`set_status` is refused by the guard outright and tested offline only, because either
status ends a set's time as a draft for good. The offline suite rehearses the whole live
run against the stand-in app.

### Consequences

- The server can now change the live app: it can add drafts, publish and archive sets,
  and change who can see one, including putting an answer key in front of the public. It
  still cannot edit a question or delete a set. (It edits one since
  [ADR 0025](0025-the-edit-tools-send-one-save-route-in-four-shapes.md) and deletes one
  since [ADR 0021](0021-a-set-is-deleted-by-its-exact-name-after-its-export-is-on-disk.md).)
- Uploading and publishing are two calls.
- A session that uploads calls the guide first, about 5,000 tokens, also when the file
  was written earlier, by someone else, or exported from the app.
- The gate knows that the guide was returned, not that it was read or followed. A
  harness that has summarised a long conversation may no longer hold the text while the
  gate stays open, and a second agent that shares the server with the first passes once
  the first has called the guide.
- Each change of status or visibility reads the whole set once first, about 60 KB for a
  median set, to check the revision and to report what the set is afterwards.
- A change made on the admin page between a model's `get_quiz` and its write refuses the
  write, and the model reads again. That includes a change it would not have undone.
- A topic or subtopic created by an upload stays after its set is gone.
- The plugin's version does not change in this step either, and both skills still work
  as they did (ADR 0022).

### Alternatives considered

- **A `publish` argument on `upload_quiz`**, as the upload script has. Rejected above.
- **Keeping the gate in the MCP session's own state** rather than in the process. The
  same thing for a stdio server; it would be the right place if the server were ever
  served over HTTP to several clients at once, and the gate would have to move then.
- **Hiding the gated tools until the guide is called.** The framework can do it, but a
  tool that is not listed cannot say why, and a model that cannot see `upload_quiz` has
  no reason to call the guide to get it. A refusal with a message teaches the order.
- **A gate that also requires `validate_quiz` on the same file.** Not needed: the upload
  runs the same validator on the file it sends.
- **An optional revision**, unchecked when left out, as the app's routes allow. Rejected:
  the app keeps that for clients that predate the revision; a tool written after it has
  no reason to write blind.
- **Sending the write without reading first**, and leaving the check to the app alone.
  The app's check is still what decides. But the tool could then say what the set is
  afterwards only from a read made after the write, which can be of a later revision
  than the one it reports.
- **Marking `set_status` as not destructive**, since archive and publish undo each
  other. Rejected: draft does not come back, and publishing can expose an answer key.
