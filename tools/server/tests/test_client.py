"""What goes on the wire: four reads, five writes that are a ``POST``, the one ``PATCH``
that saves what changed in a set and the one ``DELETE`` of a set, the addresses in
``ROUTES`` and no other, each naming its client and carrying the session; and the real
sender (urllib) against a real socket, which makes a ``GET`` with no body or a ``POST``,
``PATCH`` or ``DELETE`` with one and nothing else. What the ``PATCH`` may carry is in
test_edits.py, and what the ``DELETE`` does in test_delete.py."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from quiz_tools_mcp import client
from quiz_tools_mcp.client import METHODS, ROUTES, UNSURE, USER_AGENT, ApiError, NoAnswer, urllib_send
from support import ADMIN, ORIGIN, SOLVER, App, synthetic, tour

WRITES = ("POST", "PUT", "PATCH", "DELETE")
#: Every write this server can send, as (method, address with a set's id filled in).
ALLOWED_WRITES = {("PATCH", "/admin/sets/1"), ("DELETE", "/admin/sets/1"),
                  ("POST", "/admin/sets"), ("POST", "/admin/sets/1/publish"), ("POST", "/admin/sets/1/archive"),
                  ("POST", "/admin/sets/1/visibility"), ("POST", "/admin/sets/1/topic")}
#: Addresses a write could be aimed at: the app's own admin routes, ones a later step will add, and near misses.
WRITE_TARGETS = ("/me", "/admin/sets", "/admin/sets/1", "/admin/sets/1/publish", "/admin/sets/1/archive",
                 "/admin/sets/1/visibility", "/admin/sets/1/clone", "/admin/sets/1/topic", "/admin/sets/1/questions/1",
                 "/admin/topics", "/sets/1/attempts", "/admin/sets/1/publish/", "/admin/sets/abc/publish",
                 "/admin/sets//publish", "/admin/sets/1/publish?x=1", "/admin/sets/1/visibility/../clone",
                 "/admin/sets/1/topic/", "/admin/sets/1/topics", "/admin/sets/abc/topic", "/admin/sets/topic",
                 "/admin/topics/1", "/admin/topics/rag", "/admin/sets/1/topic?x=1")


@pytest.fixture(scope="module")
def toured() -> App:
    app = App()
    results = tour(app)
    assert sum(1 for r in results if not r.is_error) >= 20 and sum(1 for r in results if r.is_error) >= 29
    return app


def test_every_request_names_its_client_and_carries_the_session(toured):
    assert len(toured.edge.requests) >= 8
    for _, url, headers in toured.edge.requests:
        assert headers["user-agent"] == USER_AGENT and not USER_AGENT.startswith("Python")
        assert headers["cf-access-token"] == toured.session_value
        assert url.startswith(f"{ORIGIN}/quiz/api/")


def test_a_whole_tour_of_the_tools_reads_me_the_sets_and_the_topics_and_sends_only_the_five_writes_and_the_delete(toured):
    sent = {(method, url[len(f"{ORIGIN}/quiz/api"):]) for method, url, _ in toured.edge.requests}
    assert {(method, path) for method, path in sent if method == "GET"} == {
        ("GET", "/me"), ("GET", "/admin/sets"), ("GET", "/admin/sets/1"), ("GET", "/admin/sets/3"), ("GET", "/admin/sets/4"),
        ("GET", "/admin/sets/999"), ("GET", "/admin/topics")}
    assert {(method, path) for method, path in sent if method != "GET"} == {
        ("POST", "/admin/sets"), ("POST", "/admin/sets/3/visibility"), ("POST", "/admin/sets/3/publish"),
        ("POST", "/admin/sets/3/archive"), ("POST", "/admin/sets/3/topic"), ("DELETE", "/admin/sets/4")}
    for method, _, headers in toured.edge.requests:
        named = {"user-agent", "accept", "cf-access-token"}  # no origin, and a content-type only with a body
        assert set(headers) == (named if method == "GET" else named | {"content-type"})
        assert method == "GET" or headers["content-type"] == "application/json"


def test_each_write_of_the_tour_was_sent_once_with_the_revision_it_read(toured):
    """Every refused call of the tour (the guide not read, a bad file, a revision behind, a missing set,
    a status or visibility there is not, a place that is not one, a name that is not the set's) sent no
    write at all, and the one delete went to the set the tour uploaded for it."""
    assert toured.edge.bodies == [
        ("POST", "/admin/sets", synthetic(title="Uploaded by the tour")),
        ("POST", "/admin/sets/3/visibility", {"visibility": "public", "revision": 1}),
        ("POST", "/admin/sets/3/publish", {"revision": 2}),
        ("POST", "/admin/sets/3/archive", {"revision": 3}),
        ("POST", "/admin/sets/3/topic", {"topic": {"slug": "raft", "name": "Raft"},
                                         "subtopic": {"slug": "logs", "name": "Log replication"}, "revision": 4}),
        ("POST", "/admin/sets/3/topic", {"topic": {"slug": "raft", "name": "Raft"}, "subtopic": None, "revision": 5}),
        ("POST", "/admin/sets", synthetic(title="Uploaded to be deleted")),
        ("DELETE", "/admin/sets/4", {"revision": 1}),
    ]


def test_the_tour_changed_the_set_it_made_and_deleted_the_one_it_uploaded_for_that_and_no_other(toured):
    """The two seeded sets are as they were; the uploaded one is where the tour's writes left it; the one
    uploaded to be deleted is gone, and what it held is in the export."""
    exported = json.loads(Path(toured.path("deleted.json")).read_text(encoding="utf-8"))
    assert exported["title"] == "Uploaded to be deleted"
    assert [q["prompt"] for q in exported["questions"]] == [q["prompt"] for q in synthetic()["questions"]]
    written = {path.name for path in Path(toured.files.name).iterdir()}
    assert "deleted.json" in written and not written & {"first.json", "twice.json"}  # no refused delete left a file
    rows = toured.edge.as_user("GET", "/admin/sets")["sets"]
    assert sorted((r["id"], r["status"], r["visibility"], r["question_count"], r["revision"]) for r in rows) == \
        [(1, "draft", "private", 5, 1), (2, "published", "public", 3, 2), (3, "archived", "public", 5, 6)]
    assert sorted((r["id"], r["topic"], r["subtopic"]) for r in rows) == \
        [(1, "RAG", "Embeddings and vector space"), (2, "Raft", None), (3, "Raft", None)]
    assert [(t["slug"], [s["slug"] for s in t["subtopics"]]) for t in toured.edge.as_user("GET", "/admin/topics")["topics"]] == \
        [("rag", ["embeddings"]), ("raft", ["logs"])]  # the tour made one subtopic, and no topic


def test_the_edge_refuses_pythons_own_user_agent_so_the_named_one_means_something(toured):
    headers = {**client.headers_for(toured.session_value), "user-agent": "Python-urllib/3.13"}
    assert toured.edge.send("GET", f"{ORIGIN}/quiz/api/me", headers) == client.Response(403, b"error code: 1010")


def test_the_route_list_is_four_reads_five_posts_the_one_patch_and_the_one_delete_and_no_other_method():
    """The whole allowlist, spelled out: a route added to the client fails this until it is named here."""
    assert METHODS == frozenset({"GET", "POST", "PATCH", "DELETE"})
    assert [(method, pattern.pattern) for method, pattern in ROUTES] == [
        ("GET", "/me"), ("GET", "/admin/sets"), ("GET", "/admin/sets/[0-9]{1,15}"),
        ("POST", "/admin/sets"), ("PATCH", "/admin/sets/[0-9]{1,15}"), ("POST", "/admin/sets/[0-9]{1,15}/publish"),
        ("POST", "/admin/sets/[0-9]{1,15}/archive"), ("POST", "/admin/sets/[0-9]{1,15}/visibility"),
        ("GET", "/admin/topics"), ("POST", "/admin/sets/[0-9]{1,15}/topic"), ("DELETE", "/admin/sets/[0-9]{1,15}"),
    ]
    assert client.STATUS_ROUTES == {"published": "publish", "archived": "archive"}


def test_a_read_never_carries_a_body_and_a_write_always_does(server):
    app = App()
    for refused in (lambda: urllib_send("GET", f"{server}/quiz/api/me", client.headers_for("t.t.t"), b'{"title": "x"}'),
                    lambda: urllib_send("POST", f"{server}/quiz/api/admin/sets", client.headers_for("t.t.t")),
                    lambda: urllib_send("PATCH", f"{server}/quiz/api/admin/sets/1", client.headers_for("t.t.t")),
                    lambda: urllib_send("DELETE", f"{server}/quiz/api/admin/sets/1", client.headers_for("t.t.t")),
                    lambda: client.send(app.api, "GET", "/admin/sets/1", {"title": "x"}),
                    lambda: client.send(app.api, "POST", "/admin/sets/1/publish"),
                    lambda: client.send(app.api, "PATCH", "/admin/sets/1"),
                    lambda: client.send(app.api, "DELETE", "/admin/sets/1")):  # a delete always says its revision
        with pytest.raises(ApiError, match="a GET carries no body and a write always carries one"):
            refused()
    with pytest.raises(TypeError):
        client.call(app.api, "/admin/sets/1", {"title": "x"})  # the read helper takes no body at all
    assert Recorder.seen == [] and app.edge.requests == [] and app.cloudflared.calls == []


@pytest.mark.parametrize("method,path", [(method, path) for method in WRITES for path in WRITE_TARGETS
                                         if (method, path) not in ALLOWED_WRITES])
def test_no_write_but_the_seven_reaches_the_app_whatever_the_address(method, path):
    """No whole-set edit (PUT), no clone, no PATCH and no DELETE of anything but a set, and no write at
    all to an address that is not one of the seven."""
    app = App()
    with pytest.raises(ApiError, match="is not something this server does"):
        client.send(app.api, method, path, {"revision": 1})
    assert app.edge.requests == [] and app.cloudflared.calls == []  # refused before a session is even fetched


def test_the_seven_writes_are_exactly_what_the_list_above_lets_through():
    tried = {(method, path) for method in WRITES for path in WRITE_TARGETS}
    let_through = {(m, p) for m, p in tried if any(m == method and pattern.fullmatch(p) for method, pattern in ROUTES)}
    assert let_through == ALLOWED_WRITES


@pytest.mark.parametrize("path", [
    "/admin/evaluators", "/admin/evaluators/1", "/admin/evaluators/keys", "/admin/evaluators/keys/1",
    "/admin/evaluators/keys/1/check", "/admin/evaluators/order", "/admin/evaluations/rerun",
    "/admin/sets/1/../evaluators", "/admin/sets/../evaluators", "/admin/sets/1?x=/admin/evaluators", "/admin/sets/1/",
    "/admin/sets/abc", "/admin/sets/-1", "/admin/sets/1 ", "/admin/sets/1\n", "/admin/sets/1234567890123456",
    "/admin", "/topics", "/attempts", "/sets/1", "/public/topics", "", "/",
    "/admin/topics/", "/admin/topics/1", "/admin/topics/rag", "/admin/topic", "/admin/topics?x=1",
])
def test_only_the_four_addresses_can_be_read_and_the_evaluator_keys_are_never_reached(path):
    app = App()
    with pytest.raises(ApiError, match="is not something this server does"):
        client.call(app.api, path)
    for method in WRITES:
        with pytest.raises(ApiError, match="is not something this server does"):
            client.send(app.api, method, path, {"revision": 1})
        with pytest.raises(ApiError, match="is not something this server does"):
            client.write(app.api, path, {"revision": 1})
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


# ── the writes ─────────────────────────────────────────────────────────────

def test_import_sends_the_set_as_json_and_the_app_makes_a_draft_at_revision_1():
    app = App()
    made = client.import_set(app.api, synthetic(title="Sent by the client, with a ü in it"))
    assert made == {"id": 1, "name": "Sent by the client, with a ü in it", "revision": 1}
    (method, path, body), = app.edge.bodies
    assert (method, path) == ("POST", "/admin/sets") and body == synthetic(title="Sent by the client, with a ü in it")
    held = app.edge.as_user("GET", "/admin/sets/1")
    assert (held["status"], held["visibility"], held["question_count"]) == ("draft", "private", 5)


def test_publish_archive_and_visibility_send_the_revision_and_answer_with_the_one_they_made():
    app = App()
    set_id = app.edge.seed()
    assert client.set_visibility(app.api, set_id, "public", 1) == {"id": set_id, "visibility": "public", "revision": 2}
    assert client.set_status(app.api, set_id, "published", 2) == {"id": set_id, "status": "published", "revision": 3}
    assert client.set_status(app.api, set_id, "archived", 3) == {"id": set_id, "status": "archived", "revision": 4}
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/visibility", {"visibility": "public", "revision": 1}),
                               ("POST", f"/admin/sets/{set_id}/publish", {"revision": 2}),
                               ("POST", f"/admin/sets/{set_id}/archive", {"revision": 3})]


def test_a_write_with_a_revision_that_is_behind_is_refused_by_the_app_and_changes_nothing():
    app = App()
    set_id = app.edge.seed()
    app.edge.as_user("POST", f"/admin/sets/{set_id}/visibility", {"visibility": "public"})  # the web page, meanwhile
    for write in (lambda: client.set_status(app.api, set_id, "published", 1),
                  lambda: client.set_status(app.api, set_id, "archived", 1),
                  lambda: client.set_visibility(app.api, set_id, "private", 1)):
        with pytest.raises(ApiError) as refused:
            write()
        assert (refused.value.status, refused.value.code) == (409, client.STALE)
        assert "this set has changed since revision 1 of it was read, so nothing was saved" in refused.value.message
        assert UNSURE not in refused.value.message  # the app answered: it is known that nothing was written
    held = app.edge.as_user("GET", f"/admin/sets/{set_id}")
    assert (held["status"], held["visibility"], held["revision"]) == ("draft", "public", 2)


@pytest.mark.parametrize("write", [
    lambda api: client.set_status(api, 1, "draft", 1), lambda api: client.set_status(api, 1, "deleted", 1),
    lambda api: client.set_status(api, 1, "publish", 1), lambda api: client.set_status(api, 1, "../clone", 1),
    lambda api: client.set_visibility(api, 1, "hidden", 1), lambda api: client.set_visibility(api, 1, None, 1),
    lambda api: client.set_status(api, 1, "published", 0), lambda api: client.set_status(api, 1, "published", None),
    lambda api: client.set_status(api, 1, "published", True), lambda api: client.set_status(api, 1, "published", "1"),
    lambda api: client.set_visibility(api, 1, "public", -1), lambda api: client.set_visibility(api, 1, "public", 1.0),
    lambda api: client.set_status(api, "1/../2", "published", 1), lambda api: client.set_visibility(api, 0, "public", 1),
])
def test_a_status_visibility_revision_or_id_that_is_not_one_is_refused_before_anything_is_sent(write):
    app = App()
    app.edge.seed()
    with pytest.raises(ApiError) as refused:
        write(app.api)
    assert refused.value.status == 0 and app.edge.requests == [] and app.cloudflared.calls == []


def test_a_write_met_by_the_sign_in_page_signs_in_and_is_sent_once_more_and_lands_once():
    app = App()
    set_id = app.edge.seed()
    app.edge.sessions.clear()  # Access ended the session: the first POST gets its redirect and never reaches the app
    assert client.set_status(app.api, set_id, "published", 1)["revision"] == 2
    assert [method for method, _, _ in app.edge.requests] == ["POST", "POST"] and app.cloudflared.logins == 1
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/publish", {"revision": 1})]  # one reached the app
    app.edge.sessions.clear()
    assert client.import_set(app.api, synthetic())["id"] == 2
    assert [row["id"] for row in app.edge.as_user("GET", "/admin/sets")["sets"]].count(2) == 1


def test_a_write_the_worker_answers_401_to_changed_nothing_so_sending_it_again_is_safe():
    """The app answers 401 before it looks at the route (api.handle), so the retry cannot double a write."""
    app = App()
    set_id = app.edge.seed()
    app.edge.identity_reaches_the_worker = False
    with pytest.raises(ApiError, match="refused a fresh sign-in as well"):
        client.import_set(app.api, synthetic())
    assert [row["id"] for row in app.edge.as_user("GET", "/admin/sets")["sets"]] == [set_id]


def test_someone_who_is_not_an_admin_can_write_nothing():
    app = App()
    set_id = app.edge.seed()
    app.edge.who = SOLVER
    for write in (lambda: client.import_set(app.api, synthetic()), lambda: client.set_status(app.api, set_id, "published", 1),
                  lambda: client.set_visibility(app.api, set_id, "public", 1)):
        with pytest.raises(ApiError) as refused:
            write()
        assert (refused.value.status, refused.value.message) == (403, "admin only")
    rows = app.edge.as_user("GET", "/admin/sets")["sets"]
    assert [(r["id"], r["status"], r["visibility"], r["revision"]) for r in rows] == [(set_id, "draft", "private", 1)]


@pytest.mark.parametrize("answer", ["none", "500", "502-html", "200-html"])
def test_a_write_with_no_answer_that_settles_it_says_it_is_not_known_whether_it_landed(answer):
    def sender(method, url, headers, body=None):
        if answer == "none":
            raise NoAnswer(0, "could not reach quiz.test: timed out")
        return {"500": client.Response(500, b'{"error": "internal"}'), "502-html": client.Response(502, b"<html>bad gateway</html>"),
                "200-html": client.Response(200, b"<html>ok?</html>")}[answer]

    app = App()
    api = client.Api(app.api.app_url, app.api.session, send=sender)
    for write in (lambda: client.import_set(api, synthetic()), lambda: client.set_status(api, 1, "published", 1),
                  lambda: client.set_visibility(api, 1, "public", 1)):
        with pytest.raises(ApiError) as failure:
            write()
        assert failure.value.message.endswith(UNSURE) and "an upload sent twice makes two sets" in failure.value.message
    with pytest.raises(ApiError) as failure:
        client.list_sets(api)  # a read that fails has changed nothing, and does not say otherwise
    assert UNSURE not in failure.value.message


@pytest.mark.parametrize("status,body", [(403, b'{"error": "admin only"}'), (404, b'{"error": "quiz set not found"}'),
                                         (409, b'{"error": "changed", "code": "stale_revision"}'),
                                         (422, b'{"error": "a set needs at least 1 question"}'), (403, b"error code: 1010")])
def test_a_refusal_the_app_or_the_edge_answered_is_known_to_have_written_nothing(status, body):
    app = App()
    api = client.Api(app.api.app_url, app.api.session, send=lambda *request: client.Response(status, body))
    with pytest.raises(ApiError) as refused:
        client.set_status(api, 1, "published", 1)
    assert refused.value.status == status and UNSURE not in refused.value.message
    assert refused.value.code == ("stale_revision" if status == 409 else None)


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


def test_urllib_sends_a_post_with_its_body_as_json_and_nothing_else_added(server):
    body = '{"visibility": "public", "revision": 3, "note": "ü"}'.encode("utf-8")
    reply = urllib_send("POST", f"{server}/quiz/api/admin/sets/1/visibility", client.headers_for("a.session.value", body), body)
    assert reply == client.Response(200, b'{"ok": true}')
    method, path, sent, received = Recorder.seen[0]
    assert (method, path, received) == ("POST", "/quiz/api/admin/sets/1/visibility", body)
    assert sent["content-type"] == "application/json" and sent["content-length"] == str(len(body))
    assert sent["user-agent"] == USER_AGENT and sent["cf-access-token"] == "a.session.value" and "origin" not in sent


def test_urllib_sends_a_patch_with_its_body_as_json_and_nothing_else_added(server):
    body = '{"revision": 3, "settings": {"title": "ü"}}'.encode("utf-8")
    reply = urllib_send("PATCH", f"{server}/quiz/api/admin/sets/1", client.headers_for("a.session.value", body), body)
    assert reply == client.Response(200, b'{"ok": true}')
    method, path, sent, received = Recorder.seen[0]
    assert (method, path, received) == ("PATCH", "/quiz/api/admin/sets/1", body)
    assert sent["content-type"] == "application/json" and sent["content-length"] == str(len(body))
    assert sent["user-agent"] == USER_AGENT and sent["cf-access-token"] == "a.session.value" and "origin" not in sent


def test_urllib_sends_a_delete_with_its_body_as_json_and_nothing_else_added(server):
    body = b'{"revision": 3}'
    reply = urllib_send("DELETE", f"{server}/quiz/api/admin/sets/1", client.headers_for("a.session.value", body), body)
    assert reply == client.Response(200, b'{"ok": true}')
    method, path, sent, received = Recorder.seen[0]
    assert (method, path, received) == ("DELETE", "/quiz/api/admin/sets/1", body)
    assert sent["content-type"] == "application/json" and sent["content-length"] == str(len(body))
    assert sent["user-agent"] == USER_AGENT and sent["cf-access-token"] == "a.session.value" and "origin" not in sent


@pytest.mark.parametrize("method", ["PUT", "get", "post", "patch", "delete", "HEAD", "OPTIONS", ""])
@pytest.mark.parametrize("body", [None, b'{"revision": 1}'])
def test_urllib_refuses_anything_but_a_get_a_post_a_patch_or_a_delete_before_it_opens_a_connection(server, method, body):
    with pytest.raises(ApiError, match="only GET, POST, PATCH and DELETE"):
        urllib_send(method, f"{server}/quiz/api/admin/sets/1", client.headers_for("t.t.t", body), body)
    assert Recorder.seen == []


def test_urllib_never_follows_a_redirect_on_a_write_either_so_no_body_goes_elsewhere(server):
    body = b'{"revision": 1}'
    reply = urllib_send("POST", f"{server}/redirect", client.headers_for("t.t.t", body), body)
    assert reply.status == 302 and client.signed_out(reply)
    assert [(method, path) for method, path, _, _ in Recorder.seen] == [("POST", "/redirect")]


def test_urllib_never_follows_a_redirect_so_the_session_goes_nowhere_else(server):
    reply = urllib_send("GET", f"{server}/redirect", client.headers_for("t.t.t"))
    assert reply.status == 302
    assert [path for _, path, _, _ in Recorder.seen] == ["/redirect"]
    assert client.signed_out(reply)


def test_urllib_returns_a_refusal_with_its_body(server):
    reply = urllib_send("GET", f"{server}/missing", {"user-agent": USER_AGENT})
    assert reply == client.Response(404, b'{"error": "quiz set not found"}')


def test_no_answer_at_all_is_an_error_that_names_only_the_host():
    with pytest.raises(NoAnswer) as failure:
        urllib_send("GET", "http://127.0.0.1:1/quiz/api/me", {"cf-access-token": "a.session.value"})
    assert failure.value.status == 0 and failure.value.message.startswith("could not reach 127.0.0.1: ")
    assert "a.session.value" not in failure.value.message and failure.value.__cause__ is None


@pytest.mark.parametrize("path", BROKEN)
def test_a_reply_that_cannot_be_read_in_full_is_an_error_that_holds_none_of_it(server, path):
    with pytest.raises(NoAnswer) as failure:
        urllib_send("GET", f"{server}{path}", client.headers_for("a.session.value"))
    assert failure.value.status == 0 and failure.value.message.startswith("could not reach 127.0.0.1: ")
    assert "a.session.value" not in failure.value.message and "PART-OF-THE-BODY" not in failure.value.message
    assert failure.value.__cause__ is None
