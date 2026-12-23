"""The Worker entrypoint's response mapping, with the ``workers`` runtime module stubbed.

``workers`` exists only on Cloudflare, so a recording stub stands in for it.

Run:  python3 test/test_entry.py
"""

from __future__ import annotations

import contextlib
import importlib
import io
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


def _stub_worker_mail(worker_mail):
    """Put a stand-in for ``quiz_app.worker_mail`` (Worker-only) in place; returns what was there."""
    saved = sys.modules.get("quiz_app.worker_mail", _MISSING)
    shim = types.ModuleType("quiz_app.worker_mail")
    shim.worker_mail = worker_mail
    sys.modules["quiz_app.worker_mail"] = shim
    return saved


def _restore_worker_mail(saved):
    if saved is _MISSING:
        sys.modules.pop("quiz_app.worker_mail", None)
    else:
        sys.modules["quiz_app.worker_mail"] = saved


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

    async def test_a_get_sends_no_body(self):
        await self.worker_http.worker_send("GET", "https://management.example/budget", {"authorization": "b"},
                                           None, 10.0)
        [(_, init)] = self.sent
        self.assertEqual((init["method"], "body" in init), ("GET", False))


class FetchTest(unittest.IsolatedAsyncioTestCase):
    """``Default.fetch`` end to end over the SQLite stand-in: which requests it reads a
    body from. Deleting a set may name the revision it read, so DELETE is one of them."""

    ADMIN = "admin@example.com"

    async def asyncSetUp(self):
        sys.path.insert(0, str(BACKEND / "test"))
        from helpers import fresh_db, sample_import

        self.sample_import = sample_import
        # The outbound-HTTP and mail shims need the Workers runtime; nothing here sends anything.
        self.saved = sys.modules.get("quiz_app.worker_http", _MISSING)
        shim = types.ModuleType("quiz_app.worker_http")
        shim.worker_send = None
        sys.modules["quiz_app.worker_http"] = shim
        self.saved_mail = _stub_worker_mail(lambda env: None)

        class Access:
            async def getIdentity(self):
                return types.SimpleNamespace(email=FetchTest.ADMIN)

        self.worker = entry.Default()
        self.worker.env = types.SimpleNamespace(DB=fresh_db(), ADMIN_EMAILS=self.ADMIN)
        self.worker.ctx = types.SimpleNamespace(access=Access())

    async def asyncTearDown(self):
        if self.saved is _MISSING:
            sys.modules.pop("quiz_app.worker_http", None)
        else:
            sys.modules["quiz_app.worker_http"] = self.saved
        _restore_worker_mail(self.saved_mail)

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

    async def test_the_admin_page_is_told_whether_the_worker_has_its_mail_binding(self):
        """``fetch`` hands the API the binding's sender and no request ever calls it: it only
        lets the scheduled test's state say when the Worker has nothing to send with."""
        status, body = await self.send("GET", "/admin/test-alert")
        self.assertEqual((status, body["scheduled"]["state"]), (200, "waiting"))
        self.assertIn("no email binding", body["scheduled"]["error"])

        async def send(message):
            raise AssertionError("a request must never send")

        _stub_worker_mail(lambda env: send if env is self.worker.env else None)  # tearDown restores
        status, body = await self.send("GET", "/admin/test-alert")
        self.assertEqual((status, body["scheduled"]["state"]), (200, "not_run"))
        self.assertEqual((await self.send("POST", "/admin/test-alert", {}))[0], 404)


class ScheduledTest(unittest.IsolatedAsyncioTestCase):
    """``Default.scheduled``, the cron trigger's handler, over the SQLite stand-in: it sends
    the one scheduled test alert through the mail binding, to the address in the
    ``ADMIN_EMAILS`` secret, and a later tick sends nothing. The binding is a stand-in
    that records the message and sends nothing."""

    ADMIN = "admin@example.com"

    async def asyncSetUp(self):
        sys.path.insert(0, str(BACKEND / "test"))
        from helpers import fresh_db

        self.sent = []

        async def send(message):
            self.sent.append(message)
            return "<id@akshayprabhakant.com>"

        self.saved_mail = _stub_worker_mail(lambda env: send)
        self.worker = entry.Default()
        self.worker.env = types.SimpleNamespace(DB=fresh_db(), ADMIN_EMAILS=self.ADMIN)
        self.controller = types.SimpleNamespace(cron="*/5 * * * *", scheduledTime=1_798_011_000_000)

    async def asyncTearDown(self):
        _restore_worker_mail(self.saved_mail)

    async def tick(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            await self.worker.scheduled(self.controller, self.worker.env, None)
        return out.getvalue()

    async def test_the_first_tick_sends_to_the_admin_secrets_address_and_the_next_sends_nothing(self):
        logged = await self.tick()
        [message] = self.sent
        self.assertEqual(message["to"], self.ADMIN)
        self.assertIn("Sent automatically by the scheduled job", message["text"])
        self.assertNotIn(self.ADMIN, logged)
        self.assertEqual(json.loads(logged)["outcome"], "accepted")

        self.assertEqual(await self.tick(), "")
        self.assertEqual(len(self.sent), 1)

    async def test_a_worker_without_the_binding_sends_nothing_and_uses_nothing_up(self):
        _stub_worker_mail(lambda env: None)
        self.assertEqual(json.loads(await self.tick())["outcome"], "waiting")
        rows = (await self.worker.env.DB.prepare("SELECT * FROM scheduled_test_alert").all()).results
        self.assertEqual((self.sent, rows), ([], []))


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
