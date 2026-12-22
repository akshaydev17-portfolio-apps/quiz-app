"""The quiz app's HTTP API (backend/quiz_app/api.py), as the calls this server makes.

``ROUTES`` is everything this client can send (docs/adr/0012). Four reads: who is
signed in, the admin's list of sets, one set, and the topics and subtopics there are.
Five writes that are each a ``POST``: a new set imported as a draft, a set published, a set
archived, a set's visibility, and a set moved to a topic and subtopic (docs/adr/0018). One
``PATCH``, the save of what changed in a set (docs/adr/0024), which the functions here
send in four shapes and no other: a title or a time limit, one question replaced, one
question added at the end, one question deleted (docs/adr/0025). And one ``DELETE``, of
one set by its id (docs/adr/0021), which ``delete_set`` alone sends, with the revision
its caller read as the whole of its body. ``send`` refuses any other method or address
before a session is fetched, and ``urllib_send``, the one function that opens a
connection, makes a ``GET`` with no body or a ``POST``, ``PATCH`` or ``DELETE`` with one
and nothing else. So this server cannot replace a whole set or clone one: no ``PUT`` can
leave it, and the only thing it can delete is a set. The evaluator routes under
``/admin/evaluators`` handle provider API keys and are not in ``ROUTES``, nor is any
route that is not listed here: the ``DELETE`` that removes an evaluator or a key is not
the one listed. A set's id is checked to be a whole number before it goes into a path,
so no argument can turn into another address.

A write that changes a set names the revision its caller read (docs/adr/0015); the app
answers 409 with ``code`` ``stale_revision``, having written nothing, when the set has
been written since. A save of one question names the version read for that question
instead (docs/adr/0024), and is answered 409 with ``code`` ``stale_questions``, having
written nothing, when that question has been written or moved since. ``ApiError.code``
carries either. A delete names the revision as every other change to a set does, and is
answered 204 with no body when the set is gone.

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
METHODS = frozenset({"GET", "POST", "PATCH", "DELETE"})
_ID = r"[0-9]{1,15}"  # a set's id, as the app's own router reads one
ROUTES = tuple((method, re.compile(pattern)) for method, pattern in (
    ("GET", r"/me"),
    ("GET", r"/admin/sets"),
    ("GET", rf"/admin/sets/{_ID}"),
    ("POST", r"/admin/sets"),                        # import: a new set, as a draft
    ("PATCH", rf"/admin/sets/{_ID}"),                # save: only what changed in a set
    ("POST", rf"/admin/sets/{_ID}/publish"),
    ("POST", rf"/admin/sets/{_ID}/archive"),
    ("POST", rf"/admin/sets/{_ID}/visibility"),
    ("GET", r"/admin/topics"),
    ("POST", rf"/admin/sets/{_ID}/topic"),          # move: to a topic and subtopic, found by slug or created
    ("DELETE", rf"/admin/sets/{_ID}"),               # delete: one set, for good; its attempts stay, unlinked
))
#: A status ``set_status`` can give a set, and the route that gives it. The app has no way back to 'draft'.
STATUS_ROUTES = {"published": "publish", "archived": "archive"}
VISIBILITIES = ("public", "private")
STALE = "stale_revision"
STALE_QUESTIONS = "stale_questions"
#: The set's own fields a save from here may name: what ``rename_quiz`` and ``set_time_limit`` change.
SETTINGS_SAVED = ("title", "time_limit_minutes")
#: Said when a write got no answer that settles whether the app took it.
UNSURE = ("It is not known whether the app received this. Before sending it again, call list_quizzes (and get_quiz "
          "for a set) to see what the app holds now: an upload sent twice makes two sets.")
#: Said when a delete got no answer that settles whether the set is gone.
UNSURE_DELETED = ("It is not known whether the app deleted the set. Call list_quizzes to see whether it is still "
                  "there before doing anything else with it.")


NO_BODY = "a GET carries no body and a write always carries one: nothing was sent"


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


class NotKnown(ApiError):
    """A delete was sent and nothing that came back settles whether the set is gone."""


class Missing(ApiError):
    """The app itself answered a delete with its 404 for a set: the set was not there. Not the
    404 it gives an address it does not know, and not one from in front of the app."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is Access's sign-in page: report it, never follow it


_opener = urllib.request.build_opener(_NoRedirect)


def urllib_send(method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> Response:
    """One ``GET`` with no body, or one ``POST``, ``PATCH`` or ``DELETE`` with one; no redirects
    followed. Raises ``ApiError(0)`` for anything else, before a connection is opened, and
    ``NoAnswer`` when there is no answer or it cannot be read in full."""
    if method not in METHODS:
        raise ApiError(0, f"{method} is not something this server sends: only GET, POST, PATCH and DELETE")
    if (method == "GET") != (body is None):
        raise ApiError(0, NO_BODY)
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
        raise ApiError(0, NO_BODY)
    try:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:  # half of a surrogate pair: JSON can escape it, a request cannot carry it
        raise ApiError(0, "a text in this has half of an escaped character pair in it, such as \\ud83d without "
                          "its second half, so it cannot be sent to the app: nothing was sent. Write the whole "
                          "character, or remove the escape.") from None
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


def write(api: Api, path: str, body: dict, method: str = "POST") -> dict:
    """The JSON the app answers ``method path`` with (a ``POST`` unless told a ``PATCH``).
    Raises ``ApiError`` for anything but success. When the failure does not settle whether
    the app took the write (no answer, a server error, a success that cannot be read), the
    error says so and what to check. A delete does not go through here: ``delete_set``
    sends it, so nothing that builds a body for a write can aim one at a set."""
    if method not in ("POST", "PATCH"):
        raise ApiError(0, f"a write from here is a POST or a PATCH, never a {method}: nothing was sent")
    try:
        return answer_of(send(api, method, path, body))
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


def checked_position(position: object) -> int:
    if not isinstance(position, int) or isinstance(position, bool) or position < 1:
        raise ApiError(0, f"{position!r} is not a question's position: a whole number from 1, as get_quiz's outline shows it")
    return position


def checked_version(version: object) -> int:
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ApiError(0, f"{version!r} is not a question's version: a whole number from 1, as get_question shows it")
    return version


def checked_minutes(minutes: object) -> int | None:
    if minutes is not None and (not isinstance(minutes, int) or isinstance(minutes, bool) or minutes < 1):
        raise ApiError(0, f"{minutes!r} is not a time limit: whole minutes from 1, or null for none")
    return minutes


def checked_title(title: object) -> str | None:
    if title is not None and (not isinstance(title, str) or not title.strip()):
        raise ApiError(0, "a title is a text that is not blank, or null for none: nothing was sent")
    return title


def checked_question(question: object) -> dict:
    if not isinstance(question, dict):
        raise ApiError(0, "a question is an object, in the shape a quiz file holds one: nothing was sent")
    return question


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
    """Every topic with its slug, name, set count and subtopics, also one that no set is
    under. Admins only."""
    return call(api, "/admin/topics")["topics"]


def move_set(api: Api, set_id: int, topic: dict, subtopic: dict | None, revision: int) -> dict:
    """Moves a set that is still at ``revision`` under ``topic`` and ``subtopic`` (each
    ``{slug, name}``; ``None`` for no subtopic), each found by its slug or created:
    ``{id, name, revision, topic, topic_slug, subtopic, subtopic_slug, seq, moved,
    topic_created, subtopic_created}``. Admins only. The app validates both."""
    return write(api, f"/admin/sets/{checked_id(set_id)}/topic", {
        "topic": topic, "subtopic": subtopic, "revision": checked_revision(revision)})


def set_visibility(api: Api, set_id: int, visibility: str, revision: int) -> dict:
    """Makes a set that is still at ``revision`` public or private: ``{id, visibility,
    revision}``, the revision being the one this write made. Admins only."""
    if visibility not in VISIBILITIES:
        raise ApiError(0, f"{visibility!r} is not a visibility: one of {', '.join(VISIBILITIES)}")
    return write(api, f"/admin/sets/{checked_id(set_id)}/visibility",
                 {"visibility": visibility, "revision": checked_revision(revision)})


def save(api: Api, set_id: int, change: dict) -> dict:
    """Saves ``change``, which names only what changed in the set (docs/adr/0024):
    ``{id, name, revision, questions: [{position, version}]}``, the revision being the one
    this save made and the questions the ones it wrote or moved, each at that revision as
    its version. Admins only. The four functions below are its only callers: each builds
    one shape of ``change`` and nothing else, so no argument of a tool becomes a field of it."""
    return write(api, f"/admin/sets/{checked_id(set_id)}", change, method="PATCH")


def save_settings(api: Api, set_id: int, settings: dict, revision: int) -> dict:
    """Changes the fields of ``SETTINGS_SAVED`` that ``settings`` names, on a set that is
    still at ``revision``, and leaves every other field as it is."""
    unknown = sorted(name for name in settings if name not in SETTINGS_SAVED)
    if unknown or not settings:
        raise ApiError(0, f"only {' and '.join(SETTINGS_SAVED)} are changed from here, one or both: nothing was sent")
    checked = {"title": checked_title, "time_limit_minutes": checked_minutes}
    return save(api, set_id, {"revision": checked_revision(revision),
                              "settings": {name: checked[name](value) for name, value in settings.items()}})


def save_question(api: Api, set_id: int, position: int, version: int, question: dict) -> dict:
    """Replaces the question at ``position`` (from 1) with ``question`` (import shape), when
    it is still at ``version``, and touches no other question. It names no revision: a
    change to another question of the set in between does not refuse it."""
    return save(api, set_id, {"questions": [{"position": checked_position(position), "version": checked_version(version),
                                             "question": checked_question(question)}]})


def add_question(api: Api, set_id: int, question: dict, revision: int) -> dict:
    """Adds ``question`` (import shape) at the end of a set that is still at ``revision``."""
    return save(api, set_id, {"revision": checked_revision(revision), "add": [{"question": checked_question(question)}]})


def delete_question(api: Api, set_id: int, position: int, revision: int) -> dict:
    """Deletes the question at ``position`` (from 1) of a set that is still at ``revision``;
    the questions after it move up by one."""
    return save(api, set_id, {"revision": checked_revision(revision), "delete": [checked_position(position)]})


#: What the app answers, with 404, to an address it does not know; a set that is not there is "quiz set not found".
NO_SUCH_ADDRESS = "not found"


def _is_an_object(body: bytes) -> bool:
    try:
        return isinstance(json.loads(body), dict)
    except ValueError:
        return False


def delete_set(api: Api, set_id: int, revision: int) -> None:
    """Deletes a set that is still at ``revision``, for good (docs/adr/0021): its questions
    and options go with it, and the attempts started on it stay, unlinked from it
    (docs/adr/0007). Admins only. The body is the revision and nothing else, so no
    argument of a tool becomes a field of it. The app answers 204 with no body.

    Raises ``ApiError`` when the app refused, having deleted nothing: 409 with ``code``
    ``stale_revision`` when the set has been written since. Raises ``Missing`` when the app
    says the set is not there, which a set deleted a moment earlier by someone else is too.
    Raises ``NotKnown`` when what came back does not settle it (no answer, a server error,
    a success that is not the app's 204)."""
    path = f"/admin/sets/{checked_id(set_id)}"
    try:
        response = send(api, "DELETE", path, {"revision": checked_revision(revision)})
        if response.status == 204:
            return
        answer_of(response)  # a refusal, or something that is not JSON, raises here
    except ApiError as failure:
        if isinstance(failure, NoAnswer) or failure.status >= 500 or 200 <= failure.status < 300:
            raise NotKnown(failure.status, f"{failure.message}. {UNSURE_DELETED}", failure.code) from None
        if failure.status == 404 and failure.message != NO_SUCH_ADDRESS and _is_an_object(response.body):
            raise Missing(failure.status, failure.message, failure.code) from None
        raise
    raise NotKnown(response.status, f"the app answered HTTP {response.status} where it answers a delete with 204. "
                                    f"{UNSURE_DELETED}")
