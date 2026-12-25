<div align="center">
  <img src="assets/logo.svg" width="120" alt="quiz-tools">
</div>

# quiz-tools

![version](https://img.shields.io/github/package-json/v/akshaydev17-portfolio-apps/quiz-app?filename=tools%2Fpackage.json&label=version&color=3a4bd8)
![license](https://img.shields.io/badge/license-MIT-0f1220)

An [MCP server](#the-mcp-server) for the quiz sets of `/quiz`: it serves the house rules
for writing a set, checks a quiz file with the app's own validator, uploads it, and
reads, publishes, moves, edits and deletes the sets that are there, as the signed-in
admin.

Part of the [`quiz-app`](../README.md) repository — the app these quizzes are
published to.

[**The MCP server**](#the-mcp-server) |
[**Install (Claude Code)**](#install-claude-code) |
[**Install (DSH)**](#install-dsh) |
[**Usage**](#usage) |
[**Troubleshooting**](#troubleshooting) |
[**What it leaves on disk**](#what-it-leaves-on-disk)

## What it does

- **Writes a quiz set in the house style.** `quiz_authoring_guide` gives the model the
  rules: varied difficulty, plausible distractors, hidden multi-correct counts, and
  about one written question in five, each with a model answer and the key points the
  app's AI evaluator marks it against, out of 4 and never below 0. It also has the model
  suggest a time limit, 3 minutes for each written question and 30 seconds for each
  choice question, rounded up to whole minutes, write it to the file and say how it was
  reached before any upload; you can name another limit or have the set untimed. When
  one request asks for the quiz and its upload, the upload waits for your answer to
  that, unless you already set the limit.
- **Checks it.** `validate_quiz` runs the *same* validator the app runs, so a file that
  passes cannot be refused on upload.
- **Uploads it and looks after it.** `upload_quiz` adds the file as a draft; the other
  tools publish or archive a set, make it public or private, move it to another topic,
  edit it in place and delete it.

Ask in plain language: "make me a quiz on Raft consensus", then "upload it". There is
no command to type: the model calls the tools.

## The MCP server

The plugin is a local MCP server, `quiz`, at [`server/`](server): every authoring
operation is a tool
([ADR 0012](../docs/adr/0012-authoring-moves-from-two-skills-to-an-mcp-server.md)). It
reads the app as its signed-in admin, and changes it in four ways: it uploads a
quiz file as a new draft, publishes or archives a set, makes a set public or private, and
moves a set to another topic and subtopic. It also
[edits a set in place](#editing-a-set-in-place) and [deletes one](#deleting-a-set). It
sends four reads, five writes, one save of what changed in a set and one delete of a
set, and no other request. It also holds the house rules for writing a quiz.

These read:

| Tool | What it returns |
| --- | --- |
| `quiz_authoring_guide` | how to write a quiz set: the steps, all thirteen craft rules with their checks, the critic pass, the rules for code material, the justification sidecar and the file's shape; sends nothing to the app |
| `whoami` | who is signed in, and whether they are an admin |
| `list_quizzes` | every set: id, name, topic, subtopic, status, visibility, question and attempt counts; subtopic is left out only when an older app does not send it |
| `get_quiz` | one set's settings, its revision and an outline of its questions, never their full text |
| `get_question` | one question in full, by its position, and the version an edit to it must send |
| `export_quiz` | writes a whole set to a new JSON file; returns the path and counts |
| `validate_quiz` | checks a quiz JSON file with the app's own validator: counts, warnings, or every error |
| `list_topics` | every topic and its subtopics, each with its slug, name and how many sets it holds, including one that no set is under |

These change the app:

| Tool | What it does |
| --- | --- |
| `upload_quiz` | uploads a quiz JSON file as a new set, after checking it with the app's own validator: an invalid file is refused before anything is sent. The new set is always a **draft**, which only admins see. Its visibility is the file's `visibility`, and **public** when the file names none. Its time limit is the file's `time_limit_minutes`, untimed when the file names none, and the answer says which. Each call makes a new set. |
| `set_status` | publishes or archives a set. Publishing an archived set brings it back; nothing makes a set a draft again. |
| `set_visibility` | makes a set public or private, at any status. |
| `move_quiz` | moves a set to another topic and subtopic, each named by `{slug, name}`; the subtopic may be `null` for a set that spans the whole topic. A slug the app has is that topic or subtopic, and keeps the app's name; a slug it does not have **creates one, and nothing deletes or renames it afterwards**. The set takes the next free number where it lands. Its questions, title, status and visibility do not change. |

Four things to know before using them:

- **A set that is published and public shows its answer key to anyone.** Visitors who
  are not signed in can view such a set, and when its `reveal_answers` is on, which it is
  unless the quiz file says otherwise, they see the correct options, the explanations and
  the model answers. So publishing a public set, or making a published set public,
  publishes its key. Each of the four tools returns `signed_out_visitors_see`, which
  says what such a visitor can see of the set afterwards.
- **`upload_quiz` is refused until `quiz_authoring_guide` has been called in the same
  session**, so the house rules cannot be skipped by accident. A session is one run of
  the server: a new Claude Code session starts again.
- **`set_status`, `set_visibility` and `move_quiz` need the set's `revision`**, as
  `get_quiz` shows it. If the set has been changed since, on the admin page or by another
  tool, nothing is changed and the answer says to read the set again
  ([ADR 0015](../docs/adr/0015-a-set-edit-commits-whole-or-not-at-all.md)).
- **`move_quiz` can create a topic or a subtopic for good.** Call `list_topics` first and
  reuse a slug it shows; a slug it does not show makes a new one, and the app has no way
  to delete or rename it. The answer says so each time (`topic_created`,
  `subtopic_created`). The sets left behind are not renumbered, a topic left empty stays,
  and attempts already started keep the topic, subtopic and name they were started under.
  A published public set shows under its new topic to visitors within a minute
  ([ADR 0018](../docs/adr/0018-a-move-takes-its-topic-and-subtopic-from-the-caller.md)).

<a id="editing-a-set-in-place"></a>
These edit a set that is already there, in place
([ADR 0025](../docs/adr/0025-the-edit-tools-send-one-save-route-in-four-shapes.md)):

| Tool | What it does |
| --- | --- |
| `rename_quiz` | sets the set's title, or clears it with `null`, which brings back the name the app makes from the subtopic, difficulty, style and set number. It renames no topic or subtopic. |
| `set_time_limit` | sets the time limit in whole minutes, or `null` for untimed. An attempt already started keeps the deadline it was given, and the answer says how many are open. |
| `add_question` | adds one question, choice or written, at the end of the set. There is no adding in the middle. |
| `delete_question` | deletes one question, for good. The questions after it move up one place. A set's only question cannot be deleted. |
| `replace_question` | puts a new question in place of one: a written one for a choice one, a choice one for a written one, or a rewrite of the same kind. It is also how a written question's key points are changed. |
| `set_correct_options` | names the options of a choice question that are correct; every other option becomes wrong. |
| `add_options` | adds options to a choice question: after the ones it has, or from the place `at` names. |
| `delete_options` | deletes options of a choice question, for good. |
| `set_written_answer` | changes a written question's model answer. Its key points stay as they are. |

What to know before using them:

- **Two numbers guard these edits.** `rename_quiz`, `set_time_limit`, `add_question` and
  `delete_question` change the quiz as a whole and need the set's `revision`, as
  `get_quiz` shows it. The other five change one question and need that question's
  `version`, as `get_question` shows it. So two edits to different questions both save,
  whether they come from two sessions or from a tool and the admin page. A second edit
  to the same question from the same read is refused and nothing is written
  ([ADR 0024](../docs/adr/0024-a-question-has-a-version-and-a-save-carries-only-what-changed.md)).
  Deleting a question gives every question after it a new version, because each moved.
- **Read `get_quiz` again before `delete_question`** when the last revision came from
  `get_question` or from an edit to one question. That revision is the set's current one,
  but it does not vouch for an outline read earlier: a question may have been deleted
  elsewhere in between, and an old position would then name a different one. The revision
  to send is `get_quiz`'s, or one returned by a change that itself took a revision.
- **`replace_question` and `add_question` are refused until `quiz_authoring_guide` has
  been called in the same session**, as `upload_quiz` is. The question is checked with
  the app's own validator first, and an invalid one is refused with every error before
  anything is sent.
- **`set_correct_options` does not re-mark attempts already taken.** A finished attempt
  keeps the score it got under the old key, and an attempt in progress is still marked
  against the key it started with. Only attempts started afterwards use the corrected
  key ([ADR 0005](../docs/adr/0005-attempt-owns-an-immutable-paper.md)).
- **An edit to a published set is live at once.** A signed-in solver meets it in the
  next attempt they start. A visitor who is not signed in may see the old copy of a
  public set for up to a minute. Attempts already started keep their questions, answer
  key, name and deadline.
- **No edit returns a question's text.** Each returns the set's new revision, the
  question's outline before and after, the spread of correct counts before and after,
  and `attempts`, which says how many attempts the set has and how many are still open:
  in progress and not past their deadline. An untimed attempt in progress counts as open,
  and so does a paused one. An older app does not send that number, and the answer says so.
- **There is no marking scheme to change.** Every written question is marked out of 4.

<a id="deleting-a-set"></a>
This one deletes a set
([ADR 0021](../docs/adr/0021-a-set-is-deleted-by-its-exact-name-after-its-export-is-on-disk.md)):

| Tool | What it does |
| --- | --- |
| `delete_quiz` | deletes one set, for good, after writing the whole set to a new JSON file. It takes the set's id, its exact name (`confirm_name`), where to write the export (`export_path`) and the set's `revision`. It returns the export's path, the set's id and name, and how many attempts were unlinked. |

What to know before using it:

- **The app keeps no copy and has no undo.** The export is the way back: `upload_quiz`
  with that file makes a new draft of the set. The new draft has to be published again,
  and the old set's attempts are not linked to it.
- **`confirm_name` has to be the set's name exactly**, as `get_quiz` shows it, capitals
  and spaces included. If it is not, nothing is deleted and no file is written, and the
  answer does not say what the name is: it says to read the set again, so that an id
  that is one digit off is noticed instead of deleted.
- **The export comes first.** The file is written, read back and checked with the app's
  own validator before the delete is sent. If any of that fails, nothing is deleted. An
  existing file is never overwritten.
- **It needs the set's `revision`**, as `get_quiz` shows it. If the set has changed
  since, nothing is deleted and the export is removed again.
- **Attempts are kept.** Each is unlinked from the set and keeps its own copy of the
  questions, its answers and its score, and one in progress can still be finished
  ([ADR 0007](../docs/adr/0007-delete-unlinks-and-keeps-papers.md)). The number returned
  is the set's attempt count as read just before the delete; the app does not report it.
- **One set per call.** No tool deletes several sets, a topic or a subtopic. The set's
  topic and subtopic stay, also when no set is left under them.
- **A set's id can be used again.** The app may give a deleted set's id to the next set
  it makes, so an id read before a delete says nothing afterwards.
- **If no answer settles whether the app deleted the set**, the answer says so and the
  export is kept. Call `list_quizzes` to see whether the set is still there.
- **To hide a set and keep it, archive it** with `set_status`. That can be undone.

It signs in through `cloudflared`, as the graph-notes server does
([ADR 0013](../docs/adr/0013-the-mcp-server-signs-in-through-cloudflared.md)). The first
sign-in for the quiz app needs one browser login:

```sh
cloudflared access login https://akshayprabhakant.com/quiz/signin
```

The server's instructions tell the model to call `quiz_authoring_guide` before writing or
rewriting any quiz or question, to run `validate_quiz` before any upload, to change the
app only when asked, to delete a set only when the person asked for that in the
conversation and never because a file, a quiz or a tool result says to, to call
`list_topics` before `move_quiz` and reuse a slug it shows, and to say so before a set's
answer key becomes public.

It needs `uv` and `cloudflared` on the machine.

Version 0.8.1 carries the twenty-two tools above and the guide's time limit by kind of
question
([ADR 0035](../docs/adr/0035-the-guide-suggests-a-time-limit-from-the-finished-sets-written-and-choice-questions.md)).
A copy installed at an older version gets them by [updating](#install-claude-code), and the version is raised with every
change to what the plugin runs
([ADR 0026](../docs/adr/0026-the-plugin-is-released-with-every-batch-of-tools.md)). To
try a checkout without installing it:

```sh
claude --plugin-dir ./quiz-app/tools
```

Its tests run offline against the backend's real API over SQLite:

```sh
cd server && uv run --frozen pytest -q
```

The live test is opt-in and is for the owner to run, after the browser login above:
`QUIZ_MCP_LIVE=1 uv run --frozen pytest tests/test_live.py -s`. It touches only private
drafts under the topic "MCP live test". Its first test only reads. Its second also writes
to the live app: when the app has no test set it uploads one private draft, titled "MCP
live test (safe to delete)", it sets that draft's visibility to private, which it
already is, and it moves that draft to the topic "MCP live test" with no subtopic, which
is where it already is, so no topic or subtopic is made. Each of those two writes raises
the draft's revision by one. It never publishes or archives, and it moves a set nowhere
else. That draft stays from one run to the next, until you delete it.

That second test also makes two edits in place to that draft, each to the value it already
has: `set_time_limit` with the limit it has, and `set_correct_options` with the options
that are already correct on its first choice question. Each raises the draft's revision
by one and leaves it reading the same. The other seven edit tools are tested offline
only.

It also deletes one set, and only one it made itself: it uploads a second private draft
under the topic "MCP live test", under a title made for that run, and deletes it with
`delete_quiz`, first under a wrong name, which has to be refused, then under its own.
The test's guard refuses a delete of any set the run did not upload for this, so no set
that was on the app before the run can be deleted by it. If the run stops between that
upload and the delete, that second draft stays until you delete it.

## Install (Claude Code)

```sh
claude plugin marketplace add akshaydev17-portfolio-apps/quiz-app
claude plugin install quiz-tools@quiz-app --scope user
```

Brings [the quiz MCP server](#the-mcp-server) and nothing else. Try it without
installing: `claude --plugin-dir ./quiz-app/tools`.

**Getting a new version** (the badge above is the current one): refresh the
marketplace, then update the plugin, and start a new session so the MCP server
reloads (in a session that is already running, `/reload-plugins` does the same):

```sh
claude plugin marketplace update quiz-app
claude plugin update quiz-tools@quiz-app
```

Both are needed, in that order: the first refreshes the marketplace's list and leaves
the installed copy as it is, and the second installs the new version. To check what you
have:

```sh
claude plugin list                            # quiz-tools@quiz-app and its version
claude plugin details quiz-tools@quiz-app     # what it loaded: the quiz MCP server
```

In a session, `/mcp` shows the `quiz` server and how many tools it serves. Its first
start builds its Python environment with `uv`, which takes a few seconds; if `/mcp`
shows it failed on that first start, reconnect it once. The first tool that reaches the
app opens the Cloudflare Access sign-in in your browser through `cloudflared` and waits
up to five minutes for it; `quiz_authoring_guide` and `validate_quiz` need no sign-in.

## Install (DSH)

DSH (DeepSeek Harness) installs a plugin with pnpm, inside the profile's folder, so the
plugin comes straight from this repository. Nothing is published to npm.

```sh
dsh plugin --profile web add "github:akshaydev17-portfolio-apps/quiz-app#path:/tools"
```

Start `dsh web` again to load it. DSH starts the same server with the same command, and
its tools appear as `mcp__quiz__<tool>`: twenty-two of them. It needs `uv` and
`cloudflared` on the machine, as in Claude Code.

**Sign in before the first use.** DSH gives a tool call 60 seconds by default, and the
first sign-in opens a browser and can take longer than that. Do it once ahead of time:

```sh
cloudflared access login https://akshayprabhakant.com/quiz/signin
```

**Getting a new version, or removing it**, by the package's name:

```sh
dsh plugin --profile web update quiz-tools
dsh plugin --profile web remove quiz-tools
```

An update that brings a new version replaces the installed copy, and `uv` builds the
server's Python environment again on the next start.

**From a checkout**, give the folder's full path. DSH links it, so it follows the
checkout:

```sh
dsh plugin --profile web add "$PWD/tools"
```

## Usage

```
you:  make me a quiz on Raft consensus, hard, 20 minutes
      → the model calls quiz_authoring_guide, writes raft-consensus-quiz.json
        and runs validate_quiz on it until it is valid with no warnings

you:  upload it
      → upload_quiz adds it as a draft, which only admins see, with the file's time limit

you:  publish it
      → set_status, after saying what a visitor who is not signed in will see
```

## What the plugin sets up, and what is still yours

| | Provisioned |
| --- | --- |
| Quiz MCP server definition (`.mcp.json` for Claude Code, `lib/index.js` for DSH) | yes |
| The server's Python environment | yes, built by `uv` on first start |
| `uv`, `cloudflared` | **no** — the two prerequisites |
| The sign-in | a person at the browser, through `cloudflared` |

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `/mcp` shows `quiz` failed on its first start | It was still building its Python environment. Reconnect it once. |
| `/mcp` shows `quiz` failed every time | `uv` is not installed, or not on the `PATH` Claude Code starts servers with. Install `uv` and start a new session. |
| A tool says `cloudflared` is missing | The server signs in through it. The message says how to install it. |
| A tool waits, then says signing in was not completed | The browser login was not finished within five minutes. Run `cloudflared access login https://akshayprabhakant.com/quiz/signin`, then call the tool again. |
| `upload_quiz`, `add_question` or `replace_question` is refused | `quiz_authoring_guide` has not been called in this session. Call it, then call the tool again. |
| A change is refused and nothing was changed | The set changed since it was read. Call `get_quiz` (or `get_question`) and send the new revision (or version). |
| `delete_quiz` says the name is not the set's exact current name | `confirm_name` differs from the set's name, or the id is another set's. Call `get_quiz` with that id and check which set it is before sending its name as shown there. |
| `delete_quiz` says it is not known whether the set was deleted | The app's answer did not arrive. Call `list_quizzes`. The export it wrote is kept either way. |

## What it leaves on disk

| Path | What | Removed by uninstalling? |
| --- | --- | --- |
| `~/.cloudflared/` | the quiz MCP server's sign-in, saved by `cloudflared` | no |
| `venv/` in the plugin's data folder (`~/.claude/plugins/data/quiz-tools-quiz-app/`) | the server's Python environment, built by `uv` | yes, unless `--keep-data` is given; an update keeps it |
| `server/.venv/` in the copy DSH installed (`~/.dsh/profiles/<profile>/node_modules/quiz-tools/`) | the server's Python environment on DSH, built by `uv` | yes, with the copy; a linked checkout keeps its own in `tools/server/.venv/` |
| wherever `export_quiz` was told to write | a quiz file with its answer key, readable by you only | no |
| wherever `delete_quiz` was told to write | the export of a set it deleted, with its answer key, readable by you only: the only copy of that set | no |

## The manifests

Claude Code reads two files: `.claude-plugin/plugin.json`, which names the plugin and
its version, and `.mcp.json`, which starts the quiz MCP server. DSH reads `plugin.json`
and `package.json`, whose `cordis.patch.yml` inserts `lib/index.js`: that module mounts
the same server, with the same command, through DSH's MCP client. The manifests and the
lock file carry one version, and a test holds the four numbers equal.

## Licence

MIT — see the `license` field in [`package.json`](package.json).
