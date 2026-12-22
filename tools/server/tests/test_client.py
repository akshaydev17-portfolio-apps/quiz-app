"""What goes on the wire: only ``GET``s, only to the three addresses in ``ROUTES``, each
naming its client and carrying the session; and the real sender (urllib) against a real
socket, which can make nothing but a ``GET``."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from quiz_tools_mcp import client
from quiz_tools_mcp.client import METHODS, ROUTES, USER_AGENT, ApiError, urllib_send
from support import ADMIN, ORIGIN, App, tour

WRITES = ("POST", "PUT", "PATCH", "DELETE")


@pytest.fixture(scope="module")
def toured() -> App:
    app = App()
    results = tour(app)
    assert sum(1 for r in results if not r.is_error) >= 9 and sum(1 for r in results if r.is_error) >= 9
    return app


def test_every_request_names_its_client_and_carries_the_session(toured):
    assert len(toured.edge.requests) >= 8
    for _, url, headers in toured.edge.requests:
        assert headers["user-agent"] == USER_AGENT and not USER_AGENT.startswith("Python")
        assert headers["cf-access-token"] == toured.session_value
        assert url.startswith(f"{ORIGIN}/quiz/api/")


def test_a_whole_tour_of_the_tools_sends_nothing_but_gets_to_me_and_the_sets(toured):
    assert {method for method, _, _ in toured.edge.requests} == {"GET"}
    paths = {url[len(f"{ORIGIN}/quiz/api"):] for _, url, _ in toured.edge.requests}
    assert paths == {"/me", "/admin/sets", "/admin/sets/1", "/admin/sets/999"}
    for _, _, headers in toured.edge.requests:
        assert set(headers) == {"user-agent", "accept", "cf-access-token"}  # no origin, no content-type: nothing is written


def test_the_tour_left_the_app_exactly_as_it_was(toured):
    """Nothing the tools did changed a set: the two seeded sets, their statuses and their questions."""
    rows = toured.edge.as_user("GET", "/admin/sets")["sets"]
    assert [(r["id"], r["status"], r["visibility"], r["question_count"]) for r in rows] == \
        [(2, "published", "public", 3), (1, "draft", "private", 5)]


def test_the_edge_refuses_pythons_own_user_agent_so_the_named_one_means_something(toured):
    headers = {**client.headers_for(toured.session_value), "user-agent": "Python-urllib/3.13"}
    assert toured.edge.send("GET", f"{ORIGIN}/quiz/api/me", headers) == client.Response(403, b"error code: 1010")


def test_the_route_list_and_the_method_list_hold_only_gets():
    assert METHODS == frozenset({"GET"})
    assert [method for method, _ in ROUTES] == ["GET", "GET", "GET"]
    assert [pattern.pattern for _, pattern in ROUTES] == ["/me", "/admin/sets", "/admin/sets/[0-9]{1,15}"]


def test_no_call_of_the_client_accepts_a_body_so_there_is_nothing_to_write_with(server):
    app = App()
    with pytest.raises(TypeError):
        urllib_send("GET", f"{server}/quiz/api/me", client.headers_for("t.t.t"), b'{"title": "x"}')
    with pytest.raises(TypeError):
        client.send(app.api, "GET", "/admin/sets/1", {"title": "x"})
    with pytest.raises(TypeError):
        client.call(app.api, "/admin/sets/1", {"title": "x"})
    with pytest.raises(TypeError):
        client.call(app.api, "PUT", "/admin/sets/1")
    assert Recorder.seen == [] and app.edge.requests == []


@pytest.mark.parametrize("method", WRITES)
@pytest.mark.parametrize("path", ["/me", "/admin/sets", "/admin/sets/1", "/admin/sets/1/publish", "/admin/sets/1/archive",
                                  "/admin/sets/1/visibility", "/admin/sets/1/clone"])
def test_no_write_reaches_the_app_whatever_the_address(method, path):
    app = App()
    with pytest.raises(ApiError, match="is not something this server does"):
        client.send(app.api, method, path)
    assert app.edge.requests == [] and app.cloudflared.calls == []  # refused before a session is even fetched


@pytest.mark.parametrize("path", [
    "/admin/evaluators", "/admin/evaluators/1", "/admin/evaluators/keys", "/admin/evaluators/keys/1",
    "/admin/evaluators/keys/1/check", "/admin/evaluators/order", "/admin/evaluations/rerun",
    "/admin/sets/1/../evaluators", "/admin/sets/../evaluators", "/admin/sets/1?x=/admin/evaluators", "/admin/sets/1/",
    "/admin/sets/abc", "/admin/sets/-1", "/admin/sets/1 ", "/admin/sets/1\n", "/admin/sets/1234567890123456",
    "/admin", "/topics", "/attempts", "/sets/1", "/public/topics", "", "/",
])
def test_only_the_three_addresses_are_reachable_and_never_the_evaluator_keys(path):
    app = App()
    with pytest.raises(ApiError, match="is not something this server does"):
        client.call(app.api, path)
    assert app.edge.requests == [] and app.cloudflared.calls == []


def test_the_evaluator_routes_do_exist_in_the_app_so_the_refusal_above_means_something():
    app = App()
    page = app.edge.as_user("GET", "/admin/evaluators", who=ADMIN)
    assert "keys" in page or "entries" in page


@pytest.mark.parametrize("set_id", [0, -1, True, "1", "../evaluators", 1.0, None, 10 ** 15])
def test_a_set_id_that_is_not_a_whole_number_never_goes_into_a_path(set_id):
    app = App()
    with pytest.raises(ApiError, match="is not a quiz set's id"):
        client.read_set(app.api, set_id)
    assert app.edge.requests == []


def test_an_answer_that_is_not_json_is_an_error_without_its_body():
    app = App()
    api = client.Api(app.api.app_url, app.api.session,
                     send=lambda *request: client.Response(403, b"<html>error code: 1010 secret-looking-body</html>"))
    with pytest.raises(ApiError) as refused:
        client.list_sets(api)
    assert refused.value.status == 403 and refused.value.message == "the app answered HTTP 403 with something that is not JSON"


# ── the real sender ────────────────────────────────────────────────────────

BROKEN = {
    "/cut-reply": b"HTTP/1.1 200 OK\r\ncontent-length: 500\r\n\r\nPART-OF-THE-BODY",
    "/cut-refusal": b"HTTP/1.1 404 Not Found\r\ncontent-length: 500\r\n\r\nPART-OF-THE-BODY",
    "/cut-chunk": b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n500\r\nPART-OF-THE-BODY",
    "/not-http": b"PART-OF-THE-BODY\r\n\r\n",
}


class Recorder(BaseHTTPRequestHandler):
    seen: list[tuple[str, str, dict[str, str], bytes]] = []

    def answer(self):
        length = int(self.headers.get("content-length") or 0)
        Recorder.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, self.rfile.read(length)))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("location", f"http://127.0.0.1:{self.server.server_port}/followed")
            self.end_headers()
            return
        if self.path in BROKEN:
            self.wfile.write(BROKEN[self.path])
            self.close_connection = True
            return
        status, payload = (404, b'{"error": "quiz set not found"}') if self.path == "/missing" else (200, b'{"ok": true}')
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    Recorder.seen = []
    httpd = HTTPServer(("127.0.0.1", 0), Recorder)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_urllib_sends_a_get_with_exactly_the_headers_it_is_given_and_no_body(server):
    reply = urllib_send("GET", f"{server}/quiz/api/me", client.headers_for("a.session.value"))
    assert reply == client.Response(200, b'{"ok": true}')
    method, path, sent, body = Recorder.seen[0]
    assert (method, path, body) == ("GET", "/quiz/api/me", b"")
    assert sent["user-agent"] == USER_AGENT and sent["cf-access-token"] == "a.session.value"
    assert "content-type" not in sent and "content-length" not in sent and "origin" not in sent


@pytest.mark.parametrize("method", [*WRITES, "get", "HEAD", "OPTIONS", ""])
def test_urllib_refuses_anything_but_a_get_before_it_opens_a_connection(server, method):
    with pytest.raises(ApiError, match="it only reads"):
        urllib_send(method, f"{server}/quiz/api/admin/sets/1", client.headers_for("t.t.t"))
    assert Recorder.seen == []


def test_urllib_never_follows_a_redirect_so_the_session_goes_nowhere_else(server):
    reply = urllib_send("GET", f"{server}/redirect", client.headers_for("t.t.t"))
    assert reply.status == 302
    assert [path for _, path, _, _ in Recorder.seen] == ["/redirect"]
    assert client.signed_out(reply)


def test_urllib_returns_a_refusal_with_its_body(server):
    reply = urllib_send("GET", f"{server}/missing", {"user-agent": USER_AGENT})
    assert reply == client.Response(404, b'{"error": "quiz set not found"}')


def test_no_answer_at_all_is_an_error_that_names_only_the_host():
    with pytest.raises(ApiError) as failure:
        urllib_send("GET", "http://127.0.0.1:1/quiz/api/me", {"cf-access-token": "a.session.value"})
    assert failure.value.status == 0 and failure.value.message.startswith("could not reach 127.0.0.1: ")
    assert "a.session.value" not in failure.value.message and failure.value.__cause__ is None


@pytest.mark.parametrize("path", BROKEN)
def test_a_reply_that_cannot_be_read_in_full_is_an_error_that_holds_none_of_it(server, path):
    with pytest.raises(ApiError) as failure:
        urllib_send("GET", f"{server}{path}", client.headers_for("a.session.value"))
    assert failure.value.status == 0 and failure.value.message.startswith("could not reach 127.0.0.1: ")
    assert "a.session.value" not in failure.value.message and "PART-OF-THE-BODY" not in failure.value.message
    assert failure.value.__cause__ is None
