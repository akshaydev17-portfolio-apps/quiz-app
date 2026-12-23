"""What a taker is told about a written answer without a mark, and how the open results page
learns of new marks (ADR 0031): each stored cause and the status it yields, what the taker's
JSON may carry, the score in each mix, the read the page repeats, and the start warning.

The backend is the real one, in this process, over a real SQLite database: the same ``Api``,
services and SQL the Worker runs, with nothing of the store mocked. Each state below is
reached the way the app reaches it, by a submit and the every-minute trigger
(``test_marking_recovery.RecoveryCase``), and never by writing the rows by hand, except
where a test says so.

THE EVALUATOR HERE IS A STAND-IN. ``StandInEndpoint`` is not a model and calls nothing: every
mark, 429, outage, timeout, refused key and unusable reply below is a reply the test
scripted. No test here makes a network call, uses a key or runs on Cloudflare, and none
shows that a real model marks an answer or that a real provider fails this way.

Run:  python3 test/test_marking_status.py
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import unittest
from types import SimpleNamespace

import helpers  # noqa: F401  (sys.path)

from test_evaluation import ADMIN, ADMIN_ONLY_KEYS, START, StandInCipher, _keys, written_set  # noqa: E402
from test_marking_parallel import CHOICE_MAX, OTHER, FailingD1, taker  # noqa: E402
from test_marking_recovery import (  # noqa: E402
    CUT_SHORT,
    DAY,
    DECLINED,
    HOUR,
    KEY_REFUSED,
    MIN,
    NO_CREDIT,
    NO_SUCH_MODEL,
    NOT_A_VERDICT,
    OUTAGE,
    TIMED_OUT,
    GoneD1,
    RecoveryCase,
    always,
    in_turn,
    rate_limited,
    works,
)

from quiz_app.evaluators import FAKE, fake_provider
from quiz_app.models import (
    BEING_MARKED,
    COULD_NOT_BE_MARKED,
    LIMIT_REACHED,
    MARKING_PAUSED,
    MARKING_UNAVAILABLE,
    NOT_SET_UP,
)
from quiz_app.rubric import EvaluationItem, build_request
from quiz_app.services import evaluation, keyring
from quiz_app.services.evaluation import TAKER_STATUS, EvaluationSettings, estimate_micros
from quiz_app.validation import QuestionImport

FIVE = {BEING_MARKED, NOT_SET_UP, MARKING_PAUSED, LIMIT_REACHED, COULD_NOT_BE_MARKED}
ME = taker(0)


class StatusCase(RecoveryCase):
    """``RecoveryCase`` with the taker's own readings of an attempt."""

    async def marking(self, aid: str, who=ME, api=None) -> dict:
        return await self.ok(api or self.api, "GET", f"/attempts/{aid}/marking", ident=who)

    async def shown(self, aid: str, who=ME) -> list[str | None]:
        """Each written answer's ``marking_status`` as the results page is given it, in the
        order served, after checking that the read the open page repeats says the same of
        every answer and of the score."""
        results = await self.results(aid, who)
        written = [q for q in results["questions"] if q["kind"] == "subjective"]
        again = await self.marking(aid, who)
        fields = ("id", "points", "awarded_points", "evaluation", "marking_status", "feedback", "ask_again")
        self.assertEqual(sorted(again["answers"], key=lambda a: a["id"]),
                         sorted(({f: q[f] for f in fields} for q in written), key=lambda a: a["id"]))
        self.assertEqual(again["attempt"], {k: results["attempt"][k] for k in again["attempt"]})
        for q in written:
            # A status is given to exactly the answers without a mark, and it is one of five.
            if q["evaluation"] in ("awaiting", "unmarked"):
                self.assertIn(q["marking_status"], FIVE)
                self.assertEqual(q["marking_status"] == COULD_NOT_BE_MARKED, q["evaluation"] == "unmarked")
                self.assertIsNone(q["awarded_points"])
            else:
                self.assertIsNone(q["marking_status"])
        return [q["marking_status"] for q in written]

    async def reasons(self, aid: str) -> set[str | None]:
        return {m["reason"] for m in await self.marks(aid) if m["status"] == "awaiting"}

    async def lose_head_start(self, answers: int = 2, who=ME) -> str:
        """Submit, with the head start lost before it claims anything: every answer is due,
        untried, with no reason stored."""
        aid = await self.answer(await self.publish(answers), who)
        await self.close_only(aid, who)
        self.assertEqual({(m["reason"], m["next_try_at"]) for m in await self.marks(aid)}, {(None, None)})
        return aid

    async def set_cap(self, micros: int) -> None:
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": micros / 1_000_000, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})

    async def warning(self, sid: int, who=ME) -> str | None:
        """What the start page of the set is given to warn this person about."""
        intro = await self.ok(self.api, "GET", f"/sets/{sid}", ident=who)
        self.assertIn(intro["marking_unavailable"], (None, *MARKING_UNAVAILABLE))
        return intro["marking_unavailable"]

    def reopen(self) -> None:
        """A fresh invocation for the test's own reads, after something it is built from
        (the cipher) changed."""
        self.api = self.invocation()


# -- each stored cause and the status it yields -------------------------------------------

class BeingMarkedTest(StatusCase):
    async def test_an_answer_not_tried_yet_is_being_marked_when_a_call_could_be_made(self):
        await self.add_entry()
        aid = await self.lose_head_start(2)
        self.assertEqual(await self.shown(aid), [BEING_MARKED] * 2)
        await self.minutes(1)
        self.assertEqual(await self.shown(aid), [None, None])   # marked: no status any more
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 8, 0, 0, False))

    async def test_answers_a_run_holds_are_being_marked_while_their_calls_are_in_flight(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(7), ME)
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, ME, self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.assertEqual(self.first.in_flight(), 5)
        self.assertEqual({m["claim"] is not None for m in await self.marks(aid)}, {True})
        self.assertEqual(await self.shown(aid), [BEING_MARKED] * 7)
        while not head_start.done():
            self.first.end(0)
            await self.idle()
        self.assertEqual(await self.shown(aid), [None] * 7)

    async def test_an_answer_in_flight_is_being_marked_though_the_cap_has_no_room_for_a_second_call(self):
        await self.add_entry()
        sid = await self.publish(1)
        await self.take(1, taker(9), sid)                       # one marked call, to read what a call reserves
        [first] = await self.ledger()
        await self.set_cap(first["cost_micros"] + first["reserved_micros"])
        aid = await self.answer(sid, ME)
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, ME, self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.assertEqual(self.first.in_flight(), 1)
        self.assertEqual(await self.shown(aid), [BEING_MARKED])
        due = await self.lose_head_start(1, taker(1))           # an answer that would need a new call
        self.assertEqual(await self.shown(due, taker(1)), [LIMIT_REACHED])
        self.first.end(0)
        await head_start
        self.assertEqual(await self.shown(aid), [None])

    async def test_calls_still_in_flight_are_being_marked_after_one_beside_them_paused_the_model(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(5), ME)
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, ME, self.invocation(sleep=self.slot_wait)))
        await self.idle()
        self.assertEqual(self.first.in_flight(), 5)
        self.first.end(0, rate_limited(600))
        await self.idle()
        self.assertEqual(sorted(await self.shown(aid)), [BEING_MARKED] * 4 + [MARKING_PAUSED])
        for _ in range(4):
            self.first.end(0)
        await head_start
        self.assertEqual(sorted(await self.shown(aid), key=str), [None] * 4 + [MARKING_PAUSED])

    async def test_a_claim_left_by_a_run_that_was_cut_off_counts_as_held_for_three_minutes_only(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(1), ME)
        gone = GoneD1(self.db)
        self.first.hold = True
        head_start = asyncio.create_task(self.submit(aid, ME, self.invocation(gone, sleep=self.slot_wait)))
        await self.idle()
        gone.end()
        self.first.end(0)
        await head_start
        self.first.hold = False
        self.first.answer = always(rate_limited(900))
        await self.take(1, taker(1))                            # somebody else's call pauses the model
        self.clock.advance(3 * MIN - 1)
        self.assertEqual(await self.shown(aid), [BEING_MARKED])
        self.clock.advance(1)
        [mark] = await self.marks(aid)
        self.assertIsNotNone(mark["claim"])
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])

    async def test_an_unusable_reply_that_will_be_tried_again_is_still_being_marked(self):
        await self.add_entry()
        for unusable, reason in ((NOT_A_VERDICT, "invalid reply"), (DECLINED, "model declined"),
                                 (CUT_SHORT, "reply cut off")):
            with self.subTest(reason=reason):
                self.first.answer = in_turn(unusable)
                aid = await self.take(1)
                [mark] = await self.marks(aid)
                self.assertEqual((mark["reason"], mark["next_try_at"], mark["failed_at"]),
                                 (reason, self.clock.now_ms() + MIN, None))
                self.assertEqual(await self.shown(aid), [BEING_MARKED])
                await self.minutes(1)
                self.assertEqual(await self.shown(aid), [None])

    async def test_an_answer_that_found_every_slot_busy_or_that_its_run_never_reached_is_being_marked(self):
        await self.add_entry()
        holding = await self.answer(await self.publish(5), taker(1))
        self.first.hold = True
        in_flight = asyncio.create_task(self.submit(holding, taker(1), self.invocation(sleep=self.slot_wait)))
        await self.idle()
        busy = await self.take(1)
        self.assertEqual(await self.reasons(busy), {evaluation.BUSY})
        self.assertEqual(await self.shown(busy), [BEING_MARKED])
        self.first.hold = False
        while not in_flight.done():
            self.first.end(0)
            await self.idle()
        unreached = await self.take(1, taker(2), db=FailingD1(self.db, 2))   # its run fails reading the routing
        self.assertEqual(await self.reasons(unreached), {evaluation.NOT_REACHED})
        self.assertEqual(await self.shown(unreached, taker(2)), [BEING_MARKED])

    async def test_an_answer_that_keeps_losing_its_call_is_paused_only_while_its_model_is(self):
        await self.add_entry()
        self.first.answer = lambda request: TIMED_OUT if request.item.answer.startswith("0") else works(request)
        sid = await self.publish(1)
        aid = await self.take(1, ME, sid, [0])
        for lost in range(1, 6):
            with self.subTest(lost=lost):
                [mark] = await self.marks(aid)
                self.assertEqual((mark["reason"], mark["lost_calls"], mark["failed_at"]), ("provider error", lost, None))
                self.assertEqual(await self.shown(aid), [MARKING_PAUSED])        # its lost call paused the model
                self.assertEqual(await self.warning(sid, taker(20)), MARKING_PAUSED)
                self.clock.advance(MIN + 1)                     # that pause is over
                sibling = await self.take(1, taker(lost), sid)
                self.assertEqual(await self.shown(sibling, taker(lost)), [None])
                if lost > 1:                                    # its own wait is longer than the pause
                    self.assertGreater(mark["next_try_at"], self.clock.now_ms())
                self.assertEqual(await self.shown(aid), [BEING_MARKED])
                self.assertIsNone(await self.warning(sid, taker(20)))
                self.clock.advance(max(0, mark["next_try_at"] - self.clock.now_ms()))
                await self.sweep()
        self.assertEqual(await self.shown(aid), [COULD_NOT_BE_MARKED])

    async def test_an_unusable_reply_waits_as_marking_stands_now(self):
        await self.add_entry()
        self.first.answer = in_turn(NOT_A_VERDICT, rate_limited(600))
        aid = await self.take(1)
        self.assertEqual(await self.shown(aid), [BEING_MARKED])
        await self.take(1, taker(1))                            # somebody else's call pauses the model
        [mark] = await self.marks(aid)
        self.assertEqual((mark["reason"], mark["next_try_at"]), ("invalid reply", self.clock.now_ms() + MIN))
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "DELETE", f"/admin/evaluators/{entry['id']}")
        self.assertEqual(await self.reasons(aid), {"invalid reply"})
        self.assertEqual(await self.shown(aid), [NOT_SET_UP])

    async def test_an_endpoint_whose_pause_is_over_is_being_marked_again_before_the_trigger_fires(self):
        await self.add_entry()
        self.first.answer = in_turn(rate_limited(150))
        aid = await self.take(1)
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
        self.clock.advance(151_000)                             # the pause has ended; no run yet
        self.assertEqual(await self.shown(aid), [BEING_MARKED])
        await self.sweep()
        self.assertEqual(await self.shown(aid), [None])


class NotSetUpTest(StatusCase):
    async def test_with_no_entry_an_answer_says_not_set_up_before_and_after_its_first_run(self):
        untried = await self.lose_head_start(2)
        self.assertEqual(await self.shown(untried), [NOT_SET_UP] * 2)
        tried = await self.take(2, taker(1))
        self.assertEqual(await self.reasons(tried), {"no evaluator configured"})
        self.assertEqual(await self.shown(tried, taker(1)), [NOT_SET_UP] * 2)
        # The hourly look, with still nothing set up, never reads as being marked.
        for _ in range(3):
            self.clock.advance(HOUR)
            self.assertEqual(await self.shown(tried, taker(1)), [NOT_SET_UP] * 2)
            await self.sweep()
            self.assertEqual(await self.shown(tried, taker(1)), [NOT_SET_UP] * 2)
        # The owner adds a key and an entry: the answers are due and say so at once.
        await self.add_entry()
        self.assertEqual(await self.shown(tried, taker(1)), [BEING_MARKED] * 2)
        await self.minutes(1)
        self.assertEqual(await self.shown(tried, taker(1)), [None, None])

    async def test_a_key_that_cannot_be_opened_is_not_set_up(self):
        await self.add_entry()
        for cipher, reason in ((None, keyring.NO_KEY_STORAGE), (StandInCipher(b"x" * 32), keyring.KEY_UNREADABLE)):
            with self.subTest(reason=reason):
                self.cipher = cipher
                self.reopen()
                untried = await self.lose_head_start(1)
                self.assertEqual(await self.shown(untried), [NOT_SET_UP])
                aid = await self.take(1)
                self.assertEqual(await self.reasons(aid), {reason})
                self.assertEqual(await self.shown(aid), [NOT_SET_UP])
        self.assertEqual(len(self.first.calls), 0)

    async def test_a_key_of_a_provider_this_app_no_longer_has_is_not_set_up(self):
        await self.add_entry()
        await self.db.prepare("UPDATE evaluator_keys SET provider = 'gone'").run()   # by hand: no route does this
        aid = await self.take(1)
        self.assertEqual(await self.reasons(aid), {keyring.UNKNOWN_PROVIDER})
        self.assertEqual(await self.shown(aid), [NOT_SET_UP])

    async def test_a_key_whose_values_are_no_longer_valid_is_not_set_up(self):
        await self.add_entry()
        self.providers = lambda: {FAKE: dataclasses.replace(fake_provider(self.first), build=lambda values, send: None)}
        self.reopen()
        aid = await self.take(1)
        self.assertEqual(await self.reasons(aid), {keyring.BAD_KEY_VALUES})
        self.assertEqual(await self.shown(aid), [NOT_SET_UP])


class LimitReachedTest(StatusCase):
    async def test_a_reached_monthly_cap_is_limit_reached_before_and_after_the_first_run(self):
        await self.add_entry(cap=0.000001)
        untried = await self.lose_head_start(1)
        self.assertEqual(await self.shown(untried), [LIMIT_REACHED])
        aid = await self.take(2, taker(1))
        self.assertEqual(await self.reasons(aid), {"monthly cap reached"})
        self.assertEqual(await self.shown(aid, taker(1)), [LIMIT_REACHED] * 2)
        self.clock.advance(HOUR)                                # the hourly look is due
        self.assertEqual(await self.shown(aid, taker(1)), [LIMIT_REACHED] * 2)
        # The owner raises the cap.
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": 5, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
        self.assertEqual(await self.shown(aid, taker(1)), [BEING_MARKED] * 2)
        await self.minutes(1)
        self.assertEqual(await self.shown(aid, taker(1)), [None, None])

    async def test_a_cap_with_room_left_but_not_for_one_call_is_limit_reached(self):
        await self.add_entry()
        await self.take(1, taker(9))                            # one marked call, to read what a call reserves
        [first] = await self.ledger()
        [entry] = (await self.page())["entries"]
        cap = first["cost_micros"] + first["reserved_micros"] // 2   # half a call's room
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": cap / 1_000_000, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
        self.assertEqual((await self.page())["entries"][0]["usable"], True)   # the admin page: not at the cap yet
        untried = await self.lose_head_start(1)
        self.assertEqual(await self.shown(untried), [LIMIT_REACHED])
        await self.sweep()
        self.assertEqual(await self.reasons(untried), {"monthly cap reached"})
        self.assertEqual(len(self.first.calls), 1)

    async def test_the_cap_is_judged_by_what_this_answer_and_this_set_would_reserve(self):
        await self.add_entry()
        sid = await self.publish(1, reveal_answers=False)
        await self.take(1, taker(9), sid)                       # one marked call, to read what a call reserves
        [first] = await self.ledger()
        spent, real = first["cost_micros"], first["reserved_micros"]
        empty = estimate_micros(SimpleNamespace(input_price_per_mtok=0.10, output_price_per_mtok=0.50),
                                build_request(EvaluationItem("", "", (), ""), False, "0" * 8))
        self.assertLess(empty, real - 1)                        # a call for nothing at all would still fit
        await self.set_cap(spent + real - 1)
        self.assertEqual(await self.warning(sid, taker(8)), LIMIT_REACHED)
        aid = await self.answer(sid, ME)
        await self.close_only(aid, ME)
        self.assertEqual(await self.shown(aid), [LIMIT_REACHED])
        await self.sweep()                                      # and a run agrees
        self.assertEqual(await self.reasons(aid), {"monthly cap reached"})
        self.assertEqual(len(self.first.calls), 1)
        await self.set_cap(1_000_000)
        self.assertIsNone(await self.warning(sid, taker(8)))
        self.assertEqual(await self.shown(aid), [BEING_MARKED])
        await self.sweep()
        self.assertEqual(await self.shown(aid), [None])

    async def test_answers_of_one_attempt_are_each_judged_by_their_own_size(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(2), ME, [3, 4])
        for q in (await self.ok(self.api, "GET", f"/attempts/{aid}", ident=ME))["questions"]:
            if q["kind"] == "subjective" and "question 1" in q["prompt"]:
                await self.ok(self.api, "PUT", f"/attempts/{aid}/answers/{q['id']}", {"text": "4" * 300}, ME, 204)
        await self.close_only(aid, ME)
        short, long = [
            estimate_micros(SimpleNamespace(input_price_per_mtok=0.10, output_price_per_mtok=0.50),
                            build_request(EvaluationItem(f"Written question {n}: why?", f"Because of reason number {n}.",
                                                         (), text), True, "0" * 16))
            for n, text in enumerate(("3 is what answer 0 is worth.", "4" * 300))]
        self.assertLess(short, long)
        await self.set_cap(long - 1)
        self.assertEqual(sorted(await self.shown(aid)), [BEING_MARKED, LIMIT_REACHED])


class PersonalDailyLimitTest(StatusCase):
    settings = EvaluationSettings(user_daily=1, global_daily=1_000)

    async def test_a_daily_limit_per_person_is_limit_reached_for_that_person_only(self):
        await self.add_entry()
        first = await self.take(1)
        self.assertEqual(await self.shown(first), [None])
        second = await self.lose_head_start(1)                  # untried: the limit is read, not stored yet
        self.assertEqual(await self.shown(second), [LIMIT_REACHED])
        await self.sweep()
        self.assertEqual(await self.reasons(second), {"daily limit per person reached"})
        self.assertEqual(await self.shown(second), [LIMIT_REACHED])
        self.assertEqual(len(self.first.calls), 1)
        # Somebody else's answer is not held by this person's limit.
        theirs = await self.lose_head_start(1, taker(1))
        self.assertEqual(await self.shown(theirs, taker(1)), [BEING_MARKED])
        # The next UTC day it is marked by itself.
        midnight = (self.clock.now_ms() // DAY + 1) * DAY
        await self.minutes((midnight - self.clock.now_ms()) // MIN + 1)
        self.assertEqual(await self.shown(second), [None])


class SiteDailyLimitTest(StatusCase):
    settings = EvaluationSettings(user_daily=1_000, global_daily=1)

    async def test_a_daily_limit_for_the_site_is_limit_reached(self):
        await self.add_entry()
        await self.take(1, taker(1))
        untried = await self.lose_head_start(1)
        self.assertEqual(await self.shown(untried), [LIMIT_REACHED])
        aid = await self.take(1, taker(2))
        self.assertEqual(await self.reasons(aid), {"daily limit for the site reached"})
        self.assertEqual(await self.shown(aid, taker(2)), [LIMIT_REACHED])


class PausedTest(StatusCase):
    async def test_a_failing_endpoint_is_paused_whatever_the_failure(self):
        await self.add_entry()
        for reply, reason in (
            (rate_limited(150), "provider rate limit, marking paused"),
            (OUTAGE, "provider failing, marking paused"),
            (NO_SUCH_MODEL, "entry refused by provider (check its model and address), marking paused"),
            (TIMED_OUT, "provider error"),
        ):
            with self.subTest(reason=reason):
                self.first.answer = in_turn(reply)
                aid = await self.take(1)
                self.assertEqual(await self.reasons(aid), {reason})
                self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
                # While the pause runs, somebody else's untried answer is paused too, and
                # so is one the next run finds the endpoint paused for.
                other = await self.lose_head_start(1, taker(1))
                self.assertEqual(await self.shown(other, taker(1)), [MARKING_PAUSED])
                await self.sweep()
                self.assertEqual(await self.shown(other, taker(1)), [MARKING_PAUSED])
                await self.minutes(8)                           # past any of these pauses: all marked
                self.assertEqual(await self.shown(aid), [None])
                self.assertEqual(await self.shown(other, taker(1)), [None])

    async def test_a_refused_key_and_a_key_out_of_credit_are_both_paused(self):
        for provider, reply, reason in ((FAKE, KEY_REFUSED, "key refused by provider"),
                                        (OTHER, NO_CREDIT, "out of credit at provider")):
            with self.subTest(reason=reason):
                endpoint = self.first if provider == FAKE else self.second
                await self.add_entry(provider, f"{provider}-model")
                endpoint.answer = always(reply)
                aid = await self.take(1)
                self.assertEqual(await self.reasons(aid), {reason})
                self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
                # Its hourly test call is due and no run has made it yet: still paused, since
                # the key is still marked. The call is made and refused: paused.
                self.clock.advance(HOUR + 1)
                calls = len(endpoint.calls)
                self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
                await self.sweep()
                self.assertEqual(len(endpoint.calls), calls + 1)
                self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
                # The key works again with nobody touching the app.
                endpoint.answer = works
                await self.minutes(61)
                self.assertEqual(await self.shown(aid), [None])
                [entry] = (await self.page())["entries"]
                await self.ok(self.api, "DELETE", f"/admin/evaluators/{entry['id']}")

    async def test_with_a_second_entry_that_works_a_refused_key_pauses_nothing(self):
        self.first.answer = always(KEY_REFUSED)
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        await self.take(1, taker(1))                            # marks the first key refused
        aid = await self.lose_head_start(1)
        self.assertEqual(await self.shown(aid), [BEING_MARKED])


class CouldNotBeMarkedTest(StatusCase):
    async def test_three_unusable_replies_end_as_could_not_be_marked(self):
        await self.add_entry()
        self.first.answer = lambda request: works(request) if request.item.answer.startswith("3") else NOT_A_VERDICT
        aid = await self.take(2, levels=[3, 4])
        await self.minutes(7)                                   # 1 and 5 minutes of waits
        marks = await self.marks(aid)
        self.assertEqual([(m["status"], m["bad_replies"], m["failed_at"] is not None) for m in marks],
                         [("marked", 0, False), ("awaiting", 3, True)])
        shown = await self.shown(aid)
        self.assertEqual(sorted(shown, key=str), [None, COULD_NOT_BE_MARKED])
        # No 0 was written, its marks stay in the maximum, and the score is not final.
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 3, CHOICE_MAX + 8, 0, 1, True))

    async def test_an_answer_too_long_to_send_is_could_not_be_marked(self):
        from quiz_app.rubric import MAX_CALL_CHARS

        await self.add_entry()
        aid = await self.answer(await self.publish(1), ME)
        await self.db.prepare(                                   # by hand: no route stores a text this long
            "UPDATE attempt_questions SET model_answer = ? WHERE attempt_id = ? AND kind = 'subjective'"
        ).bind("a" * (MAX_CALL_CHARS + 1), aid).run()
        await self.submit(aid, ME, self.invocation(sleep=self.slot_wait))
        self.assertEqual(await self.reasons(aid), {"too long to evaluate"})
        self.assertEqual(await self.shown(aid), [COULD_NOT_BE_MARKED])


class MixedTest(StatusCase):
    async def test_one_attempt_can_hold_a_mark_a_wait_and_an_answer_that_could_not_be_marked(self):
        await self.add_entry()

        def reply(request):
            level = request.item.answer[0]
            return {"1": NOT_A_VERDICT, "2": rate_limited(600)}.get(level) or works(request)

        self.first.answer = reply
        sid = await self.publish(3)
        aid = await self.answer(sid, ME, [4, 1, 2])
        self.first.hold = True                                  # the test chooses the order the calls end in
        head_start = asyncio.create_task(self.submit(aid, ME, self.invocation(sleep=self.slot_wait)))
        await self.idle()
        for level in ("4", "1", "2"):
            self.first.end(next(i for i, (request, _, _) in enumerate(self.first.open)
                                if request.item.answer.startswith(level)))
            await self.idle()
        await head_start
        self.first.hold = False
        by_level = {q["text_answer"][0]: q for q in (await self.results(aid))["questions"]
                    if q["kind"] == "subjective"}
        self.assertEqual({level: q["marking_status"] for level, q in by_level.items()},
                         {"4": None, "1": MARKING_PAUSED, "2": MARKING_PAUSED})
        self.clock.advance(601_000)                             # the pause has ended; no run yet
        self.assertEqual(sorted(await self.shown(aid), key=str), [None, BEING_MARKED, BEING_MARKED])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 12, 2, 0, True))
        await self.shown(aid)                                   # the two reads agree


# -- what the taker's JSON carries --------------------------------------------------------

class NoLeakTest(StatusCase):
    """The taker gets one of five words. Why exactly is for the admin page."""

    CAP_USD = 0.004321                                          # an amount to look for

    async def reads(self, aid: str, sid: int, who) -> list[tuple[str, dict]]:
        paths = [f"/attempts/{aid}/results", f"/attempts/{aid}/marking", f"/attempts/{aid}",
                 "/attempts", "/topics", f"/sets/{sid}", "/me"]
        return [(path, await self.ok(self.api, "GET", path, ident=who)) for path in paths]

    async def assert_nothing_for_admins(self, aid: str, sid: int, who, statuses: set) -> None:
        marks = await self.marks(aid)
        [key] = (await self.page())["keys"] or [None]
        secrets = {m["reason"] for m in marks if m["reason"]} | set(TAKER_STATUS)
        secrets |= {evaluation.PROVIDER_ERROR, evaluation.INVALID_REPLY, evaluation.REFUSED, evaluation.CUT_OFF}
        secrets |= {"stand-in-model", "fake key", FAKE, "anthropic", "4321", "0.10", "0.5", "retry", "429", "401",
                    "next_try", "failed_at", "paused_until", "lost_calls", "bad_replies", "tries", "claim"}
        seen = set()
        for path, payload in await self.reads(aid, sid, who):
            with self.subTest(path=path):
                self.assertEqual(_keys(payload) & ADMIN_ONLY_KEYS, set())
                # The attempt's id is random hex, so by chance it can hold "401" or "429".
                text = json.dumps(payload).replace(aid, "<attempt id>")
                for secret in secrets:
                    self.assertNotIn(secret, text)
            seen |= {q.get("marking_status") for q in payload.get("questions", payload.get("answers", []))
                     if isinstance(q, dict)}
        self.assertEqual(seen - {None}, statuses)
        self.assertIsNotNone(key)

    async def test_no_status_carries_a_reason_a_provider_a_model_a_cap_or_an_error(self):
        states = (
            ("limit", self.nothing, always(None), {LIMIT_REACHED}),
            ("rate limit", self.raise_cap, always(rate_limited(900)), {MARKING_PAUSED}),
            ("refused key", self.end_pause, always(KEY_REFUSED), {MARKING_PAUSED}),
            ("unusable replies", self.new_key, always(NOT_A_VERDICT), {BEING_MARKED}),
        )
        await self.add_entry(cap=0.000001)
        for n, (name, before, answer, statuses) in enumerate(states):
            with self.subTest(state=name):
                await before()
                self.first.answer = answer
                sid = await self.publish(2)
                aid = await self.take(2, taker(n), sid)
                self.assertEqual({m["status"] for m in await self.marks(aid)}, {"awaiting"})
                await self.assert_nothing_for_admins(aid, sid, taker(n), statuses)
        # And once it could not be marked.
        await self.minutes(7)
        await self.assert_nothing_for_admins(aid, sid, taker(n), {COULD_NOT_BE_MARKED})

    async def nothing(self) -> None:
        pass

    async def raise_cap(self) -> None:
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
            "monthly_cap_usd": self.CAP_USD, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})

    async def end_pause(self) -> None:
        self.first.answer = works
        [key] = (await self.page())["keys"]
        await self.ok(self.api, "POST", f"/admin/evaluators/keys/{key['id']}/check")
        await self.minutes(1)

    async def new_key(self) -> None:
        [key] = (await self.page())["keys"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/keys/{key['id']}", {"fields": {}})
        self.first.answer = works
        await self.minutes(1)

    async def test_the_admin_page_keeps_the_reason_the_taker_is_not_given(self):
        await self.add_entry()
        self.first.answer = always(rate_limited(900))
        aid = await self.take(1)
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
        page = await self.page()
        self.assertEqual(page["queue"]["awaiting_reasons"], {"provider rate limit, marking paused": 1})
        self.assertEqual(page["entries"][0]["pause_reason"], "provider rate limit, marking paused")

    async def test_somebody_elses_attempt_is_not_found_and_an_open_one_is_refused(self):
        await self.add_entry()
        aid = await self.take(1)
        got = await self.api.handle("GET", f"/quiz/api/attempts/{aid}/marking", None, taker(1))
        self.assertEqual(got, (404, {"error": "attempt not found"}))
        still_open = await self.answer(await self.publish(1), ME)
        got = await self.api.handle("GET", f"/quiz/api/attempts/{still_open}/marking", None, ME)
        self.assertEqual(got, (409, {"error": "attempt in progress"}))


# -- the score in each mix ------------------------------------------------------------------

class ScoreTest(StatusCase):
    async def scores(self, aid: str, sid: int, who=ME) -> dict:
        """The attempt's score as each of the four reads gives it."""
        results = (await self.results(aid, who))["attempt"]
        fields = ("score", "max_score", "awaiting_count", "unmarked_count", "provisional")
        marking = (await self.marking(aid, who))["attempt"]
        [history] = [a for a in (await self.ok(self.api, "GET", "/attempts", ident=who))["attempts"] if a["id"] == aid]
        topics = (await self.ok(self.api, "GET", "/topics", ident=who))["topics"]
        [card] = [c for t in topics for g in t["groups"] for c in g["sets"] if c["id"] == sid]
        self.assertEqual({f: marking[f] for f in fields}, {f: results[f] for f in fields})
        self.assertEqual({f: history[f] for f in fields}, {f: results[f] for f in fields})
        self.assertEqual((card["last"]["score"], card["last"]["max_score"], card["last"]["provisional"]),
                         (results["score"], results["max_score"], results["provisional"]))
        return {f: results[f] for f in fields}

    async def test_the_score_says_so_far_while_any_answer_has_no_mark_and_is_final_after(self):
        await self.add_entry()
        self.first.answer = lambda request: (
            NOT_A_VERDICT if request.item.answer.startswith("1") else
            rate_limited(240) if request.item.answer.startswith("0") else works(request))
        sid = await self.publish(4)
        aid = await self.answer(sid, ME, [4, 3, 1, 0])
        await self.close_only(aid, ME)
        # Nothing marked yet: the choice marks, out of the full maximum, four answers waiting.
        self.assertEqual(await self.scores(aid, sid), {
            "score": CHOICE_MAX, "max_score": CHOICE_MAX + 16, "awaiting_count": 4, "unmarked_count": 0,
            "provisional": True})
        self.first.hold = True
        sweep = asyncio.create_task(self.sweep())
        await self.idle()
        for level in ("4", "3", "1", "0"):
            self.first.end(next(i for i, (request, _, _) in enumerate(self.first.open)
                                if request.item.answer.startswith(level)))
            await self.idle()
        await sweep
        self.first.hold = False
        # Two marked, one being tried again, one waiting for a paused endpoint.
        self.assertEqual(await self.scores(aid, sid), {
            "score": CHOICE_MAX + 7, "max_score": CHOICE_MAX + 16, "awaiting_count": 2, "unmarked_count": 0,
            "provisional": True})
        self.first.answer = lambda request: NOT_A_VERDICT if request.item.answer.startswith("1") else works(request)
        await self.minutes(12)
        # The paused one is marked (level 0: no marks, and that is a mark); the other could
        # not be marked. Its marks stay in the maximum and the score stays "so far".
        self.assertEqual(await self.scores(aid, sid), {
            "score": CHOICE_MAX + 7, "max_score": CHOICE_MAX + 16, "awaiting_count": 0, "unmarked_count": 1,
            "provisional": True})
        self.assertEqual(sorted(await self.shown(aid), key=str), [None, None, None, COULD_NOT_BE_MARKED])
        # An admin re-run marks it: the score is final.
        self.first.answer = works
        await self.rerun()
        self.assertEqual(await self.scores(aid, sid), {
            "score": CHOICE_MAX + 8, "max_score": CHOICE_MAX + 16, "awaiting_count": 0, "unmarked_count": 0,
            "provisional": False})

    async def test_a_card_shows_the_last_attempt_as_final_when_an_older_one_is_not(self):
        sid = await self.publish(1)
        older = await self.take(1, ME, sid)                     # no entry: waits
        await self.add_entry()
        self.clock.advance(MIN)
        newer = await self.answer(sid, ME)
        await self.submit(newer, ME, self.invocation(sleep=self.slot_wait))
        self.assertEqual((await self.standing(older))[4], True)
        self.assertEqual((await self.scores(newer, sid))["provisional"], False)


# -- the read the open results page repeats -------------------------------------------------

class RecordingD1:
    """The database binding, noting every statement sent through it."""

    def __init__(self, db):
        self._db = db
        self.sent: list[str] = []

    def prepare(self, sql: str):
        return _Recorded(self, self._db.prepare(sql), sql)

    async def batch(self, statements):
        self.sent += [s.sql for s in statements]
        return await self._db.batch([s.inner for s in statements])


class _Recorded:
    def __init__(self, owner: RecordingD1, inner, sql: str):
        self._owner, self.inner, self.sql = owner, inner, sql

    def bind(self, *params):
        return _Recorded(self._owner, self.inner.bind(*params), self.sql)

    async def _run(self, how: str):
        self._owner.sent.append(self.sql)
        return await getattr(self.inner, how)()

    async def first(self):
        return await self._run("first")

    async def all(self):
        return await self._run("all")

    async def run(self):
        return await self._run("run")


class MarksArriveAfter:
    """The database binding of one request, with every waiting answer marked (``mark``) right
    after the request's ``nth`` round trip to the database, from 0."""

    def __init__(self, db, nth: int, mark):
        self._db, self._left, self._mark = db, nth, mark
        self.marked = False

    def prepare(self, sql: str):
        return _Interrupted(self, self._db.prepare(sql))

    async def batch(self, statements):
        return await self.then_marks(self._db.batch([s.inner for s in statements]))

    async def then_marks(self, trip):
        result = await trip
        self._left -= 1
        if self._left == -1:
            self.marked = True
            await self._mark()
        return result


class _Interrupted:
    def __init__(self, owner: MarksArriveAfter, inner):
        self._owner, self.inner = owner, inner

    def bind(self, *params):
        return _Interrupted(self._owner, self.inner.bind(*params))

    async def first(self):
        return await self._owner.then_marks(self.inner.first())

    async def all(self):
        return await self._owner.then_marks(self.inner.all())

    async def run(self):
        return await self._owner.then_marks(self.inner.run())


class SnapshotTest(StatusCase):
    """A score is never shown as final unless it is: the last mark may be saved between any
    two reads of a request."""

    async def assert_whole_whenever_the_mark_lands(self, path, standing) -> None:
        await self.add_entry()
        sid = await self.publish(1)
        seen = set()
        for nth in range(50):
            aid = await self.lose_head_start_on(sid)
            db = MarksArriveAfter(self.db, nth, self.sweep)
            payload = await self.ok(self.invocation(db), "GET", path(aid), ident=ME)
            if not db.marked:
                break
            with self.subTest(after_round_trip=nth):
                got = standing(payload, aid, sid)
                self.assertIn(got, {(CHOICE_MAX, True), (CHOICE_MAX + 2, False)})
                seen.add(got)
        self.assertFalse(db.marked)
        self.assertEqual(len(seen), 2)                          # the mark landed before the snapshot and after it

    async def lose_head_start_on(self, sid: int) -> str:
        await self.sweep()
        self.clock.advance(1_000)
        aid = await self.answer(sid, ME)
        await self.close_only(aid, ME)
        return aid

    @staticmethod
    def of_attempt(payload, aid, sid):
        attempt = payload["attempt"]
        answers = payload.get("answers") or [q for q in payload["questions"] if q["kind"] == "subjective"]
        awarded = sum(a["awarded_points"] or 0 for a in answers)
        assert attempt["score"] == CHOICE_MAX + awarded, (attempt, answers)
        return attempt["score"], attempt["provisional"]

    async def test_the_marking_read(self):
        await self.assert_whole_whenever_the_mark_lands(lambda aid: f"/attempts/{aid}/marking", self.of_attempt)

    async def test_the_results(self):
        await self.assert_whole_whenever_the_mark_lands(lambda aid: f"/attempts/{aid}/results", self.of_attempt)

    async def test_the_history(self):
        def standing(payload, aid, sid):
            [attempt] = [a for a in payload["attempts"] if a["id"] == aid]
            return attempt["score"], attempt["provisional"]

        await self.assert_whole_whenever_the_mark_lands(lambda aid: "/attempts", standing)

    async def test_the_home_cards(self):
        def standing(payload, aid, sid):
            [card] = [c for t in payload["topics"] for g in t["groups"] for c in g["sets"] if c["id"] == sid]
            self.assertEqual(card["last"]["attempt_id"], aid)
            return card["last"]["score"], card["last"]["provisional"]

        await self.assert_whole_whenever_the_mark_lands(lambda aid: "/topics", standing)


class PollReadTest(StatusCase):
    """Watching the page must never cause an AI call. The read it repeats is asked many times
    here, in every state, with answers due and an entry that would take their calls."""

    POLLS = 40

    async def everything_stored(self) -> dict:
        tables = [r["name"] for r in await self.rows(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {table: await self.rows(f"SELECT * FROM {table} ORDER BY rowid") for table in tables}

    async def assert_reads_change_nothing(self, paths: list[str], who=ME) -> list[dict]:
        """Ask each of ``paths`` ``POLLS`` times, in fresh invocations as the Worker makes
        them. Nothing stored changes, no row is written, the stand-ins are not called, and
        every statement sent is a SELECT, but for the one that would add the signed-in
        person's own row if it were missing."""
        before, calls = await self.everything_stored(), (len(self.first.calls), len(self.second.calls))
        ledger, changes = await self.ledger(), self.db._conn.total_changes
        recorded = RecordingD1(self.db)
        payloads = []
        for _ in range(self.POLLS):
            api = self.invocation(recorded, sleep=self.slot_wait)
            for path in paths:
                payloads.append(await self.ok(api, "GET", path, ident=who))
            self.clock.advance(5_000)                           # five seconds between polls
        self.assertEqual(self.db._conn.total_changes, changes)
        self.assertEqual(await self.everything_stored(), before)
        self.assertEqual(await self.ledger(), ledger)
        self.assertEqual((len(self.first.calls), len(self.second.calls)), calls)
        self.assertEqual(self.after_response, [])               # nothing was left for after a response
        verbs = {sql.split(None, 1)[0].upper() for sql in recorded.sent}
        self.assertLessEqual(verbs, {"SELECT", "INSERT"})
        self.assertEqual({sql for sql in recorded.sent if not sql.lstrip().upper().startswith("SELECT")},
                         {"INSERT INTO users (email, role, created_at) VALUES (?, 'solver', ?) ON CONFLICT(email) DO NOTHING"})
        return payloads

    async def test_asking_while_answers_are_due_marks_nothing_and_writes_nothing(self):
        await self.add_entry()
        aid = await self.lose_head_start(6)
        await self.ok(self.api, "GET", "/me", ident=ME)
        self.assertTrue(await self.repo.due(self.clock.now_ms()))  # a sweep would take them
        payloads = await self.assert_reads_change_nothing([f"/attempts/{aid}/marking"])
        self.assertEqual({a["marking_status"] for p in payloads for a in p["answers"]}, {BEING_MARKED})
        self.assertEqual({m["tries"] for m in await self.marks(aid)}, {0})
        # The trigger, not the page, is what marks them.
        await self.sweep()
        self.assertEqual(await self.shown(aid), [None] * 6)
        self.assertEqual(len(self.first.calls), 6)

    async def test_asking_in_every_other_state_changes_nothing_either(self):
        await self.add_entry()
        self.first.answer = lambda request: {
            "1": NOT_A_VERDICT, "2": rate_limited(1_800)}.get(request.item.answer[0]) or works(request)
        sid = await self.publish(2)
        failed = await self.take(2, ME, sid, [4, 1])
        await self.minutes(7)                                   # one marked, one that could not be
        paused = await self.take(2, ME, sid, [4, 2])            # one marked, one waiting for a paused endpoint
        untried = await self.lose_head_start(2, taker(1))
        await self.ok(self.api, "GET", "/me", ident=taker(1))
        paths = [f"/attempts/{failed}/marking", f"/attempts/{paused}/marking", f"/attempts/{paused}/results",
                 "/attempts", "/topics", f"/sets/{sid}"]
        await self.assert_reads_change_nothing(paths)
        await self.assert_reads_change_nothing([f"/attempts/{untried}/marking"], taker(1))
        self.assertEqual(sorted(await self.shown(failed), key=str), [None, COULD_NOT_BE_MARKED])
        self.assertEqual(sorted(await self.shown(paused), key=str), [None, MARKING_PAUSED])
        self.assertEqual(await self.shown(untried, taker(1)), [MARKING_PAUSED] * 2)

    async def test_the_read_is_a_handful_of_queries(self):
        await self.add_entry()
        aid = await self.lose_head_start(3)
        recorded = RecordingD1(self.db)
        await self.marking(aid, api=self.invocation(recorded))
        # The person, whose attempt it is, its score with its marks, the waiting answers, and
        # one batch of what marking has stored.
        self.assertEqual(len(recorded.sent), 2 + 1 + 2 + 1 + 5)
        await self.minutes(1)
        recorded = RecordingD1(self.db)
        await self.marking(aid, api=self.invocation(recorded))
        self.assertEqual(len(recorded.sent), 2 + 1 + 2)        # all marked: nothing more to read

    async def test_it_does_not_close_an_attempt_whose_time_ran_out(self):
        sid = await self.publish(1, time_limit_minutes=5)
        aid = await self.answer(sid, ME)
        self.clock.advance(6 * MIN)
        got = await self.api.handle("GET", f"/quiz/api/attempts/{aid}/marking", None, ME)
        self.assertEqual(got, (409, {"error": "attempt in progress"}))
        [row] = await self.rows("SELECT status FROM attempts WHERE id = ?", aid)
        self.assertEqual(row["status"], "in_progress")

    async def test_marks_arrive_in_the_read_as_the_trigger_makes_them(self):
        await self.add_entry()
        sid = await self.publish(15)
        aid = await self.answer(sid, ME)
        await self.close_only(aid, ME)
        seen = []
        for _ in range(3):
            answers = (await self.marking(aid))["answers"]
            seen.append((sum(a["evaluation"] == "marked" for a in answers),
                         sum(a["marking_status"] == BEING_MARKED for a in answers),
                         (await self.marking(aid))["attempt"]["score"]))
            await self.minutes(1)
        self.assertEqual(seen, [(0, 15, CHOICE_MAX), (13, 2, CHOICE_MAX + 26), (15, 0, CHOICE_MAX + 30)])
        self.assertEqual((await self.marking(aid))["attempt"]["provisional"], False)


# -- the warning before a quiz is started ---------------------------------------------------

class StartWarningCase(StatusCase):
    async def assert_start_is_not_blocked(self, sid: int, who=ME) -> None:
        session = await self.ok(self.api, "POST", f"/sets/{sid}/attempts", None, who, 201)
        self.assertEqual(session["attempt"]["status"], "in_progress")


class StartWarningTest(StartWarningCase):
    async def test_no_warning_when_marking_is_available_or_the_quiz_has_no_written_question(self):
        written, choice_only = await self.publish(2), await self.publish(0)
        self.assertEqual(await self.warning(written), NOT_SET_UP)
        self.assertIsNone(await self.warning(choice_only))      # nothing in it needs marking
        await self.add_entry()
        self.assertIsNone(await self.warning(written))
        self.assertIsNone(await self.warning(choice_only))
        self.assertEqual(len(self.first.calls), 0)

    async def test_it_warns_in_each_unavailable_case_and_never_blocks_the_start(self):
        sid = await self.publish(1)

        async def no_entry():
            pass

        async def no_key_storage():
            await self.add_entry()
            self.cipher = None
            self.reopen()

        async def cap_reached():
            self.cipher = StandInCipher()
            self.reopen()
            [entry] = (await self.page())["entries"]
            await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
                "monthly_cap_usd": 0.000001, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})

        async def rate_limited_now():
            [entry] = (await self.page())["entries"]
            await self.ok(self.api, "PUT", f"/admin/evaluators/{entry['id']}", {
                "monthly_cap_usd": 5, "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50})
            self.first.answer = in_turn(rate_limited(1_200))
            await self.take(1, taker(5))

        async def key_refused():
            self.clock.advance(21 * MIN)                        # the pause is over
            self.first.answer = always(KEY_REFUSED)
            await self.minutes(1)

        async def out_of_credit():
            [key] = (await self.page())["keys"]
            await self.ok(self.api, "PUT", f"/admin/evaluators/keys/{key['id']}", {"fields": {}})
            self.first.answer = always(NO_CREDIT)
            await self.minutes(1)

        cases = ((no_entry, NOT_SET_UP), (no_key_storage, NOT_SET_UP), (cap_reached, LIMIT_REACHED),
                 (rate_limited_now, MARKING_PAUSED), (key_refused, MARKING_PAUSED), (out_of_credit, MARKING_PAUSED))
        for n, (arrange, expected) in enumerate(cases):
            with self.subTest(case=arrange.__name__):
                await arrange()
                calls = len(self.first.calls)
                self.assertEqual(await self.warning(sid, taker(10 + n)), expected)
                self.assertEqual(len(self.first.calls), calls)  # looking made no call
                await self.assert_start_is_not_blocked(sid, taker(10 + n))
        # Fixed by the owner: the warning is gone.
        self.first.answer = works
        [key] = (await self.page())["keys"]
        await self.ok(self.api, "PUT", f"/admin/evaluators/keys/{key['id']}", {"fields": {}})
        self.assertIsNone(await self.warning(sid))

    async def test_a_key_marked_refused_days_ago_still_warns(self):
        sid = await self.publish(1)
        await self.add_entry()
        self.first.answer = always(KEY_REFUSED)
        aid = await self.take(1, taker(1))
        await self.rerun()                                      # still refused
        await self.db.prepare("DELETE FROM attempt_text_marks WHERE attempt_id = ?").bind(aid).run()  # by hand: nothing waits
        self.clock.advance(3 * DAY)
        calls = len(self.first.calls)
        self.assertEqual(await self.warning(sid), MARKING_PAUSED)
        self.assertEqual(len(self.first.calls), calls)

    async def test_an_endpoint_that_failed_long_ago_does_not_warn(self):
        sid = await self.publish(1)
        await self.add_entry()
        self.first.answer = always(OUTAGE)
        aid = await self.take(1, taker(1))
        self.assertEqual(await self.warning(sid), MARKING_PAUSED)
        await self.db.prepare("DELETE FROM attempt_text_marks WHERE attempt_id = ?").bind(aid).run()  # by hand: nothing waits
        self.clock.advance(2 * HOUR)                            # its pause is long over; nothing tried it since
        self.assertIsNone(await self.warning(sid))

    async def test_a_set_is_judged_by_its_largest_possible_call(self):
        def question(prompt, model_answer):
            return QuestionImport(kind="subjective", prompt=prompt, model_answer=model_answer)

        await self.add_entry()
        sid = await self.authoring.create_set(
            written_set(question("Short?", "Yes."), question("Long?", "m" * 500), reveal_answers=False), ADMIN.email, START)
        await self.ok(self.api, "POST", f"/admin/sets/{sid}/publish")
        largest = estimate_micros(
            SimpleNamespace(input_price_per_mtok=0.10, output_price_per_mtok=0.50),
            build_request(EvaluationItem("Long?", "m" * 500, (), "4" * 5_000), False, "0" * 16))
        await self.set_cap(largest - 1)
        self.assertEqual(await self.warning(sid), LIMIT_REACHED)
        await self.set_cap(largest)
        self.assertIsNone(await self.warning(sid))
        # No warning, and the longest answer that may be typed is indeed taken.
        session = await self.ok(self.api, "POST", f"/sets/{sid}/attempts", None, ME, 201)
        [long] = [q for q in session["questions"] if q["prompt"] == "Long?"]
        self.assertEqual(long["max_text_length"], 5_000)
        aid = session["attempt"]["id"]
        await self.ok(self.api, "PUT", f"/attempts/{aid}/answers/{long['id']}", {"text": "4" * 5_000}, ME, 204)
        await self.submit(aid, ME, self.invocation(sleep=self.slot_wait))
        self.assertEqual([c["reserved_micros"] for c in await self.ledger()], [largest])

    async def test_resuming_is_judged_by_the_paper_already_started(self):
        await self.add_entry()
        sid = await self.publish(1)
        await self.db.prepare("UPDATE questions SET model_answer = ? WHERE set_id = ? AND kind = 'subjective'").bind(
            "m" * 500, sid).run()                               # by hand, in place of an admin's edit
        await self.assert_start_is_not_blocked(sid)
        await self.db.prepare("UPDATE questions SET model_answer = 'Short.' WHERE set_id = ? AND kind = 'subjective'").bind(
            sid).run()
        await self.set_cap(1_900)
        self.assertEqual(await self.warning(sid), LIMIT_REACHED)
        self.assertIsNone(await self.warning(sid, taker(1)))

    async def test_resuming_a_paper_with_a_written_question_the_set_has_since_lost_still_warns(self):
        sid = await self.publish(1)
        await self.assert_start_is_not_blocked(sid)
        await self.db.prepare("DELETE FROM questions WHERE set_id = ? AND kind = 'subjective'").bind(
            sid).run()                                          # by hand, in place of an admin's edit
        self.assertEqual(await self.warning(sid), NOT_SET_UP)
        self.assertIsNone(await self.warning(sid, taker(1)))    # a new start has nothing to mark


class StartWarningDailyLimitTest(StartWarningCase):
    settings = EvaluationSettings(user_daily=1, global_daily=1_000)

    async def test_a_person_at_their_daily_limit_is_warned_and_others_and_admins_are_not(self):
        sid = await self.publish(1)
        await self.add_entry()
        self.assertIsNone(await self.warning(sid))
        await self.take(1, ME, sid)
        self.assertEqual(await self.warning(sid), LIMIT_REACHED)
        self.assertIsNone(await self.warning(sid, taker(1)))
        await self.take(1, ADMIN, sid)
        self.assertIsNone(await self.warning(sid, ADMIN))       # admins are exempt from it
        await self.assert_start_is_not_blocked(sid)
        self.clock.advance(DAY)
        self.assertIsNone(await self.warning(sid))


if __name__ == "__main__":
    unittest.main()
