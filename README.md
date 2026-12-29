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
  Access Bypass list (the quiz list, the View page, its static code and
  `/quiz/api/public/*`) is open to signed-out visitors, and the Worker still
  refuses every other route without an identity
  ([ADR 0009](docs/adr/0009-signed-out-view-via-access-bypass.md)).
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
release, started by hand ([ADR 0036](docs/adr/0036-pre-prod-and-release.md)).

## Stack

The same shape as `ai-chat-archive`: a Python Cloudflare Worker + D1 for the API, a
Next.js static export uploaded as static assets for the frontend, and Cloudflare
Access (email one-time PIN) in front of every signed-in path. No framework is
used in the backend — the router is a pure function of
`(method, path, body, identity)`, and every repository is the single SQL
implementation that both D1 and the tests run against. Its one dependency is Jinja,
which renders the email layout.
