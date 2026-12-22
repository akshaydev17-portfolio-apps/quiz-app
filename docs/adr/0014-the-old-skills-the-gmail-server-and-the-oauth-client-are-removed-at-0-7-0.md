# 14. The two skills, the Gmail server and the shipped OAuth client are removed at 0.7.0

Status: Accepted. Supersedes [ADR 0008](0008-plugin-ships-a-public-oauth-client.md)
Date: 2026-12-22

## Context

[ADR 0012](0012-authoring-moves-from-two-skills-to-an-mcp-server.md) moved authoring
from two skills to an MCP server and planned to remove the skills in the last step of
the build, after the tool that deletes a quiz.
[ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md) then released the
tools in batches and kept that plan for the skills: "Both skills, the Gmail entry and
the shipped OAuth client stay and keep working in 0.6.0."

At 0.6.0 the plugin carried twenty-one tools and, beside them, everything they had
replaced: the `quiz-create` and `quiz-upload` skills, a Gmail MCP server started with
`npx` in every session, a Google OAuth client in `tools/gcp-oauth.keys.json`, which the
upload skill's sign-in script read, and the scripts that drove a browser to log in. Each thing a skill did, a tool did: `quiz_authoring_guide` holds the create
skill's text, `validate_quiz` is its script, `upload_quiz` and `set_status` are the
upload skill.

The owner's first request was to "do away with the two quiz skills and instead fold
them into the quiz app mcp server as tools". Told that the old pieces were being kept
alongside the tools so nothing would break, the owner asked "why?", and then:
"shouldnt it have been obvious to throw them away".

Keeping them had costs. The house rules were in two places, the skill and the server's
guide, and nothing tested that they agreed. Every session started an unpinned
third-party mail server. The plugin needed `node` and `npx` for that alone. And there
were two ways to log in, one of which read a mailbox.

## Decision

- **Version 0.7.0 removes the old pieces, as a release of its own, ahead of the
  delete tool.** Removed from `tools/`: `skills/` in full (both `SKILL.md` files,
  `CODE-MATERIAL.md`, `validate.py`, `upload.py`, `bootstrap.py`, `gmail_auth.py` and
  its test), the `gmail` entry of `.mcp.json`, and `gcp-oauth.keys.json`.
- **The server does not change.** The `quiz` entry of `.mcp.json` is as it was, and the
  tools are the same twenty-one. The guide and the validator were already the server's
  own copies, inside `tools/server/`, and nothing removed was read by them.
- **The DSH package mounts nothing.** The two skills were all it served
  ([ADR 0022](0022-the-plugin-stays-in-quiz-apps-marketplace-and-serves-claude-code.md)),
  so its skill provider (`lib/index.js`, `cordis.patch.yml`) is removed with them.
  `tools/plugin.json`, `tools/package.json` and its lock file stay as carriers of the
  version, which ADR 0026 holds equal in four files, and no longer name a module to
  load. Serving the server to DSH is still deferred, as ADR 0022 left it.
- **ADR 0008 is superseded.** Nothing reads a mailbox any more. Its principle, that a
  login proves the person and not the machine, and that no shared service token is
  used, is kept by [ADR 0013](0013-the-mcp-server-signs-in-through-cloudflared.md).
- **Tests keep them out.** The release check fails if `.mcp.json` or the manifest
  declares any server but `quiz`, if a `skills` folder or a `SKILL.md` ships, or if a
  keys file or a script of the old flow comes back.
- **Two guards that leaned on the scripts are kept in another form.** The skills'
  scripts proved, by running on plain `python3`, that the validator copy needs the
  standard library alone ([ADR 0023](0023-one-validator-copy-in-the-plugin-held-to-the-backends.md));
  a test now loads the copy that way itself. Five cases held `validate_quiz` to the
  words of the create skill's script; they are now held to the expected values,
  written out.
- **The git history is not rewritten.** The OAuth client stays in the history of this
  public repository (in the keys file since 0.3.3, and as constants in the sign-in
  script at 0.3.2) and in every copy installed before 0.7.0. Removing the file retires
  nothing.
- **What only the owner can do, in this order:** update each machine to 0.7.0; delete
  the OAuth client in the Google Cloud console (*APIs & Services → Credentials*), which
  is what retires it; withdraw the Gmail grant in the Google account that gave it; and
  delete what the old flow left in the home folder. The section below lists
  each piece.

## What the owner cleans up, on each machine that used a version before 0.7.0

Nothing here is used by 0.7.0. The order is the one above: update each machine, delete
the OAuth client, withdraw the grant, delete the files.

- `~/.gmail-mcp/credentials.json`: the Gmail token, a Google refresh token that can read
  the mailbox.
- `~/.gmail-mcp/gcp-oauth.keys.json`: a copy of the plugin's Google client, written by
  versions 0.3.0 to 0.3.2.
- `~/.gmail-quiz/credentials.json` and `~/.gmail-quiz/gcp-oauth.keys.json`: the same two
  files, where versions before 0.3.0 wrote them and a DSH install may have kept them.
- `~/.quiz/session.json`: a Cloudflare Access cookie for the quiz app, valid about 24
  hours after it was written.
- `~/.quiz/access-browser/`: the browser profile the login step drove.
- `~/.quiz/venv/`: the Playwright virtualenv, or the folder `QUIZ_VENV` named.
- The Gmail grant itself, withdrawn in the Google account that gave it, at
  <https://myaccount.google.com/connections>, because deleting the token file does not
  withdraw it.
- Playwright's Chromium, in Playwright's own cache (`~/Library/Caches/ms-playwright/` on
  macOS, `~/.cache/ms-playwright/` on Linux), only when nothing else on the machine uses
  Playwright.
- A `client.json` left beside the old script in a checkout
  (`tools/skills/quiz-upload/scripts/client.json`), which git still ignores and which
  holds a Google client.
- An older version's copy of the plugin, if Claude Code still has one under
  `~/.claude/plugins/cache/quiz-app/quiz-tools/<version>/`.
- On DSH: remove `quiz-tools` from any profile it was added to, and the Gmail MCP server
  from that profile when nothing else there uses it.
- The Google OAuth client: delete it where it was made, Google Cloud console, *APIs &
  Services*, *Credentials*, *OAuth 2.0 Client IDs*, the Desktop client of the quiz
  plugin's project. It is in this public repository's history (in
  `tools/gcp-oauth.keys.json` since 0.3.3, and as constants in the sign-in script at
  0.3.2) and in every copy installed before 0.7.0, so removing the file retired nothing.
  A copy still on an older version loses its Gmail login when the client is deleted, so
  the owner's machines are updated first.

## Consequences

- `/quiz-tools:quiz-create` and `/quiz-tools:quiz-upload` are gone. A quiz is written,
  checked and uploaded by asking for it: the model calls `quiz_authoring_guide`,
  `validate_quiz` and `upload_quiz`.
- The house rules are in one place, the server's guide.
- The plugin needs `uv` and `cloudflared`, and no longer `node`, `npx` or a `python3`
  for scripts. Checking a file now needs the server: there is no script to run by hand.
- No login happens with nobody at the keyboard. ADR 0013 accepted that for the server;
  it now holds for every upload.
- A DSH session gets nothing from this package, where it had the two skills.
- A copy installed before 0.7.0 keeps its skills and keeps working until that machine
  updates, or until the OAuth client is deleted, when its Gmail login stops. So the
  owner's machines are updated first.
- Updating removes nothing from a home folder: the Gmail token, the cached Access
  cookie, the browser profile and the Playwright environment stay until deleted by hand.
- `tools/plugin.json`, `tools/package.json` and the lock file now do nothing but repeat
  the version.

## Alternatives considered

- **Removing them in the last step, after the delete tool**, as ADR 0012 planned.
  Rejected by the owner: the tools already did everything the skills did.
- **Keeping one trimmed skill for the craft.** Rejected by the owner in ADR 0012: the
  guide tool serves it.
- **Deleting the DSH manifest, `package.json` and its lock file as well.** They load
  nothing now, and nothing but the README's version badge and the version test reads
  them. Not taken in this change: ADR 0026 names them as carriers of the version, and
  whether the plugin is to serve DSH again is ADR 0022's open question. Deleting them
  is one small change once that is decided.
- **Rewriting the history to take the OAuth client out.** Rejected: the repository is
  public and copies are installed, so the client is already out; only deleting it at
  Google retires it.
