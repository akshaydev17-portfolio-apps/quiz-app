# 23. One validator: the backend's, with one copy in the plugin held to it by one test

Status: Accepted (amended 2026-12-22 by [ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md))
Date: 2026-12-22

Amended at quiz-tools 0.7.0: both skills and their scripts are removed, so the server is
the only thing that uses the copy. What is said below of the scripts changed as follows.
That the copy needs the standard library alone is now held by a test in
`tools/server/tests/test_plugin.py` that loads it from its file on a Python with none of
the server's packages. The house-style warnings are computed by the server alone, and
the cases that held them to the create skill's script are held to the expected values.
The file list in `tools/package.json` names the whole `server` folder, which carries the
copy, and not the copy's own path. The copy, the one parity test and the procedure are
unchanged.

## Context

What makes a quiz file valid is decided in one place, `backend/quiz_app/validation.py`:
the Worker runs it on every import and every edit. The plugin checks a file before it
is uploaded, so an author fixes it locally in one pass, and it cannot import the
backend: an installed plugin holds `tools/` and nothing else of this repository.

So the plugin kept a self-contained copy, `tools/quiz_validation.py`, used by both
skills' scripts, and `backend/test/test_plugin_validator.py` ran the same payloads
through the copy and the backend and required the same result.

The MCP server (ADR 0012) needs the validator as well, for `validate_quiz` and for
saying whether an export would be accepted back. It is a Python package of its own at
`tools/server/`, built from its own `pyproject.toml`. Giving it a validator the simple
way would have made a third copy.

## Decision

- **The backend's validator is the only authority.** Every upload and every edit is
  validated again by the Worker, whatever a local check said.
- **The plugin holds exactly one copy, inside the server package**:
  `tools/server/quiz_tools_mcp/quiz_validation.py`. The server imports it. The two
  skills' scripts, until the skills are retired, load that same file by its path, with
  plain `python3`: the copy uses the standard library only, so nothing of the server or
  its dependencies is needed to run it, and it is loaded from its file rather than by
  putting the package's folder on the import path, so no module of the server can
  shadow one a script imports.
- **One parity test, beside the copy**: `tools/server/tests/test_validator_parity.py`.
  It requires the copy and the backend to give the same result, the same parsed set or
  the same error message, for the same payloads, as an import and as an in-place edit.

  That the copy runs with nothing installed is held separately: the plugin's tests run
  both skills' scripts on a Python that has none of the server's packages.
- **CI runs the server's tests on every push and pull request**, in the same job as the
  backend's, so a backend change on which the two disagree for a tested payload fails that
  change.
- **The procedure does not change**: change `backend/quiz_app/validation.py` first, then
  re-copy the file below its header.
- **The house-style warnings are not the validator.** A written question with no key
  points, and written questions bunched at the end of an unshuffled set, are accepted
  by the app and warned about by the plugin. The server computes them for
  `validate_quiz`; the create skill's script still computes them for itself until both
  skills are retired by a later release (ADR 0012, ADR 0026), and a test requires the two
  to say the same thing about the same files.

## Consequences

- Two copies of the rules and one parity test, as before; the server added neither.
- The parity test left `backend/test/`. A backend-only test run on a developer's
  machine no longer runs it; CI does, and so does the server's own suite.
- A rule changed in the backend and not re-copied is noticed only when a payload in the
  test meets that rule.
- The copy's path is part of the two scripts and of the DSH package's file list, which
  now name `server/quiz_tools_mcp/quiz_validation.py`.
- An installed plugin can still be behind the app, because installs update only when
  the plugin's version changes and the machine updates (ADR 0022): a copy installed
  before written questions existed knows nothing of them. The Worker's own validation
  on upload is what stops such a file, not the local check.

## Alternatives considered

- **A third copy for the server.** Rejected: three files to keep in step, and two
  parity tests or an unguarded copy.
- **Leaving the copy at `tools/quiz_validation.py` and having the server reach up to
  it.** Rejected: the server package would depend on a file outside itself that its own
  build does not include, found by walking up from wherever it happens to be installed.
- **The server importing the backend's module.** Rejected: it works in this repository
  and not in an installed plugin, which has no `backend/`.
- **Publishing the validator as a package** that the backend, the server and the
  scripts all install. Rejected: a registry name and a release unit for one file of under
  300 lines, a dependency for a Worker that has none, and the skills' scripts run on plain
  `python3` with nothing installed.
- **Generating the copy when the plugin is built.** Rejected: the plugin has no build
  step; it is installed straight from the repository.
- **Keeping the parity test in `backend/test/`**, pointed at the new path. Considered:
  it would fail in the backend's own suite, where the rule usually changes first. Not
  taken: the test belongs beside the copy it guards, the server's suite already loads
  the backend to test against, and CI runs both suites together.
