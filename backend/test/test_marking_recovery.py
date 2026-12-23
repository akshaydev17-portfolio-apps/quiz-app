"""Marking that goes on without the taker and recovers by itself (ADR 0030): one test per
way it breaks, each following the answers to their end state and checking the total.

The backend is the real one, in this process, over a real SQLite database: the same ``Api``,
services and SQL the Worker runs, with nothing of the store mocked. What stands in for the
deployed runtime:

* **the every-minute trigger** is ``minutes(n)``: the app's clock moves a minute and one
  sweep runs as its own invocation, ``n`` times. Days of marking take a moment that way;
* **the work a submit leaves for after its response** (``ctx.waitUntil`` on the Worker) is
  either run before the request returns (``take``) or collected and run by the test
  (``respond_then``), which shows the response did not wait for it;
* **a run the runtime ends midway** is a database binding that stops accepting anything
  (``GoneD1``), so nothing the run does afterwards is stored.

THE EVALUATOR HERE IS A STAND-IN. ``StandInEndpoint`` and ``FakeEvaluator`` are not models
and call nothing: every 429, outage, timeout, refused key and unusable reply below is a
reply the test scripted, in the shape the adapter gives the real ones. No test here makes a
network call, uses a key, runs on Cloudflare or is fired by a real trigger, and none shows
that a real model marks an answer or that a real provider fails this way.

Run:  python3 test/test_marking_recovery.py
"""

from __future__ import annotations

import asyncio
import itertools
import json
import unittest

import helpers  # noqa: F401  (sys.path)

from test_evaluation import ADMIN, P, START  # noqa: E402
from test_marking_parallel import (  # noqa: E402
    CHOICE_MAX,
    FREE_PLAN_SUBREQUESTS,
    OTHER,
    Case,
    CountingD1,
    FileCase,
    WatchingD1,
    level_typed,
    taker,
    verdict,
    written,
)

from quiz_app import keycipher
from quiz_app.evaluators import (
    FAKE,
    OUT_OF_CREDIT,
    RETRY_AFTER_MAX_S,
    EvaluatorReply,
    FakeEvaluator,
    failure_outcome,
    fake_provider,
    model_endpoint,
    retry_after_seconds,
)
from quiz_app.d1.evaluations import CUT_OFF_WAITS_MS
from quiz_app.models import WrittenStanding, score_is_provisional
from quiz_app.services.evaluation import (
    BAD_REPLY_LIMIT,
    CALL_SUBREQUESTS,
    LOST_CALL_LIMIT,
    SLOT_LIMIT,
    SUBMIT_SUBREQUESTS,
    SWEEP_SUBREQUESTS,
    EvaluationSettings,
    recheck_at,
)

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
ENDPOINT = model_endpoint(FAKE, {}, "stand-in-model")

# What the stand-in is scripted to reply, as the adapter reports each to the service.
TIMED_OUT = EvaluatorReply("timeout", usage_unknown=True)
NO_CONNECTION = EvaluatorReply("network", usage_unknown=True)
NO_SUCH_MODEL = EvaluatorReply("http_error", http_status=404)
BAD_REQUEST = EvaluatorReply("http_error", http_status=400)
OUTAGE = EvaluatorReply("http_error", http_status=503)
OVERLOADED = EvaluatorReply("http_error", http_status=529)
KEY_REFUSED = EvaluatorReply("key_refused", http_status=401)
NO_CREDIT = EvaluatorReply("out_of_credit", http_status=402)
NOT_A_VERDICT = EvaluatorReply("ok", text="I would give this full marks.", http_status=200,
                               input_tokens=100, output_tokens=20)
DECLINED = EvaluatorReply("refusal", http_status=200, input_tokens=100, output_tokens=1)
CUT_SHORT = EvaluatorReply("truncated", text="{", http_status=200, input_tokens=100, output_tokens=2_600)


def rate_limited(retry_after_s: float | None = None) -> EvaluatorReply:
    return EvaluatorReply("http_error", http_status=429, retry_after_s=retry_after_s)


def works(request) -> EvaluatorReply:
    """The stand-in while its provider is well: a probe is answered, an answer is given the
    level it was typed with."""
    return verdict(0) if request is None else level_typed(request)


def always(reply: EvaluatorReply):
    return lambda request: reply


def in_turn(*replies: EvaluatorReply):
    """The stand-in replying with each of ``replies`` once, in order, and well after that."""
    left = list(replies)
    return lambda request: left.pop(0) if left else works(request)


class GoneD1:
    """The database binding of an invocation the runtime has ended: from ``end()`` on,
    nothing sent through it arrives, as when a Worker is stopped between two statements."""

    def __init__(self, db):
        self._db = db
        self.ended = False

    def end(self) -> None:
        self.ended = True

    def check(self) -> None:
        if self.ended:
            raise RuntimeError("stand-in for an invocation the runtime ended")

    def prepare(self, sql: str):
        return _GoneStatement(self, self._db.prepare(sql))

    async def batch(self, statements):
        self.check()
        return await self._db.batch([s.inner for s in statements])


class _GoneStatement:
    def __init__(self, owner: GoneD1, inner):
        self._owner = owner
        self.inner = inner

    def bind(self, *params):
        return _GoneStatement(self._owner, self.inner.bind(*params))

    async def first(self):
        self._owner.check()
        return await self.inner.first()

    async def all(self):
        self._owner.check()
        return await self.inner.all()

    async def run(self):
        self._owner.check()
        return await self.inner.run()


class RecoveryCase(Case):
    """``Case`` with stand-ins that answer by themselves, a clock the trigger moves, and the
    readings these tests end on.

    A call takes no time on the app's clock, but it does last: ``CALL_TURNS`` turns of the
    event loop, so answers marked side by side are in flight together, as real calls are.
    A wait for a slot lasts a little longer than a call, as the real one does (four waits
    of 5 s against a call's 17.5 s at most)."""

    CALL_TURNS, WAIT_TURNS = 10, 12

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.first.hold = self.second.hold = False
        self.first.answer = self.second.answer = works
        self.first.turn = self.second.turn = self.a_call
        self.after_response: list = []

    async def a_call(self) -> None:
        for _ in range(self.CALL_TURNS):
            await asyncio.sleep(0)

    async def slot_wait(self, seconds: float) -> None:
        for _ in range(self.WAIT_TURNS):
            await asyncio.sleep(0)

    def sweep(self, db=None):
        """One tick of the every-minute trigger, as its own invocation."""
        return self.invocation(db, sleep=self.slot_wait).sweep()

    async def take(self, answers: int = 1, who=None, sid: int | None = None, levels=None, db=None) -> str:
        """One person answers a set of ``answers`` written questions and submits. The head
        start runs in the submit's own invocation, before this returns."""
        who = who or taker(0)
        sid = sid or await self.publish(answers)
        aid = await self.answer(sid, who, levels)
        await self.submit(aid, who, self.invocation(db, sleep=self.slot_wait))
        return aid

    async def respond_then(self, aid: str, who, db=None) -> dict:
        """Submit as the Worker does: the response comes back, and the head start is left
        in ``after_response`` for the runtime to go on with."""
        api = self.invocation(db, sleep=self.slot_wait, after=self.after_response.append)
        return await self.ok(api, "POST", f"/attempts/{aid}/submit", None, who)

    async def minutes(self, n: int, db=None) -> None:
        """``n`` minutes pass, and the every-minute trigger fires at each."""
        for _ in range(n):
            self.clock.advance(MIN)
            await self.sweep(db)

    def rerun(self):
        return self.ok(self.invocation(sleep=self.slot_wait), "POST", "/admin/evaluations/rerun")

    def page(self):
        return self.ok(self.api, "GET", "/admin/evaluators")

    async def results(self, aid: str, who=None) -> dict:
        return await self.ok(self.api, "GET", f"/attempts/{aid}/results", ident=who or taker(0))

    async def standing(self, aid: str, who=None) -> tuple:
        """(score, out of, answers awaiting, answers that couldn't be marked, provisional)
        as the taker's results page is given them."""
        a = (await self.results(aid, who))["attempt"]
        return a["score"], a["max_score"], a["awaiting_count"], a["unmarked_count"], a["provisional"]

    async def state(self, aid: str) -> list[tuple]:
        """Each written answer's (status, award, why not marked) in the set's order."""
        return [(m["status"], m["awarded"], m["reason"]) for m in await self.marks(aid)]

    async def endpoint(self) -> dict | None:
        rows = await self.rows(
            "SELECT paused_until, reason, streak, failing_since FROM evaluation_endpoints WHERE endpoint = ?", ENDPOINT)
        return rows[0] if rows else None

    async def ledger(self) -> list[dict]:
        return await self.rows(
            "SELECT attempt_id, outcome, http_status, trigger, reserved_micros, cost_micros FROM evaluation_calls "
            "ORDER BY id")

    async def spent(self) -> int:
        [row] = await self.rows("SELECT COALESCE(SUM(COALESCE(cost_micros, reserved_micros)), 0) AS n FROM evaluation_calls")
        return row["n"]

    async def assert_never_a_zero_or_a_flag(self, aid: str) -> None:
        """No answer of the attempt was ever given a 0 as a mark: only a marked answer has
        an award the taker is shown, and nothing is flagged."""
        shown = [(q["evaluation"], q["awarded_points"]) for q in (await self.results(aid))["questions"]
                 if q["kind"] == "subjective"]
        for evaluation, awarded in shown:
            self.assertIn(evaluation, ("marked", "awaiting", "unmarked"))
            if evaluation != "marked":
                self.assertIsNone(awarded)
        self.assertEqual((await self.page())["queue"]["flagged"], 0)


# -- submit returns; marking goes on without it -----------------------------------------

class SubmitTest(RecoveryCase):
    async def test_a_submit_responds_once_the_answers_are_saved_and_marking_goes_on_after(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(3), taker(0), [4, 3, 1])
        response = await self.respond_then(aid, taker(0))
        # The response is back: the attempt is closed with its answers stored, and no call
        # has been made for any of them.
        self.assertEqual(response, {"attempt_id": aid, "status": "submitted"})
        self.assertEqual(len(self.first.calls), 0)
        self.assertEqual(await self.state(aid), [("awaiting", 0, None)] * 3)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 12, 3, 0, True))
        # What it left for after the response is one piece of work, and that marks them.
        [head_start] = self.after_response
        await head_start
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("marked", 3, None), ("marked", 1, None)])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 8, CHOICE_MAX + 12, 0, 0, False))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 8)
        self.assertEqual([c["trigger"] for c in await self.ledger()], ["submit"] * 3)

    async def test_an_attempt_of_eleven_answers_finishes_with_nobody_clicking(self):
        # The owner's own example. The submit's invocation has room for ten; the trigger
        # marks the eleventh a minute later. No re-run, no second submit, no open tab.
        await self.add_entry()
        levels = [4, 3, 2, 1, 0, 4, 3, 2, 1, 0, 4]
        aid = await self.answer(await self.publish(11), taker(0), levels)
        submit = CountingD1(self.db)
        await self.respond_then(aid, taker(0), submit)
        await self.after_response.pop()
        self.assertEqual(len(self.first.calls), SUBMIT_SUBREQUESTS // CALL_SUBREQUESTS)
        self.assertLessEqual(submit.subrequests + len(self.first.calls) + 5, FREE_PLAN_SUBREQUESTS)
        self.assertEqual(sorted(m["status"] for m in await self.marks(aid)), ["awaiting"] + ["marked"] * 10)
        self.assertEqual((await self.standing(aid))[2:], (1, 0, True))
        tick = CountingD1(self.db)
        await self.minutes(1, tick)
        # due, claim, routing; one call; and the alerts' one read (ADR 0033).
        self.assertEqual(tick.subrequests + 1, 3 + CALL_SUBREQUESTS + 1)
        self.assertEqual([(m["status"], m["awarded"], m["tries"]) for m in await self.marks(aid)],
                         [("marked", float(level), 1) for level in sorted_by_prompt(levels)])
        self.assertEqual(len(self.first.calls), 11)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + sum(levels), CHOICE_MAX + 44, 0, 0, False))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + sum(levels))
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        await self.minutes(60)                                           # and nothing is ever sent again
        self.assertEqual(len(self.first.calls), 11)

    async def test_a_head_start_that_never_ran_is_made_up_by_the_trigger(self):
        # The tab is closed and the invocation is gone the moment the response is sent.
        await self.add_entry()
        aid = await self.answer(await self.publish(14), taker(0))
        await self.close_only(aid, taker(0))
        self.assertEqual(len(self.first.calls), 0)
        await self.minutes(1)
        self.assertEqual(len(self.first.calls), SWEEP_SUBREQUESTS // CALL_SUBREQUESTS)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 14)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 28)
        self.assertEqual(len(self.first.calls), 14)

    async def test_an_attempt_that_ran_out_of_time_with_the_tab_closed_is_marked_by_the_trigger(self):
        # Nobody submitted it. A read closes it (expiry is lazy, as before) and calls no
        # model; the trigger then marks it like any other waiting answer.
        await self.add_entry()
        aid = await self.answer(await self.publish(3, time_limit_minutes=1), taker(0))
        self.clock.advance(61_000)
        await self.ok(self.api, "GET", "/attempts", ident=taker(0))
        self.assertEqual(len(self.first.calls), 0)
        self.assertEqual(await self.state(aid), [("awaiting", 0, None)] * 3)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)
        self.assertEqual(len(self.first.calls), 3)

    async def test_whether_anything_is_due_is_read_from_an_index_not_from_the_table(self):
        sent = []

        class Reading:
            def prepare(_, sql):
                sent.append(sql)
                return self.db.prepare(sql)

        await self.sweep(Reading())
        # An idle sweep sends this, then the alerts' own question (ADR 0033; test_alerts
        # reads that one's plan), and nothing else.
        asked, _ = sent
        plan = await self.rows(f"EXPLAIN QUERY PLAN {asked}", 0, 0, 0)
        steps = [row["detail"] for row in plan if "attempt_text_marks" in row["detail"]]
        self.assertEqual(len(steps), 2)
        for step in steps:
            self.assertIn("USING INDEX idx_attempt_text_marks_due", step)
        # With marked answers only, it is one read too, beside the alerts' one.
        await self.add_entry()
        await self.take(3)
        idle = CountingD1(self.db)
        await self.minutes(1, idle)
        self.assertEqual(idle.subrequests, 1 + 1)


def sorted_by_prompt(levels: list[int]) -> list[int]:
    """``levels`` (in the set's order) in the order ``marks`` lists the answers: by prompt,
    as text, so question 10 comes before question 2."""
    return [levels[i] for i in sorted(range(len(levels)), key=lambda i: written(len(levels))[i].prompt)]


# -- 429 ---------------------------------------------------------------------------------

class RateLimitTest(RecoveryCase):
    async def test_a_429_with_retry_after_pauses_the_whole_endpoint_for_that_long_and_then_it_resumes(self):
        await self.add_entry()
        sid = await self.publish(8)
        aid = await self.answer(sid, taker(0))
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
        limited = self.first.open[0][0].item.question
        self.first.end(limited, rate_limited(150))             # "retry-after: 150"
        await self.idle()
        # The endpoint is paused for everyone: the three answers that had not started make
        # no call. The four already in flight cannot be called back; they end as they end.
        self.assertEqual(len(self.first.calls), SLOT_LIMIT)
        while not head_start.done():
            self.first.end(0)
            await self.idle()
        paused = ("awaiting", 0, "provider rate limit, marking paused")
        self.assertEqual(sorted(await self.state(aid)), [paused] * 4 + [("marked", 2, None)] * 4)
        waiting = [m for m in await self.marks(aid) if m["status"] == "awaiting"]
        self.assertEqual({(m["next_try_at"], m["bad_replies"], m["lost_calls"], m["failed_at"]) for m in waiting},
                         {(START + 150_000, 0, 0, None)})
        # Only the answer whose call was refused was sent at all.
        self.assertEqual(sorted((m["tries"], m["prompt"] == limited) for m in waiting), [(0, False)] * 3 + [(1, True)])
        self.assertEqual(await self.endpoint(), {"paused_until": START + 150_000, "streak": 1, "failing_since": START,
                                                 "reason": "provider rate limit, marking paused"})
        [entry] = (await self.page())["entries"]
        self.assertEqual((entry["paused_until"], entry["pause_reason"]),
                         (START + 150_000, "provider rate limit, marking paused"))
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 8, CHOICE_MAX + 32, 4, 0, True))

        # Everyone waits for it: another person's submit, the trigger and an admin re-run
        # all make no call while the pause runs.
        self.first.hold = False
        other = await self.take(2, taker(1))
        await self.minutes(2)                                   # 60 s and 120 s: not yet
        await self.rerun()
        self.assertEqual(len(self.first.calls), SLOT_LIMIT)
        self.assertEqual(await self.state(other), [paused] * 2)
        self.assertEqual({m["next_try_at"] for m in await self.marks(other)}, {START + 150_000})

        # At the first tick after it, marking resumes by itself and finishes.
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 8)
        self.assertEqual(await self.state(other), [("marked", 2, None)] * 2)
        self.assertEqual(len(self.first.calls), SLOT_LIMIT + 4 + 2)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 16)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(other), CHOICE_MAX + 4)
        self.assertEqual((await self.endpoint())["streak"], 0)
        self.assertIsNone((await self.page())["entries"][0]["paused_until"])
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        await self.assert_never_a_zero_or_a_flag(aid)

    async def test_a_429_without_retry_after_waits_one_two_four_minutes_with_one_call_after_each(self):
        await self.add_entry()
        self.first.answer = always(rate_limited())
        aid = await self.take(3)
        # The three were in flight together, so all three were refused: one failure.
        self.assertEqual(len(self.first.calls), 3)
        self.assertEqual((await self.endpoint())["paused_until"], START + MIN)
        self.assertEqual((await self.endpoint())["streak"], 1)
        self.first.peak.clear()
        calls_at = {}
        for minute in range(1, 8):
            await self.minutes(1)
            calls_at[minute] = len(self.first.calls)
        # One call when each pause ends, at 1 and at 3 minutes; the next is due at 7.
        self.assertEqual(calls_at, {1: 4, 2: 4, 3: 5, 4: 5, 5: 5, 6: 5, 7: 6})
        self.assertEqual(self.first.peak, {"stand-in-model": 1})     # one at a time while it fails
        self.assertEqual((await self.endpoint())["paused_until"], START + 7 * MIN + 8 * MIN)
        waiting = await self.marks(aid)
        self.assertEqual({(m["status"], m["reason"], m["next_try_at"], m["bad_replies"], m["lost_calls"])
                          for m in waiting},
                         {("awaiting", "provider rate limit, marking paused", START + 15 * MIN, 0, 0)})
        self.assertEqual(await self.spent(), 0)                       # a refused call costs nothing
        # The provider lets calls through again. Nobody does anything.
        self.first.answer = works
        await self.minutes(8)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        self.assertEqual(len(self.first.calls), 6 + 3)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 6, CHOICE_MAX + 12, 0, 0, False))
        await self.assert_never_a_zero_or_a_flag(aid)

    async def test_a_retry_after_is_read_as_seconds_or_a_date_and_never_for_more_than_an_hour(self):
        now = 1_700_000_000.0
        cases = {
            "30": 30.0, " 2.5 ": 2.5, "0": 0.0, "-5": 0.0, "86400": RETRY_AFTER_MAX_S,
            "Tue, 14 Nov 2023 22:14:20 GMT": 60.0,          # a minute after ``now``
            "Tue, 14 Nov 2023 22:00:00 GMT": 0.0,           # already past
            "soon": None, "": None, "nan": None, None: None,
        }
        for raw, seconds in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(retry_after_seconds(raw, now), seconds)

    async def test_a_retry_after_shorter_than_the_first_wait_does_not_shorten_it(self):
        await self.add_entry()
        self.first.answer = in_turn(rate_limited(2))
        aid = await self.take(1)
        self.assertEqual((await self.endpoint())["paused_until"], START + MIN)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.assertEqual(len(self.first.calls), 2)


# -- an outage ---------------------------------------------------------------------------

class OutageTest(RecoveryCase):
    async def test_an_outage_is_waited_out_with_growing_waits_and_costs_no_answer_anything(self):
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(4)
        self.assertEqual(len(self.first.calls), 4)                    # in flight together: one failure
        self.assertEqual(await self.state(aid), [("awaiting", 0, "provider failing, marking paused")] * 4)
        called = []
        for minute in range(1, 41):                                    # the provider is down for 40 minutes
            before = len(self.first.calls)
            await self.minutes(1)
            if len(self.first.calls) > before:
                called.append((minute, len(self.first.calls) - before))
        self.assertEqual(called, [(1, 1), (3, 1), (7, 1), (15, 1), (31, 1)])
        self.assertEqual((await self.endpoint())["paused_until"], START + 63 * MIN)
        # However long it lasts, an outage is not an answer's fault: nothing is counted on one.
        self.assertEqual({(m["bad_replies"], m["lost_calls"], m["failed_at"]) for m in await self.marks(aid)},
                         {(0, 0, None)})
        self.first.answer = works                                      # it comes back; nobody is told
        await self.minutes(22)
        self.assertEqual(len(self.first.calls), 9)                     # still waiting out the pause
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 4)
        self.assertEqual(len(self.first.calls), 9 + 4)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 8)
        self.assertEqual(await self.spent(), 4 * 20)                   # only the four that marked cost anything
        await self.assert_never_a_zero_or_a_flag(aid)

    async def test_a_provider_down_for_days_gets_one_test_call_every_six_hours_and_a_success_restores_marking(self):
        await self.add_entry()
        self.first.answer = always(OVERLOADED)
        mine = await self.take(1, taker(0))
        theirs = await self.take(1, taker(1))                          # the endpoint is paused: no call
        self.assertEqual(len(self.first.calls), 1)
        per_day = []
        for _ in range(4):
            before = len(self.first.calls)
            await self.minutes(24 * 60)
            per_day.append(len(self.first.calls) - before)
        # The first day: 1, 2, 4, 8, 16, 32, then every 60 minutes. From the first failure
        # after 24 hours without a success: four a day, for as long as an answer waits.
        self.assertEqual(per_day, [28, 4, 4, 4])
        self.assertLessEqual(1 + per_day[0], 30)
        self.assertEqual(self.first.peak, {"stand-in-model": 1})
        self.assertEqual(await self.spent(), 0)
        for aid in (mine, theirs):
            self.assertEqual(await self.state(aid), [("awaiting", 0, "provider failing, marking paused")])
        paused_until = (await self.endpoint())["paused_until"]
        self.assertEqual(paused_until - self.clock.now_ms() <= 6 * HOUR, True)
        # The provider recovers. The next test call marks, and marking is normal again.
        self.first.answer = works
        await self.minutes(6 * 60)
        for aid, who in ((mine, taker(0)), (theirs, taker(1))):
            self.assertEqual(await self.state(aid), [("marked", 2, None)])
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2)
            self.assertEqual(await self.standing(aid, who), (CHOICE_MAX + 2, CHOICE_MAX + 4, 0, 0, False))
        self.assertEqual((await self.endpoint())["streak"], 0)
        self.first.peak.clear()
        after = await self.take(6, taker(2))
        self.assertEqual(await self.state(after), [("marked", 2, None)] * 6)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})

    async def test_with_no_answer_waiting_a_failing_endpoint_is_never_called(self):
        await self.add_entry()
        self.first.answer = always(TIMED_OUT)
        await self.take(1)
        await self.minutes(2 * 24 * 60)        # the one answer has long since reached its limit
        calls = len(self.first.calls)
        self.assertEqual(calls, LOST_CALL_LIMIT)
        await self.minutes(2 * 24 * 60)
        self.assertEqual(len(self.first.calls), calls)


class IdleGapTest(RecoveryCase):
    async def fail_then_submit(self, idle_minutes: int) -> str:
        """One answer fails out by timeouts, its endpoint's last pause ends at minute 63, and
        nothing waits for ``idle_minutes`` after that. Then somebody submits, and the first
        call meets a brief rate limit."""
        await self.add_entry()
        self.first.answer = always(TIMED_OUT)
        await self.take(1, taker(9))
        await self.minutes(63)
        self.assertEqual(len(self.first.calls), LOST_CALL_LIMIT)
        self.assertEqual((await self.endpoint())["paused_until"], self.clock.now_ms())
        await self.minutes(idle_minutes)
        self.first.answer = in_turn(rate_limited(5))
        return await self.take(1)

    async def assert_paused_as_for_a_first_failure(self, aid: str) -> None:
        now = self.clock.now_ms()
        self.assertEqual(await self.endpoint(), {"paused_until": now + MIN, "streak": 1, "failing_since": now,
                                                 "reason": "provider rate limit, marking paused"})
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2)

    async def test_a_brief_rate_limit_after_three_idle_days_is_a_first_failure(self):
        await self.assert_paused_as_for_a_first_failure(await self.fail_then_submit(3 * 24 * 60))

    async def test_a_brief_rate_limit_after_five_idle_hours_is_a_first_failure(self):
        await self.assert_paused_as_for_a_first_failure(await self.fail_then_submit(5 * 60))

    async def test_the_gap_that_ends_a_run_of_failures_is_one_hour(self):
        await self.assert_paused_as_for_a_first_failure(await self.fail_then_submit(60))

    async def test_a_shorter_gap_does_not_end_it(self):
        await self.fail_then_submit(59)
        endpoint = await self.endpoint()
        self.assertEqual((endpoint["paused_until"], endpoint["streak"], endpoint["failing_since"]),
                         (self.clock.now_ms() + HOUR, 7, START))


# -- a timeout ---------------------------------------------------------------------------

class TimeoutTest(RecoveryCase):
    async def test_a_timeout_is_retried_after_a_wait_and_what_it_reserved_stays_as_spend(self):
        await self.add_entry()
        self.first.answer = in_turn(TIMED_OUT)
        aid = await self.take(1, levels=[3])
        [mark] = await self.marks(aid)
        self.assertEqual((mark["status"], mark["reason"], mark["lost_calls"], mark["next_try_at"], mark["failed_at"]),
                         ("awaiting", "provider error", 1, START + MIN, None))
        [call] = await self.ledger()
        self.assertEqual((call["outcome"], call["cost_micros"]), ("timeout", call["reserved_micros"]))
        self.assertEqual((await self.endpoint())["paused_until"], START + MIN)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 3, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)
        self.assertEqual(len(self.first.calls), 2)
        self.assertEqual(await self.spent(), call["reserved_micros"] + 20)

    async def test_an_answer_whose_calls_always_time_out_couldnt_be_marked_after_six_and_is_never_a_zero(self):
        await self.add_entry()
        self.first.answer = lambda request: works(request) if request.item.answer.startswith("4") else TIMED_OUT
        aid = await self.take(2, levels=[4, 1])        # the second answer's calls never come back
        called = []
        for minute in range(1, 24 * 60 + 1):
            before = len(self.first.calls)
            await self.minutes(1)
            if len(self.first.calls) > before:
                called.append(minute)
        # Its waits grow: 1, 2, 4, 8 and 16 minutes. The sixth call is the last, for ever.
        self.assertEqual(called, [1, 3, 7, 15, 31])
        failed, = [m for m in await self.marks(aid) if m["status"] == "awaiting"]
        self.assertEqual((failed["tries"], failed["lost_calls"], failed["failed_at"], failed["reason"]),
                         (LOST_CALL_LIMIT, LOST_CALL_LIMIT, START + 31 * MIN, "provider error"))
        # It "couldn't be marked": no award is shown, no 0 is scored, the other mark counts,
        # and the score reads as not final.
        shown = {q["text_answer"][0]: (q["evaluation"], q["awarded_points"], q["points"])
                 for q in (await self.results(aid))["questions"] if q["kind"] == "subjective"}
        self.assertEqual(shown, {"4": ("marked", 4, 4), "1": ("unmarked", None, 4)})
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 8, 0, 1, True))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        queue = (await self.page())["queue"]
        self.assertEqual((queue["awaiting"], queue["unmarked"], queue["unmarked_reasons"], queue["flagged"]),
                         (0, 1, {"provider error": 1}, 0))
        # Each of the six may have been billed, so each is kept as spend at its full estimate.
        timed_out = [c for c in await self.ledger() if c["outcome"] == "timeout"]
        self.assertEqual(len(timed_out), LOST_CALL_LIMIT)
        self.assertTrue(all(c["cost_micros"] == c["reserved_micros"] for c in timed_out))
        self.assertIn('{"event": "evaluation_gave_up", "reason": "provider error"}', self.logs)


# -- failures that are not the answer's fault, and what brings a failed answer back ------

class NotTheAnswersFaultTest(RecoveryCase):
    LONG = 6 * 60      # minutes: far longer than the 31 that six calls once took to end an answer

    async def replace_entry(self, model: str) -> None:
        """What an admin does about a wrong model: remove the entry and add the right one."""
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "DELETE", f"/admin/evaluators/{entry['id']}")
        await self.add_entry(model=model)

    async def test_a_wrong_model_ends_no_answer_and_the_corrected_entry_marks_them_all(self):
        await self.add_entry(model="no-such-model")
        self.first.answer = always(NO_SUCH_MODEL)
        aid = await self.take(4)
        await self.minutes(self.LONG)
        self.assertGreater(len(self.first.calls), LOST_CALL_LIMIT)
        self.assertEqual({(m["status"], m["lost_calls"], m["failed_at"], m["reason"]) for m in await self.marks(aid)},
                         {("awaiting", 0, None,
                           "entry refused by provider (check its model and address), marking paused")})
        self.assertEqual(await self.spent(), 0)
        self.first.answer = works
        await self.replace_entry("stand-in-model")
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 4)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 8)

    async def test_an_outage_of_refused_connections_ends_no_answer_and_is_recovered_from_alone(self):
        await self.add_entry()
        self.first.answer = always(NO_CONNECTION)
        aid = await self.take(4)
        await self.minutes(self.LONG)
        self.assertGreater(len(self.first.calls), LOST_CALL_LIMIT)
        self.assertEqual({(m["status"], m["lost_calls"], m["failed_at"], m["reason"]) for m in await self.marks(aid)},
                         {("awaiting", 0, None, "provider failing, marking paused")})
        # Nobody can prove that nothing was billed, so each reservation stays as spend.
        self.assertTrue(all(c["cost_micros"] == c["reserved_micros"] > 0 for c in await self.ledger()))
        self.first.answer = works
        await self.minutes(61)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 4)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 8)

    async def test_a_refusal_of_one_answers_request_ends_that_answer_only(self):
        await self.add_entry()
        self.first.answer = lambda request: BAD_REQUEST if request.item.answer.startswith("1") else works(request)
        aid = await self.take(4, levels=[1, 4, 3, 2])
        await self.minutes(self.LONG)
        self.assertEqual([(m["status"], m["awarded"], m["lost_calls"], m["failed_at"] is not None)
                          for m in await self.marks(aid)],
                         [("awaiting", 0, LOST_CALL_LIMIT, True), ("marked", 4, 0, False), ("marked", 3, 0, False),
                          ("marked", 2, 0, False)])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 9, CHOICE_MAX + 16, 0, 1, True))

    async def two_failed(self) -> str:
        """An attempt whose answer "1 ..." failed by timeouts and "3 ..." by three unusable replies."""
        await self.add_entry()
        self.first.answer = lambda request: (
            TIMED_OUT if request.item.answer.startswith("1") else NOT_A_VERDICT)
        aid = await self.take(2, levels=[1, 3])
        await self.minutes(self.LONG)
        self.assertEqual([(m["lost_calls"], m["bad_replies"], m["failed_at"] is not None) for m in await self.marks(aid)],
                         [(LOST_CALL_LIMIT, 0, True), (0, BAD_REPLY_LIMIT, True)])
        self.first.answer = works
        await self.minutes(self.LONG)                          # by itself, neither is ever tried again
        self.assertEqual((await self.standing(aid))[2:], (0, 2, True))
        return aid

    async def assert_only_the_timed_out_one_is_revived(self, aid: str) -> None:
        self.assertEqual([(m["lost_calls"], m["bad_replies"], m["failed_at"] is not None, m["next_try_at"])
                          for m in await self.marks(aid)], [(0, 0, False, None), (0, BAD_REPLY_LIMIT, True, None)])
        await self.minutes(61)
        self.assertEqual(await self.state(aid), [("marked", 1, None), ("awaiting", 0, "invalid reply")])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 1, CHOICE_MAX + 8, 0, 1, True))

    async def test_saving_an_entry_revives_an_answer_that_failed_by_timeouts_and_no_other(self):
        aid = await self.two_failed()
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": 5, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
        await self.assert_only_the_timed_out_one_is_revived(aid)

    async def test_a_check_that_passes_revives_an_answer_that_failed_by_timeouts_and_no_other(self):
        aid = await self.two_failed()
        [key] = (await self.page())["keys"]
        self.first.answer = always(OUTAGE)
        await self.ok(self.api, "POST", f"/admin/evaluators/keys/{key['id']}/check")
        self.assertEqual((await self.standing(aid))[2:], (0, 2, True))     # one that fails revives nothing
        self.first.answer = works
        await self.ok(self.api, "POST", f"/admin/evaluators/keys/{key['id']}/check")
        await self.assert_only_the_timed_out_one_is_revived(aid)


# -- a cause fixed while a run is under way ----------------------------------------------

class WakeDuringARunTest(RecoveryCase):
    async def held(self, answers: int = 1) -> tuple[str, asyncio.Task]:
        """An attempt whose head start is under way, its calls held open by the test."""
        aid = await self.answer(await self.publish(answers), taker(0))
        self.first.hold = True
        run = asyncio.create_task(self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait)))
        await self.idle()
        return aid, run

    async def set_cap(self, usd: float) -> None:
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": usd, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})

    async def test_a_cap_raised_while_a_run_holds_answers_it_refused_leaves_them_due_at_once(self):
        await self.add_entry()
        await self.take(1, taker(9))
        [first] = await self.ledger()
        await self.set_cap((first["cost_micros"] + first["reserved_micros"] * 1.5) / 1_000_000)   # room for one call
        aid, run = await self.held(3)
        self.assertEqual(self.first.in_flight(), 1)
        await self.set_cap(5)
        self.first.end(0)
        await run
        waiting = [m for m in await self.marks(aid) if m["status"] == "awaiting"]
        self.assertEqual([(m["reason"], m["next_try_at"]) for m in waiting], [("monthly cap reached", None)] * 2)
        self.first.hold = False
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)

    async def test_an_answers_last_lost_call_does_not_undo_a_save_made_while_it_was_in_flight(self):
        await self.add_entry()
        aid, run = await self.held()
        await self.db.prepare("UPDATE attempt_text_marks SET lost_calls = ?").bind(LOST_CALL_LIMIT - 1).run()
        self.first.end(0, OUTAGE)                              # hand it back, five calls lost
        await run
        self.clock.advance(MIN)
        sweep = asyncio.create_task(self.sweep())
        await self.idle()
        await self.set_cap(5)
        self.first.end(0, TIMED_OUT)
        await sweep
        [mark] = await self.marks(aid)
        self.assertEqual((mark["failed_at"], mark["lost_calls"], mark["next_try_at"]), (None, 0, None))

    async def test_a_key_that_works_again_wakes_the_answers_another_run_passed_over(self):
        await self.add_entry()
        self.first.answer = always(NO_CREDIT)
        mine = await self.take(1, taker(0))                    # the key is marked
        self.clock.advance(HOUR)
        self.first.hold = True
        sweep = asyncio.create_task(self.sweep())              # the hour's test call, in flight
        await self.idle()
        self.assertEqual(self.first.in_flight(), 1)
        theirs = await self.take(1, taker(1))                  # another run passes the key over
        [passed] = await self.marks(theirs)
        self.assertEqual((passed["reason"], passed["next_try_at"]), ("out of credit at provider", START + 2 * HOUR))
        self.first.end(0, verdict(2))
        await sweep
        self.assertEqual(await self.state(mine), [("marked", 2, None)])
        self.first.hold, self.first.answer = False, works
        await self.minutes(1)
        self.assertEqual(await self.state(theirs), [("marked", 2, None)])

    async def test_a_key_that_works_again_revives_no_failed_answer_and_the_testing_answer_keeps_its_own_wait(self):
        await self.add_entry()
        failed = await self.take(1, taker(1))
        await self.db.prepare(
            "UPDATE attempt_text_marks SET status = 'awaiting', awarded = 0, failed_at = ?, lost_calls = ?"
        ).bind(START, LOST_CALL_LIMIT).run()
        self.first.answer = always(NO_CREDIT)
        aid = await self.take(1, taker(0))
        self.first.answer = always(NOT_A_VERDICT)              # the key works; the reply is unusable
        await self.minutes(60)
        [mark] = await self.marks(aid)
        self.assertEqual((mark["bad_replies"], mark["next_try_at"]), (1, self.clock.now_ms() + MIN))
        self.assertEqual((await self.page())["keys"][0]["state"], "ready")
        self.assertEqual((await self.marks(failed))[0]["failed_at"], START)

    async def test_a_refusal_of_the_old_key_does_not_mark_the_one_that_replaced_it(self):
        await self.add_entry()
        fresh = itertools.count(1)
        seal = self.cipher.seal

        async def seal_anew(plaintext, aad):                   # as the real cipher: no two seals are alike
            sealed = keycipher.unpack(await seal(plaintext, aad))[1]
            return keycipher.pack(next(fresh).to_bytes(keycipher.IV_BYTES, "big"), sealed)

        self.cipher.seal = seal_anew
        [key] = (await self.page())["keys"]
        replace = f"/admin/evaluators/keys/{key['id']}"
        aid, run = await self.held()
        await self.ok(self.api, "PUT", replace, {"fields": {}})
        self.first.end(0, KEY_REFUSED)
        await run
        self.assertEqual((await self.page())["keys"][0]["state"], "ready")
        self.assertEqual((await self.marks(aid))[0]["next_try_at"], None)
        # The same for an admin's check of the old key.
        check = asyncio.create_task(self.ok(self.api, "POST", replace + "/check"))
        await self.idle()
        await self.ok(self.api, "PUT", replace, {"fields": {}})
        self.first.end(0, KEY_REFUSED)
        await check
        self.assertEqual((await self.page())["keys"][0]["state"], "ready")
        self.first.hold = False
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)])


# -- a refused key, no credit ------------------------------------------------------------

class KeyTest(RecoveryCase):
    async def test_a_refused_key_sends_the_call_to_the_next_entry_and_is_then_passed_over(self):
        self.first.answer = always(KEY_REFUSED)
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        aid = await self.take(3)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        self.assertEqual({m["tries"] for m in await self.marks(aid)}, {2})
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (3, 3))   # in flight together
        refused = [c for c in await self.ledger() if c["outcome"] == "key_refused"]
        self.assertEqual([(c["http_status"], c["cost_micros"]) for c in refused], [(401, 0)] * 3)
        key = next(k for k in (await self.page())["keys"] if k["provider"] == FAKE)
        self.assertEqual((key["state"], key["problem"], key["retry_at"]),
                         ("key_refused", "key refused by provider", START + HOUR))
        # The key is marked: the next person's answers go straight to the entry that works.
        other = await self.take(3, taker(1))
        self.assertEqual(await self.state(other), [("marked", 2, None)] * 3)
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (3, 6))
        self.assertIsNone(await self.endpoint())                # a refused key pauses no endpoint

    async def test_a_refused_key_with_no_other_entry_waits_and_resumes_when_the_key_is_replaced(self):
        await self.add_entry()
        self.first.answer = always(KEY_REFUSED)
        aid = await self.take(2)
        self.assertEqual(len(self.first.calls), 2)
        self.assertEqual({(m["status"], m["reason"], m["next_try_at"], m["bad_replies"], m["lost_calls"])
                          for m in await self.marks(aid)},
                         {("awaiting", "key refused by provider", START + HOUR, 0, 0)})
        await self.minutes(59)
        self.assertEqual(len(self.first.calls), 2)
        # The admin pastes a new key. Saving it is all it takes.
        self.first.answer = works
        [key] = (await self.page())["keys"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/keys/{key['id']}", {"fields": {}})
        self.assertEqual({m["next_try_at"] for m in await self.marks(aid)}, {None})
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        self.assertEqual(len(self.first.calls), 4)
        self.assertEqual((await self.page())["keys"][0]["state"], "ready")

    async def test_a_check_that_passes_resumes_marking_at_once(self):
        await self.add_entry()
        self.first.answer = always(NO_CREDIT)
        aid = await self.take(2)
        self.assertEqual({m["reason"] for m in await self.marks(aid)}, {"out of credit at provider"})
        self.first.answer = works                              # topped up
        [key] = (await self.page())["keys"]
        checked = await self.ok(self.api, "POST", f"/admin/evaluators/keys/{key['id']}/check")
        self.assertEqual(checked["check"]["result"], "working")
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 2)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)

    async def test_credit_restored_with_nobody_touching_the_app_ends_with_every_waiting_answer_marked(self):
        # The app cannot see a top-up. While answers wait it tries the key once an hour.
        await self.add_entry()
        self.first.answer = always(NO_CREDIT)
        mine = await self.take(4, taker(0))
        self.assertEqual(len(self.first.calls), 4)             # in flight together; then the key is marked
        theirs = await self.take(3, taker(1))                  # no call: the key is marked
        self.assertEqual(len(self.first.calls), 4)
        hourly = []
        for _ in range(5):
            before = len(self.first.calls)
            await self.minutes(60)
            hourly.append(len(self.first.calls) - before)
        self.assertEqual(hourly, [1, 1, 1, 1, 1])
        self.assertEqual(await self.spent(), 0)
        self.assertEqual(await self.state(mine), [("awaiting", 0, "out of credit at provider")] * 4)
        self.assertEqual({(m["bad_replies"], m["lost_calls"], m["failed_at"]) for m in await self.marks(mine)},
                         {(0, 0, None)})
        self.first.answer = works        # the owner adds credit at the provider, and does nothing here
        await self.minutes(60)
        # The hour's one test call marked its answer and cleared the key: the answers that
        # had passed the key over in that run are due at once, and the next tick marks them.
        self.assertEqual(len(self.first.calls), 4 + 5 + 1)
        self.assertEqual({m["next_try_at"] for aid in (mine, theirs) for m in await self.marks(aid)}, {None})
        await self.minutes(1)
        for aid, n, who in ((mine, 4, taker(0)), (theirs, 3, taker(1))):
            self.assertEqual(await self.state(aid), [("marked", 2, None)] * n)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2 * n)
            self.assertEqual(await self.standing(aid, who), (CHOICE_MAX + 2 * n, CHOICE_MAX + 4 * n, 0, 0, False))
        self.assertEqual(len(self.first.calls), 4 + 5 + 7)
        [key] = (await self.page())["keys"]
        self.assertEqual((key["state"], key["retry_at"]), ("ready", None))
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})

    async def test_a_key_refused_for_days_is_called_at_most_once_an_hour_and_not_at_all_with_nothing_waiting(self):
        await self.add_entry()
        self.first.answer = always(KEY_REFUSED)
        aid = await self.take(12, taker(0))
        await self.take(12, taker(1))
        first_burst = len(self.first.calls)
        self.assertEqual(first_burst, SLOT_LIMIT)               # those in flight when it was first refused
        times: list[int] = []
        self.first.answer = lambda request: times.append(self.clock.now_ms()) or KEY_REFUSED
        await self.minutes(3 * 24 * 60)
        # Three days, twenty-four answers waiting, a trigger every minute, and several runs
        # able to ask: 72 calls, never two within the hour.
        self.assertEqual(len(times), 3 * 24)
        self.assertTrue(all(later - earlier >= HOUR for earlier, later in zip(times, times[1:])))
        self.assertEqual(await self.spent(), 0)
        self.assertEqual(await self.state(aid), [("awaiting", 0, "key refused by provider")] * 12)
        self.assertEqual({(m["bad_replies"], m["lost_calls"], m["failed_at"]) for m in await self.marks(aid)},
                         {(0, 0, None)})
        # An admin re-run is no way around it: the key takes its one call an hour from anyone.
        await self.rerun()
        await self.rerun()
        self.assertEqual(len(times), 3 * 24)
        # With no answer waiting there is nothing to try the key for: no call at all.
        await self.db.prepare("DELETE FROM attempt_text_marks").run()
        await self.minutes(24 * 60)
        self.assertEqual(len(times), 3 * 24)

    async def test_a_long_pause_on_the_second_entry_does_not_hold_up_the_first_keys_hourly_test(self):
        self.first.answer, self.second.answer = always(NO_CREDIT), always(OUTAGE)
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        aid = await self.take(3)
        await self.minutes(25 * 60)                            # by now the second is paused for 6 hours at a time
        [paused] = await self.rows("SELECT paused_until, failing_since FROM evaluation_endpoints")
        self.assertGreater(paused["paused_until"] - self.clock.now_ms(), 4 * HOUR)
        before = len(self.first.calls), len(self.second.calls)
        await self.minutes(3 * 60)
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (before[0] + 3, before[1]))
        self.first.answer = works                              # topped up at the provider; nothing is clicked
        await self.minutes(61)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        self.assertEqual(len(self.second.calls), before[1])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)

    def pause_the_second_until(self, paused_until: int) -> None:
        """The second entry's endpoint as a day of failures leaves it."""
        self.db._conn.execute(
            "INSERT INTO evaluation_endpoints (endpoint, paused_until, reason, streak, failing_since, updated_at) "
            "VALUES (?, ?, 'provider failing, marking paused', 30, ?, ?)",
            (model_endpoint(OTHER, {}, "second-model"), paused_until, START - 25 * HOUR, START - 6 * HOUR))

    async def test_whatever_stops_at_the_second_entry_the_first_ones_time_is_kept(self):
        long_pause = START + 6 * HOUR
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        self.first.answer = always(NO_CREDIT)
        for name, reply, pause_over, lost_before, marked_ago, due in (
            ("already paused", None, False, 0, 0, HOUR),
            ("its own call meets an outage", OUTAGE, True, 0, 0, HOUR),
            ("its own call times out", TIMED_OUT, True, 0, 0, HOUR),
            ("a lost call's own wait is the longer", TIMED_OUT, True, 4, 55 * MIN, 16 * MIN),
        ):
            with self.subTest(name):
                self.second.answer = always(reply)
                await self.db.prepare("DELETE FROM evaluation_endpoints").run()
                self.pause_the_second_until(START if pause_over else long_pause)
                await self.db.prepare("UPDATE evaluator_keys SET unusable = ?, unusable_at = ? WHERE provider = ?").bind(
                    "out_of_credit" if marked_ago else None, START - marked_ago if marked_ago else None, FAKE).run()
                aid = await self.answer(await self.publish(1), taker(0))
                await self.close_only(aid, taker(0))
                await self.db.prepare("UPDATE attempt_text_marks SET lost_calls = ? WHERE attempt_id = ?").bind(
                    lost_before, aid).run()
                await self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait))
                [mark] = await self.marks(aid)
                self.assertEqual(mark["next_try_at"], START + due)
                [endpoint] = await self.rows("SELECT paused_until FROM evaluation_endpoints")
                self.assertEqual(endpoint["paused_until"], long_pause)

    async def test_a_pause_found_only_when_reserving_keeps_the_first_entrys_time_too(self):
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")

        def refused_while_another_run_pauses_the_second(request):
            self.pause_the_second_until(START + 6 * HOUR)
            return NO_CREDIT

        self.first.answer = refused_while_another_run_pauses_the_second
        aid = await self.take(1)
        self.assertEqual(len(self.second.calls), 0)
        self.assertEqual([(m["reason"], m["next_try_at"]) for m in await self.marks(aid)],
                         [("marking paused at this model", START + HOUR)])

    async def test_a_capped_entry_before_a_paused_one_is_looked_at_again_in_its_own_time(self):
        await self.add_entry(FAKE, "first-model", cap=0.000001)
        await self.add_entry(OTHER, "second-model")
        self.pause_the_second_until(START + 6 * HOUR)
        aid = await self.take(1)
        self.assertEqual({m["next_try_at"] for m in await self.marks(aid)}, {recheck_at(START)})

    async def test_the_spend_limit_429_is_a_credit_refusal_and_not_a_rate_limit(self):
        body = json.dumps({"type": "error", "error": {
            "type": "rate_limit_error", "message": "Spend limit reached.",
            "details": {"error_code": "enforced_spend_limit_reached"}}})
        self.assertEqual(failure_outcome(429, body), OUT_OF_CREDIT)
        plain = json.dumps({"type": "error", "error": {"type": "rate_limit_error", "message": "Slow down."}})
        self.assertEqual(failure_outcome(429, plain), "http_error")
        self.assertEqual(failure_outcome(429, "not json"), "http_error")


# -- cap reached, no entry, a daily limit ------------------------------------------------

class NothingToCallTest(RecoveryCase):
    async def test_with_no_entry_answers_wait_and_all_are_marked_once_one_is_added(self):
        sid = await self.publish(8)
        mine = await self.take(8, taker(0), sid)
        theirs = await self.take(8, taker(1), sid)
        for aid in (mine, theirs):
            self.assertEqual({(m["status"], m["reason"], m["next_try_at"], m["tries"]) for m in await self.marks(aid)},
                             {("awaiting", "no evaluator configured", START + HOUR, 0)})
        self.assertEqual(await self.standing(mine), (CHOICE_MAX, CHOICE_MAX + 32, 8, 0, True))
        waiting = CountingD1(self.db)
        await self.minutes(30, waiting)
        # Marking: one read a minute, and no call. The alerts (ADR 0033): one read a minute;
        # and for the two quizzes that are waiting, one transaction in each of the sixteen
        # minutes until their takers are told, and one more to record that.
        self.assertEqual(waiting.subrequests, 30 + 30 + 16 + 1)
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (0, 0))
        # The admin adds a key and an entry, and clicks nothing else.
        await self.add_entry()
        await self.minutes(1)
        await self.minutes(1)                                   # sixteen answers: thirteen, then three
        for aid in (mine, theirs):
            self.assertEqual(await self.state(aid), [("marked", 2, None)] * 8)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 16)
        self.assertEqual(len(self.first.calls), 16)
        self.assertEqual(await self.standing(mine), (CHOICE_MAX + 16, CHOICE_MAX + 32, 0, 0, False))
        await self.assert_never_a_zero_or_a_flag(mine)

    async def test_a_reached_cap_makes_no_call_and_marking_resumes_when_the_cap_is_raised(self):
        await self.add_entry(cap=0.000001)                      # no room for even one call
        aid = await self.take(3)
        self.assertEqual({(m["status"], m["reason"], m["next_try_at"], m["tries"]) for m in await self.marks(aid)},
                         {("awaiting", "monthly cap reached", START + HOUR, 0)})
        await self.minutes(3 * 60)                              # looked at again each hour: still no room
        self.assertEqual(len(self.first.calls), 0)
        self.assertEqual(await self.ledger(), [])
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": 5, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 3)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)
        self.assertEqual(len(self.first.calls), 3)

    async def test_a_retry_needs_room_under_the_cap_exactly_as_a_first_call_does(self):
        await self.add_entry()
        await self.take(1, taker(9))                            # one marked call, to read what a call reserves
        [first] = await self.ledger()
        reserve, spent = first["reserved_micros"], first["cost_micros"]
        cap = spent + 2 * reserve + reserve // 2                # room for two more calls kept in full, not three
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": cap / 1_000_000, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
        self.first.answer = always(TIMED_OUT)
        aid = await self.take(1, taker(0))
        await self.minutes(24 * 60)
        # Two timed-out calls are kept as spend. The third try is refused by the cap, with
        # no call, and it stays so: the retries never spent past the cap.
        self.assertEqual(len([c for c in await self.ledger() if c["attempt_id"] == aid]), 2)
        self.assertEqual(len(self.first.calls), 3)
        [mark] = await self.marks(aid)
        self.assertEqual((mark["status"], mark["reason"], mark["lost_calls"], mark["failed_at"], mark["tries"]),
                         ("awaiting", "monthly cap reached", 2, None, 2))
        self.assertEqual(await self.spent(), spent + 2 * reserve)
        self.assertLessEqual(await self.spent(), cap)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 4, 1, 0, True))


class DailyLimitTest(RecoveryCase):
    settings = EvaluationSettings(user_daily=1, global_daily=1_000)

    async def test_a_daily_limit_is_waited_out_and_the_answer_is_marked_the_next_day_by_itself(self):
        await self.add_entry()
        await self.take(1)
        second = await self.take(1)
        [mark] = await self.marks(second)
        self.assertEqual((mark["status"], mark["reason"], mark["next_try_at"]),
                         ("awaiting", "daily limit per person reached", recheck_at(START)))
        midnight = (START // DAY + 1) * DAY
        await self.minutes((midnight - START) // MIN)           # the rest of the UTC day
        self.assertEqual(len(self.first.calls), 1)
        await self.minutes(1)                                   # the first tick of the next one
        self.assertEqual(await self.state(second), [("marked", 2, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(second), CHOICE_MAX + 2)
        self.assertEqual(len(self.first.calls), 2)


# -- an unusable reply -------------------------------------------------------------------

class UnusableReplyTest(RecoveryCase):
    async def follow(self, minutes: int) -> list[int]:
        """Let ``minutes`` pass and return the minutes at which a call was made."""
        called = []
        for minute in range(1, minutes + 1):
            before = len(self.first.calls)
            await self.minutes(1)
            if len(self.first.calls) > before:
                called.append(minute)
        return called

    async def test_three_unusable_replies_make_it_couldnt_be_marked_never_a_zero_and_no_fourth_call(self):
        await self.add_entry()
        unusable = iter((NOT_A_VERDICT, DECLINED, CUT_SHORT))
        self.first.answer = lambda request: works(request) if request.item.answer.startswith("3") else next(unusable)
        aid = await self.take(2, levels=[3, 4])                 # "4 ..." is the answer the model cannot mark
        self.assertEqual(await self.state(aid), [("marked", 3, None), ("awaiting", 0, "invalid reply")])
        self.assertEqual((await self.marks(aid))[1]["next_try_at"], START + MIN)
        # A second try a minute later, a third five minutes after that, and never a fourth.
        self.assertEqual(await self.follow(24 * 60), [1, 6])
        [_, failed] = await self.marks(aid)
        self.assertEqual((failed["status"], failed["awarded"], failed["tries"], failed["bad_replies"],
                          failed["failed_at"], failed["reason"]),
                         ("awaiting", 0, BAD_REPLY_LIMIT, BAD_REPLY_LIMIT, START + 6 * MIN, "reply cut off"))
        shown = {q["text_answer"][0]: (q["evaluation"], q["awarded_points"], q["feedback"])
                 for q in (await self.results(aid))["questions"] if q["kind"] == "subjective"}
        self.assertEqual(shown, {"3": ("marked", 3, "Stand-in feedback."), "4": ("unmarked", None, None)})
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 3, CHOICE_MAX + 8, 0, 1, True))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)
        queue = (await self.page())["queue"]
        self.assertEqual((queue["awaiting"], queue["unmarked"], queue["unmarked_reasons"], queue["flagged"]),
                         (0, 1, {"reply cut off": 1}, 0))
        history = (await self.ok(self.api, "GET", "/attempts", ident=taker(0)))["attempts"]
        self.assertEqual([(h["score"], h["awaiting_count"], h["unmarked_count"], h["provisional"]) for h in history],
                         [(CHOICE_MAX + 3, 0, 1, True)])
        # The endpoint answered every time, so it is not paused and others are not held up.
        self.assertIsNone(await self.endpoint())
        self.assertIn('{"event": "evaluation_gave_up", "reason": "reply cut off"}', self.logs)
        await self.assert_never_a_zero_or_a_flag(aid)

    async def test_an_admin_rerun_gives_a_couldnt_be_marked_answer_three_more_tries(self):
        await self.add_entry()
        self.first.answer = always(NOT_A_VERDICT)
        aid = await self.take(1, levels=[4])
        await self.follow(60)
        self.assertEqual((len(self.first.calls), (await self.standing(aid))[3]), (3, 1))
        got = await self.rerun()                                # the reply is unusable again
        self.assertEqual(got, {"attempts_tried": 1, "still_awaiting": 1, "unmarked": 0})
        self.assertEqual(await self.follow(60), [1, 6])         # and the trigger carries its new tries on
        self.assertEqual(len(self.first.calls), 6)
        [failed] = await self.marks(aid)
        self.assertEqual((failed["tries"], failed["bad_replies"], failed["failed_at"] is not None), (6, 3, True))
        self.first.answer = works                               # until the model can mark it
        got = await self.rerun()
        self.assertEqual(got, {"attempts_tried": 1, "still_awaiting": 0, "unmarked": 0})
        self.assertEqual(await self.state(aid), [("marked", 4, None)])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 4, 0, 0, False))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        self.assertEqual(len(self.first.calls), 7)
        [marked] = await self.marks(aid)
        self.assertEqual((marked["failed_at"], marked["next_try_at"]), (None, None))

    async def test_two_unusable_replies_and_then_a_verdict_is_a_mark(self):
        await self.add_entry()
        self.first.answer = in_turn(DECLINED, NOT_A_VERDICT)
        aid = await self.take(1, levels=[1])
        self.assertEqual(await self.follow(30), [1, 6])
        self.assertEqual(await self.state(aid), [("marked", 1, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 1)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 1, CHOICE_MAX + 4, 0, 0, False))

    async def test_an_answer_too_long_to_send_couldnt_be_marked_without_a_call(self):
        from quiz_app.rubric import MAX_CALL_CHARS

        await self.add_entry()
        aid = await self.answer(await self.publish(2), taker(0))
        await self.db.prepare(
            "UPDATE attempt_questions SET model_answer = ? WHERE id = "
            "(SELECT MAX(attempt_question_id) FROM attempt_text_answers WHERE attempt_id = ?)"
        ).bind("a" * (MAX_CALL_CHARS + 1), aid).run()
        await self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait))
        self.assertEqual(sorted(await self.state(aid)), [("awaiting", 0, "too long to evaluate"), ("marked", 2, None)])
        [too_long] = [m for m in await self.marks(aid) if m["status"] == "awaiting"]
        self.assertEqual((too_long["tries"], too_long["failed_at"]), (0, START))
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 2, CHOICE_MAX + 8, 0, 1, True))
        await self.minutes(60)
        self.assertEqual(len(self.first.calls), 1)
        await self.assert_never_a_zero_or_a_flag(aid)


# -- the most one answer can cost --------------------------------------------------------

class CallBoundTest(RecoveryCase):
    async def test_one_answer_never_causes_more_than_eight_calls_that_could_be_charged(self):
        # The worst order there is: every count taken to one short of its limit before the
        # last call. Two unusable replies, five calls with no usable response, then one more.
        await self.add_entry()
        self.first.answer = in_turn(NOT_A_VERDICT, TIMED_OUT, TIMED_OUT, DECLINED, TIMED_OUT, TIMED_OUT, TIMED_OUT,
                                    TIMED_OUT, TIMED_OUT, TIMED_OUT)
        aid = await self.take(1)
        await self.minutes(3 * 24 * 60)
        self.assertEqual(len(self.first.calls), (BAD_REPLY_LIMIT - 1) + (LOST_CALL_LIMIT - 1) + 1)
        self.assertEqual(len(self.first.calls), 8)
        [failed] = await self.marks(aid)
        self.assertEqual((failed["status"], failed["tries"], failed["bad_replies"], failed["lost_calls"],
                          failed["failed_at"] is not None), ("awaiting", 8, 2, 6, True))
        # Every one of them passed the same reservation: eight ledger rows, all settled.
        self.assertEqual(len(await self.ledger()), 8)
        self.assertEqual(await self.in_flight_in_ledger(), 0)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 4, 0, 1, True))
        self.assertEqual(self.first.peak, {"stand-in-model": 1})

    async def test_no_run_spends_more_than_the_free_plan_allows_however_its_calls_end(self):
        replies = {
            "every call times out": always(TIMED_OUT),
            "every call is rate limited": always(rate_limited(30)),
            "every reply is unusable": always(NOT_A_VERDICT),
            "the key is refused": always(KEY_REFUSED),
        }
        for n, (name, reply) in enumerate(replies.items()):
            with self.subTest(name):
                self.first.answer = works
                await self.add_entry(FAKE, f"model-{n}", label=f"key {n}")
                sid = await self.publish(14)
                aid = await self.answer(sid, taker(n))
                self.first.answer = reply
                submit = CountingD1(self.db)
                before = len(self.first.calls)
                await self.respond_then(aid, taker(n), submit)
                await self.after_response.pop()
                self.assertLessEqual(submit.subrequests + len(self.first.calls) - before + 5, FREE_PLAN_SUBREQUESTS)
                for _ in range(90):
                    tick, before = CountingD1(self.db), len(self.first.calls)
                    await self.minutes(1, tick)
                    self.assertLessEqual(tick.subrequests + len(self.first.calls) - before + 5, FREE_PLAN_SUBREQUESTS)
                again, before = CountingD1(self.db), len(self.first.calls)
                await self.ok(self.invocation(again, sleep=self.slot_wait), "POST", "/admin/evaluations/rerun")
                self.assertLessEqual(again.subrequests + len(self.first.calls) - before + 5, FREE_PLAN_SUBREQUESTS)
                self.assertLessEqual(max(self.first.peak.values()), SLOT_LIMIT)
                await self.assert_total_is_the_sum_of_the_stored_rows(aid)
                await self.assert_never_a_zero_or_a_flag_for(aid, taker(n))
                # Leave nothing behind for the next case: its entry and what waits on it.
                page = await self.page()
                await self.ok(self.api, "DELETE", f"/admin/evaluators/keys/{page['keys'][0]['id']}")
                await self.db.prepare("DELETE FROM attempt_text_marks").run()

    async def assert_never_a_zero_or_a_flag_for(self, aid: str, who) -> None:
        shown = [(q["evaluation"], q["awarded_points"]) for q in (await self.results(aid, who))["questions"]
                 if q["kind"] == "subjective"]
        self.assertTrue(all(e in ("awaiting", "unmarked") and a is None for e, a in shown), shown)


# -- a run cut off midway ----------------------------------------------------------------

class CutOffTest(RecoveryCase):
    async def test_a_run_the_runtime_ends_midway_is_picked_up_and_nothing_is_marked_twice(self):
        await self.add_entry()
        levels = [4, 3, 2, 1, 4, 3, 2, 1]
        prompts = [q.prompt for q in written(8)]
        aid = await self.answer(await self.publish(8), taker(0), levels)
        self.first.hold = True
        ending = GoneD1(self.db)
        head_start = asyncio.create_task(self.submit(aid, taker(0), self.invocation(ending, sleep=self.slot_wait)))
        await self.idle()
        saved = []
        for _ in range(2):                                      # two are marked and saved
            saved.append(self.first.open[0][0].item.question)
            self.first.end(0)
            await self.idle()
        self.assertEqual((len(self.first.calls), self.first.in_flight()), (7, SLOT_LIMIT))
        in_flight = [request.item.question for request, _, _ in self.first.open]
        [not_started] = set(prompts) - set(saved) - set(in_flight)
        # The runtime ends the invocation: five calls in flight, one answer not started.
        # Nothing it does from here reaches the database: no save, no hand-back, no settle.
        ending.end()
        head_start.cancel()
        await asyncio.gather(head_start, return_exceptions=True)
        self.assertEqual(self.first.in_flight(), 0)
        held = [m for m in await self.marks(aid) if m["claim"] is not None]
        self.assertEqual((len(held), await self.in_flight_in_ledger()), (6, SLOT_LIMIT))
        so_far = sum(m["awarded"] for m in await self.marks(aid) if m["prompt"] in saved)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + so_far)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + so_far, CHOICE_MAX + 32, 6, 0, True))

        # For three minutes the claims stand: the trigger and a re-run leave the answers alone.
        self.first.hold = False
        await self.minutes(3)
        self.assertEqual((await self.rerun())["attempts_tried"], 0)
        self.assertEqual(len(self.first.calls), 7)
        # Then the trigger takes them over and marks each once. Nobody clicked anything.
        watch = WatchingD1(self.db)
        await self.minutes(1, watch)
        self.assertEqual(watch.broken, [])
        self.assertEqual(watch.mark_writes, 6)
        marks = await self.marks(aid)
        self.assertEqual([(m["status"], m["awarded"]) for m in marks], [("marked", float(level)) for level in levels])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + sum(levels))
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + sum(levels), CHOICE_MAX + 32, 0, 0, False))
        # The five that were in flight were sent twice. The run that never finished is
        # counted on every answer it held, sent or not, and as no lost call. Each has
        # exactly one mark.
        expected = {**{p: (1, 0) for p in saved}, **{p: (2, 1) for p in in_flight}, not_started: (1, 1)}
        self.assertEqual({m["prompt"]: (m["tries"], m["cut_offs"]) for m in marks}, expected)
        self.assertEqual({m["lost_calls"] for m in marks}, {0})
        sent = [request.item.question for request, _ in self.first.calls]
        self.assertEqual({prompt: sent.count(prompt) for prompt in prompts},
                         {prompt: tries for prompt, (tries, _) in expected.items()})
        # What the lost calls reserved stays as spend: they may have been billed.
        calls = await self.ledger()
        self.assertEqual(sorted(str(c["outcome"]) for c in calls), ["None"] * 5 + ["ok"] * 8)
        self.assertEqual(await self.spent(), 8 * 20 + 5 * calls[0]["reserved_micros"])
        await self.minutes(60)
        self.assertEqual(len(self.first.calls), 13)

    async def test_a_run_cancelled_in_good_order_hands_its_answers_back_at_once(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(7), taker(0))
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.first.end(0)
        await self.idle()
        head_start.cancel()
        await asyncio.gather(head_start, return_exceptions=True)
        marks = await self.marks(aid)
        self.assertEqual(sorted((m["status"], m["claim"], m["reason"] or "") for m in marks),
                         [("awaiting", None, "not reached in this run")] * 6 + [("marked", None, "")])
        self.first.hold = False
        await self.minutes(1)                                   # due at the next tick, not in three minutes
        self.assertEqual(await self.state(aid), [("marked", 2, None)] * 7)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 14)

    async def test_a_reply_that_arrives_after_its_run_lost_the_claim_changes_nothing(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(1), taker(0), [4])
        self.first.hold = True
        slow = asyncio.create_task(self.submit(aid, taker(0), self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.clock.advance(CUT_OFF_WAITS_MS[0] + 1)             # longer than a real call can last
        sweep = asyncio.create_task(self.sweep())
        await self.idle()
        self.assertEqual(self.first.in_flight(), 2)             # the same answer, sent by both
        self.first.end(1, verdict(2, "The run that holds the claim."))
        await sweep
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.first.end(0, verdict(4, "The run that lost it."))
        await slow
        [mark] = await self.rows("SELECT status, awarded, level, feedback FROM attempt_text_marks")
        self.assertEqual(mark, {"status": "marked", "awarded": 2.0, "level": 2,
                                "feedback": "The run that holds the claim."})
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2)
        self.assertEqual([c["outcome"] for c in await self.ledger()], ["ok", "ok"])   # both calls are on the books

    async def test_a_claim_left_behind_is_taken_over_after_3_6_12_24_48_then_60_minutes_by_any_run(self):
        await self.add_entry()
        for n, take_over in enumerate(("a sweep", "a re-run", "a submit")):
            aid = await self.answer(await self.publish(1), taker(n))
            await self.close_only(aid, taker(n))
            runs = {"a sweep": self.sweep, "a re-run": self.rerun,
                    "a submit": lambda: self.submit(aid, taker(n), self.invocation(sleep=self.slot_wait))}
            for cut_offs, wait in enumerate((3, 6, 12, 24, 48, 60, 60)):
                with self.subTest(take_over, cut_offs=cut_offs):
                    # A run claims it and is never heard of again.
                    self.assertEqual(len(await self.repo.claim(f"lost-{cut_offs}", self.clock.now_ms(), 10)), 1)
                    before = len(self.first.calls)
                    self.clock.advance(wait * MIN)             # at the time exactly: still held
                    await runs[take_over]()
                    self.assertEqual(await self.repo.claim("early", self.clock.now_ms(), 10), [])
                    self.assertEqual(len(self.first.calls), before)
                    self.clock.advance(1)
            await runs[take_over]()
            [mark] = await self.marks(aid)
            self.assertEqual((mark["status"], mark["cut_offs"], mark["lost_calls"], mark["tries"]), ("marked", 7, 0, 1))

    async def test_runs_cut_off_again_and_again_never_end_an_answer(self):
        await self.add_entry()
        aid = await self.take(1, db=self.dying_db())
        calls_at = [0]
        for minute in range(1, 24 * 60 + 1):
            before = len(self.first.calls)
            await self.minutes(1, self.dying_db())
            if len(self.first.calls) > before:
                calls_at.append(minute)
        # Every run dies with its call in flight. Each is taken over later than the last, and
        # at the long end the answer is sent at most once an hour.
        waits = [later - earlier for earlier, later in zip(calls_at, calls_at[1:])]
        self.assertEqual(waits[:5], [4, 7, 13, 25, 49])
        self.assertEqual(set(waits[5:]), {61})
        self.assertGreater(len(calls_at), 3 * LOST_CALL_LIMIT)
        [mark] = await self.marks(aid)
        self.assertEqual((mark["status"], mark["failed_at"], mark["lost_calls"], mark["cut_offs"]),
                         ("awaiting", None, 0, len(calls_at) - 1))
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 4, 1, 0, True))
        # The runs live again: the next one to take it over marks it.
        self.first.answer = works
        await self.minutes(61)
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2)

    def dying_db(self) -> GoneD1:
        """The binding of an invocation that the runtime ends as its first call replies."""
        db = GoneD1(self.db)
        self.first.answer = lambda request: db.end() or works(request)
        return db


# -- the background run and the admin re-run, at the same moment -------------------------

class SweepAndRerunTest(RecoveryCase):
    async def test_a_sweep_and_a_rerun_side_by_side_send_each_answer_once(self):
        await self.add_entry()
        sid = await self.publish(6)
        waiting = []
        for n in range(3):
            aid = await self.answer(sid, taker(n))
            await self.close_only(aid, taker(n))
            waiting.append(aid)
        self.first.hold = True
        watch = WatchingD1(self.db)
        sweep = asyncio.create_task(self.invocation(watch).sweep())
        rerun = asyncio.create_task(self.ok(self.invocation(watch), "POST", "/admin/evaluations/rerun"))
        await self.idle()
        # Eighteen answers. The sweep claimed thirteen and the re-run the five left: no
        # answer is held by both. Five calls are in flight, the sweep's; the re-run's five
        # answers found the endpoint full and wait for a slot.
        self.assertEqual((self.first.in_flight(), self.slot_waiters), (SLOT_LIMIT, 5))
        await self.assert_the_ledger_agrees(self.first)
        claims = await self.rows("SELECT claim, COUNT(*) AS n FROM attempt_text_marks GROUP BY claim")
        self.assertEqual(sorted(c["n"] for c in claims), [5, 13])
        while not sweep.done():                                 # the sweep refills each slot it frees
            self.first.end(0)
            await self.idle()
            await self.assert_the_ledger_agrees(self.first)
        await self.let_waiting_ask_again()                      # now the re-run's answers get theirs
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
        while not rerun.done():
            self.first.end(0)
            await self.idle()
        self.assertEqual((await rerun), {"attempts_tried": 1, "still_awaiting": 0, "unmarked": 0})
        self.assertEqual(watch.broken, [])
        self.assertEqual(watch.mark_writes, 18)
        sent = sorted((request.item.question, request.item.answer) for request, _ in self.first.calls)
        self.assertEqual(len(sent), 18)
        for aid in waiting:
            self.assertEqual([(m["status"], m["awarded"], m["tries"]) for m in await self.marks(aid)],
                             [("marked", 2, 1)] * 6)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 12)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        self.assertEqual(sorted(c["trigger"] for c in await self.ledger()), ["rerun"] * 5 + ["submit"] * 13)


class SweepAndRerunOnSeparateConnectionsTest(FileCase):
    async def test_sweeps_and_reruns_sent_at_the_same_moment_mark_each_answer_once(self):
        stand_in = FakeEvaluator()  # the deterministic stand-in: answers at once, counts its calls
        providers = {FAKE: fake_provider(stand_in)}
        self.providers = lambda: providers
        self.api = self.invocation()
        await self.add_entry(model="fake-overlap")
        sid = await self.publish(3)

        async def sweep(db):
            return await self.invocation(db, sleep=self.a_turn).sweep()

        async def rerun(db):
            return await self.invocation(db, sleep=self.a_turn).handle("POST", f"{P}/admin/evaluations/rerun", None, ADMIN)

        for round_ in range(5):
            who = taker(round_)
            aid = await self.answer(sid, who)
            await self.close_only(aid, who)                     # closed, every answer due, none sent
            before = len(stand_in.calls)
            results = self.at_the_same_moment([sweep, rerun, sweep, rerun])
            with self.subTest(round=round_):
                self.assertEqual([results[1][0], results[3][0]], [200, 200])
                self.assertEqual(results[0] + results[2] + results[1][1]["attempts_tried"]
                                 + results[3][1]["attempts_tried"], 1)        # one of the four took the attempt
                sent = [call.item.question for call, _ in stand_in.calls[before:]]
                self.assertEqual(sorted(sent), sorted(q.prompt for q in written(3)))
                self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(aid)], [("marked", 1)] * 3)
                await self.assert_total_is_the_sum_of_the_stored_rows(aid)


# -- the one rule for what a "couldn't be marked" answer does to a score -----------------

class ScoreStandingTest(unittest.TestCase):
    def test_a_couldnt_be_marked_answer_counts_like_a_waiting_one(self):
        self.assertFalse(score_is_provisional(WrittenStanding()))
        self.assertTrue(score_is_provisional(WrittenStanding(awaiting=2)))
        self.assertTrue(score_is_provisional(WrittenStanding(unmarked=1)))

    def test_when_an_answer_is_looked_at_again_with_no_call_made(self):
        self.assertEqual(recheck_at(START), START + HOUR)
        midnight = (START // DAY + 1) * DAY
        self.assertEqual(recheck_at(midnight - 10 * MIN), midnight)       # the day and the month roll over then
        self.assertEqual(recheck_at(midnight), midnight + HOUR)


if __name__ == "__main__":
    unittest.main()
