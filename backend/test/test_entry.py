"""The Worker entrypoint's response mapping, with the ``workers`` runtime module stubbed.

``workers`` exists only on Cloudflare, so a recording stub stands in for it.

Run:  python3 test/test_entry.py
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


class _Response:
    def __init__(self, body=None, headers=None, status=200):
        self.body, self.headers, self.status = body, headers, status


class _WorkerEntrypoint:
    pass


_MISSING = object()
_saved = _MISSING
entry = None


def setUpModule():
    global _saved, entry
    _saved = sys.modules.get("workers", _MISSING)
    stub = types.ModuleType("workers")
    stub.Response, stub.WorkerEntrypoint = _Response, _WorkerEntrypoint
    sys.modules["workers"] = stub
    sys.modules.pop("quiz_app.entry", None)
    from quiz_app import entry as module

    entry = module


def tearDownModule():
    sys.modules.pop("quiz_app.entry", None)
    if _saved is _MISSING:
        sys.modules.pop("workers", None)
    else:
        sys.modules["workers"] = _saved


def _shim_worker_modules(mail=None) -> dict:
    """Stand-ins for the two modules that need the Workers runtime (``js``, ``pyodide``), so
    that ``Default._api`` can be built here: no outbound HTTP, and for email ``mail`` (a
    stand-in for the binding's send, or nothing). Returns what was there, for ``_restore``."""
    saved = {name: sys.modules.get(name, _MISSING) for name in ("quiz_app.worker_http", "quiz_app.worker_mail")}
    http = types.ModuleType("quiz_app.worker_http")
    http.worker_send = None
    post = types.ModuleType("quiz_app.worker_mail")
    post.worker_mail = lambda env: mail
    sys.modules.update({"quiz_app.worker_http": http, "quiz_app.worker_mail": post})
    return saved


def _restore(saved: dict) -> None:
    for name, module in saved.items():
        if module is _MISSING:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class ResponseMappingTest(unittest.TestCase):
    def test_204_has_an_empty_string_body_and_no_content_type(self):
        r = entry._response(204, None)
        self.assertEqual((r.status, r.body, r.headers), (204, "", None))

    def test_204_ignores_a_payload(self):
        r = entry._response(204, {"ignored": True})
        self.assertEqual((r.status, r.body, r.headers), (204, "", None))

    def test_json_payload_is_serialised_with_a_content_type(self):
        r = entry._response(200, {"a": 1})
        self.assertEqual((r.status, r.body), (200, '{"a": 1}'))
        self.assertEqual(r.headers, {"content-type": "application/json"})

    def test_missing_payload_on_other_statuses_is_also_empty(self):
        r = entry._response(404, None)
        self.assertEqual((r.status, r.body, r.headers), (404, "", None))

    def test_extra_headers_join_the_content_type(self):
        r = entry._response(200, {"a": 1}, {"cache-control": "public, max-age=60"})
        self.assertEqual(
            r.headers, {"content-type": "application/json", "cache-control": "public, max-age=60"}
        )

    def test_extra_headers_survive_an_empty_body(self):
        r = entry._response(404, None, {"allow": "GET"})
        self.assertEqual((r.status, r.body, r.headers), (404, "", {"allow": "GET"}))


class WorkerPostTest(unittest.IsolatedAsyncioTestCase):
    """The Worker's ``fetch`` shim, with ``js`` and ``pyodide.ffi`` stubbed: what it hands to
    ``fetch``, and how it reads the status, the request id and the body back."""

    async def asyncSetUp(self):
        self.saved = {name: sys.modules.get(name, _MISSING) for name in ("js", "pyodide", "pyodide.ffi")}
        self.sent = []

        class JsNull:  # what a JS null looks like over pyodide's FFI: not None
            def __str__(self):
                return "jsnull"

        class Headers:
            present = {"request-id": "req_42"}

            def has(self, name):
                return name in self.present

            def get(self, name):
                return self.present.get(name, JsNull())

        class FetchResponse:
            status = 200
            headers = Headers()

            async def text(self):
                return '{"ok": true}'

        async def fetch(url, init):
            self.sent.append((url, init))
            return FetchResponse()

        js = types.ModuleType("js")
        js.fetch = fetch
        js.Object = types.SimpleNamespace(fromEntries="fromEntries")
        js.AbortSignal = types.SimpleNamespace(timeout=lambda ms: ("signal", ms))
        ffi = types.ModuleType("pyodide.ffi")
        ffi.to_js = lambda value, dict_converter=None: {"converted_by": dict_converter, **value}
        sys.modules.update({"js": js, "pyodide": types.ModuleType("pyodide"), "pyodide.ffi": ffi})
        sys.modules.pop("quiz_app.worker_http", None)
        # import_module, not "from quiz_app import worker_http": that would hand back the module
        # still attached to the package from an earlier test, bound to that test's fetch stub.
        self.worker_http = importlib.import_module("quiz_app.worker_http")

    async def asyncTearDown(self):
        sys.modules.pop("quiz_app.worker_http", None)
        for name, module in self.saved.items():
            if module is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    async def test_posts_headers_and_body_with_a_timeout_and_reads_the_reply(self):
        got = await self.worker_http.worker_send(
            "POST", "https://api.example/v1/messages", {"x-api-key": "k"}, '{"a": 1}', 25.0
        )
        [(url, init)] = self.sent
        self.assertEqual(url, "https://api.example/v1/messages")
        self.assertEqual(init, {
            "converted_by": "fromEntries", "method": "POST", "headers": {"x-api-key": "k"},
            "body": '{"a": 1}', "signal": ("signal", 25_000),
        })
        self.assertEqual((got.status, got.headers, got.text), (200, {"request-id": "req_42"}, '{"ok": true}'))

    async def test_its_own_timeout_is_told_apart_from_any_other_failure(self):
        class JsError(Exception):
            """What ``fetch`` rejects with, whatever went wrong."""

        async def fetch(url, init):
            raise JsError("the operation failed")

        aborted = types.SimpleNamespace(aborted=True, reason=types.SimpleNamespace(name="TimeoutError"))
        for signal, raised in ((aborted, TimeoutError), (types.SimpleNamespace(aborted=False), JsError)):
            with self.subTest(raised=raised.__name__):
                self.worker_http.fetch = fetch
                self.worker_http.AbortSignal = types.SimpleNamespace(timeout=lambda ms: signal)
                with self.assertRaises(raised):
                    await self.worker_http.worker_send("POST", "https://api.example/v1/messages", {}, "{}", 1.0)

    async def test_a_get_sends_no_body(self):
        await self.worker_http.worker_send("GET", "https://management.example/budget", {"authorization": "b"},
                                           None, 10.0)
        [(_, init)] = self.sent
        self.assertEqual((init["method"], "body" in init), ("GET", False))


class UrllibSendTest(unittest.IsolatedAsyncioTestCase):
    """The local server's transport, against a socket on this machine: nothing leaves it."""

    async def test_its_own_timeout_is_told_apart_from_a_refused_connection(self):
        import socket

        from quiz_app.transport import urllib_send

        listening = socket.create_server(("127.0.0.1", 0))     # takes the connection and never replies
        self.addCleanup(listening.close)
        url = f"http://127.0.0.1:{listening.getsockname()[1]}/"
        with self.assertRaises(TimeoutError):
            await urllib_send("POST", url, {}, "{}", 0.05)
        listening.close()
        with self.assertRaises(OSError) as refused:
            await urllib_send("POST", url, {}, "{}", 5.0)
        self.assertNotIsInstance(refused.exception, TimeoutError)


class FetchTest(unittest.IsolatedAsyncioTestCase):
    """``Default.fetch`` end to end over the SQLite stand-in: which requests it reads a
    body from. Deleting a set may name the revision it read, so DELETE is one of them."""

    ADMIN = "admin@example.com"

    async def asyncSetUp(self):
        sys.path.insert(0, str(BACKEND / "test"))
        from helpers import fresh_db, sample_import

        self.sample_import = sample_import
        # The outbound-HTTP and email shims need the Workers runtime; nothing here sends anything.
        self.saved = _shim_worker_modules()

        class Access:
            async def getIdentity(self):
                return types.SimpleNamespace(email=FetchTest.ADMIN)

        self.worker = entry.Default()
        self.worker.env = types.SimpleNamespace(DB=fresh_db(), ADMIN_EMAILS=self.ADMIN)
        self.worker.ctx = types.SimpleNamespace(access=Access())

    async def asyncTearDown(self):
        _restore(self.saved)

    async def send(self, method: str, path: str, body=None):
        class Request:
            url = f"https://akshayprabhakant.com/quiz/api{path}"

            async def text(self):
                return "" if body is None else json.dumps(body)

        Request.method = method
        response = await self.worker.fetch(Request())
        return response.status, json.loads(response.body) if response.body else None

    async def test_a_delete_reads_its_body_so_a_stale_revision_is_refused(self):
        _, made = await self.send("POST", "/admin/sets", self.sample_import())
        path = f"/admin/sets/{made['id']}"
        await self.send("POST", f"{path}/publish")  # the set moves on to revision 2

        status, body = await self.send("DELETE", path, {"revision": 1})
        self.assertEqual((status, body["code"]), (409, "stale_revision"))
        self.assertEqual((await self.send("GET", path))[0], 200)

        self.assertEqual(await self.send("DELETE", path, {"revision": 2}), (204, None))
        self.assertEqual((await self.send("GET", path))[0], 404)

    async def test_a_delete_with_no_body_still_deletes(self):
        _, made = await self.send("POST", "/admin/sets", self.sample_import())
        self.assertEqual(await self.send("DELETE", f"/admin/sets/{made['id']}"), (204, None))

    async def test_a_get_never_reads_a_body(self):
        class Request:
            method = "GET"
            url = "https://akshayprabhakant.com/quiz/api/me"

            async def text(self):
                raise AssertionError("a GET's body was read")

        self.assertEqual((await self.worker.fetch(Request())).status, 200)


class BackgroundMarkingTest(unittest.IsolatedAsyncioTestCase):
    """How the Worker's two handlers start marking (ADR 0030), over the SQLite stand-in and
    the real backend: ``fetch`` hands a submit's head start to ``ctx.waitUntil`` and
    responds, and ``scheduled`` runs one sweep. ``ctx`` here is a recording stand-in for the
    runtime's context: it shows what the handler hands over, not that Cloudflare keeps an
    invocation alive for it or fires a trigger.

    No evaluator is configured, so no model is called: a marking run that reaches an
    answer shows by the reason it leaves on it."""

    ADMIN = "admin@example.com"

    async def asyncSetUp(self):
        sys.path.insert(0, str(BACKEND / "test"))
        from helpers import fresh_db
        from test_evaluation import FIRST, written_set

        from quiz_app.clock import SystemClock
        from quiz_app.d1.authoring import D1QuizAuthoring

        self.sent: list[dict] = []
        self.saved = _shim_worker_modules(mail=self.stand_in_mail)

        class Access:
            async def getIdentity(self):
                return types.SimpleNamespace(email=BackgroundMarkingTest.ADMIN)

        self.db = fresh_db()
        self.handed: list = []
        self.worker = entry.Default()
        # OUTBOUND_MAIL as the live Worker's config states it: this deployment sends.
        self.worker.env = types.SimpleNamespace(DB=self.db, ADMIN_EMAILS=self.ADMIN, OUTBOUND_MAIL="on")
        self.worker.ctx = types.SimpleNamespace(access=Access(), waitUntil=self.handed.append)
        await self.send("GET", "/me")
        clock = SystemClock()
        sid = await D1QuizAuthoring(self.db, clock).create_set(written_set(FIRST), self.ADMIN, clock.now_ms())
        await self.send("POST", f"/admin/sets/{sid}/publish")
        _, session = await self.send("POST", f"/sets/{sid}/attempts")
        self.aid = session["attempt"]["id"]
        [written] = [q for q in session["questions"] if q["kind"] == "subjective"]
        await self.send("PUT", f"/attempts/{self.aid}/answers/{written['id']}", {"text": "Each has its own space."})

    async def asyncTearDown(self):
        for work in self.handed:
            work.close()
        _restore(self.saved)

    async def send(self, method: str, path: str, body=None):
        class Request:
            url = f"https://akshayprabhakant.com/quiz/api{path}"

            async def text(self):
                return "" if body is None else json.dumps(body)

        Request.method = method
        response = await self.worker.fetch(Request())
        return response.status, json.loads(response.body) if response.body else None

    async def stand_in_mail(self, message: dict) -> str:
        """A STAND-IN for the ``send_email`` binding's send: it records the message and
        sends nothing."""
        self.sent.append(message)
        return "<stand-in-message-id>"

    async def mark(self) -> dict:
        row = await self.db.prepare(
            "SELECT status, reason, claim, next_try_at FROM attempt_text_marks WHERE attempt_id = ?").bind(self.aid).first()
        return dict(row)

    async def test_a_submit_responds_and_hands_its_marking_to_wait_until(self):
        status, body = await self.send("POST", f"/attempts/{self.aid}/submit")
        self.assertEqual((status, body), (200, {"attempt_id": self.aid, "status": "submitted"}))
        # The response is back and no marking run has touched the answer.
        self.assertEqual(await self.mark(), {"status": "awaiting", "reason": None, "claim": None, "next_try_at": None})
        [work] = self.handed
        self.assertTrue(asyncio.iscoroutine(work))
        await work                                     # what the runtime does with it
        self.handed.clear()
        after = await self.mark()
        self.assertEqual((after["status"], after["reason"], after["claim"]),
                         ("awaiting", "no evaluator configured", None))

    async def test_no_other_request_hands_anything_over(self):
        await self.send("GET", "/attempts")
        await self.send("GET", "/admin/evaluators")
        self.assertEqual(self.handed, [])

    async def test_a_runtime_that_refuses_the_work_does_not_fail_the_submit_and_the_sweep_does_it(self):
        refused = []

        def wait_until(work):
            refused.append(work)
            raise RuntimeError("stand-in for a context that will not take the work")

        self.worker.ctx.waitUntil = wait_until
        status, _ = await self.send("POST", f"/attempts/{self.aid}/submit")
        self.assertEqual(status, 200)
        [work] = refused
        self.assertIsNone(work.cr_frame)               # closed: it will never run, and never warn
        self.assertEqual((await self.mark())["reason"], None)
        # The trigger's handler, called as the runtime calls it, with nobody signed in.
        self.worker.ctx = types.SimpleNamespace()
        await self.worker.scheduled(types.SimpleNamespace(cron="* * * * *", scheduledTime=0), self.worker.env, None)
        self.assertEqual((await self.mark())["reason"], "no evaluator configured")

    async def test_without_a_context_marking_runs_before_the_response(self):
        del self.worker.ctx
        api = self.worker._api(after=self.worker._after_response())
        from quiz_app.auth import Identity

        status, _ = await api.handle("POST", f"/quiz/api/attempts/{self.aid}/submit", None, Identity(self.ADMIN))
        self.assertEqual(status, 200)
        self.assertEqual((await self.mark())["reason"], "no evaluator configured")

    async def test_the_scheduled_handler_with_nothing_due_reads_twice_and_writes_nothing(self):
        sys.path.insert(0, str(BACKEND / "test"))
        from test_marking_parallel import CountingD1

        counted = CountingD1(self.db)
        self.worker.env = types.SimpleNamespace(DB=counted, ADMIN_EMAILS=self.ADMIN, OUTBOUND_MAIL="on")
        before = self.db._conn.total_changes
        await self.worker.scheduled(types.SimpleNamespace(cron="* * * * *"), self.worker.env, self.worker.ctx)
        # Marking's one read, and the alerts' one (ADR 0033).
        self.assertEqual((counted.subrequests, self.db._conn.total_changes - before), (2, 0))
        self.assertEqual((self.handed, self.sent), ([], []))

    async def test_the_scheduled_handler_sends_an_alert_through_the_binding_it_is_given(self):
        # The wiring only: the handler's sweep is followed by the alerts, and their email
        # goes to the send the Worker made from its binding (here the stand-in, which sends
        # nothing). When and to whom an alert goes is test_alerts' subject.
        await self.send("POST", f"/attempts/{self.aid}/submit")
        await self.handed.pop()                        # the head start: no evaluator, so the answer waits
        await self.db.prepare(                         # as if the scheduled runs had seen it waiting for the whole wait
            "INSERT INTO marking_alerts (attempt_id, kind, noticed_at, seen_at) VALUES (?, 'paused', 0, 0)"
        ).bind(self.aid).run()
        self.worker.ctx = types.SimpleNamespace()
        await self.worker.scheduled(types.SimpleNamespace(cron="* * * * *", scheduledTime=0), self.worker.env, None)
        [message] = self.sent
        self.assertEqual((message["to"], message["from"]["email"]), (self.ADMIN, "quiz-alerts@akshayprabhakant.com"))
        row = await self.db.prepare("SELECT mail, message_id FROM marking_alerts WHERE attempt_id = ?").bind(self.aid).first()
        self.assertEqual(dict(row), {"mail": "accepted", "message_id": "<stand-in-message-id>"})


class WorkerMailTest(unittest.IsolatedAsyncioTestCase):
    """The ``send_email`` binding's shim, with ``js`` and ``pyodide.ffi`` stubbed: what it
    hands the binding and what it reads back. Nothing is sent."""

    async def asyncSetUp(self):
        self.saved = {name: sys.modules.get(name, _MISSING)
                      for name in ("js", "pyodide", "pyodide.ffi", "quiz_app.worker_mail")}
        js = types.ModuleType("js")
        js.Object = types.SimpleNamespace(fromEntries="fromEntries")
        ffi = types.ModuleType("pyodide.ffi")
        ffi.to_js = lambda value, dict_converter=None: {"converted_by": dict_converter, **value}
        sys.modules.update({"js": js, "pyodide": types.ModuleType("pyodide"), "pyodide.ffi": ffi})
        sys.modules.pop("quiz_app.worker_mail", None)
        self.worker_mail = importlib.import_module("quiz_app.worker_mail").worker_mail

    async def asyncTearDown(self):
        for name, module in self.saved.items():
            if module is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    async def test_no_binding_means_no_sender(self):
        self.assertIsNone(self.worker_mail(types.SimpleNamespace()))

    async def test_it_hands_the_binding_a_converted_message_and_returns_the_message_id(self):
        handed = []

        class Binding:
            async def send(self, message):
                handed.append(message)
                return types.SimpleNamespace(messageId="<abc@akshayprabhakant.com>")

        send = self.worker_mail(types.SimpleNamespace(EMAIL=Binding()))
        got = await send({"from": {"email": "quiz-alerts@akshayprabhakant.com", "name": "The Quiz Room"},
                          "to": "admin@example.com", "subject": "s", "html": "<p>h</p>", "text": "t"})
        self.assertEqual(got, "<abc@akshayprabhakant.com>")
        self.assertEqual(handed, [{
            "converted_by": "fromEntries",
            "from": {"email": "quiz-alerts@akshayprabhakant.com", "name": "The Quiz Room"},
            "to": "admin@example.com", "subject": "s", "html": "<p>h</p>", "text": "t",
        }])

    async def test_a_refusal_by_the_binding_reaches_the_caller(self):
        class Binding:
            async def send(self, message):
                raise RuntimeError("E_SENDER_NOT_VERIFIED")

        with self.assertRaises(RuntimeError):
            await self.worker_mail(types.SimpleNamespace(EMAIL=Binding()))({"to": "admin@example.com"})


if __name__ == "__main__":
    unittest.main()
