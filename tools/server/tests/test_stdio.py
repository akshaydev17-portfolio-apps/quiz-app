"""The server as a harness runs it: ``python -m quiz_tools_mcp`` on stdio, with a
``cloudflared`` on its PATH and the app on a real socket.

Read raw, not through an MCP client, to hold the process to the stdio rule: stdout
carries protocol messages and nothing else, even while ``cloudflared access login``
runs and prints the session, which also must not reach stderr.
"""

from __future__ import annotations

import json
import os
import queue
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import asyncio

import pytest

from live_guard import TOPIC
from support import FakeEdge, fake_session, synthetic
from test_live import FIXTURE, live_run

PROJECT = Path(__file__).resolve().parents[1]

# `cloudflared`, as far as the server uses it: `token` prints the saved session or fails;
# `login` hands back the saved session if there is one, or "opens a browser", saves a
# session and prints it, as the real one does.
CLOUDFLARED = """#!{python}
import pathlib, sys
here = pathlib.Path(__file__).parent
saved = here / ".cloudflared" / "quiz-aud-token"
with open(here / "calls", "a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["access", "token"]:
    if not saved.exists():
        sys.stderr.write("Unable to find token for provided application. Please run login command to generate token.\\n")
        sys.exit(1)
    sys.stdout.write(saved.read_text())
elif sys.argv[1:3] == ["access", "login"] and saved.exists():
    sys.stdout.write("Successfully fetched your token:\\n\\n" + saved.read_text() + "\\n")
elif sys.argv[1:3] == ["access", "login"]:
    session = (here / "login-gives").read_text()
    saved.parent.mkdir(exist_ok=True)
    sys.stderr.write("A browser window should have opened at the following URL:\\nhttps://team.example/cdn-cgi/access/cli?noise\\n")
    saved.write_text(session)
    sys.stdout.write("Successfully fetched your token:\\n\\n" + session + "\\n")
"""


@pytest.fixture
def edge():
    """The stand-in app on a real port; ``edge.followed`` records a redirect that was followed,
    ``edge.methods`` every method that arrived."""
    httpd = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    origin = f"http://127.0.0.1:{httpd.server_port}"
    fake = FakeEdge(origin)
    fake.followed = []
    fake.methods = []

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            fake.methods.append(self.command)
            if self.path.startswith("/access-sign-in"):
                fake.followed.append(self.path)
            reply = fake.send(self.command, origin + self.path, dict(self.headers.items()))
            self.send_response(reply.status)
            if reply.status == 302:
                self.send_header("location", f"{origin}/access-sign-in")
            self.send_header("content-length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

        def log_message(self, *args):
            pass

    httpd.RequestHandlerClass = Handler
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield fake
    httpd.shutdown()
    httpd.server_close()
    thread.join()


class Stdio:
    """``python -m quiz_tools_mcp`` with ``bin_dir`` first on its PATH, spoken to line by line."""

    def __init__(self, app_url: str, bin_dir: Path):
        env = {"PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(bin_dir), "QUIZ_APP_URL": app_url}
        self.process = subprocess.Popen([sys.executable, "-m", "quiz_tools_mcp"], cwd=PROJECT, env=env, text=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.lines: queue.Queue[str] = queue.Queue()
        self.stdout: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        self._next_id = 0

    def _read(self) -> None:
        for line in self.process.stdout:
            self.stdout.append(line)
            self.lines.put(line)

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        """The response to a request; any notifications that come first are read past."""
        self._next_id += 1
        self.send({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        while True:
            message = json.loads(self.lines.get(timeout=30))
            if message.get("id") == self._next_id:
                return message

    def call(self, tool: str, **arguments) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": arguments})["result"]

    def close(self) -> str:
        """Ends the server by closing its stdin, as a harness does; returns its stderr."""
        self.process.stdin.close()
        self.process.wait(timeout=30)
        return self.process.stderr.read()


@pytest.fixture
def stdio(edge, tmp_path):
    script = tmp_path / "cloudflared"
    script.write_text(CLOUDFLARED.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    server = Stdio(f"{edge.origin}/quiz", tmp_path)
    hello = server.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "raw-stdio-test", "version": "0"}})
    assert hello["result"]["serverInfo"]["name"] == "quiz"
    assert f"`cloudflared access login {edge.origin}/quiz/signin`" in hello["result"]["instructions"]
    assert "call quiz_authoring_guide" in hello["result"]["instructions"]  # before any tool is called
    server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    yield server
    if server.process.poll() is None:
        server.process.kill()


def test_the_tools_are_listed_with_their_read_only_marks_as_a_harness_reads_them(stdio):
    tools = {tool["name"]: tool for tool in stdio.request("tools/list", {})["result"]["tools"]}
    assert set(tools) == {"quiz_authoring_guide", "whoami", "list_quizzes", "get_quiz", "get_question", "export_quiz",
                          "validate_quiz"}
    for name in ("quiz_authoring_guide", "whoami", "list_quizzes", "get_quiz", "get_question", "validate_quiz"):
        assert tools[name]["annotations"]["readOnlyHint"] is True, name
    assert tools["export_quiz"]["annotations"] == {"readOnlyHint": False, "destructiveHint": False}
    stdio.close()


def test_stdout_is_protocol_only_while_cloudflared_signs_in_and_the_session_is_seen_nowhere(stdio, edge, tmp_path):
    session = fake_session("stdio")
    edge.sessions.add(session)
    (tmp_path / "login-gives").write_text(session)  # nothing saved yet: the first call has to sign in
    set_id = edge.seed()

    guide = stdio.call("quiz_authoring_guide")  # before any sign-in: it sends nothing to the app
    assert guide["isError"] is False and "13. **Sprinkle the written questions in.**" in guide["content"][0]["text"]
    assert edge.methods == [] and not (tmp_path / "calls").exists()
    me = stdio.call("whoami")
    assert me["isError"] is False and me["structuredContent"] == {"email": "owner@example.com", "is_admin": True}
    listed = stdio.call("list_quizzes")["structuredContent"]
    assert [(q["id"], q["status"]) for q in listed["quizzes"]] == [(set_id, "draft")]
    quiz = stdio.call("get_quiz", set_id=set_id)["structuredContent"]
    assert quiz["question_count"] == 5 and len(quiz["outline"]) == 5
    question = stdio.call("get_question", set_id=set_id, position=5)["structuredContent"]["question"]
    assert question["type"] == "subjective"
    out = tmp_path / "over-stdio.json"
    exported = stdio.call("export_quiz", set_id=set_id, path=str(out))["structuredContent"]
    assert exported["questions"] == 5 and len(json.loads(out.read_text())["questions"]) == 5
    checked = stdio.call("validate_quiz", path=str(out))
    assert checked["isError"] is False and checked["structuredContent"]["valid"] is True
    missing = stdio.call("get_quiz", set_id=404)
    assert missing["isError"] is True and "quiz set not found" in missing["content"][0]["text"]

    # Access ends the session mid-use: the redirect is not followed, one sign-in, one retry.
    renewed = fake_session("stdio-renewed")
    edge.sessions = {renewed}
    (tmp_path / "login-gives").write_text(renewed)
    assert stdio.call("whoami")["structuredContent"]["is_admin"] is True

    stderr = stdio.close()
    assert stdio.process.returncode == 0

    app = f"{edge.origin}/quiz/signin"  # where cloudflared finds the Access application
    assert (tmp_path / "calls").read_text().splitlines() == [
        f"access token -app={app}", f"access login {app}", f"access token -app={app}",   # no session: sign in
        f"access token -app={app}", f"access login {app}", f"access token -app={app}",   # refused: sign in once more
    ]
    assert edge.followed == [] and set(edge.methods) == {"GET"}
    assert len(stdio.stdout) >= 9
    for line in stdio.stdout:
        message = json.loads(line)  # every line of stdout is one JSON-RPC message
        assert message["jsonrpc"] == "2.0" and ("id" in message or "method" in message)
    everything = "".join(stdio.stdout) + stderr + out.read_text()
    for secret in (session, renewed):
        assert secret not in everything and secret.split(".")[2] not in everything
    assert "Successfully fetched your token" not in everything and "A browser window should have opened" not in everything
    # The server's own notice, on stderr: the first sign-in needs one browser login, with the command.
    assert "opening the browser" in stderr and f"`cloudflared access login {app}`" in stderr


# ── the live test's own script, rehearsed against the stand-in ─────────────

@pytest.fixture
def rehearsal(edge, tmp_path):
    """The environment ``test_live.live_run`` gives the server, pointed at the stand-in app and signed in."""
    home = tmp_path / "home"
    home.mkdir()
    script = home / "cloudflared"
    script.write_text(CLOUDFLARED.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    session = fake_session("rehearsal")
    edge.sessions.add(session)
    (home / ".cloudflared").mkdir()
    (home / ".cloudflared" / "quiz-aud-token").write_text(session)
    folder = tmp_path / "files"
    folder.mkdir()
    return folder, {"PATH": f"{home}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(home), "QUIZ_APP_URL": f"{edge.origin}/quiz"}


def test_the_live_run_reads_its_own_test_set_and_no_other(rehearsal, edge, capfd):
    """What the owner runs against the live app, run here first: it passes, and asks for no set but its own."""
    folder, env = rehearsal
    real = edge.seed(synthetic(), publish=True)                      # someone's real quiz
    real_draft = edge.seed(synthetic(title="A private draft that is not the test's"))
    mine = edge.seed(json.loads(FIXTURE.read_text()))
    assert asyncio.run(live_run(folder, with_a_set=True, env=env)) is None
    asked = sorted({url[len(edge.origin):] for _, url, _ in edge.requests})
    assert asked == ["/quiz/api/admin/sets", f"/quiz/api/admin/sets/{mine}", "/quiz/api/me"]
    assert real != mine != real_draft and set(edge.methods) == {"GET"}
    said = capfd.readouterr().out  # capfd: the stdio client hands the server a real stderr
    assert said.count("PASS |") == 9 and "nothing changed: the 3 sets are as they were" in said
    assert "the export is a file the app would accept" in said
    assert "synthetic" not in said and "safe to delete" not in said  # counts, never a quiz's name


def test_the_live_run_says_how_to_make_its_test_set_when_there_is_none(rehearsal, edge):
    folder, env = rehearsal
    edge.seed(synthetic())  # a private draft, but not under the test topic
    skipped = asyncio.run(live_run(folder, with_a_set=True, env=env))
    assert f"no private draft under the topic '{TOPIC}'" in skipped and str(FIXTURE) in skipped
    assert sorted({url[len(edge.origin):] for _, url, _ in edge.requests}) == ["/quiz/api/admin/sets", "/quiz/api/me"]
    assert asyncio.run(live_run(folder, with_a_set=False, env=env)) is None


def test_the_fixture_the_owner_imports_is_a_valid_private_set_under_the_test_topic(edge):
    fixture = json.loads(FIXTURE.read_text())
    assert (fixture["topic"]["name"], fixture["visibility"]) == (TOPIC, "private")
    made = edge.as_user("GET", f"/admin/sets/{edge.seed(fixture)}")
    assert (made["status"], made["visibility"], made["topic"], made["question_count"]) == ("draft", "private", TOPIC, 4)
