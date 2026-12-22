"""The quiz app's HTTP API (backend/quiz_app/api.py), as the calls this server makes.

``ROUTES`` is everything this client can send (docs/adr/0012). Four reads: who is
signed in, the admin's list of sets, one set, and the topics and subtopics there are.
Five writes, each a ``POST``: a new set imported as a draft, a set published, a set
archived, a set's visibility, and a set moved to a topic and subtopic (docs/adr/0018).
``send`` refuses any other method or address before a session is fetched, and
``urllib_send``, the one function that opens a connection, makes a ``GET`` with no body
or a ``POST`` with one and nothing else. So this server cannot edit a set's questions,
clone a set or delete one: no ``PUT`` and no ``DELETE`` can leave it. The evaluator routes under
``/admin/evaluators`` handle provider API keys and are not in ``ROUTES``, nor is any
route that is not listed here; a set's id is checked to be a whole number before it goes
into a path, so no argument can turn into another address.

A write that changes a set names the revision its caller read (docs/adr/0015); the app
answers 409 with ``code`` ``stale_revision``, having written nothing, when the set has
been written since. ``ApiError.code`` carries that.

What a client that is not a browser has to send, found against the live app
(docs/adr/0013):
- a named user agent (Cloudflare answers 403 to Python's default one);
- the session as ``cf-access-token``. Signed out, Access answers with a redirect to
  its sign-in page, which is never followed, and the Worker answers 401 when it is
  given no identity: either leads to one fresh sign-in and one retry.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from .session import Session

USER_AGENT = "quiz-tools-mcp/0.1"
TIMEOUT_SECONDS = 30
METHODS = frozenset({"GET", "POST"})
_ID = r"[0-9]{1,15}"  # a set's id, as the app's own router reads one
ROUTES = tuple((method, re.compile(pattern)) for method, pattern in (
    ("GET", r"/me"),
    ("GET", r"/admin/sets"),
    ("GET", rf"/admin/sets/{_ID}"),
    ("POST", r"/admin/sets"),                        # import: a new set, as a draft
    ("POST", rf"/admin/sets/{_ID}/publish"),
    ("POST", rf"/admin/sets/{_ID}/archive"),
    ("POST", rf"/admin/sets/{_ID}/visibility"),
    ("GET", r"/admin/topics"),
    ("POST", rf"/admin/sets/{_ID}/topic"),          # move: to a topic and subtopic, found by slug or created
))
#: A status ``set_status`` can give a set, and the route that gives it. The app has no way back to 'draft'.
STATUS_ROUTES = {"published": "publish", "archived": "archive"}
VISIBILITIES = ("public", "private")
STALE = "stale_revision"
#: Said when a write got no answer that settles whether the app took it.
UNSURE = ("It is not known whether the app received this. Before sending it again, call list_quizzes (and get_quiz "
          "for a set) to see what the app holds now: an upload sent twice makes two sets.")


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


class ApiError(Exception):
    """The app did not do what was asked. ``status`` is the HTTP status (0: nothing was
    answered, or nothing was sent); ``code`` is the app's own name for the refusal, when
    it gives one."""

    def __init__(self, status: int, message: str, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


class NoAnswer(ApiError):
    """A request was sent and no answer came back, or none that could be read in full."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is Access's sign-in page: report it, never follow it


_opener = urllib.request.build_opener(_NoRedirect)


def urllib_send(method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> Response:
    """One ``GET`` with no body, or one ``POST`` with one; no redirects followed. Raises
    ``ApiError(0)`` for anything else, before a connection is opened, and ``NoAnswer``
    when there is no answer or it cannot be read in full."""
    if method not in METHODS:
        raise ApiError(0, f"{method} is not something this server sends: only GET and POST")
    if (method == "GET") != (body is None):
        raise ApiError(0, "a GET carries no body and a POST always carries one: nothing was sent")
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        try:
            reply = _opener.open(request, timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError as refused:
            reply = refused
        with reply:
            return Response(reply.status, reply.read())
    except (OSError, http.client.HTTPException) as failure:
        reason = getattr(failure, "reason", failure) if isinstance(failure, OSError) else type(failure).__name__
        raise NoAnswer(0, f"could not reach {urlsplit(url).hostname}: {reason}") from None


@dataclass(frozen=True)
class Api:
    """Where the app is, who is asking, and how a request is sent (tests pass a stand-in)."""

    app_url: str  # e.g. https://akshayprabhakant.com/quiz
    session: Session
    send: Callable[[str, str, dict[str, str], bytes | None], Response] = urllib_send


def headers_for(token: str, body: bytes | None = None) -> dict[str, str]:
    """What every request carries, and for one with a body what the body is."""
    headers = {"user-agent": USER_AGENT, "accept": "application/json", "cf-access-token": token}
    return headers if body is None else {**headers, "content-type": "application/json"}


def signed_out(response: Response) -> bool:
    return 300 <= response.status < 400 or response.status == 401


def send(api: Api, method: str, path: str, body: dict | None = None) -> Response:
    """The app's answer to ``method path``, signed in (once more when the session has
    lapsed). Raises ``ApiError`` for a request outside ``ROUTES`` or a refused sign-in.

    A write is sent again after a signed-out answer as a read is: Access answers a request
    without a session before it reaches the app, and the app answers 401 before it looks
    at the route, so a request answered that way has changed nothing."""
    if method not in METHODS or not any(m == method and pattern.fullmatch(path) for m, pattern in ROUTES):
        raise ApiError(0, f"{method} {path} is not something this server does")
    if (method == "GET") != (body is None):
        raise ApiError(0, "a GET carries no body and a POST always carries one: nothing was sent")
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = f"{api.app_url}/api{path}"
    token = api.session.token()
    response = api.send(method, url, headers_for(token, data), data)
    if signed_out(response):
        token = api.session.renew(token)
        response = api.send(method, url, headers_for(token, data), data)
        if signed_out(response):
            raise ApiError(response.status, (
                f"the quiz app refused a fresh sign-in as well. Run `cloudflared access login {api.session.app_url}` "
                f"in a terminal to sign in once more; if it keeps refusing, open {api.session.app_url} in a browser "
                "and sign in to check that this account may use the quiz app."))
    return response


def answer_of(response: Response) -> dict:
    """The JSON object in ``response``. Raises ``ApiError`` for anything but success."""
    try:
        answer = json.loads(response.body)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise ApiError(response.status, f"the app answered HTTP {response.status} with something that is not JSON")
    if response.status >= 400:
        code = answer.get("code")
        raise ApiError(response.status, str(answer.get("error") or f"HTTP {response.status}"),
                       code if isinstance(code, str) else None)
    return answer


def call(api: Api, path: str) -> dict:
    """The JSON the app answers ``GET path`` with. Raises ``ApiError`` for anything but
    success, ``SignInError`` when no session can be had."""
    return answer_of(send(api, "GET", path))


def write(api: Api, path: str, body: dict) -> dict:
    """The JSON the app answers ``POST path`` with. Raises ``ApiError`` for anything but
    success. When the failure does not settle whether the app took the write (no answer,
    a server error, a success that cannot be read), the error says so and what to check."""
    try:
        return answer_of(send(api, "POST", path, body))
    except ApiError as failure:
        if isinstance(failure, NoAnswer) or failure.status >= 500 or 200 <= failure.status < 300:
            raise ApiError(failure.status, f"{failure.message}. {UNSURE}", failure.code) from None
        raise


def checked_id(set_id: object) -> int:
    if not isinstance(set_id, int) or isinstance(set_id, bool) or not 0 < set_id < 10 ** 15:
        raise ApiError(0, f"{set_id!r} is not a quiz set's id: a whole number, as list_quizzes shows it")
    return set_id


def checked_revision(revision: object) -> int:
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ApiError(0, f"{revision!r} is not a set's revision: a whole number from 1, as get_quiz shows it")
    return revision


def me(api: Api) -> dict:
    """``{email, display_name, role}``: the signed-in person, as the app sees them."""
    return call(api, "/me")


def list_sets(api: Api) -> list[dict]:
    """Every set, whatever its status or visibility. Admins only."""
    return call(api, "/admin/sets")["sets"]


def read_set(api: Api, set_id: int) -> dict:
    """One set's settings and every question with its answer key, in import shape. Admins only."""
    return call(api, f"/admin/sets/{checked_id(set_id)}")


def import_set(api: Api, payload: dict) -> dict:
    """Imports ``payload`` (import shape) as a new set, which the app makes a draft:
    ``{id, name, revision}``. Admins only. The app validates it again."""
    return write(api, "/admin/sets", payload)


def set_status(api: Api, set_id: int, status: str, revision: int) -> dict:
    """Publishes or archives a set that is still at ``revision``: ``{id, status, revision}``,
    the revision being the one this write made. Admins only."""
    if status not in STATUS_ROUTES:
        raise ApiError(0, f"{status!r} is not a status a set can be given: one of {', '.join(STATUS_ROUTES)}")
    return write(api, f"/admin/sets/{checked_id(set_id)}/{STATUS_ROUTES[status]}", {"revision": checked_revision(revision)})


def list_topics(api: Api) -> list[dict]:
    """Every topic with its slug, name, set counts and subtopics, also one that no set is
    under. Admins only."""
    return call(api, "/admin/topics")["topics"]


def checked_named(value: object, what: str) -> dict:
    """A topic or subtopic as a move sends it: its slug and its name, and nothing else."""
    if not isinstance(value, dict) or not all(isinstance(value.get(part), str) for part in ("slug", "name")):
        raise ApiError(0, f"{value!r} is not a {what}: an object with a slug and a name, each a text")
    return {"slug": value["slug"], "name": value["name"]}


def move_set(api: Api, set_id: int, topic: dict, subtopic: dict | None, revision: int) -> dict:
    """Moves a set that is still at ``revision`` under ``topic`` and ``subtopic`` (each
    ``{slug, name}``; ``None`` for no subtopic), each found by its slug or created:
    ``{id, name, revision, topic, topic_slug, subtopic, subtopic_slug, seq, moved,
    topic_created, subtopic_created}``. Admins only. The app validates both again."""
    return write(api, f"/admin/sets/{checked_id(set_id)}/topic", {
        "topic": checked_named(topic, "topic"),
        "subtopic": None if subtopic is None else checked_named(subtopic, "subtopic"),
        "revision": checked_revision(revision)})


def set_visibility(api: Api, set_id: int, visibility: str, revision: int) -> dict:
    """Makes a set that is still at ``revision`` public or private: ``{id, visibility,
    revision}``, the revision being the one this write made. Admins only."""
    if visibility not in VISIBILITIES:
        raise ApiError(0, f"{visibility!r} is not a visibility: one of {', '.join(VISIBILITIES)}")
    return write(api, f"/admin/sets/{checked_id(set_id)}/visibility",
                 {"visibility": visibility, "revision": checked_revision(revision)})
