# Deploying quiz-app

A checklist, in order. **Access is set up before anything is deployed**, so
`/quiz` is never publicly reachable, not even for a minute. Only §A.8, applied
later with the owner's approval, and the one page §A.9 adds to it, open a fixed
list of pages to signed-out visitors. Sections A to G match the order you do
them in; "Verify after first deploy" lists what only the real platform can prove.

> **Precondition: §A to §C come first** (Access, D1 with its `database_id`
> committed, and the `ADMIN_EMAILS` secret), plus the GitHub `production`
> environment of §E. A push to `main` deploys to **pre-prod** only
> (`preprod.akshayprabhakant.com`, behind sign-in); the live site is deployed by
> a release, which a person starts by hand (§E,
> [ADR 0036](adr/0036-pre-prod-and-release.md)). A deploy of either refuses to
> run while `backend/wrangler.jsonc` still holds the `REPLACE_AFTER_d1_create`
> placeholder, and a release refuses to deploy unless Cloudflare Access keeps
> every signed-in path behind an Allow policy and any Bypass under `/quiz` to
> the fixed public list of §A.8 and §A.9.

Topology (details in [design.md](design.md) §2 and §7):

```
akshayprabhakant.com/quiz/api/*   → backend Worker  (Python + D1)   backend/wrangler.jsonc
akshayprabhakant.com/quiz*        → frontend Worker (static assets)  frontend/wrangler.jsonc
everything else                    → GitHub Pages (untouched)
```

The routes come from the `wrangler.jsonc` files, so nothing is set in the
dashboard. DNS for `akshayprabhakant.com` is already proxied (orange cloud),
which routes require; the archive relies on it too.

---

## A. Cloudflare Access (first, before any deploy)

Cloudflare One → Access → Applications
(`dash.cloudflare.com/<account>/one/access-controls/apps`). Add a **new**
application. Do not add destinations to the archive's existing app: one app has
one policy, so anyone invited to the quiz would also get through to the archive's
copy desk.

1. **Add an application → Self-hosted.** Name it `Quiz Room`.
2. **Destinations** (public hostname). Add two, both with domain
   `akshayprabhakant.com`:
   - path `quiz`
   - path `quiz/*`

   Both are needed, because a wildcard "does not cover the parent path"
   (`ai-chat-archive/docs/access-limits.md` §2). `quiz/*` already covers
   `/quiz/api/*`, so the API needs no destination of its own.
3. **Session duration:** **24 h or longer.** It must comfortably exceed the
   longest quiz, or a session can expire mid-attempt. The app recovers, but it is
   a jolt. 1 week is fine for an invite-only quiz.
4. **Login methods:** One-time PIN. It is already enabled account-wide for the
   archive; if it is not listed, enable it under Settings → Authentication.
5. **Policy:** name `Invited solvers`, Action **Allow**, Include → **Emails** →
   you plus each invitee.
   - **Never** use Include → "Login Methods: One-time PIN" alone. That lets *any*
     email in (`access-limits.md` §6).
   - Optional: create an Access **group** "Quiz solvers" first and Include that
     group, so inviting someone later means editing one list.
6. Leave the CORS settings, the App Launcher and the cookie settings at their
   defaults. Everything is same-origin.
7. Save. Then check:

   ```sh
   curl -sI https://akshayprabhakant.com/quiz
   ```

   It should give `302` to `<team>.cloudflareaccess.com`. (GitHub Pages is still
   the origin at this point, and that is fine.)
8. **Later, and only with the owner's approval: the public View.** This makes
   the quiz list and the View page reachable signed out
   ([ADR 0009](adr/0009-signed-out-view-via-access-bypass.md)). Do it only once
   the public API, the signed-out pages and the new CI check are deployed.
   Before that, skip it: everything stays signed in only.
   1. Add a **new** self-hosted application named `Quiz Room (public)`, with
      these destinations, all with domain `akshayprabhakant.com`: `quiz/view`,
      `quiz/view.txt`, `quiz/index.txt`, `quiz/_next/*`, `quiz/api/public/*`.
      Its one policy is `Quiz public pages`, Action **Bypass**, Include →
      **Everyone**. Leave everything else at its defaults.
   2. Move the bare `quiz` destination: remove it from `Quiz Room` (keep
      `quiz/*` and the `Invited solvers` policy as they are), then add it to
      `Quiz Room (public)`. Between the two edits no application covers
      `/quiz`, so a release started then is refused. Re-run it afterwards.

   That list, with the one destination step 9 adds, is the whole public surface.
   The Access check of a release (§E) refuses any Bypass application that
   reaches `/quiz` and holds anything else, so adding a public page
   means editing `PUBLIC_DESTINATIONS` in `.github/scripts/access_check.py` and
   ADR 0009 too. Each public destination
   is more specific than `quiz/*`, so it wins. Every other path stays behind
   `Invited solvers`, and the Worker answers `401` to every non-public API route
   without an identity even if Access let a request through. Then check:

   ```sh
   curl -sI https://akshayprabhakant.com/quiz                  # 200
   curl -s  https://akshayprabhakant.com/quiz/api/public/topics # 200 JSON
   curl -sI https://akshayprabhakant.com/quiz/set               # 302 to Access
   curl -sI https://akshayprabhakant.com/quiz/api/me            # 302 to Access
   ```

   To roll back, delete `Quiz Room (public)`, then add `quiz` back to `Quiz Room`.
9. **The release-notes page, public like the quiz list.** One edit, made after
   the change that adds the page is merged and before the release that puts it
   live ([ADR 0038](adr/0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md)):
   in `Quiz Room (public)`, add the destination `quiz/release-notes`, domain
   `akshayprabhakant.com`. Nothing else: not `quiz/release-notes.txt`, not
   `quiz/release-notes/*`; the Access check of a release refuses a Bypass on
   either. Before the edit a signed-out visitor who asks for the page, or follows
   "Release notes" at the foot of the quiz home, is sent to the sign-in, and a
   signed-in solver reads the page; a release passes its Access check before and
   after. Then check, signed out:

   ```sh
   curl -sI  https://akshayprabhakant.com/quiz/release-notes      # 200 once a release has deployed the page; 404 from the Worker before that
   curl -sI  https://akshayprabhakant.com/quiz/release-notes/     # expected: 307 to /quiz/release-notes, as /quiz/view/ answers
   curl -sI  https://akshayprabhakant.com/quiz/release-notes.txt  # 302 to Access: only the page's one path is public
   ```

   To take it back, remove that one destination.

## B. D1 (CLI, not the dashboard)

wrangler is pinned in `frontend/package.json`; install it once with
`cd frontend && npm ci`. The backend has no `node_modules` of its own, so from
`backend/` call that copy directly (a bare `npx wrangler` there would fetch
whatever version is latest):

```sh
cd backend
../frontend/node_modules/.bin/wrangler d1 create quiz-app --location apac
```

Paste the printed `database_id` into `backend/wrangler.jsonc` (replacing
`REPLACE_AFTER_d1_create`) and commit it. Then apply the schema:

```sh
../frontend/node_modules/.bin/wrangler d1 migrations apply quiz-app --remote
```

Later migrations ship by adding a file under `backend/migrations/`: a merge applies
it to the pre-prod database, and a release applies it to this one (§E).

## C. Secrets: admin emails and the evaluator key storage

```sh
cd backend
../frontend/node_modules/.bin/wrangler secret put ADMIN_EMAILS
```

Enter your email (comma-separated for several; case-insensitive). Wrangler
creates the Worker if it does not exist yet. It is a secret, not a `vars` entry,
so admin emails never land in the repo.

### The key storage secret (once, before you add any AI evaluator key)

Written answers are marked by an AI evaluator ([ADR 0010](adr/0010-subjective-answers-are-marked-by-an-evaluator.md)).
Its provider keys are **yours to manage on the admin page**, not Worker secrets
([ADR 0011](adr/0011-evaluator-keys-are-entered-on-the-admin-page-and-sealed.md)):
add a key, replace it, add another for the same model, or remove it, with no deploy
and no command line. The app stores each key only **sealed** (AES-256-GCM) under one
master key, which is the only secret this needs. It is your manual step: set it once
from your laptop. **GitHub never holds it**, and no CI step sets it.

```sh
cd backend
# 32 random bytes, base64: generated and piped straight in, never shown or saved
openssl rand -base64 32 | ../frontend/node_modules/.bin/wrangler secret put KEY_ENCRYPTION_KEY
```

CI deploys keep it ("Secrets are never deleted by a deployment"). Without it nothing
breaks: the admin page says key storage is not set up,
no key can be added, and typed answers wait, shown to their taker as *AI marking not
set up* (no marks added yet, never a 0).

**Changing the master key** makes every stored key unreadable: the admin page marks
each one "cannot be decrypted", and you paste it again (Replace). Do this only if
you think the master key leaked. A key the app stored is never shown again, by
design: keep your own copy, or make a new key at the provider.

### Adding evaluator keys (on the admin page)

Signed in as an admin, open **`/quiz/admin` → AI evaluators**:

1. **Add a key**: pick the provider, give it a label (e.g. "Anthropic, personal"),
   and paste what that provider needs. The page shows only the label, the last four
   characters and the non-secret settings afterwards.
   - **Anthropic**: an API key from the Console. Anthropic has no API for an
     account's prepaid balance, so the page shows this month's spend from each
     call's tokens, and marks the key **out of credit** when Anthropic refuses a
     call for credit (marking then moves to the next entry, retries the key after
     an hour, and **Check now** retries it at once).
   - **Bedrock**: a Bedrock API key (sent as the bearer token in `x-api-key` to
     `https://bedrock-mantle.<region>.api.aws/anthropic/v1/messages`) and the region.
     Short-term Bedrock tokens last at most 12 hours: use a long-term Bedrock API
     key with the narrowest permissions AWS allows, and an expiry you will rotate
     before. *Optional, read-only billing:* an IAM key allowed only
     `budgets:ViewBudget`, your account id and the name of an AWS Budgets budget;
     **Check now** then shows that budget's own limit, spend and what is left.
   - **Azure**: from the Foundry portal, Build → Models → your Claude deployment →
     Details: the Key, and the Target URI (the `…/anthropic` base or the full
     `…/anthropic/v1/messages`). *Optional, read-only billing:* an app registration
     (tenant id, client id, client secret) with the **Cost Management Reader** role
     on the scope (`subscriptions/<id>`, or a resource group in it) and the name of
     a consumption budget there.
2. **Add entries**: each is a key and a model (for Azure, the deployment name), in
   the order marking should try them. Prices are prefilled from published rates
   (check Bedrock's on the AWS page) and give the app's spend tracking. An optional
   **monthly cap** per entry stops the app using it once its tracked spend this
   month reaches the cap; it is shown as "$X left of cap". Leave it empty for no cap.
3. **Check now** on a key sends the smallest possible request (a few tokens, a
   fraction of a cent) to confirm the provider takes it, and refreshes its budget
   reading where it has a billing credential.

Spend shown for an entry is **the app's own tracking** of the tokens it sent,
priced at the rates you entered; a cloud budget reading is **the provider's own
figure**. Keep the provider's own spend limit or budget alert as the hard stop.

The numbers you have not settled yet are `vars` in `backend/wrangler.jsonc`, with
these defaults: `EVAL_USER_DAILY_LIMIT` (20 attempts evaluated per person per day,
each one unit however many entries it tries), `EVAL_GLOBAL_DAILY_LIMIT` (300 for the
site) and `EVAL_DEFAULT_MONTHLY_CAP_USD` (5, the cap prefilled for a new entry).
Change them there and deploy. `env.preprod` in the same file states its own values.

Once a key and an entry exist, answers that waited are marked by themselves: saving
a key, an entry or a cap makes them due, and the Worker's scheduled job marks up to
13 a minute ([ADR 0030](adr/0030-marking-runs-in-the-background-and-recovers-by-itself.md)).
**Re-run awaiting evaluations** on the same page does the same at once, up to 12
answers a press, and also tries every answer that "couldn't be marked" again. Saving a
key or an entry, or a **Check now** that passes, does that only for the ones whose reason
is `provider error`.

**Rotating a key**: make the new key at the provider, **Replace** it on the admin
page, press **Check now**, then disable the old key at the provider. **A suspected
leak**: disable the key at the provider first (marking moves down your list, or
answers wait; nothing else is affected), then Replace or Remove it on the page.
Never paste a key into a PR, an issue, a commit, a chat or a log.

### Email: the app's own sender (nothing to set here)

The backend Worker has a `send_email` binding, `EMAIL`, declared in
`backend/wrangler.jsonc` ([ADR 0027](adr/0027-the-app-sends-its-own-email-and-a-test-alert-proves-it.md)).
There is no token and no secret for it: the binding is the credential, and the deploy
token needs no email permission. It sends only as
`"The Quiz Room" <quiz-alerts@akshayprabhakant.com>`. Two things on the Cloudflare
account make it work, both already done and neither in this repo:

- `akshayprabhakant.com` is onboarded for **Email Sending** (its DNS records are live);
- the account is on **Workers Paid**, where Cloudflare sends to any address. On the
  Workers Free plan it sends only to a **verified destination address** on the account.

The Worker sends only where its `OUTBOUND_MAIL` var in the same file reads exactly `on`.
The live Worker's does; pre-prod's is `off`, so pre-prod raises the banner and sends no
email ([ADR 0036](adr/0036-pre-prod-and-release.md)).

The one email the app sends is the alert to a quiz's taker when marking has stopped or an
answer couldn't be marked
([ADR 0033](adr/0033-a-quizs-taker-is-told-once-by-email-and-banner-when-marking-stops-or-an-answer-couldnt-be-marked.md)).
It goes to the address that taker signed in with, read from the attempt; no receiving
address is in the repo. Workers Paid includes 3,000 emails a month, then $0.35 per 1,000
(Cloudflare's pricing page, read 2026-12-24); a quiz sends at most two, ever. A send that
Cloudflare refuses is recorded on the alert's row (`marking_alerts.failure`) and is not
tried again; that taker still gets the banner.

The same file declares `"triggers": {"crons": ["* * * * *"]}`: every minute Cloudflare
calls the Worker's `scheduled` handler, which marks the written answers that are due
([ADR 0030](adr/0030-marking-runs-in-the-background-and-recovers-by-itself.md)). With
nothing due and nobody to tell a run is two database reads: marking's, then the alerts'.
A new or changed trigger can take up to 15 minutes to start after a deploy.

**To stop the scheduled marking, deploy `"triggers": {"crons": []}`.** Do not delete the
`triggers` block: a deploy whose configuration has none leaves the Worker's existing cron
triggers in place. This applies to a rollback too. With the trigger off, a submit still
marks up to 10 answers after its response and the admin re-run still works; nothing else
picks up a waiting answer, and no new alert is raised: no email, no new banner.

## D. Deploy

```sh
cd backend  && uv run pywrangler deploy
cd frontend && npm run build && npx wrangler deploy
```

That is the deploy by hand, to the live Workers. The usual path is §E: a merge
deploys to pre-prod, and a release deploys the same commit to live. Never deploy
before §A is done.

A missing `ADMIN_EMAILS` does not fail the deploy: the Worker treats it as an
empty list, so it deploys fine but nobody is an admin and `/quiz/admin` shows
"Not available".

**The shared site theme: site-shell.** The frontend Worker binds the Worker
`site-shell` (`akshaydev17-portfolio-apps/site-themes`, `shell/`) as `SHELL` and passes every
200 HTML page through its `compose()`, which inserts the theme's boot script and
tokens right after `<meta charset>`, plus the script that defines the masthead's
`<site-theme-picker>`. The app bundles no theme code of its own, so a theme or
catalogue change reaches it with site-shell's next deploy, with no change here.
Composed pages load that script from `/_site/<build>/site.js`, which the zone
routes to site-shell (public, outside Access); `/quiz/_site/*` also forwards to
site-shell's files. It fails open: with site-shell missing, unreachable or
throwing, `worker.js` fetches the page again and serves it exactly as built
(Classic Light, from the `:where(:root)` block at the top of `globals.css`, with
an empty picker element). The release-notes page is the exception: it is not in the
export, site-shell draws it whole with `releaseNotes()`, and when it cannot (a site-shell
without that method included) the Worker answers a bare list
([ADR 0039](adr/0039-site-shell-draws-the-release-notes-page.md)).
`compose()` also fills the masthead's `<site-slot name="site-path">` with the
site row and the page's trail, built from site-themes' app list (`src/apps.ts`),
so adding, renaming or hiding an app there reaches the quiz with no change here.
Each page passes its own crumbs after "Quiz Room" as `data-tail`. Where site-shell
does not run, the slot stays empty.
**Deploy order:** site-shell must exist before this Worker is deployed with the
binding, or `wrangler deploy` refuses ("Worker A declares a binding to Worker B,
which does not yet exist").

## E. CI, pre-prod and release

In github.com/akshaydev17-portfolio-apps/quiz-app → Settings → Environments, create
`production`, then add two **environment secrets**. GitHub secrets are per-repo
and cannot be copied across or read back, so both must be entered again:

- `CLOUDFLARE_ACCOUNT_ID`: the same value as the archive's (it is your account
  id).
- `CLOUDFLARE_API_TOKEN`: preferably a **new** token just for this repo, so each
  repo can be rotated or revoked on its own. Create it in dash.cloudflare.com →
  My Profile → API Tokens, from the **Edit Cloudflare Workers** template, adding
  **Account · D1 · Edit** and **Account · Access: Apps and Policies · Read**, and
  scope the zone to `akshayprabhakant.com`. Reusing
  the archive's token also works if you still have its value, but Cloudflare shows
  a token only once. The token also needs **Account · Workers KV Storage · Edit**
  (the template has it): the frontend Worker binds a key-value store, the release
  gate and the tag step read both stores' release records, and the release notes
  are recorded with it. `portfolio-app bootstrap --flags-only` says whether it
  has it.

The `preprod` environment and its secrets are not entered by hand:
`portfolio-app bootstrap --env preprod` made them, with the pre-prod Workers and
database ([ADR 0036](adr/0036-pre-prod-and-release.md)). The two key-value
stores the release notes are kept in, `quiz-app-flags` and
`quiz-app-flags-preprod`, were made by `portfolio-app bootstrap --flags-only`,
without and with `--env preprod`, which also wrote each id into
`frontend/wrangler.jsonc` (the README, "The first versioned release", has the
commands; [ADR 0038](adr/0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md)).

`.github/workflows/ci.yml` runs the tests on every push and pull request,
including the export tests (`npm run test:export`: no bundled theme, the picker
element, tokens only in the fallback), the site-shell contract: the static export
served by `wrangler dev` with `akshaydev17-portfolio-apps/site-themes` `main`'s site-shell
(`npm run test:shell`), and each composed page hydrating in headless Chrome with
no console error, an upgraded `<site-theme-picker>` and the site path still in
the masthead after hydration and after a client-side navigation, and each unbound
page in Classic Light (`npm run test:hydration`), and every page type, filled from
fixtures, laying out at exactly the phone's width at 360, 390 and 412 px in both
themes, with the results score on one line and History not scrolling sideways at 320
and 390 px (`npm run test:overflow`), and the release-notes page read from the
screen with a local store holding a first version and the lines from before
versions (`npm run test:notes`). It also runs the portfolio-app tool's
`check-env` (the pre-prod environment of both Worker configs shares nothing with
the live Workers, and each environment's `FLAGS` binding names a store of its
own; its `flags check` is not run yet, since `flags.json` declares no switch, and
arrives with the first one), both configs as wrangler resolves them (`npm run test:config`),
the deploy's own helper tests (`.github/scripts/test_*.py`) and a dry-run bundle
of both Workers for both environments.

**A merge deploys to pre-prod, and only there.** On a push to `main`, after the
tests pass, `ci.yml` calls `.github/workflows/deploy.yml` for the `preprod`
environment: the Workers `quiz-app-backend-preprod` and
`quiz-app-frontend-preprod` on `preprod.akshayprabhakant.com/quiz*`, with the
database `quiz-app-preprod`, a copy of the live one in which nobody's email
address is stored but the owner's. Pre-prod sends no email. The job checks the
pre-prod sign-in, builds, copies and migrates the pre-prod database, deploys the
API Worker (with its email binding and its cron trigger) and then the frontend
Worker, has Cloudflare read the commit back from both, and smoke-checks the
pre-prod pages, the release-notes page among them (`.github/scripts/smoke.py`). The pre-prod Workers, database and
GitHub environment were made once by `portfolio-app bootstrap --env preprod`.
A manual run of `deploy.yml` on `main` deploys `main`'s head to pre-prod again;
with `refresh` ticked it first replaces the pre-prod database with a fresh copy.

**A release deploys to the live site**, and nothing else does:

```sh
gh workflow run release.yml --ref main -f sha=<the full sha pre-prod is running> -f version=vX.Y.Z
```

It is started by hand, on the owner's word for that release, with the commit and
the release's version: the one pre-prod's release record holds that commit under
(the README, "Releases", has how it gets there). A run with no version is
refused. `deploy.yml` then runs for `production`: the release gate first (the
commit is on `main`, its newest pre-prod deployment succeeded, both pre-prod
Workers are running it now, and pre-prod's release record holds it under exactly
that version, which live's record holds it under too or can take), then the
Access check below, the D1 checks, the build, the commit's pending migrations on
the live database, both deploys, and Cloudflare reading the commit back. Nothing
is requested from the live site by the job (Cloudflare answers GitHub's runners
with 403); its summary points at the manual checks of §F. A second job, `tag`,
then runs only if that one succeeded: it creates the tag `vX.Y.Z` at the released
commit and pushes that one ref, without force. It is the only job of any workflow
here whose token may write (`contents: write`), and it never moves or deletes a
tag. A release records no release note: those are recorded by hand, before it on
pre-prod and after it on live.
[ADR 0036](adr/0036-pre-prod-and-release.md) has which job touches which database, and what only the first real run can show;
[ADR 0038](adr/0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md) has the version, the tag and the release notes.

**The Access check of a release.** Before anything is built or migrated, a
release runs this repo's own script, `.github/scripts/access_check.py`; the
test job runs the script's fixtures (`test_access_check.py`) on every push. The
script asks the Cloudflare API for the account's Access applications. For each path it judges the most specific
self-hosted application covering it, the one Cloudflare enforces: an exact
destination beats a wildcard, and a longer wildcard prefix beats a shorter
one. The release fails unless:

- every signed-in-only probe path (`/quiz/set`, `/quiz/play`, `/quiz/results`,
  `/quiz/history`, `/quiz/admin`, `/quiz/signin`, `/quiz/api/me`,
  `/quiz/api/topics`, `/quiz/api/attempts`, `/quiz/api/admin/sets`) is covered
  by an application with an Allow policy and no Bypass policy (Cloudflare
  evaluates Bypass before Allow);
- each public path of §A.8 and §A.9 is covered by an application with an Allow
  policy (before the step) or a Bypass policy (after it);
- any application with a Bypass policy that reaches `/quiz` or anything below
  it holds only the §A.8 destinations, `quiz` and `quiz/release-notes`.

So a missing or broken §A never publishes the quiz, and the check passes both
before and after §A.8 and §A.9. It reads the API rather than the pages because
Cloudflare answers GitHub's runners with a 403 instead of the login redirect.
A token without
**Access: Apps and Policies · Read** fails this step with a message naming that
permission. To add it, go to My Profile → API Tokens → **Edit** on the token →
**+ Add more** → Account / Access: Apps and Policies / Read → **Continue to
summary** → **Update token**. The token value, and so the GitHub secret, stay
the same. The D1 check fails a deploy early if the token lacks D1
Edit, instead of letting the migration fail or silently do nothing behind a
green tick.

## F. Verify

After a release, on the live site, from a machine that is not a GitHub runner:

- `curl -sI https://akshayprabhakant.com/quiz` and `…/quiz/api/me` both give a
  302 to Access. (After §A.8, `/quiz` gives a 200 and `/quiz/api/me` still
  gives a 302.)
- `curl -sI https://akshayprabhakant.com/chat-archives` gives a 200 with no
  Access redirect (the archive is untouched).
- `curl -s https://akshayprabhakant.com/api/health` still shows the archive's
  health JSON.
- In a browser, signing in via OTP lands on `/quiz` with the name prompt, and
  `/quiz/api/me` shows `role: admin`.
- An email *not* on the policy gets "A code has been emailed to you", but no code
  ever arrives. That is Access's documented behaviour.
- The tag: `git ls-remote --tags https://github.com/akshaydev17-portfolio-apps/quiz-app vX.Y.Z`
  names the released commit.
- The release notes, once they are recorded on live (the README, "The first
  versioned release"): in a browser that is not signed in,
  `https://akshayprabhakant.com/quiz` has "Release notes" at its foot, and
  following it shows `/quiz/release-notes` with a block for each version, the
  newest first, then "Before v1.0.0", on the page site-shell draws (a bare
  unstyled list there means site-shell could not draw it).
  That needs §A.9; before it the link leads to the sign-in. Signed in, it is the
  same page. `/quiz/set` and `/quiz/api/me` still give a
  302 to Access signed out.

Then work through "Verify after first deploy" below.

## G. Inviting someone later

Add their email to the policy (or the group) from §A.5. No deploy is needed;
inviting is an Access edit only.

---

## Loading quizzes

1. Sign in as an admin (an email in `ADMIN_EMAILS`) and open `/quiz/admin`.
2. Upload a quiz-set JSON file. The shape is in [design.md](design.md) §4,
   "Authoring in v1": `topic`, optional `subtopic`, `difficulty`, `style`,
   `time_limit_minutes`, `scoring_policy`, and `questions` with `options` that
   each carry `body` and `correct`, or `"type": "subjective"` questions with a
   `model_answer` and optional `key_points`. Topics and subtopics are found by
   slug or created.
3. An import lands as a **draft**. Click Publish in the same page to make it
   visible to solvers. A set that fails validation (fewer than 2 options, no
   correct option, empty prompt) is rejected with the reason.

## Local development

Backend: the real `Api` over SQLite, with a fixed dev identity and no Cloudflare.

```sh
cd backend
python3 local_server.py          # http://127.0.0.1:8787/quiz/api/me
```

Environment: `PORT`, `DB_PATH`, `DEV_EMAIL` (default `dev@example.com`),
`ADMIN_EMAILS` (default `DEV_EMAIL`, so `/admin` works).

Written answers locally: the **Fake (local)** provider is always available and
calls nothing (deterministic, free). Open `/admin` → AI evaluators, add a key for
it (it needs no fields), then a `fake-overlap` entry, to have answers marked
offline. Keys are sealed with the `cryptography` package (`pip install
cryptography`; a dev-only dependency, the Worker uses Web Crypto) under
`KEY_ENCRYPTION_KEY` from the server's environment, or under a key made at start,
which loses stored keys on restart. For a real provider, use a separate dev key with
a tiny spend limit, never the production key. Tests always use the fake.

The local server marks as the Worker does, with one difference: a submit's head start
runs before the response, not after it, so a submit there waits for its marking. A sweep
on a thread, every 60 seconds, stands in for the cron trigger. It has no email binding: an
alert to a quiz's taker shows as a banner and sends nothing.

Frontend, pointed at that server:

```sh
cd frontend
NEXT_PUBLIC_API_BASE=http://127.0.0.1:8787 npm run dev
```

Tests:

```sh
# each file in the dev environment (uv installs it: Jinja for the email layout, PyYAML for the Access check test)
cd backend  && for t in test/test_*.py; do uv run python $t || exit 1; done && uv run pytest -q
# the plugin's MCP server, and its copy of the validator held to the backend's (docs/adr/0023)
cd tools/server && uv run --frozen pytest -q
cd frontend && npm run test:lib && npm run test:worker && npm run test:config && npm run build:check
# the deploy's helpers: the Access rules, the smoke check, the workflows' rules, the pre-prod copy
cd backend  && uv run python -B -m unittest discover -s ../.github/scripts -p 'test_*.py'

# the export, then the Worker with the real site-shell (needs out/ and a checkout of akshaydev17-portfolio-apps/site-themes)
cd frontend && NEXT_PUBLIC_API_BASE= npm run build && npm run test:export && SITE_THEMES_DIR=../../site-themes npm run test:shell
# the same pages in a local Google Chrome: no hydration or console error, picker upgraded; Classic Light unbound
cd frontend && SITE_THEMES_DIR=../../site-themes npm run test:hydration
# every page type on a phone (360, 390, 412 px, both themes): no page wider than the screen
cd frontend && SITE_THEMES_DIR=../../site-themes npm run test:overflow
```

`next dev` has no Worker in front of it, so the dev server shows the Classic
Light fallback and an empty picker. For theme work, serve the export with
site-shell: `npm run build && npx wrangler dev -c wrangler.jsonc -c
<site-themes>/shell/wrangler.jsonc`.

---

## Verify after first deploy

Some behaviour depends on the Python Workers and D1 runtimes and cannot be tested
off-platform: the local server and the test suite use SQLite and a fixed identity.
Each item below is an assumption the code makes. Check them once, after the first
deploy, signed in through Access. Run the snippets in the browser's DevTools
console on any `https://akshayprabhakant.com/quiz/...` page (the Access cookie
makes them same-origin and authenticated). `SET_ID` and `SET_ID_2` are the ids of
two published sets with at least two questions each; take them from
`/quiz/api/topics`. Starting an attempt consumes one of the set's
`max_attempts` (if it has a limit), so use throwaway sets, or ones with no limit.

If one fails, the "if not" note says where to look.

**(a) `self.ctx.access` identity works.** After OTP sign-in, open
`https://akshayprabhakant.com/quiz/api/me`. Expect JSON with your email and
`role: admin`. *If not:* there is no fallback. `CloudflareAccessIdentity`
(`backend/quiz_app/auth.py`) fails closed, so without `ctx.access` every
`/quiz/api` route except `/public/*` answers 401. (`ctx.access` in Python Workers is undocumented;
the archive's `access-limits.md` §8 records that question.) The fix would be a new
`IdentityProvider` that verifies the `Cf-Access-Jwt-Assertion` JWT against the
team's JWKS. That is not implemented.

**(b) A PUT answer returns 204.** The empty-body `Response("", status=204)` must
be accepted by the runtime.

```js
const a = await (await fetch('/quiz/api/sets/SET_ID/attempts', {method: 'POST'})).json();
const q = a.questions[0];
const r = await fetch(`/quiz/api/attempts/${a.attempt.id}/answers/${q.id}`, {
  method: 'PUT', headers: {'content-type': 'application/json'},
  body: JSON.stringify({option_ids: [q.options[0].id]}),
});
console.log(r.status, JSON.stringify(await r.text()));   // 204 ""
```

*If not:* a 500 or a hung request points at `_response` in
`backend/quiz_app/entry.py`.

**(c) `await request.text()` body parsing works.** Rename yourself and read it
back:

```js
await fetch('/quiz/api/me', {method: 'PATCH', headers: {'content-type': 'application/json'},
  body: JSON.stringify({display_name: 'Deploy Check'})});
console.log(await (await fetch('/quiz/api/me')).json());  // display_name: "Deploy Check"
```

*If not:* a 422 "malformed" means the body arrived empty or undecoded; check
`decode_body` and the `request.text()` call in `entry.py`. Rename yourself back
afterwards.

**(d) Starting the same set twice concurrently returns one attempt.** D1's UNIQUE
error text must contain `UNIQUE constraint failed` (the code matches on it). Use
`SET_ID_2`, a set you have no open attempt on, or the second request would just
resume the open one and prove nothing. If `max_attempts` is set, this and (e)
use up one attempt of it.

```js
const r = await Promise.all([1, 2].map(() =>
  fetch('/quiz/api/sets/SET_ID_2/attempts', {method: 'POST'}).then(x => x.json())));
console.log(r[0].attempt.id === r[1].attempt.id);         // true
```

*If not:* two ids, or a 500, means D1 words the error differently; check the
`except` in `D1AttemptRepository.create` (`backend/quiz_app/d1/attempts.py`) and
widen the match.

**(e) A second submit writes nothing.** Submit the attempt from (d) twice and
compare:

```js
const id = r[0].attempt.id;
const s = [await fetch(`/quiz/api/attempts/${id}/submit`, {method: 'POST'}).then(x => x.json()),
           await fetch(`/quiz/api/attempts/${id}/submit`, {method: 'POST'}).then(x => x.json())];
const res = await fetch(`/quiz/api/attempts/${id}/results`).then(x => x.json());
console.log(s, res.attempt);                               // same status both times, one score, no 500
```

Expect two identical `{attempt_id, status}` answers and one score. `finish`
writes the results and the status flip in one `batch()`, every statement guarded
on the attempt still being `in_progress`, so a second call writes nothing; an
unguarded second write would collide on the `attempt_results` primary key and
surface as a 500. *If not:* `finish` in `backend/quiz_app/d1/attempts.py` is the
place; check that D1 runs the batch's statements in order inside one transaction.

**(f) `/quiz/play/` with a trailing slash stays inside `/quiz`.** Visit
`https://akshayprabhakant.com/quiz/play/` by hand. It must redirect to
`/quiz/play` (or serve it), never to `akshayprabhakant.com/play` on GitHub Pages.
Behind Access, `curl` only sees the login redirect, so watch the Network tab in
the browser.

*If not:* `reprefixRedirect` in `frontend/worker.js` (covered by
`frontend/worker.test.mjs`) is the place; compare the real `Location` header with
what the stub assumes.

**(g) A set with no optional fields round-trips.** Import (in `/quiz/admin`) a set
with no `subtopic`, no `title`, no `difficulty` and no `time_limit_minutes`, and
publish it. Start it, answer a question, submit, and open the results. Each step
must succeed, and the card and intro must show it as untimed with no subtopic.
This confirms Python `None` binds as D1 `NULL`.

*If not:* a 500 on import or start points at the D1 binding of `None`; check the
`bind(...)` calls in `backend/quiz_app/d1/authoring.py` and
`backend/quiz_app/d1/attempts.py` (an untimed attempt binds `deadline_at = None`).

**(h) A key is sealed with Web Crypto and a written answer is marked through the
Worker's `fetch`.** With `KEY_ENCRYPTION_KEY` set (§C), add a key and an entry on
`/quiz/admin` → AI evaluators and press **Check now**: it must read *working*. Then
take a set with a subjective question, type an answer and submit. The results page
opens at once with the answer *Being marked*; within seconds, with no reload, it must
show *AI-marked · N/4* with feedback and the final score, and the evaluator page a few
cents or less spent. This confirms `backend/quiz_app/worker_crypto.py` (AES-GCM through
`crypto.subtle`) and the `js.fetch` call in `backend/quiz_app/worker_http.py`
(outbound `fetch` from a Python Worker, through the FFI, with an
`AbortSignal.timeout`) on Cloudflare itself; both were checked locally in workerd.

*If not:* "key storage not set up" means the secret is missing or is not 32 bytes
of base64; "cannot be decrypted" means it changed since the key was stored. An
answer that stays without a mark has its exact reason on the admin page (its taker
sees one of five statuses, [ADR 0031](adr/0031-a-written-answer-without-a-mark-says-which-of-five-statuses-it-is-in.md)):
`provider error` with no request reaching the provider points at `worker_http.py`;
the Worker's logs hold one `evaluation_call` line per call
(status, request id, model, tokens, latency, never the prompt or the key).

**(i) Marking goes on after the response, and the scheduled job finishes it.** Not yet
seen on Cloudflare with the app's own code
([ADR 0030](adr/0030-marking-runs-in-the-background-and-recovers-by-itself.md), "What is
not covered"). Submit an attempt with 11 or more written answers and leave the page.
Within about two minutes every answer must be marked, the first ten within seconds of
the submit and the rest at the next minute, with nobody pressing anything. The Worker's
logs show the scheduled runs (`wrangler tail`, or Workers → the Worker → Logs).

*If not:* answers that stay *awaiting* carry their reason on the admin page. Answers that
stay `not yet tried`, or `not reached in this run`, for more than a few minutes have one of
two causes. Either no scheduled run takes them, because the trigger is not firing: check
Workers → the Worker → Settings → Trigger Events for `* * * * *`, and allow 15 minutes
after a deploy. Or runs take them and are ended by the runtime before they finish (the
CPU or subrequest limit, which the Worker's logs name): each such run is counted in
`attempt_text_marks.cut_offs`, the answer is taken over after 3 minutes and then after
longer each time, up to an hour, and it never ends as "couldn't be marked" for it.
