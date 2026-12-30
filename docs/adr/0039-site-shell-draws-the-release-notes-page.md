# 39. site-shell draws the release-notes page

Status: Accepted. Amends [ADR 0038](0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md): its section "The page: `/quiz/release-notes`" is replaced by this record. What it decides about versions, the two stores, the provider, who can read the page, the release and the tag stands.
Date: 2026-12-30

## Context

ADR 0038 built the page as one more page of the static export, with its own markup and
stylesheet. The Election Atlas drew its page itself too, so the two looked different. Only
the notes are an app's own; the look of the page is meant to be shared. site-shell
(akshaydev17-portfolio-apps/site-themes, `shell/`), which already composes every page of
this app, now draws the whole page for any app with `releaseNotes()`; the site-themes
README, "Release notes", is the contract.

## Decision

- **The Worker asks site-shell for the page.** For `/quiz/release-notes`, `worker.js` reads
  `releaseNotes()` from its environment's store, turns it into the tool's
  `releaseNoteBlocks()`, and returns what `env.SHELL.releaseNotes(data, { app: 'quiz',
  path, icon })` answers (`frontend/release-notes.js`). The page is not in the export, and
  this repository holds no markup or CSS of it.
- **No `live` is passed**, so no version is marked as the one running. Saying which is
  takes the commit the Worker runs looked up in the release record, which is not done here.
- **It fails open to a bare list.** With site-shell unbound, without the method,
  unreachable or throwing, the Worker answers the same headings and lines with no styling,
  and `cache-control: no-store`.
- **The Worker keeps the page to one address**, which the asset layer did while the page
  was a file: `/quiz/release-notes/` and `/quiz/release-notes.html` are answered `307` to
  `/quiz/release-notes`, keeping the query. `GET` and `HEAD` only.
- **The page asks the API nothing** and has no masthead: it is the same signed in or out,
  with the site row, its place in the site path, the theme picker and a link back to the
  quizzes.
- **The smoke check** expects site-shell's title, `Release notes: Quiz Room`, and one
  `data-release-notes` place. The bare list fails it, since it is not composed.

## What the tests show

`release-notes.test.mjs` holds what the Worker hands site-shell and the bare list.
`shell-contract/notes-page.test.mjs` reads the page drawn by the real site-shell for its
content only (headings and lines, their order, nothing past the edge): CI checks site-themes
out at `main`, and a change to the template must not turn this repository's CI red. Layout,
type and colours are tested in site-themes.

## Consequences

- A change to how the page looks is made once, in site-themes, and reaches this app at
  site-shell's next release, with no change here.
- `releaseNotes()` is a contract between the two repositories: a change to it may only add.
- The page exists only behind the Worker: `next dev` does not serve it, so the link at the
  foot of the quiz home leads to a "not found" there.
- A release of this app that draws the page this way needs a live site-shell that has
  `releaseNotes()`; without one, live serves the bare list.
