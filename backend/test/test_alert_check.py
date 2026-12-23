"""The test alert (ADR 0027): who may send it, to whom, what it says, and that the
scheduled one goes out once and never again.

The real backend in one process: the real ``Api``, services and repository over SQLite.
The only stand-in is the mail binding, a recorder that **sends nothing**. So these tests
show the route's access rules, the one-shot logic and what the message says; they are
not proof that email works. That proof is a send by the deployed Worker.

Run:  python3 test/test_alert_check.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "test"))

from helpers import FlakyConnection, fresh_db  # noqa: E402

from quiz_app.auth import Identity  # noqa: E402
from quiz_app.clock import FakeClock  # noqa: E402
from quiz_app.composition import build_alert_check, build_api  # noqa: E402
from quiz_app.mail import SENDER, failure_text, new_send_id  # noqa: E402
from quiz_app.mail_templates import ADMIN_URL, test_alert  # noqa: E402

test_alert.__test__ = False  # the message builder, not a test

ADMIN = Identity("admin@example.com")
ALICE = Identity("alice@example.com")
START = 1_798_011_000_000  # 2026-12-23 07:30:00 UTC
AT = "2026-12-23 13:00:00 IST"
P = "/quiz/api/admin/test-alert"


class Outbox:
    """Stands in for the ``send_email`` binding: records each message and sends nothing."""

    def __init__(self):
        self.messages: list[dict] = []
        self.refuse_with: BaseException | None = None

    async def __call__(self, message: dict) -> str:
        self.messages.append(message)
        if self.refuse_with is not None:
            raise self.refuse_with
        return f"<message-{len(self.messages)}@akshayprabhakant.com>"


class Refused(Exception):
    """An error shaped like the binding's: a JavaScript ``Error`` with a ``code`` and a ``message``."""

    def __init__(self, code: str, message: str):
        super().__init__(f"Error: {message}")
        self.code, self.message = code, message


def ids(*values):
    """A send id maker that hands out ``values`` in order, then ``NEXT0001``, ``NEXT0002`` and so on."""
    left, later = list(values), iter(range(1, 10_000))
    return lambda: left.pop(0) if left else f"NEXT{next(later):04d}"


class Case(unittest.IsolatedAsyncioTestCase):
    ADMINS = [ADMIN.email]

    async def asyncSetUp(self):
        self.db = fresh_db()
        self.clock = FakeClock(START)
        self.outbox = Outbox()
        self.logged: list[str] = []
        self.api = build_api(self.db, self.ADMINS, self.clock, mail=self.outbox,
                             new_id=ids("AAAA1111", "BBBB2222", "CCCC3333"))

    def job(self, admins=None, mail="outbox", db=None, new_id=None):
        """The scheduled job as the Worker builds it on each tick: a fresh service over the same database."""
        return build_alert_check(
            self.db if db is None else db, self.ADMINS if admins is None else admins, self.clock,
            mail=self.outbox if mail == "outbox" else mail, log=self.logged.append,
            new_id=new_id or ids("5C4ED001", "5C4ED002", "5C4ED003"),
        )

    async def state(self, ident=ADMIN):
        status, body = await self.api.handle("GET", P, None, ident)
        self.assertEqual(status, 200, body)
        return body["scheduled"]

    async def row(self):
        return await self.db.prepare("SELECT * FROM scheduled_test_alert").all()


class ButtonTest(Case):
    async def test_an_admin_gets_it_at_their_own_address_and_is_told_what_cloudflare_said(self):
        status, body = await self.api.handle("POST", P, None, ADMIN)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"sent": {
            "send_id": "AAAA1111", "path": "button", "at": START, "to": ADMIN.email, "accepted": True,
            "message_id": "<message-1@akshayprabhakant.com>", "error": None,
        }})
        [message] = self.outbox.messages
        self.assertEqual(message["to"], ADMIN.email)
        self.assertEqual(message["from"], {"email": "quiz-alerts@akshayprabhakant.com", "name": "The Quiz Room"})

    async def test_the_email_states_the_id_path_and_time_the_page_is_told(self):
        _, body = await self.api.handle("POST", P, None, ADMIN)
        [message] = self.outbox.messages
        self.assertEqual(message["subject"], "Test alert from your live quiz app · AAAA1111")
        for part in (message["html"], message["text"]):
            self.assertIn("You clicked Send test alert", part)
            self.assertIn(AT, part)
            self.assertIn(body["sent"]["send_id"], part)

    async def test_the_recipient_is_never_taken_from_the_request(self):
        for body in ({"to": "someone-else@example.com"}, {"email": "someone-else@example.com"},
                     ["someone-else@example.com"], "someone-else@example.com"):
            status, answer = await self.api.handle("POST", P, body, ADMIN)
            self.assertEqual((status, answer["sent"]["to"]), (200, ADMIN.email), body)
        self.assertEqual({m["to"] for m in self.outbox.messages}, {ADMIN.email})
        for message in self.outbox.messages:
            self.assertNotIn("someone-else", json.dumps(message))

    async def test_every_press_is_its_own_send_with_its_own_id(self):
        first = (await self.api.handle("POST", P, None, ADMIN))[1]["sent"]["send_id"]
        second = (await self.api.handle("POST", P, None, ADMIN))[1]["sent"]["send_id"]
        self.assertEqual((first, second), ("AAAA1111", "BBBB2222"))
        self.assertEqual(len(self.outbox.messages), 2)

    async def test_a_solver_is_refused_as_on_every_admin_route_and_nothing_is_sent(self):
        for method in ("GET", "POST"):
            self.assertEqual(await self.api.handle(method, P, None, ALICE), (403, {"error": "admin only"}))
        self.assertEqual(self.outbox.messages, [])

    async def test_a_signed_out_caller_is_refused_and_nothing_is_sent(self):
        for method in ("GET", "POST"):
            self.assertEqual(await self.api.handle(method, P, None, None), (401, {"error": "sign-in required"}))
        self.assertEqual(self.outbox.messages, [])

    async def test_a_refused_send_is_answered_with_its_exact_failure(self):
        self.outbox.refuse_with = Refused("E_SENDER_NOT_VERIFIED", "email from quiz-alerts@akshayprabhakant.com not allowed")
        status, body = await self.api.handle("POST", P, None, ADMIN)
        self.assertEqual(status, 200)
        self.assertEqual(body["sent"], {
            "send_id": "AAAA1111", "path": "button", "at": START, "to": ADMIN.email, "accepted": False,
            "message_id": None,
            "error": "E_SENDER_NOT_VERIFIED: email from quiz-alerts@akshayprabhakant.com not allowed",
        })

    async def test_without_an_email_binding_the_answer_says_so(self):
        api = build_api(self.db, self.ADMINS, self.clock, mail=None)
        _, body = await api.handle("POST", P, None, ADMIN)
        self.assertEqual((body["sent"]["accepted"], body["sent"]["error"]),
                         (False, "this server has no email binding, so it cannot send"))

    async def test_the_button_does_not_touch_the_scheduled_test(self):
        await self.api.handle("POST", P, None, ADMIN)
        self.assertEqual((await self.state())["state"], "not_run")
        self.assertEqual((await self.row()).results, [])


class ScheduledTest(Case):
    async def test_before_any_tick_it_has_not_run(self):
        self.assertEqual(await self.state(), {"state": "not_run", "send_id": None, "path": "schedule",
                                              "at": None, "message_id": None, "error": None})

    async def test_the_first_tick_sends_one_email_to_the_admin_secrets_address(self):
        self.assertEqual(await self.job().run_scheduled(), "accepted")
        [message] = self.outbox.messages
        self.assertEqual(message["to"], ADMIN.email)
        self.assertEqual(message["from"], SENDER)
        self.assertEqual(message["subject"], "Test alert from your live quiz app · 5C4ED001")
        for part in (message["html"], message["text"]):
            self.assertIn("Sent automatically by the scheduled job", part)
            self.assertIn("5C4ED001", part)
            self.assertIn(AT, part)

    async def test_the_page_is_told_the_same_id_and_time_the_email_states(self):
        await self.job().run_scheduled()
        self.assertEqual(await self.state(), {
            "state": "accepted", "send_id": "5C4ED001", "path": "schedule", "at": START,
            "message_id": "<message-1@akshayprabhakant.com>", "error": None,
        })

    async def test_no_later_tick_sends_again(self):
        await self.job().run_scheduled()
        for _ in range(5):
            self.clock.advance(5 * 60_000)
            self.assertEqual(await self.job().run_scheduled(), "done-before")
        self.assertEqual(len(self.outbox.messages), 1)

    async def test_a_redeploy_does_not_send_again(self):
        """A deploy starts a new Worker over the same database: the row is what it finds."""
        await self.job().run_scheduled()
        fresh_outbox = Outbox()
        self.assertEqual(await self.job(mail=fresh_outbox).run_scheduled(), "done-before")
        self.assertEqual(fresh_outbox.messages, [])

    async def test_a_failed_send_is_recorded_with_its_exact_text_and_is_not_retried(self):
        self.outbox.refuse_with = Refused("E_EMAIL_SENDING_NOT_READY", "onboarding in progress")
        self.assertEqual(await self.job().run_scheduled(), "failed")
        self.assertEqual(await self.state(), {
            "state": "failed", "send_id": "5C4ED001", "path": "schedule", "at": START, "message_id": None,
            "error": "E_EMAIL_SENDING_NOT_READY: onboarding in progress",
        })
        self.outbox.refuse_with = None  # even once sending would work again
        self.clock.advance(5 * 60_000)
        self.assertEqual(await self.job().run_scheduled(), "done-before")
        self.assertEqual(len(self.outbox.messages), 1)
        self.assertEqual((await self.state())["state"], "failed")

    async def test_two_ticks_at_once_send_one_email(self):
        """Both read "never claimed" before either claims: only the one whose insert made the row sends."""
        first, second = self.job(), self.job()
        self.assertIsNone(await first._runs.get())
        self.assertIsNone(await second._runs.get())
        self.assertTrue(await first._runs.claim("5C4ED001", START))
        self.assertFalse(await second._runs.claim("5C4ED002", START))
        rows = (await self.row()).results
        self.assertEqual([(r["id"], r["send_id"]) for r in rows], [(1, "5C4ED001")])

    async def test_a_tick_that_loses_the_claim_sends_nothing(self):
        class Raced:
            """The repository as a tick sees it when another tick claims between its read and its claim."""

            async def get(self):
                return None

            async def claim(self, send_id, now_ms):
                return False

        job = self.job()
        job._runs = Raced()
        self.assertEqual(await job.run_scheduled(), "claimed-by-another-tick")
        self.assertEqual(self.outbox.messages, [])

    async def test_a_send_cut_off_before_its_outcome_is_recorded_shows_as_started_and_is_not_repeated(self):
        import sqlite3

        conn = sqlite3.connect(":memory:", factory=FlakyConnection)
        db = fresh_db(conn)
        api = build_api(db, self.ADMINS, self.clock, mail=self.outbox)
        conn.arm(3)  # the read, the claim, then the write of the outcome fails
        with self.assertRaises(RuntimeError):
            await self.job(db=db).run_scheduled()
        conn.disarm()
        self.assertEqual(len(self.outbox.messages), 1)  # the send itself went out
        _, body = await api.handle("GET", P, None, ADMIN)
        self.assertEqual(body["scheduled"], {"state": "started", "send_id": "5C4ED001", "path": "schedule",
                                             "at": START, "message_id": None, "error": None})
        self.assertEqual(json.loads(self.logged[-1])["outcome"], "accepted")  # the log still has it
        self.assertEqual(await self.job(db=db).run_scheduled(), "done-before")
        self.assertEqual(len(self.outbox.messages), 1)

    async def test_a_recorded_outcome_is_never_rewritten(self):
        job = self.job()
        await job.run_scheduled()
        await job._runs.finish("failed", START + 1, None, "late")
        self.assertEqual((await self.state())["state"], "accepted")

    async def test_the_log_never_carries_the_address(self):
        self.outbox.refuse_with = Refused("E_RECIPIENT_NOT_ALLOWED", f"email to {ADMIN.email} not allowed")
        await self.job().run_scheduled()
        [line] = self.logged
        self.assertNotIn(ADMIN.email, line)
        self.assertEqual(json.loads(line), {
            "event": "scheduled_test_alert", "outcome": "failed", "send_id": "5C4ED001",
            "error": "E_RECIPIENT_NOT_ALLOWED: email to <recipient> not allowed",
        })
        # the admin page still gets the exact text
        self.assertEqual((await self.state())["error"], f"E_RECIPIENT_NOT_ALLOWED: email to {ADMIN.email} not allowed")

    async def test_the_table_can_hold_one_row_only(self):
        await self.job().run_scheduled()
        with self.assertRaises(Exception):
            await self.db.prepare(
                "INSERT INTO scheduled_test_alert (id, send_id, started_at) VALUES (2, 'X', 1)"
            ).run()

    async def test_only_an_admin_reads_the_state(self):
        await self.job().run_scheduled()
        self.assertEqual(await self.api.handle("GET", P, None, ALICE), (403, {"error": "admin only"}))


class NoSingleRecipientTest(Case):
    """ADMIN_EMAILS with no address, or more than one: the job does not guess a recipient."""

    async def check(self, admins, count):
        why = f"ADMIN_EMAILS holds {count} addresses; the scheduled test alert is sent only when it holds exactly one"
        self.assertEqual(await self.job(admins=admins).run_scheduled(), "waiting")
        self.assertEqual(self.outbox.messages, [])
        self.assertEqual((await self.row()).results, [])  # the one test is not used up
        self.assertEqual(json.loads(self.logged[-1]), {"event": "scheduled_test_alert", "outcome": "waiting", "error": why})
        return why

    async def test_two_admin_addresses_send_nothing_and_the_page_says_why(self):
        admins = [ADMIN.email, "second@example.com"]
        why = await self.check(admins, 2)
        api = build_api(self.db, admins, self.clock, mail=self.outbox)
        _, body = await api.handle("GET", P, None, ADMIN)
        self.assertEqual((body["scheduled"]["state"], body["scheduled"]["error"]), ("waiting", why))

    async def test_no_admin_address_sends_nothing(self):
        await self.check([], 0)

    async def test_it_sends_once_the_secret_holds_exactly_one(self):
        await self.check([ADMIN.email, "second@example.com"], 2)
        self.assertEqual(await self.job(admins=[ADMIN.email]).run_scheduled(), "accepted")
        self.assertEqual([m["to"] for m in self.outbox.messages], [ADMIN.email])

    async def test_without_an_email_binding_it_waits_and_uses_nothing_up(self):
        self.assertEqual(await self.job(mail=None).run_scheduled(), "waiting")
        self.assertEqual((await self.row()).results, [])
        api = build_api(self.db, self.ADMINS, self.clock, mail=None)
        _, body = await api.handle("GET", P, None, ADMIN)
        self.assertEqual((body["scheduled"]["state"], body["scheduled"]["error"]),
                         ("waiting", "this server has no email binding, so it cannot send"))


class MessageTest(unittest.TestCase):
    """What the Jinja templates render: the HTML email, its plain-text alternative, its subject."""

    def message(self, path="button", send_id="4F9A2C7E"):
        return test_alert("admin@example.com", path, START, send_id)

    def test_it_has_an_html_body_and_a_plain_text_alternative(self):
        message = self.message()
        self.assertEqual(set(message), {"from", "to", "subject", "html", "text"})
        self.assertTrue(message["html"].startswith("<!DOCTYPE html>"))
        self.assertNotIn("<", message["text"].replace("<recipient>", ""))

    def test_the_subject_is_one_line(self):
        for path in ("button", "schedule"):
            subject = self.message(path)["subject"]
            self.assertNotIn("\n", subject)
            self.assertEqual(subject, subject.strip())

    def test_the_plain_text_is_the_heading_three_facts_and_the_admin_link(self):
        for path, how in (("button", "You clicked Send test alert"),
                          ("schedule", "Sent automatically by the scheduled job")):
            lines = [line.strip() for line in self.message(path)["text"].splitlines() if line.strip(" -=")]
            self.assertEqual(lines, [
                "THE QUIZ ROOM", "Your quiz app can email you", f"How:      {how}", f"Time:     {AT}",
                "Send id:  4F9A2C7E", "Open the admin page:", ADMIN_URL, "Sent by The Quiz Room",
            ])

    def test_the_html_shows_the_same_content_as_the_plain_text(self):
        from html.parser import HTMLParser

        class Shown(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_body, self.texts = False, []

            def handle_starttag(self, tag, attrs):
                self.in_body = self.in_body or tag == "body"

            def handle_data(self, data):
                if self.in_body and data.strip():
                    self.texts.append(data.strip())

        for path, how in (("button", "You clicked Send test alert"),
                          ("schedule", "Sent automatically by the scheduled job")):
            shown = Shown()
            shown.feed(self.message(path)["html"])
            self.assertEqual(shown.texts, [
                f"{how}, {AT}",  # the preheader: the inbox preview line
                "The Quiz Room", "Your quiz app can email you", "How", how, "Time", AT,
                "Send id", "4F9A2C7E", "Open the admin page", "Sent by The Quiz Room",
            ])

    def test_no_internal_word_reaches_the_reader(self):
        for path in ("button", "schedule"):
            message = self.message(path)
            for part in ("subject", "html", "text"):
                self.assertNotRegex(message[part].lower(), r"worker|probe|path")

    def test_html_values_are_escaped_and_plain_text_ones_are_not(self):
        message = self.message(send_id='<b>&"X')
        self.assertIn("&lt;b&gt;&amp;&#34;X", message["html"])
        self.assertNotIn('<b>&"X', message["html"])
        self.assertIn('<b>&"X', message["text"])

    def test_the_button_leads_to_the_admin_page(self):
        message = self.message()
        self.assertIn(f'<a href="{ADMIN_URL}"', message["html"])
        self.assertIn(ADMIN_URL, message["text"])

    def test_it_depends_on_nothing_remote(self):
        """No image, stylesheet, script or font is loaded: the one URL is the button's link."""
        html = self.message()["html"]
        for needle in ("<img", "<link", "<script", "@import", "url(", "src="):
            self.assertNotIn(needle, html)
        self.assertEqual(html.count("http"), 1)

    def test_every_colour_and_font_is_inline_for_clients_that_drop_the_style_block(self):
        html = self.message()["html"]
        without_style = html[:html.index("<style>")] + html[html.index("</style>"):]
        for needle in ("#EEF1F8", "#0F1220", "#3A4BD8", "3px double", "Georgia", "monospace", 'role="presentation"'):
            self.assertIn(needle, without_style)
        self.assertNotIn("<div class=\"qr-name qr-ink\" style=\"\"", without_style)

    def test_it_carries_a_dark_scheme_and_a_phone_layout(self):
        html = self.message()["html"]
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn("max-width: 480px", html)
        self.assertIn('name="color-scheme" content="light dark"', html)

    def test_the_recipient_is_not_written_into_the_message_body(self):
        message = self.message()
        self.assertNotIn("admin@example.com", message["html"] + message["text"] + message["subject"])

    def test_a_missing_value_is_an_error_not_a_blank(self):
        from jinja2 import UndefinedError

        from quiz_app import mail_templates

        with self.assertRaises(UndefinedError):
            mail_templates._TEST_ALERT["html"].render(path="button", sent_at=AT, admin_url=ADMIN_URL, subject="s")


class FailureTextTest(unittest.TestCase):
    def test_a_binding_error_reads_as_its_code_and_message(self):
        self.assertEqual(failure_text(Refused("E_DAILY_LIMIT_EXCEEDED", "daily limit reached")),
                         "E_DAILY_LIMIT_EXCEEDED: daily limit reached")

    def test_any_other_error_reads_as_its_class_and_text(self):
        self.assertEqual(failure_text(RuntimeError("binding gone")), "RuntimeError: binding gone")

    def test_a_missing_code_over_the_ffi_is_not_shown_as_text(self):
        class JsNull:
            def __str__(self):
                return "jsnull"

        error = Refused("x", "boom")
        error.code = JsNull()
        self.assertEqual(failure_text(error), "Refused: boom")

    def test_a_send_id_is_eight_upper_case_hex_characters(self):
        made = {new_send_id() for _ in range(50)}
        self.assertEqual(len(made), 50)
        for send_id in made:
            self.assertRegex(send_id, r"^[0-9A-F]{8}$")


if __name__ == "__main__":
    unittest.main()
