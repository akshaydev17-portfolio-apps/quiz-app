"""The plugin around the server, offline: what Claude Code starts, and what the plugin
no longer carries.

This is the release check (docs/adr/0026): every manifest gives the plugin the same
version, and the exact command in the plugin's ``.mcp.json`` (``uv run ...
--project ${CLAUDE_PLUGIN_ROOT}/server quiz-tools-mcp``, its environment in
``${CLAUDE_PLUGIN_DATA}``) starts a server that lists the tools. The command is run as
Claude Code runs an installed plugin: from a copy of the plugin's folder with nothing of
the repository around it, with both variables filled in, and spoken to over stdio by a
real MCP client, against a stand-in app on a local port and a stand-in ``cloudflared``.
So the wiring (the manifests, the command, the lock file and the entry point) is checked
without the live app and without a sign-in.

It also holds the plugin to what version 0.7.0 made it (docs/adr/0014): the quiz server
is the only server it declares, and it ships no skill, no script of the old upload flow
and no Google OAuth client. And it holds the validator copy to the standard library
alone (docs/adr/0023), which the old skills' scripts used to prove by running on plain
``python3``.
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
VALIDATOR = PLUGIN / "server" / "quiz_tools_mcp" / "quiz_validation.py"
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


def test_the_plugin_starts_the_server_with_uv_from_its_own_folder():
    quiz = MANIFEST["mcpServers"]["quiz"]
    assert quiz == {"command": "uv",
                    "args": ["run", "--quiet", "--frozen", "--no-dev", "--project", "${CLAUDE_PLUGIN_ROOT}/server", "quiz-tools-mcp"],
                    "env": {"UV_PROJECT_ENVIRONMENT": "${CLAUDE_PLUGIN_DATA}/venv"}}
    for file in ("pyproject.toml", "uv.lock", "quiz_tools_mcp/server.py", "quiz_tools_mcp/quiz_validation.py"):
        assert (PLUGIN / "server" / file).is_file(), file


def shipped() -> list[str]:
    """Every file of the plugin as it is installed, by its path from the plugin's folder."""
    made = {".venv", "__pycache__", ".pytest_cache", "node_modules"}  # the names BUILT leaves out
    return sorted(path.relative_to(PLUGIN).as_posix() for path in PLUGIN.rglob("*")
                  if path.is_file() and not made & set(path.relative_to(PLUGIN).parts))


def test_the_quiz_server_is_the_only_server_the_plugin_declares():
    """Version 0.7.0 removed the Gmail server the old upload flow read its login code with
    (docs/adr/0014). Claude Code takes a plugin's servers from ``.mcp.json`` and from its manifest."""
    assert set(MANIFEST) == {"mcpServers"} and set(MANIFEST["mcpServers"]) == {"quiz"}
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert "mcpServers" not in manifest
    # Nothing is started with npx or node, so neither is a prerequisite again.
    assert not {"npx", "node", "gmail"} & set(re.findall(r"[a-z]+", (PLUGIN / ".mcp.json").read_text().lower()))


def test_the_plugin_ships_no_skill_and_nothing_of_the_old_upload_flow():
    """The two skills, their scripts and the Google OAuth client went at 0.7.0 (docs/adr/0014):
    the tools are the only way to write, check and upload a quiz. This fails if one comes back."""
    for folder in ("skills", "lib"):  # lib held the module that mounted the skills on DSH
        assert not (PLUGIN / folder).exists(), f"tools/{folder} is back"
    files = shipped()
    names = {Path(file).name.lower() for file in files}
    assert not names & {"skill.md", "gcp-oauth.keys.json", "client.json", "credentials.json", "cordis.patch.yml"}, files
    assert not [file for file in files if "gmail" in file.lower() or file.lower().endswith(".keys.json")], files
    for name in (".claude-plugin/plugin.json", "plugin.json"):
        assert "skills" not in json.loads((PLUGIN / name).read_text()), name  # a manifest can name a folder of skills


def test_the_validator_has_one_copy_in_the_plugin():
    copies = [path.relative_to(PLUGIN).as_posix() for path in PLUGIN.rglob("quiz_validation.py") if ".venv" not in path.parts]
    assert copies == ["server/quiz_tools_mcp/quiz_validation.py"]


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


# ── the validator copy needs nothing installed ─────────────────────────────

# Loads the validator from its file alone, as a module of its own, and prints what it says of each file.
LOADS_THE_VALIDATOR = """
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("quiz_validation", sys.argv[1])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module  # dataclasses look their module up by name
spec.loader.exec_module(module)
for path in sys.argv[2:]:
    with open(path, encoding="utf-8") as file:
        payload = json.load(file)
    try:
        print(json.dumps(["ok", len(module.QuizValidator.parse(payload).questions)]))
    except module.Invalid as invalid:
        print(json.dumps(["invalid", invalid.message]))
"""


def plain_python(*arguments: str, home: Path) -> subprocess.CompletedProcess:
    """``python3 <arguments>`` on a python with no packages installed (the one this environment was
    made from, not the environment), with a home that has nothing in it."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run([BASE_PYTHON, "-I", *arguments], capture_output=True, text=True, env=env, timeout=60)


def test_the_validator_copy_loads_from_its_file_with_the_standard_library_alone(tmp_path):
    """The copy is the backend's file below a header (docs/adr/0023), and the backend's runs in a
    Worker with nothing installed. A copy that came to import the server, or a package of the
    server's, would no longer be that file. The old skills' scripts held this by running it on
    plain ``python3``; they are gone, so this runs it the same way."""
    assert plain_python("-c", "import fastmcp", home=tmp_path).returncode != 0  # that python has none of the server's packages
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(synthetic()))
    bad.write_text(json.dumps({**synthetic(), "questions": []}))
    done = plain_python("-c", LOADS_THE_VALIDATOR, str(VALIDATOR), str(good), str(bad), home=tmp_path)
    assert done.returncode == 0, done.stderr
    assert [json.loads(line) for line in done.stdout.splitlines()] == [["ok", 5], ["invalid", "a set needs at least 1 question"]]
