"""The plugin version check's rule, on lists of changed files, and the check itself
run in small git repositories made for it.

Run: python3 .github/scripts/test_plugin_version_check.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from plugin_version_check import numbers, problem, runs  # noqa: E402

SERVER = "tools/server/quiz_tools_mcp/server.py"


class WhatAnInstalledPluginRuns(unittest.TestCase):
    def test_the_server_its_lock_the_manifests_and_the_dsh_entry_are_run(self):
        for path in (SERVER, "tools/server/quiz_tools_mcp/deletion.py", "tools/server/pyproject.toml",
                     "tools/server/uv.lock", "tools/.mcp.json", "tools/lib/index.js", "tools/cordis.patch.yml",
                     "tools/package.json", "tools/.claude-plugin/plugin.json", "tools/skills/new/run.py"):
            self.assertTrue(runs(path), path)

    def test_tests_documents_pictures_and_the_rest_of_the_repository_are_not(self):
        for path in ("tools/server/tests/test_delete.py", "tools/server/tests/fixtures/live-test-set.json",
                     "tools/README.md", "tools/server/README.md", "tools/assets/logo.svg", "README.md",
                     "backend/src/quiz_api/api.py", "docs/adr/0021-x.md", ".github/workflows/ci.yml", "toolsmith/x.py"):
            self.assertFalse(runs(path), path)


class Versions(unittest.TestCase):
    def test_three_whole_numbers_are_compared_as_numbers(self):
        self.assertEqual(numbers("0.8.0"), (0, 8, 0))
        self.assertGreater(numbers("0.10.0"), numbers("0.9.0"))
        self.assertGreater(numbers("1.0.0"), numbers("0.99.99"))

    def test_anything_else_is_not_a_version(self):
        for version in ("0.8", "0.8.0.1", "v0.8.0", "0.8.0-rc.1", "0.8.x", "", "0..0", " 0.8.0", "0.8.0\n", "٠.٨.٠", None, 8):
            self.assertIsNone(numbers(version), version)


class TheRule(unittest.TestCase):
    def test_a_change_to_the_server_with_a_higher_version_passes(self):
        for before, after in (("0.7.0", "0.8.0"), ("0.7.0", "0.7.1"), ("0.9.0", "0.10.0"), ("0.7.3", "1.0.0")):
            self.assertIsNone(problem([SERVER, "tools/package.json"], before, after), (before, after))

    def test_a_change_to_the_server_with_the_same_version_is_refused_and_says_what_to_raise(self):
        wrong = problem([SERVER, "tools/server/tests/test_tools.py", "tools/README.md"], "0.7.0", "0.7.0")
        self.assertIn("alters what an installed quiz-tools plugin runs (tools/server/quiz_tools_mcp/server.py)", wrong)
        self.assertIn("leaves the plugin at version 0.7.0, where the branch it merges into has 0.7.0", wrong)
        self.assertIn("tools/package-lock.json (two places)", wrong)
        self.assertNotIn("test_tools.py", wrong)

    def test_a_version_that_went_down_or_sideways_is_refused(self):
        for before, after in (("0.8.0", "0.7.9"), ("0.10.0", "0.9.0"), ("1.0.0", "0.99.0")):
            self.assertIsNotNone(problem([SERVER], before, after), (before, after))

    def test_a_version_that_is_not_three_numbers_is_refused(self):
        self.assertIn("not three whole numbers", problem([SERVER], "0.7.0", "0.8"))
        self.assertIn("not three whole numbers", problem([SERVER], None, "next"))
        self.assertIsNotNone(problem([SERVER], "not-a-version", "0.8.0"))  # nothing to be shown to be above: refused

    def test_a_change_to_tests_and_documents_alone_needs_no_new_version(self):
        changed = ["tools/server/tests/test_delete.py", "tools/README.md", "tools/assets/logo.svg", "README.md",
                   "backend/src/quiz_api/api.py"]
        self.assertIsNone(problem(changed, "0.7.0", "0.7.0"))
        self.assertIsNone(problem([], "0.7.0", "0.7.0"))

    def test_every_file_the_plugin_runs_counts_not_only_the_server(self):
        for path in ("tools/.mcp.json", "tools/lib/index.js", "tools/server/uv.lock", "tools/plugin.json"):
            self.assertIsNotNone(problem([path], "0.7.0", "0.7.0"), path)

    def test_a_branch_with_no_plugin_yet_has_nothing_to_be_compared_with(self):
        self.assertIsNone(problem([SERVER], None, "0.1.0"))

    def test_a_long_list_of_files_is_cut_short(self):
        wrong = problem([f"tools/lib/{n}.js" for n in range(9)], "0.7.0", "0.7.0")
        self.assertIn("tools/lib/4.js and 4 more", wrong)


class RunInARepository(unittest.TestCase):
    """The script itself, as CI runs it: in a checkout whose HEAD is a merge commit."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.git("init", "--quiet", "--initial-branch=main")
        self.write("tools/.claude-plugin/plugin.json", json.dumps({"name": "quiz-tools", "version": "0.7.0"}))
        self.write(SERVER, "tools = 21\n")
        self.write("tools/server/tests/test_tools.py", "assert True\n")
        self.write("backend/api.py", "routes = 1\n")
        self.commit("main as it is")

    def git(self, *arguments):
        done = subprocess.run(["git", "-c", "user.name=check", "-c", "user.email=check@example.invalid", "-c",
                               "commit.gpgsign=false", *arguments], cwd=self.folder.name, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def write(self, path, text):
        full = os.path.join(self.folder.name, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as file:
            file.write(text)

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", message)

    def merged(self, changes):
        """A branch with ``changes``, merged into main with a merge commit, as a pull request's run checks it out."""
        self.git("checkout", "--quiet", "-b", "change")
        for path, text in changes.items():
            self.write(path, text)
        self.commit("the change")
        self.git("checkout", "--quiet", "main")
        self.write("backend/api.py", "routes = 2\n")  # main moved on meanwhile, elsewhere
        self.commit("main moved on")
        self.git("merge", "--quiet", "--no-ff", "--message", "merge", "change")

    def check(self, base="HEAD^1"):
        done = subprocess.run([sys.executable, "-B", os.path.join(HERE, "plugin_version_check.py"), base],
                              cwd=self.folder.name, capture_output=True, text=True)
        return done.returncode, done.stdout

    def test_a_tool_added_under_the_old_version_fails_the_run(self):
        self.merged({SERVER: "tools = 22\n"})
        status, said = self.check()
        self.assertEqual(status, 1)
        self.assertIn("::error::This change alters what an installed quiz-tools plugin runs", said)
        self.assertIn("leaves the plugin at version 0.7.0", said)

    def test_a_tool_added_with_the_version_raised_passes(self):
        self.merged({SERVER: "tools = 22\n",
                     "tools/.claude-plugin/plugin.json": json.dumps({"name": "quiz-tools", "version": "0.8.0"})})
        status, said = self.check()
        self.assertEqual(status, 0, said)
        self.assertIn("the version went from 0.7.0 to 0.8.0", said)

    def test_a_change_to_tests_alone_passes_and_what_main_did_meanwhile_is_not_counted(self):
        self.merged({"tools/server/tests/test_tools.py": "assert 1\n", "tools/README.md": "# quiz-tools\n"})
        status, said = self.check()
        self.assertEqual(status, 0, said)
        self.assertIn("nothing an installed plugin runs differs from HEAD^1; the version stays 0.7.0", said)

    def test_a_file_the_plugin_runs_that_is_removed_or_added_counts(self):
        self.git("checkout", "--quiet", "-b", "change")
        os.remove(os.path.join(self.folder.name, SERVER))
        self.write("tools/server/quiz_tools_mcp/deletion.py", "x = 1\n")
        self.commit("the change")
        status, said = self.check("main")
        self.assertEqual(status, 1)
        self.assertIn("deletion.py", said)
        self.assertIn("server.py", said)

    def test_a_base_that_was_not_fetched_fails_and_says_why(self):
        status, said = self.check("HEAD^1")  # the first commit has no parent, as a checkout one commit deep has none
        self.assertEqual(status, 1)
        self.assertIn("fetch-depth: 2", said)


if __name__ == "__main__":
    unittest.main()
