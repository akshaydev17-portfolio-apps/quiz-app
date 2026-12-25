"""Alerts to a quiz's taker (ADR 0033): one email and one banner per quiz and kind of problem,
when marking has stopped before it finished the quiz or an answer of it couldn't be marked.

The backend is the real one, in this process, over a real SQLite database: the same ``Api``,
services, templates and SQL the Worker runs, with nothing of the store mocked. Time is the
app's clock, moved a minute at a time with one scheduled run at each (``minutes``), as in
``test_marking_recovery``.

TWO THINGS HERE ARE STAND-INS, AND NEITHER SENDS OR CALLS ANYTHING:

* **the evaluator** is ``StandInEndpoint`` (``test_marking_parallel``): every outage, unusable
  reply and mark below is a reply the test scripted. No model, no key, no network;
* **the mail binding** is ``StandInMail``: it stands where the Worker's ``send_email``
  binding does and only records the messages it is handed. No email leaves this process.
  Its "accepted", "refused" and "no answer" are scripted too, in the shapes the binding
  gives them, so nothing here shows that Cloudflare accepts or delivers a message.

Every address is an ``example.com`` one.

Run:  uv run python test/test_alerts.py  (it needs Jinja)
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import helpers  # noqa: F401  (sys.path)

from helpers import MIGRATIONS  # noqa: E402
from test_evaluation import ADMIN, ADMIN_ONLY_KEYS, _keys  # noqa: E402
from test_mail import Refused, shown  # noqa: E402
from test_marking_parallel import CountingD1, FileCase, taker  # noqa: E402
from test_marking_recovery import (  # noqa: E402
    MIN,
    NOT_A_VERDICT,
    OUTAGE,
    GoneD1,
    RecoveryCase,
    always,
    rate_limited,
    works,
)

from quiz_app.composition import build_api
from quiz_app.d1.alerts import D1AlertRepository
from quiz_app.d1.evaluations import D1EvaluationRepository
from quiz_app.d1.sqlite_binding import SqliteD1
from quiz_app.mail import SENDER
from quiz_app.rubric import MAX_CALL_CHARS
from quiz_app.services.alerts import ALERT_SUBREQUESTS, RECHECK_REASONS, STOPPED_REASONS, AlertSettings
from quiz_app.services.evaluation import SWEEP_SUBREQUESTS, EvaluationSettings

RESULTS = "https://akshayprabhakant.com/quiz/results?attempt="
WAIT = AlertSettings().wait_ms // MIN
#: The scheduled run that tells the taker of a quiz whose problem was first seen at minute 1.
TOLD = 1 + WAIT

#: The quiz these tests publish, as the app names it (``test_evaluation.written_set``).
TOPIC, QUIZ = "RAG", "Embeddings and vector space \u00b7 Set 1"

PAUSED_BODY = ("AI marking stopped before it finished your quiz. Your answers are saved, and they'll be marked "
               "automatically when it resumes.")
COULD_NOT_BODY = ("AI marking couldn't mark every answer in your quiz. Your answers are saved, and you can retry "
                  "marking from your results where that's possible.")


class StandInMail:
    """A STAND-IN for the Worker's ``send_email`` binding, not a mail service: it records each
    message it is handed and sends nothing. ``behave`` scripts what the binding would answer:
    by default the message is "accepted" and gets an id."""

    def __init__(self, behave=None):
        self.sent: list[dict] = []
        self.behave = behave or self.accept
        self.cancelled = 0

    def accept(self, message: dict) -> str:
        return f"<stand-in-{len(self.sent)}@example.com>"

    async def hang(self, message: dict) -> str:
        """The binding never answers."""
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        raise AssertionError("unreachable")

    async def __call__(self, message: dict) -> str:
        self.sent.append(message)
        answer = self.behave(message)
        if asyncio.iscoroutine(answer):
            answer = await answer
        if isinstance(answer, BaseException):
            raise answer
        return answer


def refuse(message: dict) -> Exception:
    """The binding refuses the message, as it does one over the account's daily quota."""
    return Refused("E_DAILY_LIMIT_EXCEEDED", f"daily sending limit reached for {message['to']}")


def attempt_of(message: dict) -> str:
    """The attempt a message's button opens."""
    [link] = set(re.findall(re.escape(RESULTS) + r"([0-9a-f]+)", message["html"] + message["text"]))
    return link


class AlertCase(RecoveryCase):
    """``RecoveryCase`` with a stand-in mail binding, and the readings these tests end on."""

    alert_settings = AlertSettings()

    async def asyncSetUp(self):
        self.mail: StandInMail | None = StandInMail()
        await super().asyncSetUp()

    def invocation(self, db=None, sleep=None, after=None):
        return build_api(
            db or self.db, [ADMIN.email], self.clock, cipher=self.cipher, providers=self.providers(),
            send=self.send, settings=self.settings, log=self.logs.append, sleep=sleep or self.wait_for_slot,
            after=after, mail=self.mail, alert_settings=self.alert_settings,
        )

    async def follow(self, minutes: int) -> list[int]:
        """Let ``minutes`` pass, and return the minutes at which an email was handed over."""
        told = []
        for minute in range(1, minutes + 1):
            before = len(self.mail.sent)
            await self.minutes(1)
            told += [minute] * (len(self.mail.sent) - before)
        return told

    async def banners(self, who=None) -> list[dict]:
        return (await self.ok(self.invocation(), "GET", "/alerts", ident=who or taker(0)))["alerts"]

    def dismiss(self, aid: str, kind: str, who=None, status=200):
        return self.ok(self.invocation(), "POST", f"/attempts/{aid}/alerts/{kind}/dismiss", None, who or taker(0), status)

    async def alerts(self) -> list[tuple]:
        """Every alert row: (attempt, kind, raised?, what its email came to)."""
        return [(r["attempt_id"], r["kind"], r["raised_at"] is not None, r["mail"]) for r in await self.rows(
            "SELECT attempt_id, kind, raised_at, mail FROM marking_alerts ORDER BY noticed_at, attempt_id, kind")]

    async def too_long(self, answers: int, who=None, sid: int | None = None) -> str:
        """An attempt of ``answers`` written answers of which one is too long to send: that
        one "couldn't be marked" the moment the head start looks at it, with no call made."""
        who = who or taker(0)
        aid = await self.answer(sid or await self.publish(answers), who)
        await self.db.prepare(
            "UPDATE attempt_questions SET model_answer = ? WHERE id = "
            "(SELECT MAX(attempt_question_id) FROM attempt_text_answers WHERE attempt_id = ?)"
        ).bind("a" * (MAX_CALL_CHARS + 1), aid).run()
        await self.submit(aid, who, self.invocation(sleep=self.slot_wait))
        return aid

    def down_for(self, minutes: int, reply=OUTAGE):
        """The stand-in failing every call with ``reply`` for the next ``minutes`` of the
        app's clock, and well after that."""
        until = self.clock.now_ms() + minutes * MIN
        return lambda request: reply if self.clock.now_ms() < until else works(request)

    def assert_alert(self, message: dict, who, aid: str, eyebrow: str, heading: str, body: str, count_row: tuple,
                     subject: str, score: str, quiz: str = QUIZ) -> None:
        """One alert's email, whole: to whom, from whom, and every word a reader sees, in
        the HTML and in the plain-text alternative."""
        self.assertEqual(set(message), {"from", "to", "subject", "html", "text"})
        self.assertEqual((message["to"], message["from"]), (who.email, SENDER))
        self.assertEqual(message["subject"], subject.format(quiz=quiz))
        self.assertEqual(shown(message["html"]), [
            heading,                                    # the preview line a mail client shows
            "The Quiz Room", eyebrow, heading, body,
            "Quiz", f"{TOPIC} \u00b7 {quiz}", "Score so far", score, count_row[0], count_row[1],
            "See your results", "Sent by The Quiz Room",
        ])
        self.assertEqual(re.findall(r'<a href="([^"]+)"', message["html"]), [RESULTS + aid])
        text = message["text"]
        self.assertEqual(" ".join(text.split()), " ".join([
            "THE QUIZ ROOM", "=" * 42, eyebrow.upper(), heading, body,
            f"Quiz: {TOPIC} \u00b7 {quiz}", f"Score so far: {score}", f"{count_row[0]}: {count_row[1]}",
            "See your results:", RESULTS + aid, "-" * 42, "Sent by The Quiz Room",
        ]))
        self.assertTrue(text.endswith("Sent by The Quiz Room\n"))


# -- marking paused ----------------------------------------------------------------------

class PausedTest(AlertCase):
    async def test_an_outage_that_lasts_tells_the_taker_once_and_the_banner_goes_when_marking_resumes(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(3)
        self.assertEqual(await self.banners(), [])
        self.assertEqual(await self.follow(TOLD - 1), [])
        self.assertEqual(await self.banners(), [])              # the banner comes with the email, not before
        self.assertEqual(await self.follow(1), [1])             # the run at minute 16
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Marking paused", "3 of your answers aren't marked yet", PAUSED_BODY,
            ("Not marked", "3 written answers"), "Marking paused: {quiz}", "12 / 24")
        self.assertEqual(await self.alerts(), [(aid, "paused", True, "accepted")])
        self.assertEqual(await self.banners(), [
            {"attempt_id": aid, "kind": "paused", "quiz": QUIZ, "answers": 3}])
        # It goes on for a day: nothing more is sent, and the banner stays.
        self.assertEqual(await self.follow(24 * 60), [])
        self.assertEqual(len(await self.banners()), 1)
        # The provider is back. Marking resumes by itself, and the banner is gone with no write.
        self.first.answer = works
        await self.minutes(6 * 60)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        before = self.db._conn.total_changes
        self.assertEqual(await self.banners(), [])
        self.assertEqual(self.db._conn.total_changes, before)
        self.assertEqual((len(self.mail.sent), await self.alerts()), (1, [(aid, "paused", True, "accepted")]))

    async def test_one_answer_reads_in_the_singular(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(1)
        await self.minutes(TOLD)
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Marking paused", "1 of your answers isn't marked yet", PAUSED_BODY,
            ("Not marked", "1 written answer"), "Marking paused: {quiz}", "12 / 16")

    async def test_a_failure_that_clears_within_minutes_sends_nothing_and_shows_nothing(self):
        # Each is a pause shorter than the wait: an outage of seven minutes (the tries at 0, 1
        # and 3 fail, the fourth, at minute 7, works), and a provider that asks for ten
        # minutes and for fourteen.
        for hiccup, minutes, reply in (("three failures", 7, OUTAGE),
                                       ("retry-after 10 min", 10, rate_limited(600)),
                                       ("retry-after 14 min", 14, rate_limited(14 * 60))):
            with self.subTest(hiccup=hiccup):
                await self.asyncSetUp()
                await self.add_entry()
                self.first.answer = self.down_for(minutes, reply)
                aid = await self.take(3)
                self.assertEqual({status for status, _, _ in await self.state(aid)}, {"awaiting"})
                shown_at = []
                for minute in range(1, 61):
                    await self.minutes(1)
                    shown_at += [minute] * len(await self.banners())
                self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
                self.assertEqual((self.mail.sent, shown_at), ([], []))
                # What the runs had noticed is forgotten: the problem went away by itself.
                self.assertEqual(await self.alerts(), [])

    async def test_a_pause_as_long_as_the_wait_does_tell_the_taker(self):
        await self.add_entry()
        self.first.answer = self.down_for(WAIT + 2, rate_limited(WAIT * 60 + 120))
        aid = await self.take(2)
        self.assertEqual(await self.follow(60), [TOLD])
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)

    async def test_with_nothing_set_up_the_taker_is_told_marking_is_paused_in_the_same_words(self):
        aid = await self.take(2)                                # no key and no entry at all
        self.assertEqual({m["reason"] for m in await self.marks(aid)}, {"no evaluator configured"})
        self.assertEqual(await self.follow(3 * 60), [TOLD])
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Marking paused", "2 of your answers aren't marked yet", PAUSED_BODY,
            ("Not marked", "2 written answers"), "Marking paused: {quiz}", "12 / 20")
        self.assertEqual([b["kind"] for b in await self.banners()], ["paused"])
        await self.add_entry()                                  # the owner sets it up
        await self.minutes(2)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual((await self.banners(), len(self.mail.sent)), ([], 1))

    async def test_a_second_pause_in_the_same_quiz_sends_no_second_email(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(3)
        self.assertEqual(await self.follow(60), [TOLD])
        await self.dismiss(aid, "paused")
        # It works for one answer and then fails again, for hours.
        outage = always(OUTAGE)
        marked = []
        self.first.answer = lambda request: (marked.append(1) or works(request)) if not marked else outage(request)
        self.assertEqual(await self.follow(6 * 60), [])
        self.assertEqual(sorted(s for s, _, _ in await self.state(aid)), ["awaiting", "awaiting", "marked"])
        self.assertEqual((await self.alerts(), await self.banners()), ([(aid, "paused", True, "accepted")], []))

    async def test_three_quizzes_paused_together_are_told_two_a_minute(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        sid = await self.publish(1)
        aids = [await self.take(1, taker(n), sid) for n in range(3)]
        self.assertEqual(await self.follow(60), [TOLD, TOLD, TOLD + 1])
        self.assertEqual(sorted((m["to"], attempt_of(m)) for m in self.mail.sent),
                         sorted((taker(n).email, aid) for n, aid in enumerate(aids)))


class BetweenTriesTest(AlertCase):
    """The banner between the end of a wait and the scheduled run that tries again."""

    async def until_the_pause_has_ended(self, answers: int = 2) -> str:
        """A quiz whose taker has been told, eight seconds after its endpoint's pause ended
        and with no run since."""
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(answers)
        await self.minutes(TOLD)
        await self.pause_ends()
        return aid

    async def pause_ends(self) -> None:
        until = (await self.endpoint())["paused_until"]
        while self.clock.now_ms() + MIN < until:
            await self.minutes(1)
        self.clock.advance(until - self.clock.now_ms() + 8_000)

    async def shown(self) -> list[tuple]:
        before = self.db._conn.total_changes
        banners = await self.banners()
        self.assertEqual(self.db._conn.total_changes, before)
        return [(b["attempt_id"], b["kind"], b["answers"]) for b in banners]

    async def test_the_banner_stays_from_the_end_of_a_pause_until_marking_works_again(self):
        aid = await self.until_the_pause_has_ended()
        self.assertEqual(await self.shown(), [(aid, "paused", 2)])
        await self.sweep()                                      # tried again, and it fails again
        self.assertEqual(await self.shown(), [(aid, "paused", 2)])
        await self.pause_ends()
        self.assertEqual(await self.shown(), [(aid, "paused", 2)])
        self.first.answer = works
        await self.sweep()
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual((await self.shown(), len(self.mail.sent)), ([], 1))

    async def test_the_banner_stays_while_a_run_holds_the_answers_it_is_trying_again(self):
        aid = await self.until_the_pause_has_ended()
        now = self.clock.now_ms()
        held = await D1EvaluationRepository(self.db).claim("stand-in run", now, 12)
        self.assertEqual(len(held), 2)
        self.clock.advance(5_000)
        self.assertEqual(await self.shown(), [(aid, "paused", 2)])

    async def test_an_endpoint_that_answers_again_ends_the_banner_before_every_answer_is_marked(self):
        aid = await self.until_the_pause_has_ended()
        self.first.answer = always(NOT_A_VERDICT)
        await self.sweep()
        self.assertEqual({status for status, _, _ in await self.state(aid)}, {"awaiting"})
        self.assertEqual(await self.shown(), [])

    async def test_answers_woken_by_the_admin_end_the_banner_at_once(self):
        await self.until_the_pause_has_ended()
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": None, "input_price_per_mtok": entry["input_price_per_mtok"],
            "output_price_per_mtok": entry["output_price_per_mtok"]})
        self.assertEqual(await self.shown(), [])

    async def test_with_nothing_set_up_the_banner_stays_until_the_next_look_and_goes_when_it_is_set_up(self):
        aid = await self.take(2)
        await self.minutes(TOLD)
        [due] = {r["next_try_at"] for r in await self.rows("SELECT next_try_at FROM attempt_text_marks")}
        while self.clock.now_ms() + MIN < due:
            await self.minutes(1)
        self.clock.advance(due - self.clock.now_ms() + 8_000)
        self.assertEqual(await self.shown(), [(aid, "paused", 2)])
        await self.add_entry()
        self.assertEqual(await self.shown(), [])
        # Held by the run that is about to mark them: still gone.
        await D1EvaluationRepository(self.db).claim("stand-in run", self.clock.now_ms(), 12)
        self.assertEqual(await self.shown(), [])

    async def test_a_wait_that_ended_longer_ago_than_the_grace_shows_nothing(self):
        await self.until_the_pause_has_ended()
        self.clock.advance(self.alert_settings.grace_ms)
        self.assertEqual(await self.shown(), [])


class LimitReachedTest(AlertCase):
    settings = EvaluationSettings(user_daily=1, global_daily=1_000)

    async def test_a_reached_limit_tells_the_taker_marking_is_paused_in_the_same_words(self):
        await self.add_entry()
        first = await self.take(1)
        second = await self.take(1)
        self.assertEqual([m["reason"] for m in await self.marks(second)], ["daily limit per person reached"])
        self.assertEqual(await self.follow(60), [TOLD])
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), second, "Marking paused", "1 of your answers isn't marked yet", PAUSED_BODY,
            ("Not marked", "1 written answer"), "Marking paused: {quiz}", "12 / 16",
            quiz="Embeddings and vector space \u00b7 Set 2")
        self.assertEqual([(b["attempt_id"], b["kind"]) for b in await self.banners()], [(second, "paused")])
        self.assertEqual(await self.state(first), [("marked", 2, None)])
        # The next UTC day it is marked by itself, and the banner is gone.
        await self.minutes(2 * 60)
        self.assertEqual(await self.state(second), [("marked", 2, None)])
        self.assertEqual((await self.banners(), len(self.mail.sent)), ([], 1))


class SpendingCapOfZeroTest(AlertCase):
    """A monthly cap of 0 on the one evaluator is a cap of nothing, not "no cap" (that is an
    empty cap, ``null``). It is how marking can be made to stand still on purpose without a
    single model call: every call is priced above 0, so none fits under it."""

    async def set_cap(self, cap) -> dict:
        """The admin saves the entry's cap on the evaluators page, prices as they were."""
        [entry] = (await self.page())["entries"]
        page = await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": cap, "input_price_per_mtok": entry["input_price_per_mtok"],
            "output_price_per_mtok": entry["output_price_per_mtok"]})
        return page["entries"][0]

    async def test_a_cap_of_0_stops_marking_with_no_call_tells_the_taker_and_marking_resumes_when_it_is_lifted(self):
        await self.add_entry()
        capped = await self.set_cap(0)
        self.assertEqual((capped["monthly_cap_usd"], capped["usable"], capped["problem"]),
                         (0.0, False, "monthly cap reached"))
        aid = await self.take(2)
        self.assertEqual([m["reason"] for m in await self.marks(aid)], ["monthly cap reached"] * 2)
        written = [q for q in (await self.results(aid))["questions"] if q["kind"] == "subjective"]
        self.assertEqual([q["marking_status"] for q in written], ["limit_reached"] * 2)
        self.assertEqual(await self.follow(60), [TOLD])
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Marking paused", "2 of your answers aren't marked yet", PAUSED_BODY,
            ("Not marked", "2 written answers"), "Marking paused: {quiz}", "12 / 20")
        self.assertEqual([(b["attempt_id"], b["kind"], b["answers"]) for b in await self.banners()], [(aid, "paused", 2)])
        # An hour stopped, and the stand-in evaluator was never called.
        self.assertEqual(len(self.first.calls), 0)
        self.assertEqual(await self.rows("SELECT token FROM evaluation_calls"), [])

        # The cap is lifted (an empty cap is no cap). The next run marks both answers, with
        # one call each; the banner is gone by itself and no second email follows.
        self.assertEqual((await self.set_cap(None))["monthly_cap_usd"], None)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual(len(self.first.calls), 2)
        self.assertEqual(await self.follow(60), [])
        self.assertEqual((await self.banners(), len(self.mail.sent)), ([], 1))


# -- an answer couldn't be marked --------------------------------------------------------

class CouldNotBeMarkedTest(AlertCase):
    async def test_answers_failing_one_after_another_make_one_email_that_counts_them_all(self):
        # One answer is too long to send and fails at once. The other two get unusable
        # replies and fail at minute 6, after their third. One email, when the last has failed.
        await self.add_entry()
        self.first.answer = always(NOT_A_VERDICT)
        aid = await self.too_long(3)
        self.assertEqual((await self.standing(aid))[2:4], (2, 1))
        self.assertEqual(await self.follow(5), [])
        self.assertEqual((await self.standing(aid))[2:4], (2, 1))
        self.assertEqual(await self.banners(), [])
        self.assertEqual(await self.follow(1), [1])
        self.assertEqual((await self.standing(aid))[2:4], (0, 3))
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Couldn't be marked", "3 of your answers couldn't be marked", COULD_NOT_BODY,
            ("Couldn't be marked", "3 written answers"), "3 answers couldn't be marked: {quiz}", "12 / 24")
        self.assertEqual(await self.banners(), [
            {"attempt_id": aid, "kind": "could_not_be_marked", "quiz": QUIZ,
             "answers": 3}])
        self.assertEqual(await self.follow(24 * 60), [])
        self.assertEqual(await self.alerts(), [(aid, "could_not_be_marked", True, "accepted")])

    async def test_one_answer_reads_in_the_singular(self):
        await self.add_entry()
        aid = await self.too_long(2)
        self.assertEqual(await self.follow(60), [1])            # the other answer is marked: nothing to wait for
        [message] = self.mail.sent
        self.assert_alert(
            message, taker(0), aid, "Couldn't be marked", "1 of your answers couldn't be marked", COULD_NOT_BODY,
            ("Couldn't be marked", "1 written answer"), "1 answer couldn't be marked: {quiz}", "14 / 20")

    async def test_a_retry_that_fails_again_sends_no_second_email_and_the_banner_follows_the_answers(self):
        await self.add_entry()
        self.first.answer = always(NOT_A_VERDICT)
        aid = await self.take(2)
        self.assertEqual(await self.follow(30), [6])
        self.assertEqual([b["answers"] for b in await self.banners()], [2])
        # The taker retries both. While they are being tried again nothing "couldn't be
        # marked", so there is no banner; they fail again, and it is back. No second email.
        await self.ok(self.invocation(sleep=self.slot_wait), "POST", f"/attempts/{aid}/retry-marking", None, taker(0))
        self.assertEqual(await self.banners(), [])
        self.assertEqual(await self.follow(30), [])
        self.assertEqual([(b["kind"], b["answers"]) for b in await self.banners()], [("could_not_be_marked", 2)])
        # Retried again with the provider well: marked, and the banner is gone for good.
        self.first.answer = works
        await self.ok(self.invocation(sleep=self.slot_wait), "POST", f"/attempts/{aid}/retry-marking", None, taker(0))
        await self.minutes(2)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual((await self.banners(), len(self.mail.sent)), ([], 1))

    async def test_a_quiz_with_both_problems_gets_one_email_of_each_kind_and_never_more(self):
        # One answer is too long; the other two wait out an outage that lasts. After the wait
        # the taker is told both things, once each. When the provider is back its replies
        # are unusable, so those two fail as well: the count on the banner follows, and no
        # third email does.
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.too_long(3)
        self.assertEqual(await self.follow(60), [TOLD, TOLD])
        self.assertEqual(sorted((m["to"], m["subject"]) for m in self.mail.sent), [
            (taker(0).email, f"1 answer couldn't be marked: {QUIZ}"),
            (taker(0).email, f"Marking paused: {QUIZ}"),
        ])
        self.assertEqual({attempt_of(m) for m in self.mail.sent}, {aid})
        self.assertEqual(sorted((b["kind"], b["answers"]) for b in await self.banners()),
                         [("could_not_be_marked", 1), ("paused", 2)])
        self.first.answer = always(NOT_A_VERDICT)
        self.assertEqual(await self.follow(6 * 60), [])
        self.assertEqual((await self.standing(aid))[2:4], (0, 3))
        self.assertEqual([(b["kind"], b["answers"]) for b in await self.banners()], [("could_not_be_marked", 3)])
        self.assertEqual(await self.alerts(), [(aid, "could_not_be_marked", True, "accepted"), (aid, "paused", True, "accepted")])


# -- once only -----------------------------------------------------------------------------

class OnceOnlyTest(AlertCase):
    async def due(self, takers: int = 1) -> list[str]:
        """Quizzes whose alert the next scheduled run raises."""
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        sid = await self.publish(2)
        aids = [await self.take(2, taker(n), sid) for n in range(takers)]
        await self.minutes(TOLD - 1)
        self.assertEqual((self.mail.sent, await self.alerts()), ([], [(aid, "paused", False, None) for aid in sorted(aids)]))
        self.clock.advance(MIN)
        return aids

    async def test_two_scheduled_runs_at_once_send_one_email(self):
        [aid] = await self.due()
        await asyncio.gather(self.sweep(), self.sweep(), self.sweep())
        self.assertEqual([(m["to"], attempt_of(m)) for m in self.mail.sent], [(taker(0).email, aid)])
        self.assertEqual(await self.alerts(), [(aid, "paused", True, "accepted")])
        self.assertEqual(await self.follow(3 * 60), [])

    async def test_a_run_cut_off_after_the_claim_sends_nothing_later_and_the_banner_still_shows(self):
        # The runtime ends the invocation at the moment it would send: the alert is claimed,
        # nothing went out, and nothing is recorded. It is not known to the app whether the
        # message left, so no later run sends it.
        [aid] = await self.due()
        gone = GoneD1(self.db)

        def cut_off(message):
            gone.end()
            return asyncio.CancelledError("stand-in for an invocation the runtime ended")

        self.mail.behave = cut_off
        with self.assertRaises(asyncio.CancelledError):
            await self.sweep(gone)
        self.assertEqual(await self.alerts(), [(aid, "paused", True, None)])
        self.mail = StandInMail()
        self.assertEqual(await self.follow(24 * 60), [])
        self.assertEqual(await self.alerts(), [(aid, "paused", True, None)])
        self.assertEqual([b["attempt_id"] for b in await self.banners()], [aid])

    async def test_a_run_cut_off_after_the_send_does_not_send_again(self):
        [aid] = await self.due()
        gone = GoneD1(self.db)

        def sent_then_cut_off(message):
            gone.end()                                           # the message went; the run ends before it is recorded
            return "<stand-in-accepted@example.com>"

        self.mail.behave = sent_then_cut_off
        await self.sweep(gone)
        self.assertEqual((len(self.mail.sent), await self.alerts()), (1, [(aid, "paused", True, None)]))
        self.assertIn('{"event": "alert_error", "error_class": "RuntimeError"}', self.logs)
        self.mail.behave = self.mail.accept
        self.assertEqual(await self.follow(24 * 60), [])
        self.assertEqual(len(self.mail.sent), 1)

    async def test_a_refused_send_is_recorded_and_not_tried_again(self):
        [aid] = await self.due()
        self.mail.behave = refuse
        await self.sweep()
        [row] = await self.rows("SELECT mail, message_id, failure, mail_at FROM marking_alerts")
        self.assertEqual(row, {"mail": "failed", "message_id": None, "mail_at": self.clock.now_ms(),
                               "failure": f"E_DAILY_LIMIT_EXCEEDED: daily sending limit reached for {taker(0).email}"})
        self.mail.behave = self.mail.accept
        self.assertEqual(await self.follow(24 * 60), [])
        self.assertEqual(len(self.mail.sent), 1)                # the one that was refused
        # The banner needs no email.
        self.assertEqual([b["attempt_id"] for b in await self.banners()], [aid])
        # The log says what happened and to which kind, never to whom or why in the binding's words.
        self.assertIn('{"event": "alert_raised", "kind": "paused", "mail": "failed"}', self.logs)
        self.assertNotIn("example.com", "".join(self.logs))

    async def test_with_no_mail_binding_the_alert_is_raised_and_shown_without_an_email(self):
        [aid] = await self.due()
        self.mail = None
        await self.sweep()
        self.assertEqual(await self.alerts(), [(aid, "paused", True, "none")])
        self.assertEqual([b["attempt_id"] for b in await self.banners()], [aid])

    async def test_a_template_that_cannot_be_rendered_is_a_failed_email_and_nothing_else(self):
        await self.due()
        api = self.invocation(sleep=self.slot_wait)

        def broken(alert):
            raise ValueError("stand-in for a template that cannot be rendered")

        with patch("quiz_app.services.alerts._compose", broken):
            await api.sweep()
        [row] = await self.rows("SELECT mail, failure FROM marking_alerts")
        self.assertEqual(row, {"mail": "failed", "failure": "ValueError: stand-in for a template that cannot be rendered"})
        self.assertEqual(self.mail.sent, [])


class OverlappingClaimsTest(AlertCase):
    """The claim itself, sent from separate connections at the same moment."""

    open_db = FileCase.open_db
    at_the_same_moment = FileCase.at_the_same_moment

    async def test_of_claims_sent_at_the_same_moment_exactly_one_raises_each_alert(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        sid = await self.publish(1)
        aids = sorted([await self.take(1, taker(n), sid) for n in range(2)])
        await self.minutes(TOLD - 1)
        self.clock.advance(MIN)
        now, settings = self.clock.now_ms(), self.alert_settings

        def claim():
            async def job(db):
                repo = D1AlertRepository(db, STOPPED_REASONS, RECHECK_REASONS)
                return await repo.step(now, uuid4().hex, settings.wait_ms, settings.grace_ms, settings.per_run)
            return job

        raised = self.at_the_same_moment([claim() for _ in range(8)])
        self.assertEqual(sorted(len(r) for r in raised), [0] * 7 + [2])
        self.assertEqual(sorted(a.attempt_id for r in raised for a in r), aids)
        self.assertEqual(await self.alerts(), [(aid, "paused", True, None) for aid in aids])


# -- marking never waits for an email, and no email costs a model call -------------------------

class MarkingUnchangedTest(AlertCase):
    alert_settings = AlertSettings(send_timeout_s=0.05)

    async def outcome(self, mail, db_of=lambda db: db) -> dict:
        """One and the same course of events, with ``mail`` in the binding's place: an outage
        that lasts, a quiz that waits it out, one with an answer too long to send, the
        provider back. What marking stored at the end, and what the alerts came to."""
        await self.asyncSetUp()
        self.mail = mail
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        waiting = await self.take(3, taker(0))
        self.clock.advance(1_000)
        failed = await self.too_long(2, taker(1))
        slowest = 0.0
        for _ in range(40):
            self.clock.advance(MIN)
            began = time.monotonic()
            await self.sweep()
            slowest = max(slowest, time.monotonic() - began)
        self.first.answer = works
        await self.minutes(6 * 60)
        ledger = await self.rows(
            "SELECT outcome, http_status, trigger, reserved_micros, cost_micros, endpoint, created_at FROM evaluation_calls "
            "ORDER BY id")
        return {
            # By status: which of a quiz's questions is the long one differs from run to run.
            "marks": [sorted((m["status"], m["awarded"], m["reason"], m["tries"], m["failed_at"], m["next_try_at"])
                             for m in await self.marks(aid)) for aid in (waiting, failed)],
            "scores": await self.rows("SELECT score, max_score, status FROM attempts ORDER BY finished_at"),
            "ledger": ledger,
            "calls": (len(self.first.calls), len(self.second.calls)),
            "endpoint": await self.endpoint(),
            "alerts": sorted((kind, raised, mail) for _, kind, raised, mail in await self.alerts()),
            "slowest_run_s": slowest,
        }

    async def test_a_failing_a_hanging_and_a_missing_send_leave_marking_exactly_as_a_working_one_does(self):
        working = await self.outcome(StandInMail())
        self.assertEqual(working["alerts"], [("could_not_be_marked", True, "accepted"), ("paused", True, "accepted"),
                                             ("paused", True, "accepted")])
        self.assertEqual([[m[0] for m in marks] for marks in working["marks"]],
                         [["marked"] * 3, ["awaiting", "marked"]])
        self.assertGreater(len(working["ledger"]), 5)
        for name, mail, came_to in (
            ("refused", StandInMail(refuse), "failed"),
            ("no answer", (hanging := StandInMail()), "failed"),
            ("raises", StandInMail(lambda message: RuntimeError("stand-in for a binding that is gone")), "failed"),
            ("no binding", None, "none"),
        ):
            with self.subTest(send=name):
                if name == "no answer":
                    hanging.behave = hanging.hang
                got = await self.outcome(mail)
                for part in ("marks", "scores", "ledger", "calls", "endpoint"):
                    self.assertEqual(got[part], working[part], part)
                self.assertEqual(got["alerts"], [(kind, raised, came_to) for kind, raised, _ in working["alerts"]])
                # A run that sends is over within the send's own limit (here 0.05 s, 5 s in the Worker).
                self.assertLess(got["slowest_run_s"], 2.0)
        # The sends that never answered were given up on, each once: three alerts, three sends.
        self.assertEqual((len(hanging.sent), hanging.cancelled), (3, 3))
        self.assertEqual(AlertSettings().send_timeout_s, 5.0)

    async def test_a_send_that_never_answers_is_recorded_as_failed_with_how_long_it_was_given(self):
        await self.asyncSetUp()
        self.mail.behave = self.mail.hang
        await self.take(1)                                      # nothing set up: paused
        await self.minutes(TOLD)
        [row] = await self.rows("SELECT mail, failure FROM marking_alerts")
        self.assertEqual(row, {"mail": "failed", "failure": "no answer within 0.05 s"})

    async def test_the_alerts_make_no_model_call_and_touch_nothing_of_marking(self):
        # Everything the alerts' part of a run sends to the database, as SQL: it reads the
        # marks and writes only its own table.
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        await self.take(2)
        await self.minutes(TOLD - 1)
        self.clock.advance(MIN)
        calls = len(self.first.calls)
        sent = []

        class Reading:
            def prepare(_, sql):
                sent.append(sql)
                return self.db.prepare(sql)

            async def batch(_, statements):
                return await self.db.batch(statements)

        api = self.invocation(Reading(), sleep=self.slot_wait)
        self.assertEqual(await api._alerts.run(), 1)
        self.assertEqual((len(self.first.calls), len(self.mail.sent)), (calls, 1))
        writes = [sql for sql in sent if not sql.lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(writes), 5)                        # notice x2, forget, claim, record
        for sql in writes:
            self.assertRegex(sql, r"^(INSERT INTO|UPDATE|DELETE FROM) marking_alerts\b")
        for sql in sent:
            for table in ("evaluation_calls", "evaluator_keys", "evaluator_entries"):
                self.assertNotIn(table, sql)


# -- who is told -----------------------------------------------------------------------------

class RecipientTest(AlertCase):
    async def test_each_email_goes_to_the_taker_of_its_own_quiz_and_to_nobody_else(self):
        await self.add_entry()
        sid = await self.publish(2)
        fine = await self.take(2, taker(2), sid)                # marked before anything goes wrong
        mine = await self.take(2, ADMIN, sid)                   # the admin's own quiz, marked as well
        self.first.answer = always(OUTAGE)
        paused = {taker(n).email: await self.take(2, taker(n), sid) for n in (0, 1)}
        failed = await self.too_long(2, taker(3))
        await self.minutes(3 * 60)
        owners = {r["id"]: r["user_email"] for r in await self.rows("SELECT id, user_email FROM attempts")}
        self.assertEqual(sorted((m["to"], attempt_of(m)) for m in self.mail.sent), sorted(
            [(email, aid) for email, aid in paused.items()]
            + [(taker(3).email, failed), (taker(3).email, failed)]))    # its other answer waits: both kinds
        everyone = {ADMIN.email} | {taker(n).email for n in range(4)}
        for message in self.mail.sent:
            self.assertIsInstance(message["to"], str)
            self.assertEqual(message["to"], owners[attempt_of(message)])
            self.assertFalse({"cc", "bcc", "replyTo", "headers"} & set(message))
            # No address at all is written into a message, the reader's own included.
            for email in everyone:
                self.assertNotIn(email, message["subject"] + message["html"] + message["text"])
        self.assertFalse({ADMIN.email, taker(2).email} & {m["to"] for m in self.mail.sent})
        for aid in (fine, mine):
            self.assertNotIn(aid, [attempt_of(m) for m in self.mail.sent])

    async def test_an_admin_who_took_the_quiz_is_told_as_its_taker(self):
        self.first.answer = always(OUTAGE)
        await self.add_entry()
        aid = await self.take(1, ADMIN)
        await self.minutes(TOLD)
        self.assertEqual([(m["to"], attempt_of(m)) for m in self.mail.sent], [(ADMIN.email, aid)])

    async def test_a_banner_is_shown_to_the_quizs_taker_only_and_only_they_can_dismiss_it(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(2)
        await self.minutes(TOLD)
        self.assertEqual([b["attempt_id"] for b in await self.banners(taker(0))], [aid])
        for other in (taker(1), ADMIN):
            self.assertEqual(await self.banners(other), [])
            self.assertEqual(await self.dismiss(aid, "paused", other, status=404), {"error": "attempt not found"})
        self.assertEqual([b["attempt_id"] for b in await self.banners(taker(0))], [aid])
        await self.dismiss(aid, "nonsense", status=422)
        self.assertEqual(await self.dismiss(aid, "could_not_be_marked"), {"alerts": await self.banners()})  # none raised
        self.assertEqual(len(await self.banners()), 1)
        # Dismissed by its taker: gone, stored on the alert, and it stays gone.
        self.assertEqual(await self.dismiss(aid, "paused"), {"alerts": []})
        [row] = await self.rows("SELECT dismissed_at FROM marking_alerts")
        self.assertEqual(row["dismissed_at"], self.clock.now_ms())
        await self.minutes(60)
        self.assertEqual(await self.banners(), [])
        await self.dismiss(aid, "paused")                       # again: nothing changes
        self.assertEqual(await self.rows("SELECT dismissed_at FROM marking_alerts"), [row])

    async def test_the_banner_read_gives_a_taker_nothing_meant_for_admins_and_writes_nothing(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(2)
        await self.minutes(TOLD)
        before = self.db._conn.total_changes
        payload = await self.ok(self.invocation(), "GET", "/alerts", ident=taker(0))
        self.assertEqual(self.db._conn.total_changes, before)
        self.assertEqual(_keys(payload) & ADMIN_ONLY_KEYS, set())
        self.assertEqual(_keys(payload), {"alerts", "attempt_id", "kind", "quiz", "answers"})
        text = json.dumps(payload).replace(aid, "<attempt id>")
        for secret in ("provider", "stand-in-model", "503", "paused_until", "next_try", "raised", "mail", "example.com"):
            self.assertNotIn(secret, text)

    async def test_a_page_shows_three_banners_at_most_the_newest_first(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aids = []
        for _ in range(4):
            aids.append(await self.take(1))
            await self.minutes(1)
        await self.minutes(TOLD + 4)
        self.assertEqual(len(self.mail.sent), 4)
        self.assertEqual([b["attempt_id"] for b in await self.banners()], aids[:0:-1])


# -- what an email says about itself: nothing ----------------------------------------------------

class WordsTest(AlertCase):
    async def test_no_email_says_anything_about_itself_or_carries_an_id(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.too_long(3)
        await self.minutes(TOLD)
        self.assertEqual(len(self.mail.sent), 2)                # one of each kind
        about_itself = re.compile(
            r"\b(tests?|testing|stand-?in|sample|demo|example|automated|automatic message|do not reply|no-?reply|"
            r"this (e-?mail|message|alert|notification)|you are receiving|you received|because you|unsubscribe|"
            r"sent (at|on|to|because)|message id|send id|attempt|id|ref(erence)?|ticket|debug|note)\b", re.IGNORECASE)
        for message in self.mail.sent:
            link = RESULTS + aid
            for part in (message["subject"], "\n".join(shown(message["html"])), message["text"].replace(link, "")):
                self.assertIsNone(about_itself.search(part), part)
                # No id: the attempt's is in the button's address and nowhere a reader sees.
                self.assertNotIn(aid, part)
                self.assertIsNone(re.search(r"\b[0-9a-f]{8,}\b|\d{5,}", part), part)
            # The link is the one place the attempt is named: once in the HTML, once in the text.
            self.assertEqual((message["html"].count(aid), message["text"].count(aid)), (1, 1))
            self.assertEqual(message["text"].count(link), 1)
            # No time, no address, nothing about marking's insides.
            for needle in ("UTC", "IST", "2023", "provider", "model answer", "503", "retry-after", "@"):
                self.assertNotIn(needle, message["subject"] + "\n".join(shown(message["html"])) + message["text"])

    async def test_the_plain_text_alternative_says_what_the_html_says(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        await self.too_long(3)
        await self.minutes(TOLD)
        for message in self.mail.sent:
            self.assertTrue(message["text"].strip())
            seen = shown(message["html"])[1:]                   # after the preview line
            flat = " ".join(message["text"].split()).lower()
            for words in seen:
                self.assertIn(words.lower(), flat, words)

    async def test_a_quiz_name_with_markup_in_it_is_shown_as_text(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        sid = await self.publish(1, title='<b>Bold</b> & "quoted"')
        await self.take(1, sid=sid)
        await self.minutes(TOLD)
        [message] = self.mail.sent
        self.assertEqual(message["subject"], 'Marking paused: <b>Bold</b> & "quoted"')
        self.assertIn(f'{TOPIC} \u00b7 <b>Bold</b> & "quoted"', shown(message["html"]))
        self.assertNotIn("<b>Bold</b>", message["html"])
        self.assertIn('<b>Bold</b> & "quoted"', message["text"])


# -- nothing from before alerts went live --------------------------------------------------------

class BeforeGoLiveTest(AlertCase):
    """The database as it is the moment before migration 0016, with problems the real backend
    left in it; then 0016, as the deploy applies it. Every other migration is in place from
    the start: the later ones add what today's Worker reads to mark at all, and none of them
    touches what 0016 adds."""

    FILE = "0016_marking_alerts.sql"

    def open_db(self):
        db = SqliteD1(":memory:")
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name != self.FILE:
                db.executescript(path.read_text())
        return db

    async def test_problems_that_were_over_or_standing_before_go_live_send_nothing_and_show_nothing(self):
        await self.add_entry()
        # Before: one quiz with answers that couldn't be marked, one whose problem came and
        # went, and one that is still waiting when alerts go live.
        self.first.answer = always(NOT_A_VERDICT)
        failed = await self.take(2, taker(0))
        await self.minutes(10)
        self.assertEqual((await self.standing(failed))[2:4], (0, 2))
        self.first.answer = self.down_for(40)
        over = await self.take(2, taker(1))
        await self.minutes(2 * 60)
        self.assertEqual(await self.state(over), [("marked", 2, None)] * 2)
        self.first.answer = always(OUTAGE)
        standing = await self.take(2, taker(2))
        await self.minutes(30)
        # Until now the Worker's alerts had no table to work with. They failed by themselves,
        # every minute, and marking went on (the three quizzes above are as marking left them).
        self.assertIn('{"event": "alert_error", "error_class": "OperationalError"}', self.logs)
        self.assertNotIn('"evaluation_error"', "".join(self.logs))

        self.db.executescript((MIGRATIONS / self.FILE).read_text())
        [start] = await self.rows("SELECT finished_after FROM marking_alert_start")
        [last] = await self.rows("SELECT MAX(finished_at) AS at FROM attempts")
        self.assertEqual(start["finished_after"], last["at"])
        self.logs.clear()
        self.assertEqual(await self.follow(6 * 60), [])
        self.assertEqual(await self.alerts(), [])
        for n in range(3):
            self.assertEqual(await self.banners(taker(n)), [])
        self.assertEqual(self.logs.count('{"event": "alert_error", "error_class": "OperationalError"}'), 0)
        # A retry of an old answer that fails again is still that old quiz: nothing.
        self.first.answer = always(NOT_A_VERDICT)
        await self.ok(self.invocation(sleep=self.slot_wait), "POST", f"/attempts/{failed}/retry-marking", None, taker(0))
        self.assertEqual(await self.follow(60), [])
        self.assertEqual((await self.standing(failed))[2:4], (0, 2))

        # A quiz finished after go-live, in the same outage, does tell its taker.
        self.first.answer = always(OUTAGE)
        new = await self.take(2, taker(2))
        self.assertEqual(await self.follow(60), [TOLD])
        self.assertEqual([(m["to"], attempt_of(m)) for m in self.mail.sent], [(taker(2).email, new)])
        self.assertEqual([b["attempt_id"] for b in await self.banners(taker(2))], [new])
        self.assertNotIn(standing, [a for a, *_ in await self.alerts()])


# -- what a scheduled run pays for the alerts ----------------------------------------------------

class CostTest(AlertCase):
    async def test_an_idle_run_pays_one_read_and_a_run_that_tells_two_takers_pays_five(self):
        await self.add_entry()
        idle = CountingD1(self.db)
        await self.sweep(idle)
        self.assertEqual(idle.subrequests, 1 + 1)               # marking's read, and the alerts'
        self.first.answer = always(OUTAGE)
        sid = await self.publish(1)
        for n in range(3):
            await self.take(1, taker(n), sid)
        await self.minutes(TOLD - 1)
        self.clock.advance(MIN)
        api = self.invocation(run := CountingD1(self.db), sleep=self.slot_wait)
        self.assertEqual(await api._alerts.run(), 2)
        # The read, the transaction that notices and claims, two sends, the transaction that records.
        self.assertEqual(run.subrequests + len(self.mail.sent), ALERT_SUBREQUESTS)
        self.assertEqual(ALERT_SUBREQUESTS, 3 + self.alert_settings.per_run)
        # With marking's own most (the calls it has room for, and its four statements), a
        # scheduled run stays inside the fifty a Free-plan invocation may make.
        self.assertLessEqual(SWEEP_SUBREQUESTS + 4 + ALERT_SUBREQUESTS, 50)

    async def test_while_a_quiz_waits_to_be_told_a_run_pays_one_read_and_one_transaction(self):
        await self.take(1)                                      # nothing set up
        await self.minutes(3)
        waiting = CountingD1(self.db)
        await self.sweep(waiting)
        self.assertEqual(waiting.subrequests, 1 + 2)            # marking's read; the alerts' read and transaction
        await self.minutes(TOLD)
        told = CountingD1(self.db)
        await self.sweep(told)
        self.assertEqual(told.subrequests, 1 + 1)               # told already: the read finds nothing to do

    async def test_the_every_minute_question_reads_the_waiting_answers_through_their_index(self):
        sent = []

        class Reading:
            def prepare(_, sql):
                sent.append(sql)
                return self.db.prepare(sql)

        await self.sweep(Reading())
        _, asked = sent
        binds = [0, *STOPPED_REASONS, 0, "paused", "could_not_be_marked"]
        plan = [row["detail"] for row in await self.rows(f"EXPLAIN QUERY PLAN {asked}", *binds)]
        marks = [step for step in plan if "attempt_text_marks" in step or " m " in f"{step} "]
        self.assertEqual(len(marks), 2, plan)
        self.assertIn("USING INDEX idx_attempt_text_marks_due", marks[0])
        self.assertIn("USING INDEX idx_attempt_text_marks_status", marks[1])
        # Neither the marks nor the attempts are read whole.
        for step in plan:
            self.assertNotRegex(step, r"^SCAN (m|a|attempt_text_marks|attempts)\b")


if __name__ == "__main__":
    unittest.main()
