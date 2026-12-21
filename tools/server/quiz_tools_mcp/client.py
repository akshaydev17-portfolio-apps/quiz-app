"""The quiz app's HTTP API (backend/quiz_app/api.py), as the calls this server makes.

``ROUTES`` is everything this client can send: who is signed in, the admin's list of
sets, and one set. Every entry is a ``GET``, and ``METHODS`` holds nothing else, so this
server cannot change the app: ``send`` refuses any other method before a request is
built, and ``urllib_send``, the one function that opens a connection, can only make a
``GET`` and takes no body. The evaluator routes under ``/admin/evaluators`` handle
provider API keys and are not in ``ROUTES``, nor is any route that is not listed here;
a set's id is checked to be a whole number before it goes into a path, so no argument
can turn into another address.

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
METHODS = frozenset({"GET"})
_ID = r"[0-9]{1,15}"  # a set's id, as the app's own router reads one
ROUTES = tuple((method, re.compile(pattern)) for method, pattern in (
    ("GET", r"/me"),
    ("GET", r"/admin/sets"),
    ("GET", rf"/admin/sets/{_ID}"),
))


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


class ApiError(Exception):
    """The app did not do what was asked. ``status`` is the HTTP status (0: no answer)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is Access's sign-in page: report it, never follow it


_opener = urllib.request.build_opener(_NoRedirect)


def urllib_send(method: str, url: str, headers: dict[str, str]) -> Response:
    """One ``GET``, no redirects followed, no body. Raises ``ApiError(0)`` for any other
    method, before anything is sent, and when there is no answer or it cannot be read in full."""
    if method not in METHODS:
        raise ApiError(0, f"{method} is not something this server sends: it only reads")
    request = urllib.request.Request(url, data=None, method="GET", headers=headers)
    try:
        try:
            reply = _opener.open(request, timeout=TIMEOUT_SECONDS)
        except urllib.error.HTTPError as refused:
            reply = refused
        with reply:
            return Response(reply.status, reply.read())
    except (OSError, http.client.HTTPException) as failure:
        reason = getattr(failure, "reason", failure) if isinstance(failure, OSError) else type(failure).__name__
        raise ApiError(0, f"could not reach {urlsplit(url).hostname}: {reason}") from None


@dataclass(frozen=True)
class Api:
    """Where the app is, who is asking, and how a request is sent (tests pass a stand-in)."""

    app_url: str  # e.g. https://akshayprabhakant.com/quiz
    session: Session
    send: Callable[[str, str, dict[str, str]], Response] = urllib_send


def headers_for(token: str) -> dict[str, str]:
    return {"user-agent": USER_AGENT, "accept": "application/json", "cf-access-token": token}


def signed_out(response: Response) -> bool:
    return 300 <= response.status < 400 or response.status == 401


def send(api: Api, method: str, path: str) -> Response:
    """The app's answer to ``method path``, signed in (once more when the session has
    lapsed). Raises ``ApiError`` for a request outside ``ROUTES`` or a refused sign-in."""
    if method not in METHODS or not any(m == method and pattern.fullmatch(path) for m, pattern in ROUTES):
        raise ApiError(0, f"{method} {path} is not something this server does")
    url = f"{api.app_url}/api{path}"
    token = api.session.token()
    response = api.send(method, url, headers_for(token))
    if signed_out(response):
        token = api.session.renew(token)
        response = api.send(method, url, headers_for(token))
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
        raise ApiError(response.status, str(answer.get("error") or f"HTTP {response.status}"))
    return answer


def call(api: Api, path: str) -> dict:
    """The JSON the app answers ``GET path`` with. Raises ``ApiError`` for anything but
    success, ``SignInError`` when no session can be had."""
    return answer_of(send(api, "GET", path))


def checked_id(set_id: object) -> int:
    if not isinstance(set_id, int) or isinstance(set_id, bool) or not 0 < set_id < 10 ** 15:
        raise ApiError(0, f"{set_id!r} is not a quiz set's id: a whole number, as list_quizzes shows it")
    return set_id


def me(api: Api) -> dict:
    """``{email, display_name, role}``: the signed-in person, as the app sees them."""
    return call(api, "/me")


def list_sets(api: Api) -> list[dict]:
    """Every set, whatever its status or visibility. Admins only."""
    return call(api, "/admin/sets")["sets"]


def read_set(api: Api, set_id: int) -> dict:
    """One set's settings and every question with its answer key, in import shape. Admins only."""
    return call(api, f"/admin/sets/{checked_id(set_id)}")
