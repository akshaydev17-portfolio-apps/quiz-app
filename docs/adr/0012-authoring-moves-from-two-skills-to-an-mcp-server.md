# 12. Admin authoring moves from two skills to an MCP server in the plugin; both skills retire and the server serves the writing craft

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

### No skill remains: the server serves the craft

Both skills are retired at the plugin release step. `quiz-upload` has nothing a tool
cannot do. `quiz-create`'s validator is the `validate_quiz` tool, and its craft is served
by the server in three parts:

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
  on inside the first 2,048 and the list of rules after it. Tests hold both.
- **A record, per server session, that the guide was served.** The tools that write quiz
  content (`upload_quiz`, `replace_question` and `add_question`, in later steps) ask it
  first and refuse, with a message that says to call the guide, until it has been. A
  session is one run of the server process. The record and its refusal are built and
  tested in this step; nothing calls them yet, because no tool writes yet.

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
- The craft is now where every MCP client can reach it, and the tools that write can
  check that it was asked for. The record says the guide was called in this session. It
  does not say the rules were followed, and it outlasts a long conversation's own memory
  of the text: a harness that has summarised the conversation may no longer hold the
  guide, and the record still stands. The instructions' short list is what stays in
  front of the model then.
- The guide is about 21,000 characters, roughly 5,000 tokens, each time it is called.
- The critic pass needs a harness that can start a second agent with its own context.
  That was true of the skill as well; the server cannot supply one.
- Until the plugin release step the guidance exists twice, in the server's guide and in
  the `quiz-create` skill, and a change to one has to be made to the other. Nothing
  tests that they agree; the release step ends it by deleting the skill.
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
