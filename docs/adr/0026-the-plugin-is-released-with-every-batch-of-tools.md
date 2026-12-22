# 26. The plugin is released with every batch of tools: its version rises in the change that adds them

Status: Accepted (amended 2026-12-22 by [ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md): 0.7.0 is the release that removes the skills; and by [ADR 0021](0021-a-set-is-deleted-by-its-exact-name-after-its-export-is-on-disk.md): CI checks that the version is raised)
Date: 2026-12-22

This is the part [ADR 0022](0022-the-plugin-stays-in-quiz-apps-marketplace-and-serves-claude-code.md)
left open: how the plugin is versioned and released. It replaces the single release at
the end that [ADR 0012](0012-authoring-moves-from-two-skills-to-an-mcp-server.md) planned.

## Context

`quiz-tools` reaches a machine as an installed Claude Code plugin: a copy of `tools/`,
kept under the version in `tools/.claude-plugin/plugin.json`. Claude Code replaces that
copy only when the version string changes, however many commits are pushed in between
(its documentation, "How Claude Code computes the version").

ADR 0012 builds the MCP server in steps and planned one plugin release at the very end,
in the step that also retires both skills. Until then every step left the version at
0.4.0. Three steps landed that way: the reads; upload, status and visibility; moving a
set and listing topics. That put twelve tools on `main` and none of them on a machine
that already had the plugin, because an update does nothing while the version is the
same.

The owner rejected that plan. The graph-notes plugin, which this server is modelled on,
is released from the skills package with a version raised for every batch of tools:
0.2.0 for the group boxes, 0.3.0 for the editing tools, 0.4.0 for the pictures, 0.5.0
for the workflows, and a third number for each fix between them. Its repository says
"Merging a change to it is its release. Bump `version` in its
`.claude-plugin/plugin.json` whenever it changes". The owner asked for `quiz-tools` to be
released the same way, so that an installed plugin picks the tools up on update.

## Decision

- **A change to what an installed plugin runs raises the plugin's version in the same
  change.** That is the server and its tools, the skills and `.mcp.json`. A batch that
  adds tools raises the second number, and a fix to what is already there raises the
  third, as graph-notes does. A change to tests or documents alone raises nothing.
- **Merging that change to `main` is the release.** The marketplace serves `tools/` from
  the default branch (ADR 0022). Nothing is published to npm, nothing is tagged and
  there is no release run.
- **0.6.0 is the first release in this way.** It carries twenty-one tools. Twelve were
  on `main` unreleased: `quiz_authoring_guide`, `whoami`, `list_quizzes`, `get_quiz`,
  `get_question`, `export_quiz`, `validate_quiz`, `list_topics`, `upload_quiz`,
  `set_status`, `set_visibility` and `move_quiz`. Nine arrive in the same change, the
  tools that edit a set in place
  ([ADR 0025](0025-the-edit-tools-send-one-save-route-in-four-shapes.md)): `rename_quiz`,
  `set_time_limit`, `add_question`, `delete_question`, `replace_question`,
  `set_correct_options`, `add_options`, `delete_options` and `set_written_answer`. No
  0.5.0 was released: that number was prepared for the twelve alone, and that change was
  folded into this one before it merged.
- **The version is one number in four files.** `tools/.claude-plugin/plugin.json` is the
  one Claude Code reads. `tools/plugin.json` (the DSH manifest), `tools/package.json`
  and `tools/package-lock.json` carry the same number and are raised with it. A test
  holds the four equal. The marketplace entry carries no version, so Claude Code has
  one place to read it from. `tools/server/pyproject.toml` versions the server's own
  Python package, which nothing installs by version, and it stays as it is.
- **A release does not wait for the skills to retire.** Both skills, the Gmail entry and
  the shipped OAuth client stay and keep working in 0.6.0. The release that removes
  them (ADR 0012) is a later one of the same kind, and no longer the only one. It is
  0.7.0, the next one, ahead of the delete tool ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)). Since then "what
  an installed plugin runs" is the server, its tools, `.mcp.json` and, on DSH, the entry
  module that mounts the server (`lib/index.js`).
- **CI checks each release starts.** The step "quiz-tools plugin starts and serves its
  tools" runs the `quiz` command from `tools/.mcp.json` as Claude Code runs an installed
  plugin: from a copy of `tools/` with nothing of the repository around it, with
  `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` filled in. It asks the server for
  its tools over stdio and requires exactly the expected names. It runs against a
  stand-in app and a stand-in `cloudflared`, with no sign-in and no request to the live
  app. The same step holds the four version numbers equal.

## Consequences

- An installed copy gets a batch of tools with two commands and a new session:
  `claude plugin marketplace update quiz-app`, then
  `claude plugin update quiz-tools@quiz-app`. `claude plugin list` shows the version it
  then has.
- A merge alone changes no machine. Claude Code does not update plugins from a
  marketplace like this one on its own unless that is switched on for it, so the two
  commands are run by hand on each machine.
- Two changes to the tools that are open at once both edit the same version lines. The
  second to merge takes the next number.
- Nothing refused a change to the tools that left the version alone: the rule was this
  record and the README. Since 0.8.0 a check does. In a pull request, CI compares the
  checkout with the tip of the branch it merges into
  (`.github/scripts/plugin_version_check.py`). When a file under `tools/` differs,
  other than its tests, its documents and its pictures, the version has to be higher
  than that branch's, or the run fails and says which four files to raise. It runs in
  pull requests only: a push straight to `main` is not checked. It compares with the
  branch as it was when the run started, so of two pull requests that both raise the
  version to the same number, the second is caught only when its run starts after the
  first has merged.
- The `quiz` server still reports its own package's version, 0.1.0, to a harness. The
  plugin's version is read with `claude plugin list`, not from the server.
- A push to `main` also runs the app's two deploy jobs, so a release of the plugin
  deploys the Workers again from unchanged code.
- The DSH mount reads the plugin from a checkout and serves the skills only (ADR 0022).
  It sees the new number after `git pull`, and still has no quiz tools. Since 0.7.0 it
  serves the quiz MCP server and no skill (the amendment to [ADR 0022](0022-the-plugin-stays-in-quiz-apps-marketplace-and-serves-claude-code.md)).

## Alternatives considered

- **One release at the end**, as ADR 0012 planned. Rejected by the owner: tools that
  are finished and merged stayed out of reach of the installed plugin for as long as
  the last step took.
- **No version in the manifest.** Claude Code then takes the commit of the installed
  folder as the version, so every merge would be a release without anyone raising a
  number. Rejected: the DSH manifest, the package and the README's badge need a number
  anyway, graph-notes carries one, and a number says what a machine has.
- **The version in the marketplace entry as well.** Rejected: the manifest's version
  wins when both are set, so a second copy can only disagree with it.
