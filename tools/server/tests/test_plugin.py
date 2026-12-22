"""The plugin around the server, offline: what Claude Code starts, what DSH starts, and
what the plugin no longer carries.

This is the release check (docs/adr/0026): every manifest gives the plugin the same
version, and the exact command in the plugin's ``.mcp.json`` (``uv run ...
--project ${CLAUDE_PLUGIN_ROOT}/server quiz-tools-mcp``, its environment in
``${CLAUDE_PLUGIN_DATA}``) starts a server that lists the tools. The command is run as
Claude Code runs an installed plugin: from a copy of the plugin's folder with nothing of
the repository around it, with both variables filled in, and spoken to over stdio by a
real MCP client, against a stand-in app on a local port and a stand-in ``cloudflared``.
So the wiring (the manifests, the command, the lock file and the entry point) is checked
without the live app and without a sign-in.

The same is done for DSH (docs/adr/0022): its entry module, ``lib/index.js``, is loaded
by Node against a stand-in for the DSH MCP client, what it registers is held to the
command in ``.mcp.json``, and that command is started and asked for its tools.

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
    """Every file git tracks in the plugin, which is what a release carries, by its path from the
    plugin's folder. A file git ignores in a checkout is not one of them."""
    listed = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--", "tools"],
                            capture_output=True, text=True, check=True, timeout=60).stdout
    return [Path(file).relative_to("tools").as_posix() for file in listed.split("\0") if file]


def test_the_quiz_server_is_the_only_server_the_plugin_declares():
    """Version 0.7.0 removed the Gmail server the old upload flow read its login code with
    (docs/adr/0014). Claude Code takes a plugin's servers from ``.mcp.json`` and from its manifest."""
    assert set(MANIFEST) == {"mcpServers"} and set(MANIFEST["mcpServers"]) == {"quiz"}
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert "mcpServers" not in manifest


def test_the_plugin_ships_no_skill_and_nothing_of_the_old_upload_flow():
    """The two skills, their scripts and the Google OAuth client went at 0.7.0 (docs/adr/0014):
    the tools are the only way to write, check and upload a quiz. This fails if one comes back."""
    files = shipped()
    assert ".mcp.json" in files
    assert not [file for file in files if Path(file).parts[0] == "skills"], files
    names = {Path(file).name.lower() for file in files}
    assert not names & {"skill.md", "gcp-oauth.keys.json", "client.json", "credentials.json"}, files
    assert not [file for file in files if "gmail" in file.lower() or file.lower().endswith(".keys.json")], files
    for name in (".claude-plugin/plugin.json", "plugin.json"):
        assert "skills" not in json.loads((PLUGIN / name).read_text()), name  # a manifest can name a folder of skills


def test_the_validator_has_one_copy_in_the_plugin():
    copies = [path.relative_to(PLUGIN).as_posix() for path in PLUGIN.rglob("quiz_validation.py") if ".venv" not in path.parts]
    assert copies == ["server/quiz_tools_mcp/quiz_validation.py"]


def installed_copy(tmp_path: Path) -> Path:
    """The plugin as a harness has it once installed: a copy of its folder alone, so nothing above it is there."""
    installed = tmp_path / "installed" / "quiz-tools"
    shutil.copytree(PLUGIN, installed, ignore=BUILT)
    return installed


def served(edge, tmp_path: Path, command: str, args: list[str], extra: dict[str, str]) -> tuple[set, dict, dict, int]:
    """Starts ``command`` as a harness would, signed in through a stand-in ``cloudflared`` and pointed at
    the stand-in app, and asks it over stdio for its tools, who is signed in and one seeded quiz."""
    home = tmp_path / "home"
    home.mkdir()
    script = home / "cloudflared"
    script.write_text(CLOUDFLARED.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    session = fake_session("plugin")
    edge.sessions.add(session)
    (home / ".cloudflared").mkdir()
    (home / ".cloudflared" / "quiz-aud-token").write_text(session)
    set_id = edge.seed(synthetic())
    env = {"PATH": os.pathsep.join([str(home), str(Path(shutil.which("uv")).parent), "/usr/bin", "/bin"]),
           "HOME": str(home), "QUIZ_APP_URL": f"{edge.origin}/quiz",
           **{name: os.environ[name] for name in ("UV_CACHE_DIR", "XDG_CACHE_HOME") if name in os.environ}, **extra}
    # HOME is a stand-in, and uv keeps its cache and its Pythons under the real one: point it at both,
    # so the run installs from what this test run already downloaded and with the Python running it.
    if "UV_CACHE_DIR" not in env and "XDG_CACHE_HOME" not in env:
        env["UV_CACHE_DIR"] = subprocess.run(["uv", "cache", "dir"], capture_output=True, text=True, timeout=60).stdout.strip()
    env["UV_PYTHON"] = BASE_PYTHON
    transport = StdioTransport(command=command, args=args, env=env, cwd=str(tmp_path))

    async def run() -> tuple[set, dict, dict]:
        async with Client(transport, timeout=300) as mcp:
            names = {tool.name for tool in await mcp.list_tools()}
            return names, (await mcp.call_tool("whoami")).data, (await mcp.call_tool("get_quiz", {"set_id": set_id})).data

    return (*asyncio.run(run()), set_id)


@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv, which is what the plugin starts the server with")
def test_the_command_in_the_manifest_starts_a_server_that_lists_the_tools_and_reads_a_quiz(edge, tmp_path):  # noqa: F811
    installed, data = installed_copy(tmp_path), tmp_path / "plugin-data"

    def filled(text: str) -> str:
        return text.replace("${CLAUDE_PLUGIN_ROOT}", str(installed)).replace("${CLAUDE_PLUGIN_DATA}", str(data))

    quiz = json.loads((installed / ".mcp.json").read_text())["mcpServers"]["quiz"]
    names, me, got, set_id = served(edge, tmp_path, filled(quiz["command"]), [filled(arg) for arg in quiz["args"]],
                                    {name: filled(value) for name, value in quiz["env"].items()})
    assert names == TOOLS and me == {"email": "owner@example.com", "is_admin": True}  # TOOLS: every name, in test_tools.py
    assert (got["id"], got["question_count"], len(got["outline"])) == (set_id, 5, 5)
    # Its environment lives in the plugin's data, which an update keeps, and none is made in the plugin's folder.
    assert (data / "venv").is_dir() and not [made for made in installed.rglob("*venv") if made.is_dir()]
    assert set(edge.methods) == {"GET"}
    assert (tmp_path / "home" / "calls").read_text().splitlines() == [f"access token -app={edge.origin}/quiz/signin"]


# ── DSH: the same server, mounted through the DSH MCP client ───────────────

DSH_CLIENT = "@deepseek-ai/dsh-mcp-client"
# What lib/index.js imports from the DSH MCP client. DSH supplies the real one; nothing here installs it.
STAND_IN_CLIENT = """
export const name = "mcp-client";
export const inject = ["tools"];
export const Config = {};
export function apply() {}
"""
# Loads the entry module as DSH does, applies it to a context that only records, and prints what it mounted.
# The mount stays pending until it is released, as DSH's does until the client has listed the server's tools,
# and ``ready_before_mount`` says whether the entry was done before that.
RECORDS_WHAT_IS_MOUNTED = """
import { pathToFileURL } from "node:url";
const entry = await import(pathToFileURL(process.argv[1]).href);
const mounted = [];
let release;
const listed = new Promise((resolve) => { release = resolve; });
let ready = false;
const applied = Promise.resolve(entry.apply({
  plugin: (plugin, config) => {
    mounted.push({ plugin: plugin.name, config });
    return listed;
  },
})).then(() => { ready = true; });
await new Promise((resolve) => setImmediate(resolve));  // every promise that can settle by now has
const ready_before_mount = ready;
release();
await applied;
console.log(JSON.stringify({ name: entry.name, inject: entry.inject, mounted, ready_before_mount }));
"""
#: A machine without Node skips the tests that load the entry module; CI never does, so there a missing Node fails.
needs_node = pytest.mark.skipif(shutil.which("node") is None and not os.environ.get("CI"),
                                reason="needs node, which is what DSH loads the plugin's entry module with")


def dsh_entry(installed: Path) -> dict:
    """What the package's entry module mounts when DSH applies it, from a copy of the plugin's folder
    with a stand-in for the DSH MCP client where Node looks a package's dependencies up."""
    package = json.loads((installed / "package.json").read_text())
    client = installed / "node_modules" / DSH_CLIENT
    client.mkdir(parents=True)
    (client / "package.json").write_text(json.dumps({"name": DSH_CLIENT, "type": "module", "main": "index.js"}))
    (client / "index.js").write_text(STAND_IN_CLIENT)
    done = subprocess.run(["node", "--input-type=module", "-e", RECORDS_WHAT_IS_MOUNTED, str(installed / package["main"])],
                          capture_output=True, text=True, timeout=60, cwd=str(installed))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_dsh_package_names_its_entry_module_its_patch_and_what_it_ships():
    """DSH reads ``package.json``: the patch it applies to its composition, which inserts the entry
    module, and the files a packed copy carries. Each has to be there, and the server among them."""
    import yaml  # with fastmcp, which this environment is made from

    package, files = json.loads((PLUGIN / "package.json").read_text()), shipped()
    assert package["main"] in files and package["exports"]["."] == f"./{package['main']}"
    patch = (PLUGIN / package["dsh"]["bundle"]["patch"]).relative_to(PLUGIN).as_posix()
    assert patch in files
    assert yaml.safe_load((PLUGIN / patch).read_text()) == [{"insert": [{"id": "quiz-tools", "name": f"./{package['main']}"}]}]
    for listed in package["files"]:
        assert [file for file in files if file == listed or file.startswith(f"{listed}/")], listed
    carried = [file for file in files if any(file == listed or file.startswith(f"{listed}/") for listed in package["files"])]
    for needed in (package["main"], patch, "plugin.json", "server/pyproject.toml", "server/uv.lock",
                   "server/quiz_tools_mcp/server.py", "server/quiz_tools_mcp/quiz_validation.py"):
        assert needed in carried, needed
    assert set(package["peerDependencies"]) == {DSH_CLIENT}  # DSH supplies it; the package has no dependency of its own
    # So the lock file names this package alone: nothing of DSH is pinned here.
    assert set(json.loads((PLUGIN / "package-lock.json").read_text())["packages"]) == {""}


@needs_node
def test_the_dsh_entry_mounts_the_quiz_server_alone_with_the_command_in_mcp_json(tmp_path):
    """One server for both harnesses: what DSH is told to start is what ``.mcp.json`` tells Claude Code
    to start, with the package's own folder where Claude Code has ``${CLAUDE_PLUGIN_ROOT}``."""
    installed = installed_copy(tmp_path).resolve()  # Node names a module by its real path
    entry = dsh_entry(installed)
    quiz = json.loads((installed / ".mcp.json").read_text())["mcpServers"]["quiz"]
    assert (entry["name"], entry["inject"]) == ("quiz-tools", ["tools"])
    assert entry["mounted"] == [{"plugin": "mcp-client", "config": {
        "transport": "stdio", "serverName": "quiz", "command": quiz["command"],
        "args": [arg.replace("${CLAUDE_PLUGIN_ROOT}", str(installed)) for arg in quiz["args"]]}}]  # and no skill provider


@needs_node
def test_the_dsh_entry_is_ready_only_once_the_quiz_server_is_mounted(tmp_path):
    """DSH starts a one-shot run's only turn as soon as its plugins are ready, so an entry that is ready
    before its MCP client has listed the tools leaves that turn without them, and without an error."""
    assert dsh_entry(installed_copy(tmp_path).resolve())["ready_before_mount"] is False


@needs_node
@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv, which is what the plugin starts the server with")
def test_the_command_the_dsh_entry_declares_starts_a_server_that_lists_the_tools_and_reads_a_quiz(edge, tmp_path):  # noqa: F811
    installed = installed_copy(tmp_path).resolve()
    (config,) = [mounted["config"] for mounted in dsh_entry(installed)["mounted"]]
    names, me, got, set_id = served(edge, tmp_path, config["command"], config["args"], config.get("env", {}))
    assert names == TOOLS and me == {"email": "owner@example.com", "is_admin": True}
    assert (got["id"], got["question_count"], len(got["outline"])) == (set_id, 5, 5)
    assert set(edge.methods) == {"GET"}
    assert (tmp_path / "home" / "calls").read_text().splitlines() == [f"access token -app={edge.origin}/quiz/signin"]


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
