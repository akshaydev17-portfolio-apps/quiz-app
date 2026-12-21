# 12. Admin authoring moves from two skills to an MCP server in the plugin

Status: Accepted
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
- **The first step is read-only, in code and not only by intent.** It has six tools:
  `whoami`, `list_quizzes`, `get_quiz`, `get_question`, `export_quiz`, `validate_quiz`.
  The server's client holds an allowlist of three addresses (`/quiz/api/me`,
  `/quiz/api/admin/sets`, `/quiz/api/admin/sets/{id}`), every one a `GET`; it refuses
  any other method or address before a session is fetched; and the one function that
  opens a connection can only make a `GET` and takes no body. A later step that adds a
  write has to change all three, visibly. The evaluator routes under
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

### What remains a skill

`quiz-upload` has nothing a tool cannot do, so it goes when upload is a tool and the
plugin is released. `quiz-create` is two kinds of work. Its mechanical check, the
validator, is now the `validate_quiz` tool. Its craft (the house rules for writing
questions and the critic pass by a second context) is instructions for the model, which
a server cannot run: it has to live where the model reads it.

## Consequences

- The harness can list the tools, show what each does and tell a read from a change;
  the first step can be tried against the live app with no way to alter it.
- The server needs `uv` on the machine, and `cloudflared` to sign in (ADR 0013). Its
  environment is built on first start, in the plugin's data folder.
- The server lives in the same repository as the backend, so its tests drive the
  backend's real `Api` over the SQLite stand-in in one process: the admin check, every
  route and every wire shape under test are the app's own.
- `revision` and `attempt_count` on a set's read are added to the backend by a separate
  step. The tools return them when the app sends them and leave them out when it does
  not, so the server and the backend can be released in either order.
- An export is not yet a file the app would accept back. The admin read gives a set's
  topic and subtopic by name only, and an import needs their slugs, which no route
  returns. `export_quiz` writes the names with a null slug and says so
  (`upload_ready: false`, with the validator's own messages). Until a backend step
  returns slugs, a person fills them in before uploading an export as a new set. This
  matters to the later delete step, whose safety rests on an export that can be
  uploaded again.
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

## Open questions

- Where the create skill's craft rules live after the release. The design report
  recommends one trimmed skill kept in the plugin, as graph-notes ships a server and a
  skill together; an MCP prompt is the alternative, which as far as the documentation
  shows a person has to type. To be settled at the plugin release step.
