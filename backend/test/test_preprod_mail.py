"""Pre-prod sends no email (ADR 0036): the proof that can be had before anything is deployed.

Pre-prod's database is a copy of the live one, and the Worker's every-minute job emails the
taker of a quiz whose marking has stopped. So a pre-prod Worker that could send would email
the people in the copy. Two things stop it, and this file holds both:

* **the Worker's own gate** (``mail.sender_for``): the binding's send is made only where the
  ``OUTBOUND_MAIL`` var reads exactly ``on``. ``backend/wrangler.jsonc`` says ``on`` for the
  live Worker and ``off`` in ``env.preprod``;
* **the binding** in ``env.preprod``: its only allowed destination is an address at
  ``preprod.invalid``, a name that can never be delivered to (RFC 2606).

The Worker tests run the real entrypoint, the real ``worker_mail`` shim, the real backend and
a real SQLite database, with the vars **read from wrangler.jsonc itself**, so a change to that
file is a change to what these tests run. An alert is made due for takers under three kinds
of address, and the stand-in for the binding must be handed nothing.

TWO THINGS HERE ARE STAND-INS, AND NEITHER SENDS ANYTHING:

* **the mail binding** is ``RecordingBinding``: it stands where ``env.EMAIL`` does and only
  records what it is handed;
* **the Workers runtime** (``workers``, ``js``, ``pyodide``) is stubbed, as in ``test_entry``.

What this cannot show: that Cloudflare refuses a recipient outside the binding's list. That
is Cloudflare's documented behaviour (``E_RECIPIENT_NOT_ALLOWED``) and no test here reaches
it, because the gate stops every message before the binding.

Every address is an ``example.com`` one or a placeholder.

Run:  uv run python test/test_preprod_mail.py
"""

from __future__ import annotations

import importlib
import json
import sys
import types
import unittest

import helpers  # noqa: F401  (sys.path)

from helpers import BACKEND, fresh_db  # noqa: E402

CONFIG = BACKEND / "wrangler.jsonc"
UNDELIVERABLE = "@preprod.invalid"
SENDER = "quiz-alerts@akshayprabhakant.com"

ADMIN = "owner@example.com"
#: The takers an alert is made due for: the owner, whose address a copy keeps; a person's
#: real address, as a row holds it between a copy's import and its rewrite, or after someone
#: signs in on pre-prod; and a placeholder, as every other copied row holds.
TAKERS = (ADMIN, "ada@example.com", "taker-7@preprod.invalid")

_MISSING = object()
_saved_workers = _MISSING
entry = None


def read_jsonc(path) -> dict:
    """A wrangler config as data: JSON with ``//`` and ``/* */`` comments, which are skipped
    only outside strings (a route pattern ends in ``/*``)."""
    text, out, i, in_string = path.read_text(), [], 0, False
    while i < len(text):
        ch, pair = text[i], text[i:i + 2]
        if in_string:
            out.append(text[i:i + 2] if ch == "\\" else ch)
            i += 2 if ch == "\\" else 1
            in_string = ch != '"'
        elif pair == "//":
            i = text.find("\n", i) if "\n" in text[i:] else len(text)
        elif pair == "/*":
            i = text.index("*/", i) + 2
        else:
            out.append(ch)
            in_string = ch == '"'
            i += 1
    return json.loads("".join(out))


def setUpModule():
    global _saved_workers, entry
    _saved_workers = sys.modules.get("workers", _MISSING)
    stub = types.ModuleType("workers")

    class Response:
        def __init__(self, body=None, headers=None, status=200):
            self.body, self.headers, self.status = body, headers, status

    stub.Response, stub.WorkerEntrypoint = Response, type("WorkerEntrypoint", (), {})
    sys.modules["workers"] = stub
    sys.modules.pop("quiz_app.entry", None)
    entry = importlib.import_module("quiz_app.entry")


def tearDownModule():
    sys.modules.pop("quiz_app.entry", None)
    if _saved_workers is _MISSING:
        sys.modules.pop("workers", None)
    else:
        sys.modules["workers"] = _saved_workers


class RecordingBinding:
    """A STAND-IN for the ``send_email`` binding ``env.EMAIL``: it records each message it is
    handed and sends nothing."""

    def __init__(self):
        self.handed: list[dict] = []

    async def send(self, message):
        self.handed.append(message)
        return types.SimpleNamespace(messageId="<stand-in@example.com>")


# -- what wrangler.jsonc says ------------------------------------------------------------

class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.live = read_jsonc(CONFIG)
        self.preprod = self.live["env"]["preprod"]

    def test_the_live_worker_says_it_sends_and_pre_prod_says_it_does_not(self):
        self.assertEqual(self.live["vars"]["OUTBOUND_MAIL"], "on")
        self.assertEqual(self.preprod["vars"]["OUTBOUND_MAIL"], "off")

    def test_pre_prod_states_every_var_the_live_worker_has(self):
        # Vars are not inherited: one left out would simply be missing in pre-prod.
        self.assertEqual(set(self.preprod["vars"]), set(self.live["vars"]))

    def test_pre_prods_binding_may_send_to_no_address_that_exists(self):
        [binding] = self.preprod["send_email"]
        self.assertEqual(binding["name"], "EMAIL")
        self.assertNotIn("destination_address", binding)
        allowed = binding["allowed_destination_addresses"]
        self.assertTrue(allowed)
        for address in allowed:
            self.assertTrue(address.endswith(UNDELIVERABLE), f"{address} is an address mail could reach")

    def test_the_live_binding_is_what_it_was(self):
        self.assertEqual(self.live["send_email"], [{"name": "EMAIL", "allowed_sender_addresses": [SENDER]}])

    def test_the_every_minute_job_is_the_only_trigger_in_either_place(self):
        self.assertEqual(self.live["triggers"], {"crons": ["* * * * *"]})
        self.assertEqual(self.preprod["triggers"], {"crons": ["* * * * *"]})


# -- the gate ----------------------------------------------------------------------------

class SenderForTest(unittest.TestCase):
    def setUp(self):
        from quiz_app.mail import sender_for

        self.sender_for = sender_for
        self.asked = 0

    def binding_send(self):
        self.asked += 1
        return "the binding's send"

    def test_only_the_exact_word_on_gives_the_bindings_send(self):
        self.assertEqual(self.sender_for("on", self.binding_send), "the binding's send")
        self.assertEqual(self.asked, 1)

    def test_anything_else_gives_no_sender_and_never_touches_the_binding(self):
        for setting in (None, "", "off", "ON", "On", " on", "on ", "on\n", "true", "1", "yes", "owner", "anyone"):
            with self.subTest(setting=setting):
                self.assertIsNone(self.sender_for(setting, self.binding_send))
        self.assertEqual(self.asked, 0)


# -- the Worker, with each deployment's vars ----------------------------------------------

class DeploymentCase(unittest.IsolatedAsyncioTestCase):
    """The Worker entrypoint over SQLite, with an alert due for each of ``TAKERS``. ``vars``
    are the deployment's, as wrangler.jsonc states them."""

    def vars(self) -> dict:
        raise NotImplementedError

    async def asyncSetUp(self):
        from test_evaluation import FIRST, written_set

        from quiz_app.clock import SystemClock
        from quiz_app.d1.authoring import D1QuizAuthoring

        self.saved = {name: sys.modules.get(name, _MISSING)
                      for name in ("js", "pyodide", "pyodide.ffi", "quiz_app.worker_mail", "quiz_app.worker_http")}
        js = types.ModuleType("js")
        js.Object = types.SimpleNamespace(fromEntries="fromEntries")
        ffi = types.ModuleType("pyodide.ffi")
        ffi.to_js = lambda value, dict_converter=None: dict(value)
        http = types.ModuleType("quiz_app.worker_http")
        http.worker_send = None                         # no outbound HTTP: no evaluator is set up
        sys.modules.update({"js": js, "pyodide": types.ModuleType("pyodide"), "pyodide.ffi": ffi,
                            "quiz_app.worker_http": http})
        sys.modules.pop("quiz_app.worker_mail", None)   # the real shim, over the stubbed runtime

        self.binding = RecordingBinding()
        self.db = fresh_db()
        self.handed: list = []
        self.who = ADMIN
        case = self

        class Access:
            async def getIdentity(self):
                return types.SimpleNamespace(email=case.who)

        self.worker = entry.Default()
        self.worker.env = types.SimpleNamespace(DB=self.db, ADMIN_EMAILS=ADMIN, EMAIL=self.binding, **self.vars())
        self.worker.ctx = types.SimpleNamespace(access=Access(), waitUntil=self.handed.append)

        await self.send("GET", "/me")
        clock = SystemClock()
        sid = await D1QuizAuthoring(self.db, clock).create_set(written_set(FIRST), ADMIN, clock.now_ms())
        await self.send("POST", f"/admin/sets/{sid}/publish")
        self.attempts: dict[str, str] = {}
        for taker in TAKERS:
            self.who = taker
            await self.send("GET", "/me")
            _, session = await self.send("POST", f"/sets/{sid}/attempts")
            aid = session["attempt"]["id"]
            [written] = [q for q in session["questions"] if q["kind"] == "subjective"]
            await self.send("PUT", f"/attempts/{aid}/answers/{written['id']}", {"text": "Each has its own space."})
            await self.send("POST", f"/attempts/{aid}/submit")
            await self.handed.pop()                     # the head start: no evaluator, so the answer waits
            await self.db.prepare(                      # as if the scheduled runs had seen it waiting for the whole wait
                "INSERT INTO marking_alerts (attempt_id, kind, noticed_at, seen_at) VALUES (?, 'paused', 0, 0)"
            ).bind(aid).run()
            self.attempts[taker] = aid

    async def asyncTearDown(self):
        for work in self.handed:
            work.close()
        for name, module in self.saved.items():
            if module is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    async def send(self, method: str, path: str, body=None):
        class Request:
            url = f"https://preprod.akshayprabhakant.com/quiz/api{path}"

            async def text(self):
                return "" if body is None else json.dumps(body)

        Request.method = method
        response = await self.worker.fetch(Request())
        return response.status, json.loads(response.body) if response.body else None

    async def every_minute_job(self, runs: int = 3):
        """The cron trigger's handler, as the runtime calls it. A run raises two alerts at
        most, so three runs raise all of ``TAKERS``'s."""
        self.worker.ctx = types.SimpleNamespace()
        for _ in range(runs):
            await self.worker.scheduled(types.SimpleNamespace(cron="* * * * *", scheduledTime=0), self.worker.env, None)

    async def alerts(self) -> dict[str, tuple]:
        """Each taker's alert: whether it was raised, and what its email came to."""
        rows = (await self.db.prepare(
            "SELECT a.user_email, al.raised_at, al.mail FROM marking_alerts al JOIN attempts a ON a.id = al.attempt_id"
        ).all()).results
        return {row["user_email"]: (row["raised_at"] is not None, row["mail"]) for row in rows}


class PreprodSendsNothingTest(DeploymentCase):
    def vars(self) -> dict:
        return read_jsonc(CONFIG)["env"]["preprod"]["vars"]

    async def test_alerts_due_for_the_owner_a_real_address_and_a_placeholder_hand_the_binding_nothing(self):
        await self.every_minute_job()
        self.assertEqual(self.binding.handed, [])
        # Each alert was raised all the same, with "none" for its email: no send was tried.
        # A send that was tried and refused would read "failed", one that went out "accepted".
        self.assertEqual(await self.alerts(), {taker: (True, "none") for taker in TAKERS})

    async def test_the_taker_still_sees_the_banner(self):
        await self.every_minute_job()
        case = self

        class Access:
            async def getIdentity(self):
                return types.SimpleNamespace(email=case.who)

        self.worker.ctx = types.SimpleNamespace(access=Access(), waitUntil=self.handed.append)
        self.who = "ada@example.com"
        status, body = await self.send("GET", "/alerts")
        self.assertEqual(status, 200)
        self.assertEqual([alert["attempt_id"] for alert in body["alerts"]], [self.attempts["ada@example.com"]])
        self.assertEqual(self.binding.handed, [])

    async def test_no_request_a_person_makes_hands_the_binding_anything(self):
        # Every request of the setup has been made by now: sign-in, publishing, starting,
        # answering and submitting a quiz, and each submit's marking head start.
        self.assertEqual(self.binding.handed, [])

    async def test_a_pre_prod_worker_whose_var_went_missing_still_sends_nothing(self):
        del self.worker.env.OUTBOUND_MAIL
        await self.every_minute_job()
        self.assertEqual(self.binding.handed, [])
        self.assertEqual(await self.alerts(), {taker: (True, "none") for taker in TAKERS})


class LiveSendsTest(DeploymentCase):
    """The same alerts with the live Worker's vars. It is here to show that the case above
    can fail: with ``on`` the very same run hands the binding one message for each taker."""

    def vars(self) -> dict:
        return read_jsonc(CONFIG)["vars"]

    async def test_with_the_live_vars_each_alert_is_handed_to_the_binding_for_its_own_taker(self):
        await self.every_minute_job()
        self.assertEqual(sorted(message["to"] for message in self.binding.handed), sorted(TAKERS))
        self.assertEqual({message["from"]["email"] for message in self.binding.handed}, {SENDER})
        self.assertEqual(await self.alerts(), {taker: (True, "accepted") for taker in TAKERS})


if __name__ == "__main__":
    unittest.main()
