# 22. The plugin stays in quiz-app's own marketplace and serves Claude Code first

Status: Accepted (amended 2026-12-22 by [ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md): the skills are gone, so the DSH package mounts nothing)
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
  not mount the server; nothing is published to npm. Since 0.7.0 there are no skills
  ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)): `lib/index.js` and `cordis.patch.yml` are removed, the DSH
  manifest and `package.json` stay only to carry the version, and a DSH session gets
  nothing from the package until the server is served there.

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
