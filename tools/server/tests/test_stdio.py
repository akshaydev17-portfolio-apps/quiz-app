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
from test_tools import EDITS_A_SET, TOOLS

#: The tools that edit a set in place, and what each takes after the set's id: a change to the set
#: or to its list of questions takes the set's revision, a change to one question that question's version.
EDITS = {"rename_quiz": ["title", "revision"], "set_time_limit": ["minutes", "revision"],
         "add_question": ["question", "revision"], "delete_question": ["position", "revision"],
         "replace_question": ["position", "version", "question"], "set_correct_options": ["position", "version", "correct"],
         "add_options": ["position", "version", "options"], "delete_options": ["position", "version", "option_positions"],
         "set_written_answer": ["position", "version", "model_answer"]}
assert set(EDITS) == EDITS_A_SET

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
            length = int(self.headers.get("content-length") or 0)
            reply = fake.send(self.command, origin + self.path, dict(self.headers.items()),
                              self.rfile.read(length) if length else None)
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


def test_the_tools_are_listed_with_their_marks_as_a_harness_reads_them(stdio):
    tools = {tool["name"]: tool for tool in stdio.request("tools/list", {})["result"]["tools"]}
    assert set(tools) == TOOLS
    for name in ("quiz_authoring_guide", "whoami", "list_quizzes", "get_quiz", "get_question", "validate_quiz", "list_topics"):
        assert tools[name]["annotations"]["readOnlyHint"] is True, name
    for name in ("export_quiz", "upload_quiz"):  # each makes something new and alters nothing there is
        assert tools[name]["annotations"] == {"readOnlyHint": False, "destructiveHint": False}, name
    for name in ("set_status", "set_visibility"):  # each alters a set that exists
        assert tools[name]["annotations"] == {"readOnlyHint": False, "destructiveHint": True}, name
        assert tools[name]["inputSchema"]["required"] == ["set_id", name.removeprefix("set_"), "revision"]
    move = tools["move_quiz"]  # it alters a set that exists too, and has to be told the subtopic, if only as null
    assert move["annotations"] == {"readOnlyHint": False, "destructiveHint": True}
    assert move["inputSchema"]["required"] == ["set_id", "topic", "subtopic", "revision"]
    assert tools["list_topics"]["inputSchema"].get("required", []) == []
    for name, takes in EDITS.items():  # each alters a set that exists too, and none of its arguments may be left out
        assert tools[name]["annotations"] == {"readOnlyHint": False, "destructiveHint": True}, name
        assert tools[name]["inputSchema"]["required"] == ["set_id", *takes], name
    delete = tools["delete_quiz"]  # it removes a set that exists: marked as the tools that alter one, and takes one id
    assert delete["annotations"] == {"readOnlyHint": False, "destructiveHint": True}
    assert delete["inputSchema"]["required"] == ["set_id", "confirm_name", "export_path", "revision"]
    assert delete["inputSchema"]["properties"]["set_id"]["type"] == "integer"
    assert delete["inputSchema"]["properties"]["confirm_name"]["type"] == "string"
    stdio.close()


def test_stdout_is_protocol_only_while_cloudflared_signs_in_and_the_session_is_seen_nowhere(stdio, edge, tmp_path):
    session = fake_session("stdio")
    edge.sessions.add(session)
    (tmp_path / "login-gives").write_text(session)  # nothing saved yet: the first call has to sign in
    set_id = edge.seed()

    upload = tmp_path / "upload.json"
    upload.write_text(json.dumps(synthetic(title="Uploaded over stdio")))
    early = stdio.call("upload_quiz", path=str(upload))  # the guide has not been called in this session
    assert early["isError"] is True and "Call quiz_authoring_guide first" in early["content"][0]["text"]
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

    # The writes, over the same pipe: a new draft, made public, published; then a revision that is behind.
    made = stdio.call("upload_quiz", path=str(upload))["structuredContent"]
    assert (made["id"], made["name"], made["status"], made["visibility"]) == (set_id + 1, "Uploaded over stdio", "draft", "private")
    shown = stdio.call("set_visibility", set_id=made["id"], visibility="public", revision=made["revision"])["structuredContent"]
    live = stdio.call("set_status", set_id=made["id"], status="published", revision=shown["revision"])["structuredContent"]
    assert (live["status"], live["visibility"], live["revision"]) == ("published", "public", made["revision"] + 2)
    assert live["signed_out_visitors_see"].startswith("every question with its answer key")
    behind = stdio.call("set_status", set_id=made["id"], status="archived", revision=made["revision"])
    assert behind["isError"] is True and "nothing was changed" in behind["content"][0]["text"]
    held = edge.as_user("GET", f"/admin/sets/{made['id']}")
    assert (held["status"], held["visibility"], held["revision"], held["question_count"]) == ("published", "public", live["revision"], 5)
    assert [(method, path) for method, path, _ in edge.bodies] == [
        ("POST", "/admin/sets"), ("POST", f"/admin/sets/{made['id']}/visibility"), ("POST", f"/admin/sets/{made['id']}/publish")]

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
    assert edge.followed == [] and set(edge.methods) == {"GET", "POST"}
    assert len(stdio.stdout) >= 14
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


def everything(edge) -> list:
    """Every set of the stand-in app in full, but for the revision."""
    sets = [edge.as_user("GET", f"/admin/sets/{row['id']}") for row in edge.as_user("GET", "/admin/sets")["sets"]]
    return sorted(({name: value for name, value in held.items() if name != "revision"} for held in sets), key=lambda held: held["id"])


def test_the_live_run_touches_its_own_test_set_and_no_other(rehearsal, edge, capfd):
    """What the owner runs against the live app, run here first: it passes, asks for no set but its own and
    the one it uploads to delete, keeps its own set private, and deletes only the one it uploaded for that."""
    folder, env = rehearsal
    real = edge.seed(synthetic(), publish=True)                      # someone's real quiz
    real_draft = edge.seed(synthetic(title="A private draft that is not the test's"))
    mine = edge.seed(json.loads(FIXTURE.read_text()))
    before, topics_before = everything(edge), edge.as_user("GET", "/admin/topics")
    assert asyncio.run(live_run(folder, with_a_set=True, env=env)) is None
    extra = mine + 1  # the set the run uploaded in order to delete it
    asked = sorted({url[len(edge.origin):] for _, url, _ in edge.requests})
    assert asked == ["/quiz/api/admin/sets", f"/quiz/api/admin/sets/{mine}", f"/quiz/api/admin/sets/{mine}/topic",
                     f"/quiz/api/admin/sets/{mine}/visibility", f"/quiz/api/admin/sets/{extra}", "/quiz/api/admin/topics",
                     "/quiz/api/me"]
    assert real != mine != real_draft
    first = json.loads(FIXTURE.read_text())["questions"][0]
    uploaded = edge.bodies[4][2]
    assert uploaded["title"].startswith("MCP live test: uploaded to be deleted (") and uploaded["visibility"] == "private"
    assert {**uploaded, "title": None} == {**json.loads(FIXTURE.read_text()), "title": None}
    assert edge.bodies[4:] == [("POST", "/admin/sets", uploaded), ("DELETE", f"/admin/sets/{extra}", {"revision": 1})]
    assert [(method, url[len(edge.origin):]) for method, url, _ in edge.requests if method == "DELETE"] == [
        ("DELETE", f"/quiz/api/admin/sets/{extra}")]  # one delete arrived, and the refused one never left
    exported = json.loads((folder / "deleted.json").read_text())
    assert exported["title"] == uploaded["title"] and len(exported["questions"]) == 4
    assert edge.bodies[:4] == [
        ("PATCH", f"/admin/sets/{mine}", {"revision": 1, "settings": {"time_limit_minutes": 5}}),
        ("PATCH", f"/admin/sets/{mine}", {"questions": [{"position": 1, "version": 1, "question": {
            "type": "choice", "prompt": first["prompt"], "explanation": first["explanation"], "points": 1.0,
            "options": first["options"]}}]}),
        ("POST", f"/admin/sets/{mine}/visibility", {"visibility": "private", "revision": 3}),
        ("POST", f"/admin/sets/{mine}/topic", {"topic": {"slug": "mcp-live-test", "name": TOPIC}, "subtopic": None,
                                               "revision": 4})]
    # No set reads differently: the four writes kept the test set as it was, but for its revision and one version,
    # and the set uploaded to be deleted is gone.
    assert [{**held, "question_versions": None} for held in everything(edge)] == \
        [{**held, "question_versions": None} for held in before]
    now = edge.as_user("GET", f"/admin/sets/{mine}")
    assert (now["revision"], now["question_versions"]) == (5, [3, 1, 1, 1])
    assert [held["question_versions"] for held in everything(edge) if held["id"] != mine] == \
        [held["question_versions"] for held in before if held["id"] != mine]
    assert edge.as_user("GET", "/admin/topics") == topics_before  # and no topic or subtopic was made
    said = capfd.readouterr().out  # capfd: the stdio client hands the server a real stderr
    assert said.count("PASS |") == 15 and "nothing else changed: the 3 sets that were there are as they were" in said
    assert ("delete_quiz: a second private draft this run uploaded was refused under a name not exactly its own, then "
            "deleted under its own after its export of 4 questions was written; the app has the 3 sets it had before") in said
    assert "uploaded to be deleted" not in said
    assert "set_time_limit and set_correct_options: the test set kept its time limit and its answer key" in said
    assert "list_topics: 2 topics and 1 subtopics, holding the 3 sets between them" in said
    assert "move_quiz: the test set moved to where it already is" in said
    assert "upload_quiz: not called, the app already has 1 test set(s)" in said
    assert "the export is a file the app would accept" in said and "the older revision was refused" in said
    assert "synthetic" not in said and "safe to delete" not in said  # counts, never a quiz's name


def test_the_live_run_uploads_its_own_test_set_when_there_is_none_and_only_then(rehearsal, edge, capfd):
    folder, env = rehearsal
    other = edge.seed(synthetic())  # a private draft, but not under the test topic
    before = everything(edge)
    assert asyncio.run(live_run(folder, with_a_set=True, env=env)) is None
    mine = other + 1
    made = edge.as_user("GET", f"/admin/sets/{mine}")
    assert (made["topic"], made["status"], made["visibility"], made["question_count"]) == (TOPIC, "draft", "private", 4)
    assert [(method, path) for method, path, _ in edge.bodies] == [
        ("POST", "/admin/sets"), ("PATCH", f"/admin/sets/{mine}"), ("PATCH", f"/admin/sets/{mine}"),
        ("POST", f"/admin/sets/{mine}/visibility"), ("POST", f"/admin/sets/{mine}/topic"),
        ("POST", "/admin/sets"), ("DELETE", f"/admin/sets/{mine + 1}")]  # the last two: uploaded to be deleted, and deleted
    assert edge.bodies[0][2]["topic"]["name"] == TOPIC and edge.bodies[0][2]["visibility"] == "private"
    assert [held for held in everything(edge) if held["id"] != mine] == before  # the other set is untouched
    said = capfd.readouterr().out
    assert "upload_quiz: no test set on the app, so the fixture was uploaded as a private draft of 4 questions" in said
    assert "and the one this run uploaded is a private draft" in said and "safe to delete" not in said
    # A second run (in a folder of its own, as every live run has) finds that set and uploads nothing more.
    again = folder.parent / "files-of-the-second-run"
    again.mkdir()
    assert asyncio.run(live_run(again, with_a_set=True, env=env)) is None
    # Each run uploads one set to delete and deletes it; the set the runs keep was uploaded once, by the first.
    assert [(method, path) for method, path, _ in edge.bodies if path == "/admin/sets" or method == "DELETE"] == [
        ("POST", "/admin/sets"), ("POST", "/admin/sets"), ("DELETE", f"/admin/sets/{mine + 1}"),
        ("POST", "/admin/sets"), ("DELETE", f"/admin/sets/{mine + 1}")]
    assert [body["title"] == "MCP live test (safe to delete)" for _, path, body in edge.bodies if path == "/admin/sets"] == [
        True, False, False]
    assert len(edge.as_user("GET", "/admin/sets")["sets"]) == 2


def test_the_live_run_that_only_reads_sends_no_write(rehearsal, edge):
    folder, env = rehearsal
    edge.seed(synthetic())
    assert asyncio.run(live_run(folder, with_a_set=False, env=env)) is None
    assert sorted({url[len(edge.origin):] for _, url, _ in edge.requests}) == [
        "/quiz/api/admin/sets", "/quiz/api/admin/topics", "/quiz/api/me"]
    assert edge.bodies == [] and set(edge.methods) == {"GET"}


def test_the_fixture_the_owner_imports_is_a_valid_private_set_under_the_test_topic(edge):
    fixture = json.loads(FIXTURE.read_text())
    assert (fixture["topic"]["name"], fixture["visibility"]) == (TOPIC, "private")
    made = edge.as_user("GET", f"/admin/sets/{edge.seed(fixture)}")
    assert (made["status"], made["visibility"], made["topic"], made["question_count"]) == ("draft", "private", TOPIC, 4)
