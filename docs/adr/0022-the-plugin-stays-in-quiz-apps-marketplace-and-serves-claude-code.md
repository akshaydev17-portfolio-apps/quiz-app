# 22. The plugin stays in quiz-app's own marketplace and serves Claude Code first

Status: Accepted, amended 2026-12-22 with [DSH is served the same server](#amendment-dsh-is-served-the-same-server)
Date: 2026-12-22

This records where the plugin lives and which harness its MCP server serves in its first
release. How the plugin is versioned and released is
[ADR 0026](0026-the-plugin-is-released-with-every-batch-of-tools.md): with every batch
of tools, not once when the server replaces both skills (ADR 0012).

## Context

`quiz-tools` is a Claude Code plugin at `tools/` in this repository, which is public and
is itself a plugin marketplace (`.claude-plugin/marketplace.json` lists `quiz-tools` at
`./tools`). The same folder is also a DSH package, mounted from a checkout through
`lib/index.js`, which serves the two skills.

The plugin now carries an MCP server (ADR 0012). The graph-notes server, which it is
modelled on, is distributed differently: graph-notes is a private repository, so the
public skills package holds a copy of its server, refreshed by a script and recorded
with per-file hashes, and lists the plugin in that package's marketplace. The skills
package also lists npm packages for the Codex and Antigravity catalogue.

## Decision

- **The plugin stays in quiz-app's own marketplace, at `./tools`.** The server's source
  lives in the plugin, at `tools/server/`, and is the only copy. quiz-app is public, so
  nothing has to be copied anywhere to be installed.
- **The server is not published as a package.** It is run from source by `uv`, from the
  `pyproject.toml` and lock file beside it, pinned to an exact FastMCP version. Its
  environment is built in the plugin's data folder, which survives a plugin update.
- **The first release serves Claude Code only.** The server is declared in the plugin's
  `.mcp.json`, which Claude Code reads. The DSH mount keeps serving the skills and does
  not mount the server; nothing is published to npm. The amendment below changes this
  at 0.7.0: there are no skills, and the DSH mount serves the server.

## Consequences

- One repository and one release unit for the backend's rules, the server that calls
  them and the tests that hold the two together. A backend change and the server change
  that needs it can be reviewed side by side, though they still deploy separately.
- Existing installs stay on the marketplace they already have.
- An installed copy is a snapshot. It updates only when the plugin's version changes,
  and only when that machine refreshes the marketplace and updates the plugin: a
  version change is necessary and not sufficient. The read-only server was added
  without a version change, so a copy already installed at that version did not get
  it by updating, while a fresh install, or an update from an older version, did.
  ADR 0026 ended that: version 0.6.0 carries the server, and the version rises with
  every batch of tools. On any machine it can be run from a checkout with
  `claude --plugin-dir <checkout>/tools`.
- The plugin does not appear in the Codex and Antigravity catalogue, which lists npm
  packages only, and a DSH session has no quiz tools.
- A machine needs `uv` and `cloudflared` (ADR 0013). The server says how to install
  `cloudflared` when it is missing; a missing `uv` shows as the server failing to start.

## Alternatives considered

- **Moving the plugin into the skills package as a path plugin**, as graph-notes is,
  for one marketplace holding everything. Rejected: it brings a copy step and a
  two-repository release, and existing installs would have to switch marketplace.
  graph-notes pays that cost because its repository is private; quiz-app's is not.
- **Also serving the DSH mount** in the first release. Deferred: a second harness to
  wire and test before the tools themselves are complete.
- **Also publishing to npm**, for the Codex and Antigravity catalogue. Deferred: a new
  package's first publish is by hand, a Trusted Publisher can be registered only after
  it, and publishing through OIDC from the skills repository's new organisation has not
  been proven since the move.
- **Publishing the server to PyPI** and starting it with `uvx`. Rejected: a release
  unit and a registry name for a server that only this plugin starts, and installed
  plugins would then run a version chosen by the registry, not by the plugin they have.

---

## Amendment: DSH is served the same server

**Added:** 2026-12-22

### Context

Version 0.7.0 removes both skills ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)), which were all the DSH package
mounted. That left its manifest, `package.json`, lock file and entry module with nothing
to serve, and the first form of that change kept three of them only to carry the
version. The owner's answer:

> dont delete the dsh files, modify them na so that the plugin can be installed for dsh
> as well? see graph notes for any instructions, if not then only delete the files.

The graph-notes plugin in the skills package already does this: its `lib/index.js`
mounts its MCP server through DSH's MCP client, `@deepseek-ai/dsh-mcp-client`.

### Decision

- **The DSH package mounts the quiz MCP server, and nothing else.** `tools/lib/index.js`
  registers one stdio server named `quiz` through `@deepseek-ai/dsh-mcp-client`, as
  graph-notes registers its own. It mounts no skill provider: the plugin has no skill. It
  waits for that mount, so DSH starts no turn before the server's tools are listed.
- **It is the same server, started by the same command.** `uv run --quiet --frozen
  --no-dev --project <the package's server folder> quiz-tools-mcp`, which is what
  `.mcp.json` gives Claude Code with `${CLAUDE_PLUGIN_ROOT}/server` in that place. A
  test loads the entry module in Node against a stand-in for the DSH client, requires
  what it registers to equal the `.mcp.json` entry, and starts that command and counts
  its tools.
- **`package.json` is a DSH package again**: `main` and `exports` name the entry module,
  `dsh.bundle.patch` names `cordis.patch.yml`, which inserts it, and `files` lists what
  a copy carries, the server included. The DSH client is a peer dependency, as in
  graph-notes, with the range `>=0.1.5-rc.2`: DSH supplies its own copy and installs no
  peer beside it, and a linked folder does not load without the declaration.
  `engines.dsh` is what DSH's own compatibility check reads. The lock file names this
  package alone.
- **It installs from this repository, with no npm publish.** `dsh plugin --profile
  <name>` forwards to pnpm in the profile's folder, and pnpm takes a git address with a
  folder: `github:akshaydev17-portfolio-apps/quiz-app#path:/tools`. The repository is
  public, so no credentials are needed.
- **Nothing is published to npm**, as before.

### Consequences

- A DSH session has every tool the server has, under DSH's names for them:
  `mcp__quiz__<tool>`.
- On DSH the server's Python environment is built by `uv` inside the package's `server`
  folder. The entry module passes no `UV_PROJECT_ENVIRONMENT`, as graph-notes passes
  none; `.mcp.json` passes one for Claude Code, which gives a plugin a data folder.
- The sign-in is the same: `cloudflared`, with a person at the browser (ADR 0013).
- DSH gives a tool call 60 seconds by default, and the server waits up to five minutes
  for a first browser sign-in, so a slow first sign-in fails that call on DSH. The
  README tells DSH users to sign in with `cloudflared` ahead of time.
- Verified by running DSH 0.3.0-rc.4 from a scratch install with its own home, with no
  sign-in: installed from a local folder (linked) and from a scratch git remote of the
  branch with `#path:/tools` (copied), each booted with `--no-open`, started the server
  with the command above and registered twenty-one `mcp__quiz__` tools; `update` and
  `remove` by the package's name both worked.
- Not run: a model session calling a tool, which needs a DeepSeek sign-in; the
  `cloudflared` sign-in from inside DSH; and anything but macOS.

### Alternatives considered

- **Deleting the DSH files.** Rejected by the owner, above.
- **Keeping them only as carriers of the version.** That is what they were for the
  length of one review, and they then did nothing.
- **Pinning DSH's packages in the lock file**, which is what `npm install` writes for a
  peer dependency: 119 packages. Rejected: nothing here installs them, DSH installs
  with pnpm and brings its own, and the pins would only go stale.
- **Publishing the package to npm**, which is how the skills package's other plugins
  reach DSH. Not needed: the git address installs it.
- **Passing `UV_PROJECT_ENVIRONMENT`** from the entry module, to keep the environment
  out of the package's folder. Not taken: graph-notes does not, and no folder that DSH
  keeps for a plugin across an update is known here.
