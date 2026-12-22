"""The plugin around the server, offline: what Claude Code starts, and the two skills
that are still there.

The first half is the release check (docs/adr/0026): every manifest gives the plugin the
same version, and the exact command in the plugin's ``.mcp.json`` (``uv run ...
--project ${CLAUDE_PLUGIN_ROOT}/server quiz-tools-mcp``, its environment in
``${CLAUDE_PLUGIN_DATA}``) starts a server that lists the tools. The command is run as
Claude Code runs an installed plugin: from a copy of the plugin's folder with nothing of
the repository around it, with both variables filled in, and spoken to over stdio by a
real MCP client, against a stand-in app on a local port and a stand-in ``cloudflared``.
So the wiring (the manifests, the command, the lock file and the entry point) is checked
without the live app and without a sign-in.

The second half holds the retiring skills to what they did before the validator moved
into this package (docs/adr/0023): their scripts still find it and still run on plain
``python3``, with nothing installed.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from support import REPO, fake_session, synthetic
from test_stdio import CLOUDFLARED, edge  # noqa: F401  (the stand-in app on a real port, as a fixture)
from test_tools import TOOLS

PLUGIN = REPO / "tools"
MANIFEST = json.loads((PLUGIN / ".mcp.json").read_text())
#: The Python this test environment was made from: no fastmcp, nothing of the server installed.
BASE_PYTHON = getattr(sys, "_base_executable", None) or sys.executable
SCRIPTS = {"validate": PLUGIN / "skills" / "quiz-create" / "scripts" / "validate.py",
           "upload": PLUGIN / "skills" / "quiz-upload" / "scripts" / "upload.py"}
#: Made by running the plugin from a checkout (uv, Python, npm), never part of what is installed.
BUILT = shutil.ignore_patterns(".venv", "__pycache__", ".pytest_cache", "node_modules")


def test_every_manifest_gives_the_plugin_the_same_version():
    """A copy already installed is updated only when the version in ``.claude-plugin/plugin.json``
    changes, so a release raises it (docs/adr/0026); the DSH manifest, the package and its lock file
    carry the same number and are raised with it."""
    lock = json.loads((PLUGIN / "package-lock.json").read_text())
    versions = {name: json.loads((PLUGIN / name).read_text())["version"]
                for name in (".claude-plugin/plugin.json", "plugin.json", "package.json")}
    versions |= {"package-lock.json": lock["version"], "package-lock.json, its own package": lock["packages"][""]["version"]}
    assert len(set(versions.values())) == 1, versions
    assert re.fullmatch(r"\d+\.\d+\.\d+", versions[".claude-plugin/plugin.json"]), versions
    # The marketplace names the plugin's folder and no version: one place for Claude Code to read it from.
    (listed,) = [plugin for plugin in json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text())["plugins"]
                 if plugin["name"] == "quiz-tools"]
    assert listed["source"] == "./tools" and "version" not in listed


def test_the_plugin_starts_the_server_with_uv_from_its_own_folder_and_keeps_what_it_had():
    quiz = MANIFEST["mcpServers"]["quiz"]
    assert quiz == {"command": "uv",
                    "args": ["run", "--quiet", "--frozen", "--no-dev", "--project", "${CLAUDE_PLUGIN_ROOT}/server", "quiz-tools-mcp"],
                    "env": {"UV_PROJECT_ENVIRONMENT": "${CLAUDE_PLUGIN_DATA}/venv"}}
    for file in ("pyproject.toml", "uv.lock", "quiz_tools_mcp/server.py", "quiz_tools_mcp/quiz_validation.py"):
        assert (PLUGIN / "server" / file).is_file(), file
    # Retiring the upload skill and its mail reader is a later step: this one removes nothing.
    assert MANIFEST["mcpServers"]["gmail"]["args"] == ["-y", "@jessicaoy89/gmail-mcp"]
    for kept in ("gcp-oauth.keys.json", "skills/quiz-upload/SKILL.md", "skills/quiz-create/SKILL.md",
                 "skills/quiz-upload/scripts/gmail_auth.py", "skills/quiz-upload/scripts/bootstrap.py"):
        assert (PLUGIN / kept).is_file(), kept


def test_the_validator_has_one_copy_in_the_plugin_and_the_package_ships_it():
    copies = [path.relative_to(PLUGIN).as_posix() for path in PLUGIN.rglob("quiz_validation.py") if ".venv" not in path.parts]
    assert copies == ["server/quiz_tools_mcp/quiz_validation.py"]
    assert "server/quiz_tools_mcp/quiz_validation.py" in json.loads((PLUGIN / "package.json").read_text())["files"]


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv, which is what the plugin starts the server with")
def test_the_command_in_the_manifest_starts_a_server_that_lists_the_tools_and_reads_a_quiz(edge, tmp_path):  # noqa: F811
    # Claude Code runs an installed plugin from a copy of its folder alone, so nothing above it is there.
    home, data, installed = tmp_path / "home", tmp_path / "plugin-data", tmp_path / "installed" / "quiz-tools"
    shutil.copytree(PLUGIN, installed, ignore=BUILT)
    home.mkdir()
    script = home / "cloudflared"
    script.write_text(CLOUDFLARED.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    session = fake_session("plugin")
    edge.sessions.add(session)
    (home / ".cloudflared").mkdir()
    (home / ".cloudflared" / "quiz-aud-token").write_text(session)
    set_id = edge.seed(synthetic())

    def filled(text: str) -> str:
        return text.replace("${CLAUDE_PLUGIN_ROOT}", str(installed)).replace("${CLAUDE_PLUGIN_DATA}", str(data))

    quiz = json.loads((installed / ".mcp.json").read_text())["mcpServers"]["quiz"]
    env = {"PATH": os.pathsep.join([str(home), str(Path(shutil.which("uv")).parent), "/usr/bin", "/bin"]),
           "HOME": str(home), "QUIZ_APP_URL": f"{edge.origin}/quiz",
           **{name: os.environ[name] for name in ("UV_CACHE_DIR", "XDG_CACHE_HOME") if name in os.environ},
           **{name: filled(value) for name, value in quiz["env"].items()}}
    # HOME is a stand-in, and uv keeps its cache and its Pythons under the real one: point it at both,
    # so the run installs from what this test run already downloaded and with the Python running it.
    if "UV_CACHE_DIR" not in env and "XDG_CACHE_HOME" not in env:
        env["UV_CACHE_DIR"] = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, timeout=60).stdout.strip()
    env["UV_PYTHON"] = BASE_PYTHON
    transport = StdioTransport(command=filled(quiz["command"]), args=[filled(arg) for arg in quiz["args"]], env=env, cwd=str(tmp_path))

    async def run() -> tuple[set, dict, dict]:
        async with Client(transport, timeout=300) as mcp:
            names = {tool.name for tool in await mcp.list_tools()}
            return names, (await mcp.call_tool("whoami")).data, (await mcp.call_tool("get_quiz", {"set_id": set_id})).data

    names, me, got = asyncio.run(run())
    assert names == TOOLS and me == {"email": "owner@example.com", "is_admin": True}  # TOOLS: every name, in test_tools.py
    assert (got["id"], got["question_count"], len(got["outline"])) == (set_id, 5, 5)
    # Its environment lives in the plugin's data, which an update keeps, and none is made in the plugin's folder.
    assert (data / "venv").is_dir() and not [made for made in installed.rglob("*venv") if made.is_dir()]
    assert set(edge.methods) == {"GET"}
    assert (home / "calls").read_text().splitlines() == [f"access token -app={edge.origin}/quiz/signin"]


# ── the two skills, until the plugin release retires them ──────────────────

def plain_python(*arguments: str, home: Path) -> subprocess.CompletedProcess:
    """``python3 <arguments>`` as a skill runs a script: a python with no packages installed (the one
    this environment was made from, not the environment), and for safety a home with nothing in it and
    an app address nothing listens on."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "QUIZ_BASE": "http://127.0.0.1:1"}
    return subprocess.run([BASE_PYTHON, "-I", *arguments], capture_output=True, text=True, env=env, timeout=60)


def test_the_python_the_skill_scripts_are_run_with_here_has_none_of_the_servers_packages(tmp_path):
    assert plain_python("-c", "import fastmcp", home=tmp_path).returncode != 0


def test_the_create_skills_validate_script_still_finds_the_validator(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(synthetic()))
    bad.write_text(json.dumps({**synthetic(), "questions": []}))
    done = plain_python(str(SCRIPTS["validate"]), str(good), home=tmp_path)
    assert (done.returncode, done.stdout.strip()) == (0, "OK — 5 question(s), 1 written, 13 option(s) total")
    refused = plain_python(str(SCRIPTS["validate"]), str(bad), home=tmp_path)
    assert refused.returncode != 0 and refused.stderr.strip() == "invalid: a set needs at least 1 question"


def test_the_upload_skills_script_still_finds_the_validator_and_refuses_a_bad_file_before_any_login(tmp_path):
    """An invalid file ends the script before it looks for a session or sends anything."""
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**synthetic(), "questions": []}))
    refused = plain_python(str(SCRIPTS["upload"]), str(bad), home=tmp_path)
    assert refused.returncode != 0
    assert refused.stderr.strip() == "not uploading — invalid quiz: a set needs at least 1 question"
    assert plain_python(str(SCRIPTS["upload"]), "--help", home=tmp_path).returncode == 0


# Runs a script to its end, then prints what it left importable: any folder of the server on the
# import path, and any of the server's modules loaded under a bare name.
AFTER_RUNNING = """
import json, runpy, sys
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit:
    pass
server = [place for place in sys.path if "quiz_tools_mcp" in place or place.rstrip("/").endswith("/server")]
print(json.dumps({"path": server, "modules": sorted({"client", "session", "server", "quiz"} & set(sys.modules)),
                  "validator": sys.modules["quiz_validation"].__file__}))
"""


@pytest.mark.parametrize("script", sorted(SCRIPTS))
def test_a_script_loads_the_validator_from_its_file_and_puts_nothing_of_the_server_on_the_import_path(script, tmp_path):
    """So a module of the server (client, session, server, quiz) can never shadow one a script imports."""
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**synthetic(), "questions": []}))  # refused before upload.py looks for a session
    done = plain_python("-c", AFTER_RUNNING, str(SCRIPTS[script]), str(bad), home=tmp_path)
    assert done.returncode == 0, done.stderr
    left = json.loads(done.stdout.splitlines()[-1])
    assert left["path"] == [] and left["modules"] == []
    assert Path(left["validator"]) == PLUGIN / "server" / "quiz_tools_mcp" / "quiz_validation.py"
