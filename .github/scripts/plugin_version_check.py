"""Refuse a pull request that changes what an installed quiz-tools plugin runs and
leaves the plugin's version as it is on the branch it merges into.

Claude Code replaces an installed copy of the plugin only when the version in
tools/.claude-plugin/plugin.json changes, so a change merged under the old number
reaches no machine (docs/adr/0026-the-plugin-is-released-with-every-batch-of-tools.md).

Run: python3 .github/scripts/plugin_version_check.py BASE

BASE is the commit to compare the checkout with. In a pull request's run the
checkout is the merge commit, so BASE is HEAD^1: the tip of the branch the pull
request merges into. That parent is there only when the checkout fetched it
(`fetch-depth: 2` in .github/workflows/ci.yml); without it this fails, and says so.

The rule:

1. What an installed plugin runs is everything under tools/ but its tests
   (tools/server/tests/), its documents (any .md) and its pictures (tools/assets/).
   A change to those alone raises nothing.
2. When any other file under tools/ differs from BASE, the version has to be higher
   than BASE's: three whole numbers, compared as numbers, so 0.10.0 is above 0.9.0.

It reads git and two files and asks nothing of the network. That the four manifests
carry one number is held by tools/server/tests/test_plugin.py, so one is read here.
"""

import json
import subprocess
import sys

MANIFEST = "tools/.claude-plugin/plugin.json"
PLUGIN = "tools/"
NOT_RUN = ("tools/server/tests/", "tools/assets/")


def runs(path):
    """Whether an installed plugin runs or reads ``path``: a file under tools/ that is not a test, a document or a picture."""
    return path.startswith(PLUGIN) and not path.startswith(NOT_RUN) and not path.endswith(".md")


def numbers(version):
    """``"0.8.0"`` as ``(0, 8, 0)``, or ``None`` for anything that is not three whole numbers."""
    parts = version.split(".") if isinstance(version, str) else []
    if len(parts) != 3 or not all(part.isascii() and part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def problem(changed, base_version, version):
    """What is wrong, as one sentence, or ``None``. ``base_version`` is ``None`` when BASE has no plugin."""
    released = sorted(path for path in changed if runs(path))
    if not released:
        return None
    now = numbers(version)
    if now is None:
        return f"{MANIFEST} gives the plugin the version {version!r}, which is not three whole numbers like 0.8.0."
    if base_version is None:
        return None
    before = numbers(base_version)
    if before is not None and now > before:
        return None
    shown = ", ".join(released[:5]) + (f" and {len(released) - 5} more" if len(released) > 5 else "")
    return (f"This change alters what an installed quiz-tools plugin runs ({shown}) and leaves the plugin at version "
            f"{version}, where the branch it merges into has {base_version}. Claude Code replaces an installed copy "
            f"only when the version changes, so raise it in tools/.claude-plugin/plugin.json, tools/plugin.json, "
            f"tools/package.json and tools/package-lock.json (two places): the second number for a batch of tools, "
            f"the third for a fix (docs/adr/0026).")


def git(*arguments):
    return subprocess.run(["git", *arguments], capture_output=True, text=True)


def main(arguments):
    if len(arguments) != 1:
        print("usage: plugin_version_check.py BASE", file=sys.stderr)
        return 2
    base = arguments[0]
    if git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").returncode != 0:
        print(f"::error::{base} is not a commit in this checkout, so the plugin's version cannot be compared with it. "
              f"The checkout has to fetch the commit the pull request merges into (fetch-depth: 2).")
        return 1
    listed = git("diff", "--name-only", "--no-renames", base, "--", PLUGIN)
    if listed.returncode != 0:
        print(f"::error::git could not list what differs from {base}: {listed.stderr.strip()}")
        return 1
    changed = [line for line in listed.stdout.splitlines() if line]
    held = git("show", f"{base}:{MANIFEST}")
    try:
        base_version = json.loads(held.stdout).get("version") if held.returncode == 0 else None
        with open(MANIFEST, encoding="utf-8") as manifest:
            version = json.load(manifest).get("version")
    except (OSError, ValueError, AttributeError) as failure:
        print(f"::error::{MANIFEST} could not be read as a manifest: {failure}")
        return 1
    wrong = problem(changed, base_version, version)
    if wrong:
        print(f"::error::{wrong}")
        return 1
    released = [path for path in changed if runs(path)]
    if released:
        print(f"quiz-tools: {len(released)} file(s) an installed plugin runs differ from {base}, and the version went "
              f"from {base_version} to {version}.")
    else:
        print(f"quiz-tools: nothing an installed plugin runs differs from {base}; the version stays {version}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
