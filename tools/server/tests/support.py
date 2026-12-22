"""Shared by the offline tests: the app without Cloudflare or a network.

``FakeEdge`` stands in for Cloudflare in front of the *real* API (backend/quiz_app, over
in-memory SQLite, the same code the Worker runs): it refuses Python's default user agent
and answers a request without a valid session with Access's redirect, as the live edge
does, then hands the request to ``Api.handle`` with the identity Access resolved. So
the admin check, every route and every wire shape are the app's own, not a copy of them.

``FakeCloudflared`` stands in for the ``cloudflared`` binary behind ``Session.run``.

Every set here is synthetic: made up for these tests, none of it from the live app.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from fastmcp import Client

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
for place in (BACKEND, BACKEND / "test"):
    if str(place) not in sys.path:
        sys.path.insert(0, str(place))

from helpers import sample_import  # noqa: E402
from quiz_app.api import decode_body  # noqa: E402
from quiz_app.auth import Identity  # noqa: E402
from quiz_app.composition import build_api  # noqa: E402
from quiz_app.d1.sqlite_binding import SqliteD1  # noqa: E402

from quiz_tools_mcp.client import Api, Response  # noqa: E402
from quiz_tools_mcp.server import build_server, sign_in_url  # noqa: E402
from quiz_tools_mcp.session import Session, expired  # noqa: E402

APP_URL = "https://quiz.test/quiz"
ORIGIN = "https://quiz.test"
SIGN_IN = sign_in_url(APP_URL)
ADMIN = "owner@example.com"
SOLVER = "solver@example.com"

LONG_PROMPT = ("A retrieval pipeline re-ranks the top fifty passages with a cross-encoder before the answer is "
               "generated, and latency doubles; which of these changes reduce the added latency without discarding "
               "the re-ranking step altogether? TAIL-OF-THE-LONG-PROMPT")
MODEL_ANSWER = "Vectors from different models live in different spaces, so they are not comparable. MODEL-ANSWER-TEXT"


def written(**extra) -> dict:
    question = {"type": "subjective",
                "prompt": "Why must every stored vector be re-embedded after the embedding model is swapped? WRITTEN-PROMPT-TAIL",
                "explanation": "EXPLANATION-OF-THE-WRITTEN-ONE",
                "model_answer": MODEL_ANSWER,
                "key_points": ["different vector spaces KEY-POINT-ONE", "not comparable KEY-POINT-TWO"]}
    question.update(extra)
    return question


def synthetic(**overrides) -> dict:
    """An import payload with a long prompt, a written question and a spread of correct counts:
    three choice questions from the backend's sample (3, 2 and 1 correct), one more with 2, one written."""
    questions = sample_import()["questions"] + [
        {"prompt": LONG_PROMPT, "explanation": "EXPLANATION-OF-THE-LONG-ONE", "points": 1, "options": [
            {"body": "Re-rank fewer passages OPTION-BODY-A", "correct": True},
            {"body": "Use a smaller cross-encoder OPTION-BODY-B", "correct": True},
            {"body": "Raise the embedding dimension OPTION-BODY-C", "correct": False},
            {"body": "Disable caching OPTION-BODY-D", "correct": False}]},
        written(),
    ]
    payload = sample_import(title="Embeddings, synthetic", description="A made-up set for the MCP server's tests.",
                            visibility="private", questions=questions)
    payload.update(overrides)
    return payload


def fake_session(tag: str, expires_in: float = 3600) -> str:
    """A string shaped like an Access session (a JWT with an ``exp``), unique per ``tag``."""
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'RS256'})}.{part({'exp': int(time.time() + expires_in), 'tag': tag})}.c2lnbmF0dXJl{tag}"


class FakeEdge:
    """Cloudflare (the user-agent rule and Access) in front of the real API over SQLite."""

    def __init__(self, origin: str = ORIGIN):
        self.origin = origin
        self.db = SqliteD1(sqlite3.connect(":memory:", check_same_thread=False))  # tools run on worker threads
        for migration in sorted((BACKEND / "migrations").glob("*.sql")):
            self.db.executescript(migration.read_text())
        self.api = build_api(self.db, [ADMIN])
        self.sessions: set[str] = set()   # the sessions Access accepts
        self.who = ADMIN                  # whose sessions they are
        self.identity_reaches_the_worker = True  # False: Access lets the request in, the Worker is told nobody
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.bodies: list[tuple[str, str, object]] = []  # every write that got past Access: method, path, body as JSON
        self.meanwhile: list = []         # each is called once, just before the next write reaches the API
        self.extra: dict = {}             # fields a later backend adds to its admin reads
        self.withheld: set[str] = set()   # fields an older backend does not send in them
        self._lock = threading.Lock()

    def as_user(self, method: str, path: str, body: dict | None = None, who: str = ADMIN, status: int | None = None):
        """A request straight to the API as ``who`` (the web page, another person): no edge in front."""
        with self._lock:
            got, payload = asyncio.run(self.api.handle(method, f"/quiz/api{path}", body, Identity(who)))
        assert got == status if status else got < 400, (got, payload)
        return payload

    def seed(self, payload: dict | None = None, publish: bool = False) -> int:
        """A synthetic set, imported as the admin (a draft unless ``publish``); returns its id."""
        made = self.as_user("POST", "/admin/sets", payload or synthetic())
        if publish:
            self.as_user("POST", f"/admin/sets/{made['id']}/publish")
        return made["id"]

    def _as_sent(self, fields: dict) -> dict:
        """A set's fields as an app of another version would send them."""
        return {name: value for name, value in {**fields, **self.extra}.items() if name not in self.withheld}

    def send(self, method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> Response:
        """What ``client.urllib_send`` would get back from the live app for this request."""
        headers = {name.lower(): value for name, value in headers.items()}
        self.requests.append((method, url, headers))
        if not headers.get("user-agent") or headers["user-agent"].startswith("Python-urllib"):
            return Response(403, b"error code: 1010")
        if headers.get("cf-access-token") not in self.sessions:
            return Response(302, b"<html><head><title>302 Found</title></head></html>")
        assert url.startswith(self.origin), url
        identity = Identity(self.who) if self.identity_reaches_the_worker else None
        sent = None
        if method != "GET":  # the Worker reads a body on a write only (backend/quiz_app/entry.py)
            sent = decode_body(body)
            self.bodies.append((method, url[len(self.origin) + len("/quiz/api"):], sent))
            while self.meanwhile:
                self.meanwhile.pop(0)()
        with self._lock:
            status, payload = asyncio.run(self.api.handle(method, url[len(self.origin):], sent, identity))
        if status == 200 and "/admin/sets" in url:
            if "sets" in payload:
                payload = {"sets": [self._as_sent(row) for row in payload["sets"]]}
            else:
                payload = self._as_sent(payload)
        return Response(status, b"" if payload is None else json.dumps(payload).encode())


class FakeCloudflared:
    """``cloudflared access token`` and ``access login`` as ``subprocess.run`` would run them.

    ``saved`` is the session on disk, a file in ``store``. ``login`` hands back a saved
    session that has not expired, as the real one does; otherwise it makes a new one and
    has ``edge`` accept it, unless ``login_works`` is False (the person never finished)
    or ``installed`` is.
    """

    def __init__(self, edge: FakeEdge, store: Path, saved: str | None = None):
        self.edge = edge
        self.file = store / "quiz.test-quiz-aud-quiz-room-token"
        self.saved = saved
        self.installed = True
        self.login_works = True
        self.calls: list[tuple[list[str], dict]] = []
        self.logins = 0

    @property
    def saved(self) -> str | None:
        return self.file.read_text() if self.file.exists() else None

    @saved.setter
    def saved(self, value: str | None) -> None:
        if value is None:
            self.file.unlink(missing_ok=True)
        else:
            self.file.write_text(value)

    def __call__(self, argv: list[str], **kwargs) -> subprocess.CompletedProcess:
        self.calls.append((argv, kwargs))
        if not self.installed:
            raise FileNotFoundError(2, "No such file or directory: 'cloudflared'")
        if argv[:3] == ["cloudflared", "access", "token"]:
            assert kwargs["stdout"] == subprocess.PIPE
            return subprocess.CompletedProcess(argv, 0 if self.saved else 1, stdout=self.saved or "")
        assert argv[:3] == ["cloudflared", "access", "login"], argv
        self.logins += 1
        if not self.login_works:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output="Please open the following URL")
        if self.saved and not expired(self.saved, time.time()):
            return subprocess.CompletedProcess(argv, 0)
        self.saved = fake_session(f"login{self.logins}")
        self.edge.sessions.add(self.saved)
        return subprocess.CompletedProcess(argv, 0)


class App:
    """The MCP server over a ``FakeEdge``, signed in as the admin with one valid saved session."""

    def __init__(self, signed_in: bool = True):
        self.edge = FakeEdge()
        self.session_value = fake_session("first")
        if signed_in:
            self.edge.sessions.add(self.session_value)
        self._store = tempfile.TemporaryDirectory()
        self.files = tempfile.TemporaryDirectory()  # where export_quiz writes, validate_quiz and upload_quiz read
        store = Path(self._store.name)
        self.cloudflared = FakeCloudflared(self.edge, store, self.session_value if signed_in else None)
        self.api = Api(APP_URL, Session(SIGN_IN, run=self.cloudflared, store=store), send=self.edge.send)
        self.server = build_server(self.api)

    def path(self, name: str) -> str:
        return str(Path(self.files.name).resolve() / name)

    def file(self, name: str, payload: object) -> str:
        """``payload`` as a JSON file in this app's folder; returns its path."""
        Path(self.path(name)).write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
        return self.path(name)

    def call(self, tool: str, **arguments) -> dict:
        """The tool's result through a real MCP client session; raises ``ToolError`` as a client sees it."""
        return asyncio.run(self._call(tool, arguments))

    def result(self, tool: str, **arguments):
        """The whole ``CallToolResult``, errors included (never raises for a failed tool)."""
        return asyncio.run(self._call(tool, arguments, raw=True))

    async def _call(self, tool: str, arguments: dict, raw: bool = False):
        async with Client(self.server) as mcp_client:
            result = await mcp_client.call_tool(tool, arguments, raise_on_error=not raw)
            return result if raw else result.data


def tour(app: App) -> list:
    """Every tool once, and the ways a call fails, as ``CallToolResult``s: what a harness would see."""
    results = []

    def do(tool: str, **arguments):
        results.append(app.result(tool, **arguments))
        return results[-1].data if not results[-1].is_error else None

    first = app.edge.seed()
    app.edge.seed(sample_import(topic={"slug": "raft", "name": "Raft"}, subtopic=None), publish=True)
    do("upload_quiz", path=app.file("too-early.json", synthetic()))  # refused: the guide has not been called
    do("quiz_authoring_guide")
    do("whoami")
    do("list_quizzes")
    do("list_quizzes", topic="raft", status="published")
    do("list_topics")
    do("get_quiz", set_id=first)
    do("get_question", set_id=first, position=4)
    do("get_question", set_id=first, position=5)
    exported = do("export_quiz", set_id=first, path=app.path("tour.json"))
    do("validate_quiz", path=exported["path"])
    do("validate_quiz", path=app.file("good.json", synthetic()))
    # and the failures: missing, malformed, refused before anything is sent
    do("get_quiz", set_id=999)
    do("get_quiz", set_id=0)
    do("get_quiz", set_id="../evaluators")
    do("get_question", set_id=first, position=99)
    do("export_quiz", set_id=first, path=app.path("tour.json"))      # never overwrites
    do("export_quiz", set_id=first, path="relative/tour.json")
    do("export_quiz", set_id=first, path=app.path("no-such-folder/tour.json"))
    do("validate_quiz", path=app.path("missing.json"))
    do("validate_quiz", path=app.file("broken.json", "{not json"))
    do("validate_quiz", path=app.file("bad.json", {**synthetic(), "questions": []}))
    do("list_quizzes", status="deleted")
    # the writes: a new private draft, made public, published, archived, moved under another topic and subtopic
    made = do("upload_quiz", path=app.file("upload.json", synthetic(title="Uploaded by the tour")))
    hidden = do("set_visibility", set_id=made["id"], visibility="public", revision=made["revision"])
    live = do("set_status", set_id=made["id"], status="published", revision=hidden["revision"])
    gone = do("set_status", set_id=made["id"], status="archived", revision=live["revision"])
    raft = {"slug": "raft", "name": "Raft"}
    moved = do("move_quiz", set_id=made["id"], topic=raft, subtopic={"slug": "logs", "name": "Log replication"},
               revision=gone["revision"])
    do("move_quiz", set_id=made["id"], topic=raft, subtopic=None, revision=moved["revision"])
    # and their failures: an invalid file, a revision that is behind, a set that is not there, a status there is not
    do("upload_quiz", path=app.file("bad-upload.json", {**synthetic(), "questions": []}))
    do("upload_quiz", path=app.path("missing-upload.json"))
    do("set_status", set_id=made["id"], status="published", revision=live["revision"])
    do("set_visibility", set_id=made["id"], visibility="private", revision=made["revision"])
    do("set_status", set_id=999, status="published", revision=1)
    do("set_status", set_id=first, status="draft", revision=1)
    do("set_visibility", set_id=first, visibility="hidden", revision=1)
    # and a move's: a revision that is behind, a set that is not there, a slug that is not one, no subtopic said
    do("move_quiz", set_id=made["id"], topic=raft, subtopic=None, revision=moved["revision"])
    do("move_quiz", set_id=999, topic=raft, subtopic=None, revision=1)
    do("move_quiz", set_id=first, topic={"slug": "Not A Slug", "name": "Raft"}, subtopic=None, revision=1)
    do("move_quiz", set_id=first, topic=raft, subtopic={"slug": "logs", "name": " "}, revision=1)
    do("move_quiz", set_id=first, topic=raft, revision=1)
    do("move_quiz", set_id=first, topic="raft", subtopic=None, revision=1)
    # the delete: of one more draft the tour uploads for it, by its exact name, after its export is written
    doomed = do("upload_quiz", path=app.file("doomed.json", synthetic(title="Uploaded to be deleted")))
    gone = {"set_id": doomed["id"], "confirm_name": "Uploaded to be deleted", "export_path": app.path("deleted.json"),
            "revision": doomed["revision"]}
    # and its failures: a name that is nearly right, a file that is there, a revision ahead, a set that is not there
    do("delete_quiz", **{**gone, "confirm_name": "uploaded to be deleted"})
    do("delete_quiz", **{**gone, "export_path": app.path("tour.json")})
    do("delete_quiz", **{**gone, "revision": doomed["revision"] + 1})
    do("delete_quiz", **{**gone, "set_id": 999})
    do("delete_quiz", set_id=first, confirm_name="Uploaded to be deleted", export_path=app.path("first.json"), revision=1)
    do("delete_quiz", **gone)
    do("delete_quiz", **{**gone, "export_path": app.path("twice.json")})  # it is gone
    return results
