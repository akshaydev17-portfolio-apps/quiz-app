# 38. A release has a version, a public release-notes page and a tag; the tool's actions move to v9.0.0

Status: Accepted. Amends [ADR 0036](0036-pre-prod-and-release.md) (a release is started with a version as well as a commit, the gate asks pre-prod's release record about it, and a second job tags the commit), [ADR 0037](0037-the-model-endpoints-label-is-declared-not-an-address.md) (the tool's actions are at `v9.0.0`) and [ADR 0009](0009-signed-out-view-via-access-bypass.md) (the public list gains one destination, `/quiz/release-notes`). Amended by [ADR 0039](0039-site-shell-draws-the-release-notes-page.md): site-shell draws the page, so the section "The page" below no longer describes it.
Date: 2026-12-30

## Context

Since ADR 0036 a merge reaches pre-prod only, and the live site moves by a release started
by hand. No release has been run through that path yet. The owner decided that the first
one goes out once, as `v1.0.0`: what pre-prod runs, plus a public release-notes page headed
by version, as the Election Atlas has had since its own `v1.0.0`
(`akshayprabhakant.com/elections/release-notes/`), in one change on one branch.

The portfolio-app tool (`akshaydev17-portfolio-apps/my-skills-package`) holds everything
that is the same for every app: a key-value store for each environment with a release
record and the notes, the commands that write them, a provider file a Worker reads them
through, a release gate that takes the version, and a step that tags the released commit.
ADR 0037 left all of that out when it moved the actions to `v7.1.0`. This change takes it
up, and moves the actions to `v9.0.0`.

Two things make the Quiz Room different from the atlas:

- **Its pages are a static export, hydrated by React**, served by a small Worker
  (`frontend/worker.js`). The atlas's Worker writes the notes into HTML nothing later
  re-renders. Here React takes the page over after it loads.
- **The live app is behind Cloudflare Access**, with a fixed list of paths a signed-out
  visitor may reach (ADR 0009). A new page is signed-in only until it is on that list.

Not in this change: recording any release note (the owner approves the wording first, and
the lines are in no file of this repository), any deploy or release, any setting in
Cloudflare Access or GitHub, and any feature switch. The two stores were made for it by
the fleet, with the tool (below); nothing in this repository creates one.

## Decision

### The tool's actions are at v9.0.0, and never below it

Every `uses:` line of the tool names `@v9.0.0`. Between `v7.1.0` and `v9.0.0` there are two
major versions, and each one's upgrade notes were applied:

- **`v8.0.0`: the release gate takes the version.** `release-gate` has a `version` input and
  refuses, before anything is deployed, unless pre-prod's release record holds the commit
  under exactly that version. `deploy.yml` passes it (below). Asked with no version the gate
  passes for as long as live's record holds none, which is the case at the first versioned
  release, so the refusal of an empty version is this repo's own, in the Guard.
- **`v9.0.0`: records are safe against a store that answers late.** A read of Workers KV
  can answer with what a key held before a write, for about a minute. From `v9.0.0` each
  write of a record also goes to a copy written once, every command works from the last
  write whatever the key answers, and each reads its own write back before it ends (up to
  180 seconds). For an app the upgrade is its `uses:` lines and nothing else. **Every writer
  of a store must be on `v9.0.0` or later**: an older version writes a record from its key
  alone and can write a stale copy back over a newer one. No job of this repository writes
  a store (no workflow uses `flags-record-check` or `rollback`, and none runs a `flags`
  command), so the writers are the commands run by hand, from a checkout of the tool at
  `v9.0.0` or later. `test_workflows.py` refuses any step that uses an older
  version, and any step that would write a store.

  The gate and the tag step make one more request for each record, may list a record's
  copies for up to three minutes for each store, and have two new refusals (an incomplete
  list of copies; two writes that did not see each other). The README, "Releases", says what
  to do for each. Neither has been seen on a real store.

CI does not run the tool's `flags-check` yet: `flags.json` declares no switch, so there is
nothing for it to check. It arrives with the first switch.

### The stores, and who makes them

| | live | pre-prod |
|---|---|---|
| Workers KV namespace | `quiz-app-flags` | `quiz-app-flags-preprod` |
| binding, in `frontend/wrangler.jsonc` | `FLAGS`, at the top level | `FLAGS`, in `env.preprod` |

The names are the tool's, derived from the repository. Only the frontend Worker binds the
store: it is the one that serves pages. The API Worker reads no switch and no note, and
binds none. `check-env` (rule C9) holds the binding: the only key-value binding is `FLAGS`,
each environment has a real id, and pre-prod's is not the live one. `frontend/config.test.mjs`
holds the same of the configs as wrangler resolves them.

**The two stores were made on 2026-12-30 by the tool at `v9.0.0`, run by the fleet from
this branch**, and by nothing in this repository:

```sh
portfolio-app bootstrap --flags-only --repo akshaydev17-portfolio-apps/quiz-app --clone <checkout> [--apply]                # quiz-app-flags
portfolio-app bootstrap --env preprod --flags-only --repo akshaydev17-portfolio-apps/quiz-app --clone <checkout> [--apply]  # quiz-app-flags-preprod
```

Without `--apply` each prints a plan and reads only. For a store that does not exist yet
the plan lists `+ create key-value store "<name>"` and that it will write the store's id
over the marker in `frontend/wrangler.jsonc` (and a `·` line saying `backend/wrangler.jsonc`
binds no store, which is intended). With `--apply` it created the store with the setup
token and wrote its id into the config: two lines of that file, committed here. Both
tokens need the account permission **Workers KV Storage: Edit**: the setup token to create
a store, the deploy token (the `CLOUDFLARE_API_TOKEN` secret of both GitHub environments) to
deploy a Worker that binds one and to record notes. The plan names the token that lacks it.

### `flags.json` declares no switch, and the app has no OpenFeature SDK

`flags.json` is `{ "version": 1, "flags": {}, "retired": [] }`. It is there because the
tool's provider takes the declared switches, and the Worker passes it to the provider.

`frontend/flags-provider.mjs` is the tool's provider file, copied byte for byte;
`release-notes.test.mjs` holds its SHA-256, so an edit here fails. The Worker uses it for
one thing, `releaseNotes()`. **The OpenFeature SDK is not installed**: it is how an app
reads a switch, and this app has none. The first change that adds a switch adds the SDK,
reads the switch through it, as the tool's README describes, and adds the `flags-check`
step to `ci.yml`; nothing here is in its way.

### The page: `/quiz/release-notes`

- **Built with one line where the notes go.** `app/release-notes/page.tsx` is a page of
  the static export like the others, with the masthead, its place in the site path, and a
  `<div class="relnotes" data-notes-slot>` that holds
  `<p class="none" data-release-notes>No release notes yet.</p>`.
- **The Worker writes the notes in when it serves the page** (`frontend/release-notes.js`).
  For the path `/release-notes` and no other, `worker.js` reads `releaseNotes()` from the
  environment's own store and replaces that exact line with the blocks: a list, one item
  for each block, each a heading and its lines, then "Last updated …". The blocks, their
  order and their headings (`v1.0.0 · 30 December 2026`, `Before v1.0.0`) are the tool's
  (`releaseNoteBlocks`); this repo words nothing and escapes every value. The notes change
  without a deploy, so the answer carries no `ETag`, `Last-Modified` or `Content-Length`
  of the file's. The page then goes through site-shell like every other.
- **It fails open.** With no store bound, nothing recorded, or a store that cannot be
  read, the page is served as built and says "No release notes yet.". Only a store that
  cannot be read is logged, by the tool's provider, as
  `flags: the release notes could not be read (<reason>)`: once for each running copy of
  the Worker, until that copy next reads the switch states. The Worker only ever reads the store:
  two keys, `release-notes` and `state`.
- **React leaves the Worker's markup where it is.** The place for the notes is filled
  through `dangerouslySetInnerHTML` with `suppressHydrationWarning`, and its first value in
  the browser is read from the served document before React takes the page over, so the
  server's HTML and the first render agree and React 19 does not rewrite it. Back from
  another page of the app in the same page load shows the notes already read. When the page
  is reached by a client-side move in a page load that never served it (History, a reload
  there, then Back), the page fetches `/quiz/release-notes` and takes the notes from that
  answer.
- **The quiz home links it at its foot** ("Release notes"), with a plain `<a>`, not a Next
  `<Link>`: following it loads the page from the Worker, which is what writes the notes in,
  and asks for no page data (`/quiz/release-notes.txt`).
- **One address.** `/quiz/release-notes/` and `/quiz/release-notes.html` are answered `307`
  to `/quiz/release-notes` by the asset layer (the Worker re-prefixes the `Location`, as
  for every page); anything below it is a `404`. That is the Worker's answer; on the live
  host Access decides first whether a request reaches it (below).

Only routes under `/quiz` are touched: the frontend Worker's one route is
`akshayprabhakant.com/quiz*`, unchanged.

### Who can read it

**On pre-prod**, the whole host is behind one sign-in, so the page is read signed in, as
every pre-prod page is.

**On the live site the page is public**, because the quiz's other public pages are: signed
out, `/quiz` and `/quiz/view` answer `200` today (checked 2026-12-30). It becomes public by
one edit in Cloudflare Access, which no workflow makes and which is not part of this
change: **the destination `akshayprabhakant.com/quiz/release-notes` is added to the
application `Quiz Room (public)`** (the Bypass application of ADR 0009). **The decided
order: after this change is merged, and before the release that puts the page live.**
Until the release nothing links the page and the live Worker has none, so the edit shows
nowhere when it is made; from the release on, the link at the foot of the quiz home works
for a signed-out visitor at once.

- **Without that destination**, a signed-out visitor who asks for `/quiz/release-notes`,
  or follows the link at the foot of the quiz home, is sent to the Access login (`302`),
  as for any signed-in page; a signed-in solver reads the page. That is what the live host
  answers today for the path.
- **Once it is added**, a signed-out visitor gets the page: the masthead with "Sign in",
  the notes, and "Back to quizzes". The page's one API call, `/quiz/api/me`, stays behind
  Access and is how the page learns that nobody is signed in, exactly as on the quiz home.
- `.github/scripts/access_check.py` has `/quiz/release-notes` in `PUBLIC_DESTINATIONS`. So a
  release passes its Access check both before and after the destination is added (rule 2
  of ADR 0009 accepts an Allow or a Bypass on a public path), and a Bypass on anything wider
  (`/quiz/release-notes.txt`, `/quiz/release-notes/*`, a glob) is refused.
- The page's data file, `/quiz/release-notes.txt`, is not made public and is never asked
  for by the app's own link. A client-side move to the page from another page of the app
  (only Back and Forward do that) fetches the page itself, unless this page load already
  has the notes.

The slash form on the live host, once the destination is added, is expected to be public
and to answer `307` to the bare form, as `/quiz/view/` does today with only `quiz/view` on
the list. That is an inference from the other page, to be checked when the destination
exists.

### A release names its version, and its commit is tagged

- **`release.yml`** has two required inputs, `sha` and `version`, and two jobs.
  `production` calls `deploy.yml` with both. `tag` needs it, so it runs only after the
  deploy succeeded: the tool's `release-tag` creates the annotated tag `vX.Y.Z` at the
  released commit and pushes that one ref, without force. It is the only job of any
  workflow whose token may write (`contents: write`, nothing else), it names the
  `production` environment for the deploy token it reads Cloudflare with, and its steps are
  the checkout, Node and the tool's action: it runs no file of the commit.
- **`deploy.yml`** has a `version` input on `workflow_call` only (a manual run still offers
  pre-prod only, and a pre-prod deploy has no version). Its Guard refuses a production
  deploy with an empty version. The release gate is given the version and refuses, before
  anything is built, migrated or deployed: a version that is not `vX.Y.Z`; one pre-prod's
  release record does not hold this commit under; and one live's record cannot take.
- **The version reaches a program only as an action's input or an environment variable**,
  never as text in a script.
- **No workflow records a note.** A release's notes are recorded by hand with the tool's
  `flags` commands: on pre-prod before the release, which is how the owner reads them
  first and what the gate then checks, and on live after it, with the owner's words. The
  README has the commands for the first release and what the operator sees while one
  waits.

### The smoke check

`.github/scripts/smoke.py`, after every pre-prod deploy, also asks for
`/quiz/release-notes`: it must be the composed page with exactly one place for the notes.
The log says which the place holds (the notes of pre-prod's store, or none) and never a
line of them.

## What the tests show, and what only pre-prod and the first release can

Shown here, with no Cloudflare account:

- `frontend/release-notes.test.mjs` (Node): the provider is the tool's file; the markup for
  one version and the block from before versions, for several versions in any stored
  order, and for a store with no version yet; every value written as text; the Worker
  writing the notes into that one path only, reading two keys and writing none; the page
  as built for an empty, missing, unreadable or malformed store; the notes surviving
  site-shell's fallback.
- `frontend/shell-contract/notes-page.test.mjs` (headless Chrome, the Worker in local
  workerd behind the real site-shell, a local key-value store holding the document the
  tool at `v9.0.0` wrote for `flags before-notes` and `flags release --version v1.0.0`
  against its own stand-in): the two blocks with their headings and every line, read from
  the screen after React has taken the page over, on a wide screen and at 360, 390 and
  412 px, with no console error or hydration warning; "No release notes yet." for a store
  with nothing recorded, or with only the lines from before versions; the live Worker
  showing nothing of pre-prod's store and the reverse; a signed-out reader; the link at the
  foot of the quiz home; the slash form; Back from another page after a
  reload there, which fetches the notes.
- `.github/scripts/test_workflows.py`: the version reaches the Guard, the gate and the tag
  step and nothing else; a release with no version is refused by the Guard before the gate;
  the tag job is the only one that may write, needs the deploy, and has exactly its three
  steps; no step uses the tool below `v9.0.0`; no step writes a store.
- `test_access_check.py` and `test_smoke.py`: the Access rules with and without the new
  destination; the smoke check of the page against a stand-in host.
- The tool's own `check-env` and `flags check` at `v9.0.0`, run by hand over this
  branch; of the two, CI runs `check-env` only.

Not shown by any of it, and seen only on the real thing:

- **That both tokens may use the two stores.** The ids in `frontend/wrangler.jsonc` are
  the ones the tool wrote when it created them; `check-env` refuses a config without a
  store id (`[C9] … has no store id`), and `config.test.mjs` a marker in its place. No test
  here asks Cloudflare whether a store of that id exists: the first pre-prod deploy does.
- **That a deployed Worker reads a real store**, and what the tool's commands write to one:
  first seen when the notes are recorded on pre-prod. The lines used in the tests are the
  tests' own.
- **How long a real store takes to show a write.** The tool's figures (about a minute, 180
  seconds at most) come from its tests against a stand-in that answers a minute late.
- **The release itself**: the Guard and the gate on GitHub, the tag job's push, and the
  page on the live host signed out, which no runner can request (Cloudflare answers
  GitHub's runners with `403`). `docs/deploy.md` §F has the manual checks.

## Consequences

- The first release needs, in this order: the merge, and its pre-prod deploy; the Access
  destination that makes the page public on live; the notes recorded on pre-prod and read
  by the owner; the owner's word; the release with `version=v1.0.0`; the notes recorded on
  live.
- Adding a public page is still three edits (ADR 0009): the Access application,
  `PUBLIC_DESTINATIONS`, and an ADR. The check passes in either order.
- Each request for the page reads two keys of the store. The provider asks for the notes
  with a cache of 60 seconds at Cloudflare's edge, so a line recorded now can take about a
  minute to show on the page, and longer while the store itself still answers with what the
  key held before.
- A visitor with scripts off gets the notes too: they are in the HTML the Worker serves.

## Alternatives considered

- **Fetch the notes in the browser from a new public API route.** The API Worker is Python
  and the tool's provider is JavaScript, so the reading and block-making would be rewritten
  here, and Access would need a second public destination. The frontend Worker already
  stands in front of every page.
- **Write the notes into the export at build time.** A note recorded after a deploy would
  not show until the next one, and pre-prod and live would show the same notes.
- **A Next `<Link>` to the page.** It asks for `/quiz/release-notes.txt`, which holds no
  notes and would need its own public destination, and the page would then fetch itself
  anyway.
- **Install the OpenFeature SDK now.** Nothing would call it.
