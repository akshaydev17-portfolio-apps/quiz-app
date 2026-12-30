# 36. A merge deploys to pre-prod only; a release, started by hand, promotes the commit to the live site; pre-prod sends no email

Status: Accepted (amended 2026-12-30 by [ADR 0037](0037-the-model-endpoints-label-is-declared-not-an-address.md): a model endpoint's label holds an `@` and is declared as not an address, three more columns are free text, and the tool's actions are at `v7.1.0`; and by [ADR 0038](0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md): a release is started with a version as well as a commit, the release gate asks pre-prod's release record about it, a second job of `release.yml` tags the commit, and the tool's actions are at `v9.0.0`). Amends [ADR 0033](0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md) (the Worker sends an alert's email only where its `OUTBOUND_MAIL` var says `on`) and [ADR 0009](0009-signed-out-view-via-access-bypass.md) (the Access check runs in a release, not on every push to `main`).
Date: 2026-12-30

## Context

Until this change a push to `main` deployed both Workers to the live site and migrated the
live database, with nothing in between. The owner approved one pre-prod pattern for every app
on akshayprabhakant.com (the design, `pf-preprod-pattern/report.md`, 2026-12-28): a second
hostname, `preprod.akshayprabhakant.com`, with the same paths as live, behind one sign-in for
the whole host; twin Workers and a twin database for every app; a merge deploys there; and a
release to live happens only on the owner's word for that release. The shared steps are the
actions of the portfolio-app tool (`akshaydev17-portfolio-apps/my-skills-package`). The site
shell, the election atlas and Time Track are on pre-prod already. This is the Quiz Room's
turn.

Two things make this app different from the ones before it:

- **It sends email, from a job that runs every minute.** The job tells the taker of a quiz
  when its marking has stopped (ADR 0033), at the address stored on the attempt. A pre-prod
  database is a copy of the live one, so a pre-prod Worker that could send would email the
  people in the copy.
- **A person's address is the key of its rows.** `users.email` is the primary key, and
  `attempts.user_email` and `quiz_sets.created_by` are foreign keys to it.

The owner's later rule for every app: a pre-prod copy holds nobody's stored email address
but the owner's.

Not in this change: feature switches, release notes, any page or behaviour of the live site,
the other apps, and anything in Cloudflare Access. This change created nothing on Cloudflare
and nothing in GitHub's settings: the twins and the GitHub environment were made by the
tool's `bootstrap --env preprod`, from this branch, by the fleet.

## Decision

### Names and paths

| | live | pre-prod |
|---|---|---|
| host | `akshayprabhakant.com` | `preprod.akshayprabhakant.com` |
| frontend Worker | `quiz-app-frontend` | `quiz-app-frontend-preprod` |
| its one route | `akshayprabhakant.com/quiz*` | `preprod.akshayprabhakant.com/quiz*` |
| API Worker | `quiz-app-backend` | `quiz-app-backend-preprod` |
| its one route | `akshayprabhakant.com/quiz/api/*` | `preprod.akshayprabhakant.com/quiz/api/*` |
| database | `quiz-app` | `quiz-app-preprod` |
| site shell bound as `SHELL` | `site-shell` | `site-shell-preprod` |
| GitHub environment | `production` | `preprod` |

The prefix is `/quiz`. Those four route lines are every route of this app; there is no
site-wide route, and no other app's route is named. `quiz*` is one pattern because a route
matches the query string too (`frontend/worker.js`); the Worker passes a path that is not
the app's (`/quizzes`) on to the origin untouched, on either host. The pre-prod Workers have
`workers_dev` and `preview_urls` off, so they answer on the pre-prod host and nowhere else.
`env.preprod` states its routes, triggers, bindings and vars in full: wrangler copies routes
and triggers from the top level into an environment that leaves them out, and copies no var
and no binding.

### Three workflows

- **`ci.yml`**: the tests, on every pull request, push to `main` and manual run. On a push
  to `main` that passes, it calls `deploy.yml` for `preprod` with the merge commit.
- **`deploy.yml`**: one job that deploys both Workers to one environment. Called by `ci.yml`
  (`preprod`) and by `release.yml` (`production`); a manual run offers `preprod` only. Its
  first step, the Guard, refuses `production` unless a person started the run
  (`workflow_dispatch`), refuses any branch but `main`, and for pre-prod refuses any commit
  but the one the run was started on.
- **`release.yml`**: started by hand with a full commit sha. It calls `deploy.yml` for
  `production`. In that job the tool's `release-gate` runs before any file of the commit is
  run: the commit must be on `main`, GitHub's newest `preprod` deployment of it must have
  succeeded, and Cloudflare must say both pre-prod Workers are running it now.

So a merge reaches pre-prod and nothing else, and the live site changes only when the owner
says so for that release. A green pre-prod means a commit may be released, not that it is.

Every `uses:` line of the tool is at exactly `@v6.0.0`: `check-env`, `check-access`,
`check-workers`, `seed`, `migrate`, `release-gate`, `verify-deploy`. `check-workers` runs
before anything is copied or migrated: a deploy never creates a Worker (the tool's README,
"Workers exist before their first deploy"). `seed` and `migrate` run as the tool's actions.
Time Track ran them through a filter of its own (`quiet_d1.py`) because they printed row
counts into a public log; from v6.0.0 they print no figure about the data, so this repo has
no such filter. `.github/dependabot.yml` is the election atlas's, with its first line
naming this ADR: Dependabot proposes a new version of the tool on the day it is cut, in a
pull request of its own, and every other action after three days, together.

### Which job touches which database

`quiz-app` is the live database; `quiz-app-preprod` is its twin.

| workflow and trigger | job | `quiz-app` (live) | `quiz-app-preprod` |
|---|---|---|---|
| `ci.yml`, pull request | `test` | nothing | nothing |
| `ci.yml`, manual run | `test` | nothing | nothing |
| `ci.yml`, push to `main` | `test` | nothing | nothing |
| `ci.yml`, push to `main` | `deploy-preprod` (calls `deploy.yml`, `preprod`) | **read** by one export, and only when a migration is pending | **written**: `migrate` (the copy first, when a migration is pending); then the deployed Workers |
| `deploy.yml`, manual run on `main` | `deploy` (`preprod`) | **read** by one export, when `refresh` is ticked or a migration is pending | **written**: `seed` (with `refresh`), `migrate`; then the deployed Workers |
| `release.yml`, manual run on `main` | `production` (calls `deploy.yml`, `production`) | **written**: `migrate`, the commit's pending migrations; then the deployed Workers | nothing (the release gate reads GitHub's deployment records and Cloudflare's Worker versions, no database) |

The live database is written by one step of one workflow: `migrate` with `env: production`,
which runs only when `inputs.environment == 'production'` and the event is
`workflow_dispatch`, after the Guard and the release gate. Nothing in a merge writes it. A
merge reads it only through an export, which Cloudflare says "will block other database
requests" while it runs (the design, 7.2, from D1's import and export page): a short pause on
a database this size, and only when a merge carries a migration or the owner asks for a
fresh copy.

Each Worker's own every-minute job writes the database it is bound to: the live Worker
`quiz-app`, the pre-prod Worker `quiz-app-preprod`.

### The access checks, kept

Every check the old workflow made is still made, in `deploy.yml`:

| the old `ci.yml` | now |
|---|---|
| `test_access_check.py` in the test job | the same file, run with the other deploy helper tests in the test job |
| `access_check.py` before each of the two production deploy jobs | the same script, unchanged, before anything is built or migrated in a production run |
| "Check the D1 database_id is set" | the same grep, in every run; `check-env` also refuses the tool's marker in `env.preprod` |
| "Check the deployment secrets exist" | the Guard, which also requires the service token for pre-prod |
| "Check the token can reach D1" | the same request, in every run, before anything is copied or migrated |
| `wrangler d1 migrations apply quiz-app --remote` | the tool's `migrate`, which also prints a restore point first and runs D1's foreign-key check after |

For pre-prod the sign-in check is the tool's `check-access --env preprod`: one Access app
guards the whole pre-prod hostname with the sign-in policy and has no Bypass. This repo's
own script is about the live host's layout and is not run for pre-prod.

### Pre-prod sends no email

The brief for this change allowed "only to the owner, or off". It is **off**, by two things
that do not depend on each other, and neither can be undone by a row of the database:

1. **The Worker's own gate.** `mail.sender_for` gives the Worker the binding's send only
   where its `OUTBOUND_MAIL` var reads exactly `on`. `backend/wrangler.jsonc` says `on` at
   the top level and `off` in `env.preprod`. A var is not inherited by an environment, so a
   pre-prod config that lost the line would have no var, and no var sends nothing: it fails
   closed. With no sender the alert service raises the alert, shows the banner and records
   `mail = 'none'`, exactly as the local server does; it never composes a message
   (`services/alerts.py`).
2. **The binding.** `env.preprod` restates the `send_email` binding (the tool requires every
   binding to be restated) with one allowed destination, `nobody@preprod.invalid`. `.invalid`
   is reserved (RFC 2606): no such domain can exist. Cloudflare's documentation says a send
   to a recipient outside the list "fails with `E_RECIPIENT_NOT_ALLOWED`". `check-env` is told
   that this is the only address the binding may name, in every run of the tests and before
   every deploy, so a pull request that puts a real address there is refused.

Why off and not "to the owner": the owner's address would have to be written into
`backend/wrangler.jsonc`, in a public repository, and the binding alone would not make it
safe: a binding limited to the owner refuses the other recipients, but each refusal is
still an attempt to send to a person in the copy, recorded as that person's failed alert.
So an alert's email cannot be rehearsed on pre-prod: a change to it is first sent for real
after a release. Turning pre-prod email on for the owner later needs three things, none of
which is in this change: the owner's address in the committed config (or a change to the
tool), a rule in the Worker that sends to that address only, and the results link in the
email following the host (`mail_templates.RESULTS_URL` names the live host; no pre-prod
email is composed today, so it is not changed here).

**Every path that can send a message outward**, read from the code, and what pre-prod does:

| path | where | live | pre-prod |
|---|---|---|---|
| an alert's email | `worker_mail.py`, called only from `AlertService` in the every-minute job (`Api.sweep`) | sent to the taker of the quiz, through the `EMAIL` binding | **not sent**: no sender (1), and a binding that could deliver to nobody (2) |
| a marking call to a model provider | `worker_http.py` `fetch`, from a submit's head start, the every-minute job, an admin's "check now" and a retry | made with a stored evaluator key | **none with a copied key**: `after-seed.sql` deletes every stored key and entry, and pre-prod's `KEY_ENCRYPTION_KEY` is its own, so a copied key could not be opened anyway. An answer waits as "not set up". If the owner adds a key on pre-prod's admin page, pre-prod calls that provider with that key: a request to an API, not a message to a person |
| a balance read from a provider's billing API | the same `fetch`, from the admin page and the every-minute job | made with a stored billing credential | none, for the same reason |
| the frontend Worker's requests | `worker.js`: the assets, the site shell, and a pass-through for paths that are not the app's | to `site-shell` and the origin | to `site-shell-preprod` and the pre-prod host's origin; it holds no secret and adds nothing to a request |
| the pages' own requests | `lib/api.ts`: the app's API on the same origin, and Access's sign-out | same origin | same origin |

There is no queue, no webhook, no error-reporting service and no other mail path: the search
of the backend and the frontend for `fetch`, `send`, a binding named for mail, and the usual
names found only the rows above. No workflow step sends anything either; the one request a
step makes itself is to Cloudflare's API, to ask whether the token reaches D1.

### The every-minute job runs in pre-prod

`env.preprod` keeps `"crons": ["* * * * *"]`, and `check-env` is told so (`allow-cron`). It
runs because it is how a written answer gets its mark after the first half minute (ADR 0030)
and how an alert's banner is raised (ADR 0033): with it off, pre-prod could not rehearse the
part of the app that changes most. It can send no email (above) and, on a copy, can call no
model. What it does on a fresh copy is find nothing it can mark and write that down.

One thing follows that the owner should know. A copy on request (`refresh`) runs while the
pre-prod Worker's job is ticking. If a tick writes a row between the import and the tool's
comparison of the copy with the export, the tool prints `counts match: no`, empties the twin
and fails the run; run it again. Nothing is leaked by that: it is a failed copy, not a wrong
one. The first copy is not exposed to it, since the placeholder Worker has no job.

### The copy of the live data

Call 4 (a): pre-prod's database is a copy of the live one. The owner's later rule: nobody's
stored address in it but the owner's. The tool does this in `seed`, and in `migrate` when a
migration is pending, in this order: export, import, **replace the declared contact column
and prove it**, compare the copy with the export, run **`preprod/after-seed.sql`**, **redact
the declared free-text columns**, **scan every other column**, prove the contact column
again. A failure at any point empties the twin. After the migrations it redacts, scans and
proves once more.

`preprod/after-seed.sql` is the tool's documented hook, not a step of this repo's workflows:
the tool runs it, inside its own failure envelope.

**The workaround, and the limit of the tool it works around.** The tool replaces a contact
column from each row's own id (`user-<id>@preprod.invalid`). That cannot be done to
`users.email`, `attempts.user_email` and `quiz_sets.created_by`: one address keys all three,
with foreign keys enforced, so each must change to the same value together. Declared the way
Time Track declared its column, the tool's statement fails (`UNIQUE constraint failed:
users.email`, or a foreign-key failure, depending on the rows) and the copy is emptied. So:

- one contact column is declared, `evaluation_calls.user_email`, which has an id of its own
  and no foreign key. The tool replaces and proves it;
- `after-seed.sql` then replaces the three keyed columns together: it adds a `users` row
  under a placeholder for each person, moves that person's attempts and sets to it, and
  deletes the old row. It names no address and no row: it knows the owner's address only as
  the one value the tool's proved column still holds that is not a placeholder. A person's
  placeholder is `taker-<n>@preprod.invalid`, `n` being the row's rowid in the copy. It
  switches no check off, so D1 refuses any statement that would leave a foreign key
  dangling;
- **the proof stays the tool's**: its scan reads every column of the copy after that SQL has
  run, and again after the migrations, and fails the job and empties the twin if any value is
  shaped like an address that is neither the owner's nor at `preprod.invalid`. With the keyed
  part of the SQL removed, the tool's seed fails naming exactly those three columns.

A change to the tool so that it can follow a key is filed as a follow-up; when it exists,
the three columns are declared and that part of the SQL goes.

If the owner has no row in `evaluation_calls` (no marking call was ever made in their name),
the SQL has nothing to recognise the owner by and keeps nobody: the owner's rows get a
placeholder like anyone's, and the owner signing in on pre-prod starts with an empty
account. That is the safe direction.

One foreign-key check is the tool's, before the hook; the check after it is `migrate`'s,
which runs in every pre-prod deploy and after every copy, and D1 enforces the keys on each
statement of the hook as it runs.

**Every table and column that holds an address, a name, or text a person typed**, and what
becomes of it in a copy. There is no phone number in the schema.

| column | holds | in the copy |
|---|---|---|
| `users.email` | a person's address; the primary key | the owner's kept; every other becomes `taker-<n>@preprod.invalid` (`after-seed.sql`) |
| `attempts.user_email` | the taker's address | follows its `users` row (`after-seed.sql`) |
| `quiz_sets.created_by` | the author's address | follows its `users` row (`after-seed.sql`) |
| `evaluation_calls.user_email` | whose marking call it was | the owner's kept; every other becomes `user-<id>@preprod.invalid`, proved (the declared contact column) |
| `users.display_name` | the name a person typed | kept; an address inside it becomes `redacted@preprod.invalid` (free text) |
| `attempt_text_answers.body` | what a taker typed as a written answer | kept, addresses inside redacted |
| `attempt_text_marks.feedback`, `feedback_full`, `reason` | the evaluator's text on an answer, which may quote it; why an answer has no mark | kept, addresses inside redacted |
| `marking_alerts.failure`, `scheduled_test_alert.error` | the text of a refused email, which may name its recipient | kept, addresses inside redacted |
| `marking_alerts.message_id`, `scheduled_test_alert.message_id` | the id Cloudflare gave an accepted email, shaped like an address | redacted |
| `evaluation_calls.rubric`, `outcome`; `evaluation_endpoints.reason` | a copy of quiz content a call was made with; a provider's error text | kept, addresses inside redacted |
| quiz content: `topics.name`, `description`; `subtopics.name`; `quiz_sets.title`, `description`; `questions.prompt`, `explanation`, `model_answer`, `key_points`; `options.body` | what an admin wrote | kept; whatever is shaped like an address inside it is redacted |
| the same content as an attempt froze it: `attempts.topic_name`, `subtopic_name`, `title`; `attempt_questions.prompt`, `explanation`, `model_answer`, `key_points`; `attempt_options.body` | | the same |
| `evaluator_keys` (every column), `evaluator_entries` | the sealed provider keys, their labels, hints, settings and billing credentials | **every row deleted** (`after-seed.sql`) |

Names stay. A display name is what a person chose to be called in the app, the owner's rule
is about addresses, and a name that is itself an address is redacted. Written answers stay
too, with any address in them redacted. So a pre-prod copy still holds other people's names
and what they wrote; it sits behind the pre-prod sign-in, which admits only the
sign-in policy's list.

The quiz content is declared although nobody's address belongs in it. The scan cannot tell
an address from text that is merely shaped like one, and an undeclared column that holds
such text fails the copy: `recall@10` beside `sklearn.metrics` is shaped like one. Declared,
such a value reads `redacted@preprod.invalid` on pre-prod and the copy is made. So a question
on pre-prod can show that placeholder where live shows `recall@10`; live is not touched.

Three of the free-text columns have a CHECK on their length: `users.display_name` (60),
`attempt_text_answers.body` (10,000) and `attempt_text_marks.feedback` (400). The redaction
adds at most 22 characters for each `@`, and a value that outgrew its CHECK would fail the
whole copy. So `after-seed.sql` first replaces a value with no room for that by
`redacted@preprod.invalid` whole, as the tool does with a value it cannot redact in part. It
is not cut to fit: a cut inside an address would leave a piece the scan does not recognise.

Every other text column holds an id, a state from a fixed list, a date, a provider's or
model's name, or an endpoint's URL. `test_preprod_copy.py` holds every text column of the
schema to one of the four lists (the contact column, the three keyed columns, free text, no
running text), so a migration that adds a text column fails the tests until its author says
which it is.

Nothing printed in a workflow is a figure about the data: the tool prints `counts match:
yes` or `no`, one yes/no line per contact column, one line for the scan, and the names of
the tables a migration changed. The smoke check prints statuses and content types, never a
body.

### Who is an admin on pre-prod (call 7)

An admin is whoever's address is in the Worker's `ADMIN_EMAILS` secret (ADR 0003). The
pre-prod Worker's `ADMIN_EMAILS` is the tool config's `allowedEmails`: `preprod/secrets.json`
marks it `allowed-emails`, and `bootstrap --env preprod` set it on
`quiz-app-backend-preprod` from the config file on the owner's machine. That is the list
the owner named in call 7, and the list the sign-in policy `portfolio-app sign-in` is made
from; it is not a new list. `KEY_ENCRYPTION_KEY` is marked `generate`: 32 random bytes made
by the tool for pre-prod alone, never the live key.

This change widens nobody's access. To be an admin on pre-prod a person must first pass the
pre-prod host's sign-in, which admits that same list; nobody is added to any list; the live
Worker's secret is not read or changed; and no Access app or policy was created or altered.
Whether the live Worker's `ADMIN_EMAILS` holds the same addresses cannot be read from this
repo, since it is a secret set by hand (docs/deploy.md §C).

### What the pre-prod machine token is to this app

The deploy's smoke check passes the pre-prod sign-in with the Access service token
`preprod-checks`. To the app it is nobody, by the code:

- the only source of identity is `ctx.access.getIdentity()` (`auth.py`): no header is
  trusted, and an identity counts only if it carries an email;
- a service token stands for a machine and has no email, so `identify` returns `None`,
  after one retry, and logs the miss as `no-email`;
- `Api.handle` answers `401 {"error": "sign-in required"}` to every path but the read-only
  `/quiz/api/public/*`, before any user is read or written.

So the token can read the public list of quizzes, which is what a signed-out visitor of the
live site is given once the signed-out View is on (ADR 0009), and nothing else; it can write nothing, and no `users` row
is made for it. The smoke check asserts both on every pre-prod deploy: 401 on two signed-in
routes (a 200 there fails the deploy), and the public list answering, which shows the Worker
reads its database. What `getIdentity()` returns for a service token is not documented for
Python Workers; the 401 is the same whether it returns nothing or an identity without an
email.

## Where the design and the merged tool and repos disagree, and which was followed

| The design says | The tool and the repos do | Followed |
|---|---|---|
| `release.yml` runs the release gate, then calls `deploy.yml` (5.4) | the gate is a step of the job that deploys | the repos (Time Track) |
| `deploy.yml` takes any sha when dispatched (5.4) | a manual run deploys pre-prod only, and only its own commit | the repos |
| the smoke check runs in both environments, and is skipped without the token (5.4) | the Guard refuses a pre-prod deploy without the token; nothing is requested from the live zone from a runner | the repos; the release's summary says what it did not check |
| this app's pre-prod email is "limited to the owner" by the binding (8.2) | `check-env` needs the destination stated in the committed config, and this repo is public | neither: pre-prod email is off, which the brief for this change allows |
| the results link in an email "must follow the deployment" (8.2) | | not done: pre-prod composes no email |
| stored addresses are copied (7.6) | from v4.0.0 the tool replaces every stored address but the owner's, by the owner's later rule | the tool |
| the app declares its contact columns (the tool's README; Time Track's `users.email`) | the tool's rewrite cannot follow a key three tables share | the workaround above, accepted for this change; the tool's scan is the proof |
| every shared step is one of the tool's actions (5.4, 12) | Time Track's `main` still runs `seed` and `migrate` through `quiet_d1.py`, at v4.0.0 | the tool at v6.0.0, as actions |
| `.github/dependabot.yml` "exactly as" the election atlas's (the brief) | its first line names the election atlas's own ADR | the same file with that one comment line naming this ADR, as Time Track did |

## Consequences

- **The merge of this change is the first real pre-prod deploy**, and the first copy of the
  live database. Nothing of it has run on Cloudflare.
- After that merge the live site does not change until the owner asks for a release: the
  live Workers keep running what they run now. The first release puts this change's code on
  live, where it behaves as before, since the live Worker's `OUTBOUND_MAIL` is `on`.
- A manual run of `ci.yml` no longer deploys anything; it tests.
- A release of a commit that carries a migration applies it to the live database after it
  has been applied to a fresh copy on pre-prod.
- A pre-prod page can show `redacted@preprod.invalid` inside quiz text or a name.
- On pre-prod no written answer is marked until the owner adds an evaluator key there.
- The owner's address is in no file of this repository. It reaches the two copying steps as
  the `preprod` environment's `PREPROD_OWNER_EMAIL` secret.

## Alternatives rejected

- **Pre-prod email to the owner only.** Above: the owner's address in a public file, and
  sends attempted, and refused, for the people in the copy.
- **Leaving the binding out of `env.preprod`.** `check-env` refuses an environment that does
  not restate a binding the top level has.
- **The gate alone, or the binding alone.** The gate is a line of config and a line of code;
  the binding is enforced by Cloudflare. One mistake in either leaves the other.
- **The cron off in pre-prod.** Then pre-prod cannot show marking after the first half
  minute or an alert's banner, which is most of what recent changes touched.
- **Deleting other people's rows from the copy.** It would satisfy the address rule and
  leave pre-prod without the history, attempts and results the pages are for.
- **Declaring the three keyed columns and waiting for a tool change.** The copy fails until
  then, so there is no pre-prod.
- **Not declaring the quiz content.** A seed would fail the day a question mentioned
  `recall@10`, on a merge that had nothing to do with it.

## Evidence

No real email was sent, to anyone, by any test; every address in a test is made up.

- **`backend/test/test_preprod_mail.py`** runs the Worker's entrypoint, the real binding
  shim and the real backend over SQLite with each deployment's vars **read from
  `wrangler.jsonc` itself**, an alert due for three takers (the owner, a real-looking
  address, a placeholder) and a stand-in binding that records. With pre-prod's vars the
  binding is handed nothing, for all three, and each alert is recorded with `mail = 'none'`;
  the same holds with the var missing. With the live vars the same run hands the binding one
  message per taker, which shows the first test can fail. Broken on purpose: a gate that
  ignores the var fails 17 assertions; `env.preprod` saying `on` fails 3.
- **`frontend/config.test.mjs`** reads both configs as wrangler 4.152.0 resolves them: each
  Worker's one route on each host, the twin database's id and that it is not the live one,
  `site-shell-preprod`, `OUTBOUND_MAIL` on and off, the pre-prod binding's one undeliverable
  destination, and each live Worker's resolved config as it was plus the one var.
- **The tool's `check-env` at v6.0.0** on this branch, with the GitHub environments read:
  both configs isolated, every declared column accepted, `preprod` and `production` take
  jobs from `main` only. Without `allow-cron` it refuses the cron (C4).
- **`.github/scripts/test_preprod_copy.py`** runs `after-seed.sql` on a database built from
  this repo's migrations with foreign keys on, holding four people, six attempts and three
  sets: every other person's address is gone from all four columns, a person's attempts and
  sets follow one placeholder, every row is still there, the owner's rows keep the owner's
  address, an owner with no marking call is replaced too, the keys are gone, a second run
  changes nothing, and the result is the same for
  another owner's address and other row ids. In each length-limited column, a value at or near
  the limit that holds an address passes and leaves no part of it. It stands in for the tool's
  step before the hook with the tool's own statement, and says so.
- **The tool's real `seed` and `migrate --env preprod`** (v6.0.0, wrangler 4.152.0) were run
  on this branch's config, migrations and `preprod/` files against a **local** D1 database of
  made-up rows, the tool's Cloudflare calls answered by its own test stand-in: `counts match:
  yes`, `placeholders verified: yes`, `every other column scanned: no email address found
  but the owner's and placeholders`. Three runs that must fail did: without the keyed part of
  the SQL (the scan names the three columns, the twin is emptied); with the three declared as
  Time Track declared its column (`UNIQUE constraint failed: users.email`); and with the quiz
  content and message ids undeclared (the scan names them). The script and its output are
  kept with the task's records, outside the repo. That run was before `after-seed.sql`
  replaced text with no room for its redaction.
- **`.github/scripts/test_workflows.py`** parses the three workflows and runs the Guard as
  bash: which trigger starts what; that no merge event passes the Guard for `production`;
  that the one step that writes the live database is `migrate` with `env: production` in a
  run started by hand, after the gate; one version of the tool on every line; the owner's
  address handed to the two copying steps and nothing else; `check-workers` before anything
  is copied or migrated; the sign-in check of each environment before anything is built; no step
  that sets a Worker var or secret.
- **`.github/scripts/test_smoke.py`** runs the smoke check against a stand-in of the pre-prod host
  with one thing broken at a time: it fails on each, never sends the token to another host,
  follows no redirect, prints no body.
- `wrangler deploy --dry-run` and `pywrangler deploy --dry-run`, for the live Workers and
  with `--env preprod`: all four bundle, and the API Worker's pre-prod bindings read
  `env.EMAIL (nobody@preprod.invalid …)`, `env.DB (quiz-app-preprod)`, `OUTBOUND_MAIL
  ("off")`. `actionlint` passes the three workflows.

## What only the first real pre-prod deploy and the first release can show

The tests show what the files say and what the code does with them. They do not show:

- **That Cloudflare accepts a `send_email` binding whose only destination is an address
  that cannot exist.** Its documentation does not say whether a deploy checks the address.
  If the first pre-prod deploy of the API Worker is refused for it, nothing is live and no
  email can have been sent; the fix is a decision (the owner's address in the config, or a
  change to the tool), not a retry.
- **That Cloudflare refuses a recipient outside the list.** No test reaches the binding with
  a message, since the gate stops every one first.
- **The first copy**: that the export, the import, the tool's replacement, this repo's SQL,
  the redaction and the scan pass on the live data. A value shaped like an address in a
  column listed as holding no running text fails the copy, safely, and names the column.
- That the pre-prod Workers replace their placeholders, keep the two secrets `bootstrap`
  set, and that the every-minute job runs there and sends nothing: the job's log lines read
  `"mail": "none"`.
- That the service token passes the gate from a runner and is nobody to the API; that the
  pages are composed by `site-shell-preprod`.
- **The first release**: the release gate on a real deployment record, `migrate` on the live
  database, and Cloudflare reading the sha back from the live Workers. Nothing is requested
  from the live host by the job; its summary points at the manual checks of docs/deploy.md §F.
