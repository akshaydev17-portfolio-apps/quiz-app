<div align="center">
  <img src="assets/logo.svg" width="112" alt="The Quiz Room">
</div>

# The Quiz Room

[![live](https://img.shields.io/badge/live-akshayprabhakant.com%2Fquiz-3a4bd8)](https://akshayprabhakant.com/quiz)
[![CI](https://github.com/akshaydev17-portfolio-apps/quiz-app/actions/workflows/ci.yml/badge.svg)](https://github.com/akshaydev17-portfolio-apps/quiz-app/actions/workflows/ci.yml)

Invite-only, timed, multiple-choice quizzes. Questions live in **sets** under
**topics**; a question has any number of options and any number of them may be
correct; a set can carry a time limit. Nothing is marked — no right, no wrong, no
count — until the solver submits or the clock runs out.

[**Take a quiz**](https://akshayprabhakant.com/quiz) |
[**Authoring plugin**](tools/README.md) |
[**Design**](docs/design.md) |
[**Deploy**](docs/deploy.md) |
[**Release notes**](https://akshayprabhakant.com/quiz/release-notes) |
[**Stack**](#stack)

## What it is

- **Sets under topics.** "RAG › Embeddings and vector space · Set 1" is derived from
  the set's topic, subtopic, difficulty and sequence — never typed by hand.
- **Multi-correct by design.** Tick any combination; the answer key is the set of
  options marked correct. Every quiz is marked the same way: +2 for each correct
  option ticked, −1 for each wrong one, −2 for a question left blank, so a score
  can go below zero.
- **Written answers are AI-marked, never negative.** A subjective question is
  typed into a text box and marked out of 4 by an AI evaluator against its model
  answer, with partial credit and short feedback; blank or wrong scores 0, never
  less ([ADR 0010](docs/adr/0010-subjective-answers-are-marked-by-an-evaluator.md)).
  Each answer is sent in its own model call, at most five at a time per model
  endpoint
  ([ADR 0029](docs/adr/0029-a-written-answer-is-marked-by-its-own-call-at-most-five-at-a-time-per-model-endpoint.md)).
  Submit does not wait for it: marking runs after the response and from a job that
  runs every minute, so it carries on with the tab closed, waits out a rate limit or
  an outage, and resumes by itself when a key, a model entry or a cap is fixed. An
  answer whose reply cannot be used is tried three times and then reads "couldn't be
  marked"; it is never scored 0
  ([ADR 0030](docs/adr/0030-marking-runs-in-the-background-and-recovers-by-itself.md)).
  An answer without a mark says which it is (being marked, AI marking not set up,
  marking paused, limit reached, couldn't be marked), the score reads "27 / 46 so far"
  until every answer is marked, the open results page shows new marks without a
  reload, and the start page says so when AI marking is not available
  ([ADR 0031](docs/adr/0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md)).
  An answer that couldn't be marked has a **Retry marking** button, on the results page
  and in History: five tries a day for each answer, with the tries left shown; a retry
  that cannot run now says so and uses no try. The admin has a list of all such answers
  with a retry that has no limit
  ([ADR 0032](docs/adr/0032-an-answer-that-couldnt-be-marked-can-be-set-to-be-marked-again.md)).
  The admin adds the keys (Anthropic API, Amazon Bedrock, Azure AI Foundry) on the
  admin page, where they are stored sealed and never shown again, and orders the
  key · model entries marking tries, each with an optional monthly cap
  ([ADR 0011](docs/adr/0011-evaluator-keys-are-entered-on-the-admin-page-and-sealed.md),
  [deploy §C](docs/deploy.md)).
- **The server owns the clock.** The deadline is fixed at start, the browser's
  countdown only displays it, and closing the tab cannot buy time.
- **Pausing freezes the clock.** A paused attempt keeps its time, its answers, and
  the exact paper it was served.
- **History is the solver's, not the author's.** Editing or deleting a quiz never
  rewrites someone's past attempt: every attempt keeps its own copy of the
  questions, so the per-question breakdown survives even after the quiz is gone.
- **Invite-only to take a quiz.** Cloudflare Access with an email one-time PIN
  guards every signed-in path. Once the public View is switched on, a fixed
  Access Bypass list ([deploy §A.8 and §A.9](docs/deploy.md): the quiz list, the
  View page, the release notes, the static code and `/quiz/api/public/*`) is open
  to signed-out visitors, and the Worker still refuses every other route without
  an identity ([ADR 0009](docs/adr/0009-signed-out-view-via-access-bypass.md)).
- **A quiz's taker is told when marking stops, once.** When AI marking has been stopped
  for a submitted quiz for 15 minutes, or an answer in it couldn't be marked, that quiz's
  taker gets one email and a banner on the quiz home, History and results, with a link
  to that quiz's results. One email per quiz for each of the two problems, never
  repeated; nobody else is told. The banner can be dismissed and goes by itself once
  the problem is over. A failure that clears within minutes tells nobody
  ([ADR 0033](docs/adr/0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md)).
  The app sends its own email, as `"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`,
  through a binding on the Worker and a shared layout of Jinja templates
  ([ADR 0027](docs/adr/0027-the-app-sends-its-own-email-and-a-test-alert-proves-it.md),
  [ADR 0028](docs/adr/0028-the-test-alert-its-trigger-and-its-admin-panel-are-removed-and-the-sending-code-stays.md)).
- **Each quiz is public or private.** Its author chooses, in the admin editor or the
  set's JSON (`visibility`, default `public`). Every signed-in solver can take a public
  quiz; a private one only admins see and take. Turning a quiz private never takes away
  an attempt already started or finished.

## The authoring plugin → [`tools/`](tools/README.md)

Quizzes are written, checked, uploaded, edited and deleted through a packaged agent plugin, not
by hand-editing JSON. It lives in this repo at **[`tools/`](tools/README.md)** and is a
local MCP server, `quiz`, with twenty-two tools:

| Tools | What they do |
| --- | --- |
| `quiz_authoring_guide`, `validate_quiz` | The house rules for writing a quiz set, and the app's own validator run on a quiz file. Neither needs a sign-in. |
| `whoami`, `list_quizzes`, `get_quiz`, `get_question`, `export_quiz`, `list_topics` | Read the app as its signed-in admin: the sets, one set as an outline, one question in full, a whole set written to a file, the topics. |
| `upload_quiz`, `set_status`, `set_visibility`, `move_quiz` | Add a quiz file as a new draft, publish or archive a set, make it public or private, move it to another topic and subtopic. |
| `rename_quiz`, `set_time_limit`, `add_question`, `delete_question`, `replace_question`, `set_correct_options`, `add_options`, `delete_options`, `set_written_answer` | [Edit a set in place](tools/README.md#editing-a-set-in-place). |
| `delete_quiz` | [Deletes one set for good](tools/README.md#deleting-a-set), by its exact name, after writing an export of it to a file. |

```sh
# Claude Code
claude plugin marketplace add akshaydev17-portfolio-apps/quiz-app
claude plugin install quiz-tools@quiz-app --scope user

# Claude Code, updating a copy that is already installed
claude plugin marketplace update quiz-app
claude plugin update quiz-tools@quiz-app

# DSH (DeepSeek Harness)
dsh plugin --profile web add "github:akshaydev17-portfolio-apps/quiz-app#path:/tools"
```

It signs in through `cloudflared`, with a person at the browser, and needs `uv` and
`cloudflared` on the machine.

**Full instructions — install, every tool, sign-in, troubleshooting, what it leaves on
disk — are in
[`tools/README.md`](tools/README.md).**

## Repo layout

| Path | What |
| --- | --- |
| [`backend/`](backend) | Python Cloudflare Worker: the API, D1 repositories, migrations, the email templates, tests. |
| [`frontend/`](frontend) | Next.js static export: the quiz UI, deployed as static assets under `/quiz`. |
| [`tools/`](tools/README.md) | **The authoring plugin** — the quiz MCP server and its tools, packaged for Claude Code and DSH. |
| [`docs/design.md`](docs/design.md) | The design: topology, auth, schema, request flows. |
| [`docs/deploy.md`](docs/deploy.md) | The deploy runbook: Access, D1, secrets, CI, first-deploy checks. |
| [`design/`](design) | Clickable frontend sketches — open the HTML in a browser — and the tab icon strip. |

## Run it locally

Two processes; the frontend talks to the backend's origin.

```sh
# API + database, on :8787 (creates backend/quiz.db on first run)
cd backend && python3 local_server.py

# UI, on http://localhost:3000/quiz
cd frontend && npm install && NEXT_PUBLIC_API_BASE=http://127.0.0.1:8787 npx next dev
```

The dev server signs you in as `DEV_EMAIL` (default `dev@example.com`) and treats
that address as an admin, so `/admin` works without Cloudflare Access. It also runs
the marking sweep once a minute, as the deployed Worker's cron trigger does.

## Deploy

Per [`docs/deploy.md`](docs/deploy.md): Cloudflare Access first, then D1, then
`ADMIN_EMAILS`. A push to `main` deploys to pre-prod only
(`preprod.akshayprabhakant.com`, behind sign-in); the live site is deployed by a
release, started by hand with a commit and a version
([ADR 0036](docs/adr/0036-pre-prod-and-release.md), [Releases](#releases)).

## Release notes

`/quiz/release-notes` lists what has changed in the Quiz Room, newest first, in blocks headed
by version (`v1.0.0 · <day>`), with one last block, `Before v1.0.0`, for everything the app
did before it had versions. The quiz home links it at its foot.

- **The notes are not in this repository.** They are recorded by hand, with the
  [portfolio-app tool](https://github.com/akshaydev17-portfolio-apps/my-skills-package)'s
  `flags` commands, into a key-value store: `quiz-app-flags` for the live site and
  `quiz-app-flags-preprod` for pre-prod. Each line is approved by the owner before it is
  recorded. The frontend Worker binds its environment's store as `FLAGS`
  (`frontend/wrangler.jsonc`) and only ever reads it.
- **The page is site-shell's.** The Worker reads the notes and hands them to
  `env.SHELL.releaseNotes()`, which draws the whole page with the template every app of the
  site shares ([site-themes](https://github.com/akshaydev17-portfolio-apps/site-themes), "Release
  notes"); its look is changed there, not here (`frontend/release-notes.js`). The blocks,
  their order and their headings come from the tool's provider file, copied byte for byte
  (`frontend/flags-provider.mjs`). With nothing recorded, or a store that cannot be read,
  the page says "No release notes yet.". If site-shell cannot draw it, the Worker answers
  the same notes as a bare list. A line recorded now can take about a minute to show.
- **`flags.json` declares the app's feature switches: none yet.** The Worker
  hands it to the tool's provider. CI does not run the tool's `flags check` yet: that
  check arrives with the first switch.
- **Who can read it.** On pre-prod, anyone signed in to pre-prod. On the live site it is
  public, like the quiz list: `akshayprabhakant.com/quiz/release-notes` is added as a
  destination of the Access application `Quiz Room (public)` after the change that adds the
  page is merged and before the release that puts it live. Without that destination a
  signed-out visitor is sent to the sign-in, and a signed-in solver reads the page
  ([deploy §A.9](docs/deploy.md)).

[ADR 0038](docs/adr/0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md)
and [ADR 0039](docs/adr/0039-site-shell-draws-the-release-notes-page.md)
have the reasons, and what the tests show against what only pre-prod and the first release
can.

## Releases

The live site moves only by a release. A release promotes one commit, the one pre-prod is
running, to the live Workers, under a version, and tags that commit with the version:

```sh
gh workflow run release.yml --repo akshaydev17-portfolio-apps/quiz-app --ref main -f sha=<full 40-character commit sha> -f version=vX.Y.Z
```

It is run only on the owner's explicit word for that release. The version is the next one:
`v1.0.0` for the first, and higher than every version live has recorded after that. It is
the version the owner's word names, and pre-prod's release record must already hold the
commit under it, which is how the owner comes to read the notes on pre-prod first.

What the run does, in this order, stopping at the first step that fails
([deploy §E](docs/deploy.md) has each in full):

1. **Guard.** The run is on `main`, `sha` is a full commit sha, a version is given, and the
   deploy secrets are set.
2. **The release gate**, before any file of the commit is run and before anything is built,
   migrated or deployed: the commit is on `main`; GitHub's newest `preprod` deployment of
   it succeeded; Cloudflare says both pre-prod Workers are running it now; and pre-prod's
   release record holds the commit under exactly the version given, with live's record
   holding it under that version or able to take it. Refused with nothing deployed: a
   version that is not `v`, three plain numbers and two dots; one never recorded on
   pre-prod for this commit, or recorded as another number; and one live's record cannot
   take. For a version pre-prod does not hold, the step prints the command that records it
   there first.
3. The config and the live sign-in layout are checked, the frontend is built, the commit's
   pending migrations are applied to the live database, both Workers are deployed tagged
   with the commit, and Cloudflare must read the commit back from both.
4. **The tag** (the job `tag`, only when everything above succeeded): the annotated tag
   `vX.Y.Z` is created at the released commit and that one ref is pushed, without force.
   The step refuses, and creates nothing, unless the live Workers run the commit, the
   commit is on `main`, both release records agree with the version as in step 2, and the
   repository has no tag of that name on another commit. A tag that already names the
   commit is left as it is, so the job can be run again. It is the only job of any workflow
   here whose token may write, and it may write `contents` only.

A release records no note and writes no store: the notes are recorded by hand, on pre-prod
before the release and on live after it.

**When the gate refuses the version,** nothing has been deployed. Record the version on
pre-prod for the commit, with the command the step printed, and start the release again; or
start it again with the version pre-prod's record does hold, if the wrong one was typed.

**When the tag step refuses,** the release has run: the live site is on the new commit,
with no tag. The gate asked the same question before the deploy, so what is left is a
record that changed in the minutes between, or one of the two refusals below. While
pre-prod still runs the commit, record it there again (`flags release --env preprod --sha
<sha> --version vX.Y.Z …`), then run the failed job again (`gh run rerun <run id>
--failed`).

**When the gate or the tag step refuses over a record's copies.** Since the tool's `v9.0.0`
each write of a release record also goes to a copy that is written once, and both steps read
the names of a record's copies as well as its key. Neither step writes anything. Two
refusals come from that, and neither has been seen on a real store (the tool's tests make
them happen in a stand-in):

- **The list of a record's copies is incomplete.** The step lists again for up to three
  minutes for each store before it says so. Start the release again a few minutes later, or
  run the failed tag job again.
- **The record was written twice from copies that did not show each other,** so one of the
  two writes is not in it. The step names the log entry whose write is missing. From the
  fleet's machine, read that entry (`portfolio-app flags log --env <preprod or production>
  --entry <its id>`), run again the command that recorded what still holds, for that
  environment and with `--lost <its id>`, and then start the release, or the failed tag
  job, again.

### The first versioned release: v1.0.0

The Quiz Room's first version is `v1.0.0`: what pre-prod runs, with the release-notes page.
Its notes are one line for `v1.0.0`, and a few lines under "Before v1.0.0" for what the app
did before it had versions. **The lines are the owner's to approve, and are in no file of
this repository**: in the commands below each `<…line…>` stands for one approved line,
given byte for byte. A line is plain words, at most 200 characters, with no `<` or `>` (the
tool refuses one that has either, so a command pasted with its placeholder still in it
records nothing).

The commands are the tool's, run by hand in a checkout of this repository with the deploy
token. `portfolio-app` is not on npm: from a checkout of
`akshaydev17-portfolio-apps/my-skills-package` it is
`node <that checkout>/packages/portfolio-app/skills/portfolio-app/scripts/portfolio-app.mjs`,
with `--clone <this checkout>` when run from elsewhere. **That checkout is at the tag the
`uses:` lines of `.github/workflows/deploy.yml` name, `v9.0.0`, or a later one, and never an
earlier one**: an earlier version writes a record from its key alone and can write an older
copy back over a newer one. `<name>` is who runs them. No workflow runs any of them, and
none of them deploys.

**The two stores exist.** They were made once, on 2026-12-30, by the tool at `v9.0.0`,
from the branch that adds the page, and their ids are in `frontend/wrangler.jsonc`
(`check-env` refuses a config without them):

```sh
portfolio-app bootstrap --flags-only --repo akshaydev17-portfolio-apps/quiz-app --clone <checkout> --apply                 # created quiz-app-flags
portfolio-app bootstrap --env preprod --flags-only --repo akshaydev17-portfolio-apps/quiz-app --clone <checkout> --apply   # created quiz-app-flags-preprod
```

Run again without `--apply`, each prints a plan and reads only: the store it found, each
Worker config's binding (and a `·` line saying `backend/wrangler.jsonc` binds no store,
which is intended: the API Worker reads none), and whether each token may use key-value
stores. Both the setup token and the deploy token need the account permission **Workers KV
Storage: Edit**; the plan names the one that lacks it.

**What a recording command does, and what the operator sees.** Each command reads its own
write back before it prints its closing line. A read of the store can answer with what a
key held before the write, for about a minute, so between a command's `recorded as …` line
and its closing line it can print:

```
  written. Waiting for the store to show it, up to 180 seconds: a read can answer with what a key held before the write, for about a minute
  the store shows it, after 60 seconds
```

The first of those lines can stand for up to three minutes with nothing after it. The
command is waiting, not stuck: leave it, and run the next command only when this one has
returned. The closing line is `done` for `before-notes` and `the release of <commit> to
pre-prod is recorded as v1.0.0` for `release`. The figures are the tool's, from its tests
against a stand-in store that answers a minute late; how long a real store takes has not
been measured. These stores are new, so their first write is by `v9.0.0` and every record
has its copies from the start.

- **`written, but not confirmed`, exit 1.** The write was taken, and the store did not show
  it within three minutes or showed another write that did not see it. Run
  `portfolio-app flags notes --env <env>` and `portfolio-app flags log --env <env>`. If
  they do not show the write, or the command named another entry, run the same command
  again: a line that is already recorded is not recorded twice (`= already recorded: …`,
  then `nothing to record; nothing was written`).
- **A refusal that names a log entry whose write is "not in" the record.** Read what it
  prints, and run again the command that recorded that entry, with `--lost <that entry's
  id>`.
- **Anything else it refuses with** is not something this section knows: stop, record
  nothing more, and report what it printed.

**(a) On pre-prod, for the owner to read, once the change that adds the page is merged and
its pre-prod deploy is green.** No word is needed: pre-prod's record is a preview. Right
after that deploy, before anything is recorded,
`https://preprod.akshayprabhakant.com/quiz/release-notes` says "No release notes yet.".

```sh
# 1. the commit pre-prod runs now: <commit> in every command below
portfolio-app status --env preprod

# 2. the lines from before versions, one --note for each. Recorded, and not shown yet: the page shows them with the first version
portfolio-app flags before-notes --env preprod --by <name> \
    --note "<…first approved line from before v1.0.0…>" \
    --note "<…the next…>"

# 3. v1.0.0, for that commit, with its one line. Both blocks appear on pre-prod's page with this write
portfolio-app flags release --env preprod --sha <commit> --version v1.0.0 --by <name> \
    --note "<…the approved line of v1.0.0…>"

# 4. what pre-prod's page now serves, as text
portfolio-app flags notes --env preprod
```

Step 2 says `not shown yet: pre-prod has recorded no version …` before its `done`; that is
expected. **Before the owner is asked to read, step 4 must print the version's line under
`entries` and `before` with every line of step 2, and no line that starts with `!`.** The
owner then reads `https://preprod.akshayprabhakant.com/quiz/release-notes`, signed in:
`v1.0.0 · <the day of step 3>` with its line, then `Before v1.0.0` with the others. The live
site is unchanged. Step 3 is refused unless pre-prod is running `<commit>`. If another merge
reaches pre-prod before the release, the commit to release is the new one: run step 3 again
for it, with the same version and the same line (the version is a label on pre-prod and
moves with it); step 2 is not run again while step 4 still prints its lines.

**(b) The page is made public on the live site after the merge and before the release.**
It is one edit in Cloudflare Access, made by the fleet and by no workflow: add the
destination `akshayprabhakant.com/quiz/release-notes` to the application `Quiz Room
(public)` ([deploy §A.9](docs/deploy.md)). In that order the edit shows nowhere when it is
made: until the release, nothing links the page and the live Worker has no such page, so a
signed-out visitor who types the address gets the app's "not found". From the release on,
the link at the foot of the quiz home leads a signed-out visitor to the page. The release
passes its Access check with or without the destination; were the edit left until after the
release, the link would lead a signed-out visitor to the sign-in in the meantime.

**(c) The live release, on the owner's word for it.** `<commit>` is the commit pre-prod runs
and holds as `v1.0.0`; `<the owner's words>` are the words of that go-ahead, as given. If
pre-prod's record does not hold `<commit>` as `v1.0.0`, step 1 stops at the release gate
with nothing deployed.

```sh
# 1. the release: the gate, the live deploy of <commit>, and the tag v1.0.0 at <commit>
gh workflow run release.yml --repo akshaydev17-portfolio-apps/quiz-app --ref main -f sha=<commit> -f version=v1.0.0

# 2. when that run is green: the lines from before versions, into live's record, with the owner's words
portfolio-app flags before-notes --env production --by <name> --word "<the owner's words>" \
    --note "<…first approved line from before v1.0.0…>" \
    --note "<…the next…>"

# 3. the release, into live's record. The live page shows both blocks with this write
portfolio-app flags release --env production --sha <commit> --version v1.0.0 --by <name> \
    --word "<the owner's words>" --note "<…the approved line of v1.0.0…>"

# 4. what the live page now serves, as text
portfolio-app flags notes --env production
```

Step 2 comes before step 3 so that the live page gets both blocks in one write. Between the
green run and step 3 the live site is on the new commit and its page says "No release notes
yet.". Steps 2 and 3 wait for the store as on pre-prod, and are answered the same way when
one ends with `written, but not confirmed` or refuses. **Before the owner is told that the
release notes are live, step 4 must print the version's line and `before` with every line,
and no line that starts with `!`**, and `https://akshayprabhakant.com/quiz/release-notes`
must show both blocks in a browser that is not signed in ([deploy §F](docs/deploy.md)). The
day in live's heading is the day of step 3, so it can differ from pre-prod's. Every later
release is the pre-prod `flags release`, the workflow and the live `flags release`, with
the next version; `before-notes` is not run again.

## Stack

The same shape as `ai-chat-archive`: a Python Cloudflare Worker + D1 for the API, a
Next.js static export uploaded as static assets for the frontend, and Cloudflare
Access (email one-time PIN) in front of every signed-in path. No framework is
used in the backend — the router is a pure function of
`(method, path, body, identity)`, and every repository is the single SQL
implementation that both D1 and the tests run against. Its one dependency is Jinja,
which renders the email layout.
