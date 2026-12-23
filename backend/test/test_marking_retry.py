"""Retry marking (ADR 0032): a taker asks for an answer that "couldn't be marked" to be
marked again, five times a day for each answer; History asks for a whole attempt; an admin
asks for anyone's, with no daily count.

The backend is the real one, in this process, over a real SQLite database: the same ``Api``,
services and SQL the Worker runs, with nothing of the store mocked. What stands in for the
deployed runtime is what ``test_marking_recovery`` describes: ``minutes(n)`` for the
every-minute trigger, and the work a request leaves for after its response either run
before the request returns or collected by the test (``after_response``). Two requests "at
once" are shown two ways: stopped by the test just before their write and let go together
(``HeldD1``), and sent from separate threads over separate connections to a database file
(``at_the_same_moment``).

THE EVALUATOR HERE IS A STAND-IN. ``StandInEndpoint`` is not a model and calls nothing:
every unusable reply, rate limit and mark below is a reply the test scripted. No test here
makes a network call, uses a key or runs on Cloudflare, and none shows that a real model
marks an answer, that a real provider fails this way, or that D1 orders two writes as
SQLite does.

Run:  python3 test/test_marking_retry.py
"""

from __future__ import annotations

import asyncio
import json
import unittest

import helpers  # noqa: F401  (sys.path)

from test_evaluation import ADMIN, ADMIN_ONLY_KEYS, P, _keys  # noqa: E402
from test_marking_parallel import (  # noqa: E402
    CHOICE_MAX,
    FREE_PLAN_SUBREQUESTS,
    CountingD1,
    FileCase,
    taker,
)
from test_marking_recovery import DAY, HOUR, MIN, NO_CREDIT, NOT_A_VERDICT, always, rate_limited, works  # noqa: E402
from test_marking_status import ME, StatusCase  # noqa: E402

from quiz_app.d1.evaluations import RETRY_NO_ANSWER, RETRY_NONE_LEFT, RETRY_NOT_FAILED, TakerRetry
from quiz_app.evaluators import FAKE
from quiz_app.models import BEING_MARKED, COULD_NOT_BE_MARKED, LIMIT_REACHED, MARKING_PAUSED
from quiz_app.rubric import MAX_CALL_CHARS
from quiz_app.services import evaluation
from quiz_app.services.evaluation import (
    BAD_REPLY_LIMIT,
    CALL_SUBREQUESTS,
    RETRY_REQUESTED,
    SUBMIT_SUBREQUESTS,
    TAKER_RETRIES_PER_DAY,
    TAKER_STATUS,
    EvaluationSettings,
    utc_day,
)

OTHER_TAKER = taker(1)
FULL = {"left": TAKER_RETRIES_PER_DAY, "per_day": TAKER_RETRIES_PER_DAY, "back_at": None, "too_long": False}
#: Text only the statement that makes an answer wait again contains.
RETRY_WRITE = "retry_count = CASE"
#: What follows an answer through a retry: everything stored about marks, scores and calls.
STORED = ("attempt_text_marks", "attempts", "attempt_results", "evaluation_calls", "evaluation_endpoints")


class HeldD1:
    """The database binding of one request, stopped just before it sends the statement
    containing ``marker``: ``reached`` says it is there, having read whatever it reads
    first, and it goes on when the test sets ``go``. This is how a test puts two requests,
    or a request and a run, in the gap between a check and the write that follows it."""

    def __init__(self, db, marker: str = RETRY_WRITE):
        self._db = db
        self._marker = marker
        self.reached = asyncio.Event()
        self.go = asyncio.Event()

    async def _pass(self, *sqls: str) -> None:
        if any(self._marker in sql for sql in sqls):
            self.reached.set()
            await self.go.wait()

    def prepare(self, sql: str):
        return _HeldStatement(self, sql, self._db.prepare(sql))

    async def batch(self, statements):
        await self._pass(*(s.sql for s in statements))
        return await self._db.batch([s.inner for s in statements])


class _HeldStatement:
    def __init__(self, owner: HeldD1, sql: str, inner):
        self._owner = owner
        self.sql = sql
        self.inner = inner

    def bind(self, *params):
        return _HeldStatement(self._owner, self.sql, self.inner.bind(*params))

    async def first(self):
        await self._owner._pass(self.sql)
        return await self.inner.first()

    async def all(self):
        await self._owner._pass(self.sql)
        return await self.inner.all()

    async def run(self):
        await self._owner._pass(self.sql)
        return await self.inner.run()


def unusable_for(*levels: int):
    """The stand-in giving a reply that is no verdict for the answers typed with one of
    ``levels``, and marking every other answer."""
    return lambda request: (
        NOT_A_VERDICT if request is not None and int(request.item.answer[0]) in levels else works(request))


class RetryCase(StatusCase):
    """``StatusCase`` with one evaluator entry, answers that "couldn't be marked", and the
    three retries as requests."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.add_entry()

    async def given_up(self, answers: int = 1, who=ME, levels=None, sid=None) -> str:
        """One person's submitted attempt whose every written answer "couldn't be marked":
        the stand-in gave ``BAD_REPLY_LIMIT`` unusable replies for each, over nine minutes.
        The stand-in marks again afterwards."""
        self.first.answer = always(NOT_A_VERDICT)
        aid = await self.take(answers, who, sid, levels)
        await self.minutes(9)
        self.first.answer = works
        marks = await self.marks(aid)
        self.assertEqual([(m["status"], m["failed_at"] is not None, m["bad_replies"], m["tries"]) for m in marks],
                         [("awaiting", True, BAD_REPLY_LIMIT, BAD_REPLY_LIMIT)] * answers)
        return aid

    async def ids(self, aid: str, who=ME) -> list[int]:
        """The question ids of the attempt's written answers, in the set's authored order."""
        questions = (await self.results(aid, who))["questions"]
        return [q["id"] for q in sorted((q for q in questions if q["kind"] == "subjective"), key=lambda q: q["prompt"])]

    async def left(self, aid: str, who=ME) -> list[dict | None]:
        """What the results page is given about retrying each written answer, in the set's
        authored order, after checking that the read the open page repeats says the same."""
        await self.shown(aid, who)
        questions = (await self.results(aid, who))["questions"]
        return [q["ask_again"] for q in sorted((q for q in questions if q["kind"] == "subjective"),
                                               key=lambda q: q["prompt"])]

    async def statuses(self, aid: str, who=ME) -> list[str | None]:
        """Each written answer's status as its taker is shown it, in the set's authored order."""
        await self.shown(aid, who)
        questions = (await self.results(aid, who))["questions"]
        return [q["marking_status"] for q in sorted((q for q in questions if q["kind"] == "subjective"),
                                                    key=lambda q: q["prompt"])]

    async def can_ask(self, who=ME) -> dict[str, int]:
        """By attempt id, how many answers History is told a retry can be asked for now."""
        return {row["id"]: row["ask_again_count"]
                for row in (await self.ok(self.api, "GET", "/attempts", ident=who))["attempts"]}

    async def stored(self) -> dict:
        return {table: await self.rows(f"SELECT * FROM {table} ORDER BY 1, 2") for table in STORED}

    async def counts(self, aid: str) -> list[tuple]:
        """Each written answer's (day of its taker's last retry, retries that day), in the
        set's authored order."""
        return [(m["retry_day"], m["retry_count"]) for m in await self.rows(
            "SELECT m.retry_day, m.retry_count FROM attempt_text_marks m "
            "JOIN attempt_questions aq ON aq.id = m.attempt_question_id WHERE m.attempt_id = ? ORDER BY aq.prompt", aid)]

    def today(self) -> str:
        return utc_day(self.clock.now_ms())

    async def retry(self, aid: str, qid: int | None = None, who=ME, api=None, status: int = 200) -> dict:
        """The taker's retry of one answer, or with no ``qid`` History's of the attempt. The
        head start runs in the request's own invocation, before this returns, unless ``api``
        collects it. Whatever comes back is checked to carry nothing meant for admins."""
        path = f"/attempts/{aid}/retry-marking" if qid is None else f"/attempts/{aid}/answers/{qid}/retry-marking"
        got = await self.ok(api or self.invocation(sleep=self.slot_wait), "POST", path, None, who, status)
        await self.assert_nothing_for_admins_in(got)
        return got

    def answering_first(self, db=None):
        """An invocation as the Worker makes it: the response comes back, and what it left
        for afterwards is in ``after_response``."""
        return self.invocation(db, sleep=self.slot_wait, after=self.after_response.append)

    async def assert_nothing_for_admins_in(self, payload: dict) -> None:
        reasons = {r["reason"] for r in await self.rows("SELECT DISTINCT reason FROM attempt_text_marks") if r["reason"]}
        secrets = reasons | set(TAKER_STATUS) | {
            evaluation.PROVIDER_ERROR, evaluation.INVALID_REPLY, evaluation.REFUSED, evaluation.CUT_OFF, RETRY_REQUESTED,
            "stand-in-model", "fake key", FAKE, "anthropic", "retry", "tries", "next_try", "failed_at",
            "paused_until", "lost_calls", "bad_replies", "claim", "@",
        }
        self.assertEqual(_keys(payload) & ADMIN_ONLY_KEYS, set())
        text = json.dumps(payload)                              # words only: an attempt's id is random hex
        for secret in secrets:
            self.assertNotIn(secret, text)

    def admin_retry(self, aid: str, qid: int, who=ADMIN, api=None, status: int = 200):
        return self.ok(api or self.invocation(sleep=self.slot_wait), "POST",
                       f"/admin/attempts/{aid}/answers/{qid}/retry-marking", None, who, status)

    async def pause_the_endpoint(self) -> None:
        """Somebody else's answer meets a rate limit: the model endpoint is paused for
        fifteen minutes, for everyone. The stand-in is well again afterwards."""
        self.first.answer = always(rate_limited(900))
        await self.take(1, taker(8))
        self.first.answer = works
        self.assertGreater((await self.endpoint())["paused_until"], self.clock.now_ms())


# -- the taker's retry of one answer ------------------------------------------------------

class RetryTest(RetryCase):
    async def test_a_retry_answers_at_once_and_the_mark_arrives_afterwards(self):
        aid = await self.given_up(2, levels=[4, 3])
        first, second = await self.ids(aid)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 8, 0, 2, True))
        self.assertEqual(await self.left(aid), [FULL, FULL])
        calls = len(self.first.calls)

        got = await self.retry(aid, first, api=self.answering_first())
        # The response is back and no call has been made: the answer waits, due now, with
        # its full count of tries, and the page is told it is being marked.
        self.assertEqual((got["waiting_again"], got["refused"]), ([first], {}))
        self.assertEqual(len(self.first.calls), calls)
        self.assertEqual(got["marking"], await self.marking(aid))
        answers = {a["id"]: a for a in got["marking"]["answers"]}
        self.assertEqual({k: answers[first][k] for k in ("evaluation", "marking_status", "awarded_points", "ask_again")},
                         {"evaluation": "awaiting", "marking_status": BEING_MARKED, "awarded_points": None,
                          "ask_again": None})
        self.assertEqual({k: answers[second][k] for k in ("evaluation", "marking_status", "ask_again")},
                         {"evaluation": "unmarked", "marking_status": COULD_NOT_BE_MARKED, "ask_again": FULL})
        waiting, untouched = await self.marks(aid)
        self.assertEqual({k: waiting[k] for k in ("status", "failed_at", "bad_replies", "lost_calls", "next_try_at",
                                                  "claim", "reason", "tries")},
                         {"status": "awaiting", "failed_at": None, "bad_replies": 0, "lost_calls": 0,
                          "next_try_at": None, "claim": None, "reason": RETRY_REQUESTED, "tries": BAD_REPLY_LIMIT})
        self.assertIsNotNone(untouched["failed_at"])
        self.assertEqual(await self.counts(aid), [(self.today(), 1), (None, 0)])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 8, 1, 1, True))

        # What it left for after the response is one piece of work: the attempt's head start.
        [head_start] = self.after_response
        await head_start
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("awaiting", 0, "invalid reply")])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 8, 0, 1, True))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        self.assertEqual(await self.left(aid), [None, FULL])
        self.assertEqual((await self.ledger())[-1]["trigger"], "submit")   # the same run a submit starts
        self.assertEqual([line for line in self.logs if "evaluation_retry" in line],
                         ['{"event": "evaluation_retry", "by": "taker"}'])

    async def test_the_poll_the_page_repeats_shows_the_mark_without_a_reload(self):
        aid = await self.given_up(1, levels=[3])
        [qid] = await self.ids(aid)
        before = await self.marking(aid)
        self.assertEqual((before["attempt"]["awaiting_count"], before["attempt"]["unmarked_count"]), (0, 1))
        got = await self.retry(aid, qid, api=self.answering_first())
        # Something is awaiting again: the page's poll, which stops for good when nothing
        # is, has a reason to go on.
        self.assertEqual((got["marking"]["attempt"]["awaiting_count"], got["marking"]["attempt"]["unmarked_count"]),
                         (1, 0))
        await self.after_response.pop()
        after = await self.marking(aid)
        self.assertEqual(after["attempt"], {**before["attempt"], "score": CHOICE_MAX + 3, "awaiting_count": 0,
                                            "unmarked_count": 0, "provisional": False})
        self.assertEqual([(a["evaluation"], a["awarded_points"], a["ask_again"]) for a in after["answers"]],
                         [("marked", 3, None)])

    async def test_five_a_day_for_each_answer_then_refused_until_the_next_utc_day(self):
        aid = await self.given_up(2, levels=[4, 1])
        first, second = await self.ids(aid)
        self.first.answer = unusable_for(4)                     # "4 ..." stays the answer no reply is usable for
        calls = len(self.first.calls)
        for used in range(TAKER_RETRIES_PER_DAY):
            self.assertEqual((await self.left(aid))[0], {**FULL, "left": TAKER_RETRIES_PER_DAY - used})
            got = await self.retry(aid, first)
            self.assertEqual((got["waiting_again"], got["refused"]), ([first], {}))
            self.assertEqual((await self.statuses(aid))[0], BEING_MARKED)
            # It fails again by item 2's rules: three unusable replies, then no fourth call.
            await self.minutes(9)
            self.assertEqual(await self.statuses(aid), [COULD_NOT_BE_MARKED] * 2)
            calls += BAD_REPLY_LIMIT
            self.assertEqual(len(self.first.calls), calls)
        midnight = (self.clock.now_ms() // DAY + 1) * DAY
        self.assertEqual(await self.left(aid), [{**FULL, "left": 0, "back_at": midnight}, FULL])
        self.assertEqual(await self.counts(aid), [(self.today(), TAKER_RETRIES_PER_DAY), (None, 0)])

        # The sixth is refused, and so is every one after it today: nothing changes.
        before = await self.stored()
        for _ in range(2):
            got = await self.retry(aid, first)
            self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(first): "none_left"}))
        self.clock.advance(midnight - self.clock.now_ms() - 1)  # the last millisecond of the day
        got = await self.retry(aid, first)
        self.assertEqual(got["refused"], {str(first): "none_left"})
        self.assertEqual(await self.stored(), before)
        self.assertEqual(len(self.first.calls), calls)
        # The count is each answer's own: the other answer of the attempt has all five.
        self.assertEqual((await self.left(aid))[1], FULL)

        # At the stated time the five are back.
        self.clock.advance(1)
        self.assertEqual(self.clock.now_ms(), midnight)
        self.assertEqual((await self.left(aid))[0], FULL)
        self.first.answer = works
        got = await self.retry(aid, first)
        self.assertEqual((got["waiting_again"], got["refused"]), ([first], {}))
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("awaiting", 0, "invalid reply")])
        self.assertEqual(await self.counts(aid), [(self.today(), 1), (None, 0)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        await self.assert_never_a_zero_or_a_flag(aid)

    async def test_an_answer_that_is_marked_or_already_waiting_is_refused_and_untouched(self):
        aid = await self.given_up(2, levels=[4, 3])
        marked, failed = await self.ids(aid)
        await self.retry(aid, marked)
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("awaiting", 0, "invalid reply")])
        before, calls = await self.stored(), len(self.first.calls)
        got = await self.retry(aid, marked)
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(marked): "not_needed"}))
        # The statement that would write refuses it too, whoever asks and whatever was read first.
        mine = TakerRetry(ME.email, self.today(), TAKER_RETRIES_PER_DAY)
        for asker in (mine, None):
            self.assertEqual(await self.repo.retry(aid, [marked], RETRY_REQUESTED, asker), {marked: RETRY_NOT_FAILED})
        page = await self.admin_retry(aid, marked)
        self.assertEqual((page["retry"]["refused"], page["retry"]["waits_for"]), ("not_needed", None))
        self.assertEqual(await self.stored(), before)
        self.assertEqual(len(self.first.calls), calls)

        # An answer that waits, not having failed, needs no retry either.
        waiting = await self.lose_head_start(1)
        [qid] = await self.ids(waiting)
        before = await self.stored()
        got = await self.retry(waiting, qid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "not_needed"}))
        self.assertEqual(await self.repo.retry(waiting, [qid], RETRY_REQUESTED, mine), {qid: RETRY_NOT_FAILED})
        self.assertEqual((await self.stored(), self.after_response), (before, []))

    async def test_what_is_not_a_written_answer_of_a_finished_attempt_of_mine_is_not_found(self):
        aid = await self.given_up(1)
        [qid] = await self.ids(aid)
        choice = next(q["id"] for q in (await self.results(aid))["questions"] if q["kind"] == "choice")
        open_one = await self.answer(await self.publish(1), ME)
        before, calls = await self.stored(), len(self.first.calls)
        self.assertEqual(await self.retry(aid, choice, status=404), {"error": "answer not found"})
        self.assertEqual(await self.retry(aid, 987_654, status=404), {"error": "answer not found"})
        self.assertEqual(await self.retry(open_one, qid, status=409), {"error": "attempt in progress"})
        self.assertEqual(await self.retry(open_one, status=409), {"error": "attempt in progress"})
        self.assertEqual(await self.stored(), before)
        self.assertEqual(len(self.first.calls), calls)

    async def test_another_takers_answer_is_refused_like_one_that_does_not_exist(self):
        aid = await self.given_up(1)
        [qid] = await self.ids(aid)
        before, calls = await self.stored(), len(self.first.calls)
        for theirs, missing in ((f"/attempts/{aid}/answers/{qid}/retry-marking", f"/attempts/nope/answers/{qid}/retry-marking"),
                                (f"/attempts/{aid}/retry-marking", "/attempts/nope/retry-marking")):
            with self.subTest(path=theirs):
                got = await self.ok(self.answering_first(), "POST", theirs, None, OTHER_TAKER, 404)
                self.assertEqual(got, {"error": "attempt not found"})
                self.assertEqual(got, await self.ok(self.api, "POST", missing, None, OTHER_TAKER, 404))
        # The statement that would write names the taker, so it refuses even a caller that
        # got past the checks before it.
        other = TakerRetry(OTHER_TAKER.email, self.today(), TAKER_RETRIES_PER_DAY)
        self.assertEqual(await self.repo.retry(aid, [qid], RETRY_REQUESTED, other), {qid: RETRY_NO_ANSWER})
        self.assertEqual(await self.repo.retry("nope", [qid], RETRY_REQUESTED, other), {qid: RETRY_NO_ANSWER})
        self.assertEqual((await self.stored(), len(self.first.calls), self.after_response), (before, calls, []))
        self.assertEqual(await self.left(aid), [FULL])

    async def test_the_statement_that_writes_counts_the_day_itself(self):
        # Whatever the request read first, the write refuses a sixth of the day.
        aid = await self.given_up(1)
        [qid] = await self.ids(aid)
        mine = TakerRetry(ME.email, self.today(), TAKER_RETRIES_PER_DAY)
        for n in range(1, TAKER_RETRIES_PER_DAY + 1):
            self.assertEqual(await self.repo.retry(aid, [qid], RETRY_REQUESTED, mine), {qid: None})
            self.assertEqual(await self.counts(aid), [(self.today(), n)])
            await self.db.prepare(                              # given up on again, as a run leaves it
                "UPDATE attempt_text_marks SET failed_at = ?, bad_replies = 3 WHERE attempt_id = ?").bind(1, aid).run()
        before = await self.stored()
        self.assertEqual(await self.repo.retry(aid, [qid], RETRY_REQUESTED, mine), {qid: RETRY_NONE_LEFT})
        self.assertEqual(await self.stored(), before)
        tomorrow = TakerRetry(ME.email, utc_day(self.clock.now_ms() + DAY), TAKER_RETRIES_PER_DAY)
        self.assertEqual(await self.repo.retry(aid, [qid], RETRY_REQUESTED, tomorrow), {qid: None})
        self.assertEqual(await self.counts(aid), [(tomorrow.day, 1)])

    async def test_an_answer_too_long_to_send_has_no_retry_and_says_so(self):
        aid = await self.answer(await self.publish(2), ME)
        await self.db.prepare(
            "UPDATE attempt_questions SET model_answer = ? WHERE id = "
            "(SELECT MAX(attempt_question_id) FROM attempt_text_answers WHERE attempt_id = ?)"
        ).bind("a" * (MAX_CALL_CHARS + 1), aid).run()
        await self.submit(aid, ME, self.invocation(sleep=self.slot_wait))
        [too_long] = [q["id"] for q in (await self.results(aid))["questions"] if q.get("evaluation") == "unmarked"]
        told = {q["id"]: q["ask_again"] for q in (await self.results(aid))["questions"] if q["kind"] == "subjective"}
        self.assertEqual(told[too_long], {**FULL, "left": 0, "too_long": True})
        await self.shown(aid)
        self.assertEqual(await self.can_ask(), {aid: 0})
        before, calls = await self.stored(), len(self.first.calls)
        got = await self.retry(aid, too_long)
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(too_long): "too_long"}))
        got = await self.retry(aid)                             # History's asks for nothing
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {}))
        page = await self.admin_retry(aid, too_long)
        self.assertEqual((page["retry"]["refused"], page["retry"]["waits_for"]), ("too_long", None))
        self.assertEqual((await self.stored(), len(self.first.calls)), (before, calls))
        # The admin's list marks it, so the page offers no retry for it. Its reason stays.
        [listed] = page["queue"]["unmarked_answers"]
        self.assertEqual((listed["question_id"], listed["reason"], listed["too_long"]),
                         (too_long, "too long to evaluate", True))


# -- a retry that cannot run now ------------------------------------------------------------

class RefusedNowTest(RetryCase):
    async def refused(self, aid: str, why: str) -> None:
        """A retry of the attempt's one answer is refused with ``why``, whichever button
        asks, and nothing changes: no call, no count, no row."""
        [qid] = await self.ids(aid)
        before, calls = await self.stored(), len(self.first.calls)
        got = await self.retry(aid, qid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): why}))
        self.assertEqual(got["marking"]["answers"][0]["ask_again"], FULL)
        got = await self.retry(aid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): why}))
        self.assertEqual((await self.stored(), len(self.first.calls), self.after_response), (before, calls, []))
        self.assertEqual(await self.left(aid), [FULL])
        self.assertEqual(await self.shown(aid), [COULD_NOT_BE_MARKED])
        self.assertEqual(await self.can_ask(), {aid: 1})        # a retry is left; History keeps its button

    async def accepted(self, aid: str, level: int = 2) -> None:
        [qid] = await self.ids(aid)
        got = await self.retry(aid, qid)
        self.assertEqual((got["waiting_again"], got["refused"]), ([qid], {}))
        self.assertEqual(await self.state(aid), [("marked", level, None)])
        self.assertEqual(await self.counts(aid), [(self.today(), 1)])

    async def test_while_marking_is_paused(self):
        aid = await self.given_up(1)
        await self.pause_the_endpoint()
        await self.refused(aid, "paused")
        await self.minutes(16)                                  # the pause ends; nothing retried it meanwhile
        self.assertEqual(await self.shown(aid), [COULD_NOT_BE_MARKED])
        await self.accepted(aid)

    async def test_while_the_monthly_cap_has_no_room(self):
        aid = await self.given_up(1)
        await self.set_cap(await self.spent())
        await self.refused(aid, "limit_reached")
        await self.set_cap(1_000_000)
        await self.accepted(aid)

    async def test_while_no_evaluator_is_set_up(self):
        aid = await self.given_up(1)
        [entry] = (await self.page())["entries"]
        await self.ok(self.api, "DELETE", f"/admin/evaluators/{entry['id']}")
        await self.refused(aid, "not_set_up")
        await self.add_entry(model="another-stand-in-model")
        await self.accepted(aid)


# -- a key marked unusable whose hourly test call is due ---------------------------------------

class KeyTestDueTest(RetryCase):
    async def key_marked(self, answers: int) -> tuple[str, list[int]]:
        """An attempt whose every answer "couldn't be marked", nothing waiting, and the one
        key marked out of credit a moment ago by the admin's Check now."""
        aid = await self.given_up(answers)
        [key] = (await self.page())["keys"]
        self.first.answer = always(NO_CREDIT)
        await self.ok(self.api, "POST", f"/admin/evaluators/keys/{key['id']}/check", None, ADMIN)
        self.assertEqual(await self.key_state(), "out_of_credit")
        self.assertEqual((await self.page())["queue"]["awaiting"], 0)
        return aid, await self.ids(aid)

    async def key_state(self) -> str:
        [key] = (await self.page())["keys"]
        return key["state"]

    async def test_a_retry_is_refused_until_the_test_is_due_and_then_makes_it_and_is_marked(self):
        aid, [qid] = await self.key_marked(1)
        self.first.answer = works                               # topped up at the provider; nobody tells the app
        self.clock.advance(HOUR - 1)
        before, calls = await self.stored(), len(self.first.calls)
        for asked in (qid, None):
            got = await self.retry(aid, asked)
            self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "paused"}))
        self.assertEqual((await self.stored(), len(self.first.calls)), (before, calls))

        self.clock.advance(1)
        self.assertEqual(await self.warning(await self.publish(1)), MARKING_PAUSED)   # the start notice stays as it was
        got = await self.retry(aid, qid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([qid], {}))
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])                     # and so do the statuses
        await self.after_response.pop()
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.assertEqual(await self.counts(aid), [(self.today(), 1)])
        self.assertEqual(await self.key_state(), "ready")

    async def test_while_the_key_is_still_refused_the_answer_waits_and_the_next_retry_is_refused(self):
        aid, [first, second] = await self.key_marked(2)
        self.clock.advance(HOUR)
        calls = len(self.first.calls)
        got = await self.retry(aid, first)
        self.assertEqual((got["waiting_again"], got["refused"]), ([first], {}))
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.statuses(aid), [MARKING_PAUSED, COULD_NOT_BE_MARKED])
        self.assertEqual(await self.counts(aid), [(self.today(), 1), (None, 0)])

        self.clock.advance(HOUR - 1)
        before = await self.stored()
        for asked in (second, None):
            got = await self.retry(aid, asked)
            self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(second): "paused"}))
        self.assertEqual((await self.stored(), len(self.first.calls)), (before, calls + 1))

        self.first.answer = works                               # topped up: the waiting answer makes the next test
        await self.minutes(1)
        self.assertEqual(await self.statuses(aid), [None, COULD_NOT_BE_MARKED])
        self.assertEqual(await self.key_state(), "ready")

    async def test_historys_retry_makes_one_test_call_and_the_rest_are_marked_after_it(self):
        aid, ids = await self.key_marked(3)
        self.clock.advance(HOUR)
        calls = len(self.first.calls)
        got = await self.retry(aid)
        self.assertEqual((got["waiting_again"], got["refused"]), (sorted(ids), {}))
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.statuses(aid), [MARKING_PAUSED] * 3)
        self.assertEqual(await self.counts(aid), [(self.today(), 1)] * 3)
        self.first.answer = works
        await self.minutes(61)
        self.assertEqual(await self.statuses(aid), [None] * 3)
        self.assertEqual(len(self.first.calls), calls + 4)

    async def test_an_admins_retry_says_it_waits_only_while_the_test_is_not_due(self):
        aid, [first, second] = await self.key_marked(2)
        page = await self.admin_retry(aid, first)
        self.assertEqual((page["retry"]["refused"], page["retry"]["waits_for"]), (None, "paused"))
        self.clock.advance(HOUR)
        self.first.answer = works
        page = await self.admin_retry(aid, second)
        self.assertEqual((page["retry"]["refused"], page["retry"]["waits_for"]), (None, None))
        await self.minutes(1)
        self.assertEqual(await self.statuses(aid), [None, None])


class DailyLimitTest(RetryCase):
    settings = EvaluationSettings(user_daily=1, global_daily=1_000)

    async def test_the_persons_daily_limit_refuses_a_retry_and_binds_one_an_admin_made(self):
        aid = await self.given_up(1, levels=[3])
        [qid] = await self.ids(aid)
        tomorrow = (self.clock.now_ms() // DAY + 1) * DAY
        self.clock.advance(tomorrow - self.clock.now_ms())
        await self.take(1)                                      # today's one attempt with marking, for this person
        before, calls = await self.stored(), len(self.first.calls)
        got = await self.retry(aid, qid)
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "limit_reached"}))
        self.assertEqual((await self.stored(), len(self.first.calls)), (before, calls))
        self.assertEqual(await self.left(aid), [FULL])

        # An admin's retry is accepted, and the limit still holds the call back.
        page = await self.admin_retry(aid, qid)
        self.assertEqual(page["retry"], {"attempt_id": aid, "question_id": qid, "refused": None,
                                         "waits_for": "limit_reached"})
        self.assertEqual(len(self.first.calls), calls)
        self.assertEqual(await self.state(aid), [("awaiting", 0, "daily limit per person reached")])
        self.assertEqual(await self.shown(aid), [LIMIT_REACHED])
        await self.minutes(30)
        self.assertEqual(len(self.first.calls), calls)
        # The next UTC day it is marked by itself, and the taker's own count was never used.
        self.clock.advance(DAY)
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 3, None)])
        self.assertEqual(await self.counts(aid), [(None, 0)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)


class CapTest(RetryCase):
    async def test_a_cap_with_room_for_one_call_marks_one_retried_answer_and_holds_the_other(self):
        aid = await self.given_up(2, levels=[4, 3])
        reserved = [row["reserved_micros"] for row in await self.ledger()]
        await self.set_cap(await self.spent() + max(reserved))  # either answer fits alone, not both
        calls = len(self.first.calls)
        got = await self.retry(aid)
        # Each answer is judged alone, so both are accepted and counted; the run then
        # reserves for one and the cap refuses the other, which waits as any answer does.
        self.assertEqual((got["waiting_again"], got["refused"]), (sorted(await self.ids(aid)), {}))
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(sorted(m["status"] for m in await self.marks(aid)), ["awaiting", "marked"])
        self.assertEqual(await self.reasons(aid), {"monthly cap reached"})
        self.assertEqual(sorted(s for s in await self.shown(aid) if s), [LIMIT_REACHED])
        self.assertEqual(await self.counts(aid), [(self.today(), 1)] * 2)
        await self.assert_total_is_the_sum_of_the_stored_rows(aid)
        await self.set_cap(1_000_000)                           # an admin's save makes it due; the trigger marks it
        await self.minutes(1)
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("marked", 3, None)])
        self.assertEqual(len(self.first.calls), calls + 2)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 7)


# -- one call and one mark, whatever arrives together ----------------------------------------

class TwoAtOnceTest(RetryCase):
    async def test_two_retries_that_both_read_the_answer_as_failed_write_once(self):
        aid = await self.given_up(1, levels=[3])
        [qid] = await self.ids(aid)
        calls = len(self.first.calls)
        held = [HeldD1(self.db) for _ in range(2)]
        requests = [asyncio.create_task(self.retry(aid, qid, api=self.invocation(db, sleep=self.slot_wait)))
                    for db in held]
        for db in held:
            await db.reached.wait()
        # Both have read the answer as one that couldn't be marked, with five retries left,
        # and neither has written. Now both write.
        self.assertEqual(await self.counts(aid), [(None, 0)])
        for db in held:
            db.go.set()
        got = await asyncio.gather(*requests)
        self.assertEqual(sorted(r["waiting_again"] for r in got), [[], [qid]])
        self.assertEqual([r["refused"] for r in got if r["refused"]], [{str(qid): "not_needed"}])
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.state(aid), [("marked", 3, None)])
        self.assertEqual(await self.counts(aid), [(self.today(), 1)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)

    async def test_a_second_click_while_the_first_retrys_call_is_out_makes_no_second_call(self):
        aid = await self.given_up(1, levels=[4])
        [qid] = await self.ids(aid)
        calls = len(self.first.calls)
        self.first.hold = True
        first = asyncio.create_task(self.retry(aid, qid))
        await self.idle()
        self.assertEqual(self.first.in_flight(), 1)             # a run holds the answer; its call is out
        self.assertIsNotNone((await self.marks(aid))[0]["claim"])
        for _ in range(3):                                      # the same button again, and other tabs
            got = await self.retry(aid, qid)
            self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "not_needed"}))
            got = await self.retry(aid)
            self.assertEqual((got["waiting_again"], got["refused"]), ([], {}))
        self.assertEqual((await self.shown(aid), await self.left(aid)), ([BEING_MARKED], [None]))
        self.assertEqual((len(self.first.calls), self.first.in_flight()), (calls + 1, 1))
        self.first.end()
        await first
        self.assertEqual(await self.state(aid), [("marked", 4, None)])
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.counts(aid), [(self.today(), 1)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)

    async def test_a_retry_while_an_admins_rerun_holds_the_answer_changes_nothing(self):
        aid = await self.given_up(1, levels=[2])
        [qid] = await self.ids(aid)
        calls = len(self.first.calls)
        self.first.hold = True
        rerun = asyncio.create_task(self.rerun())
        await self.idle()
        self.assertEqual(self.first.in_flight(), 1)
        before = await self.stored()
        got = await self.retry(aid, qid)
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "not_needed"}))
        page = await self.admin_retry(aid, qid)
        self.assertEqual(page["retry"]["refused"], "not_needed")
        self.assertEqual(await self.stored(), before)
        self.first.end()
        await rerun
        self.assertEqual(await self.state(aid), [("marked", 2, None)])
        self.assertEqual(len(self.first.calls), calls + 1)
        self.assertEqual(await self.counts(aid), [(None, 0)])   # the refused retry used none

    async def test_a_retry_whose_write_arrives_while_a_run_is_marking_or_has_marked_changes_nothing(self):
        for landing in ("while the run's call is out", "after the run saved its mark"):
            with self.subTest(the_write_lands=landing):
                aid = await self.given_up(1, taker(len(self.after_response) + 2), levels=[3])
                who = taker(len(self.after_response) + 2)
                self.after_response.append(None)                # one more taker next time round
                [qid] = await self.ids(aid, who)
                calls = len(self.first.calls)
                held = HeldD1(self.db)
                retry = asyncio.create_task(self.retry(aid, qid, who, self.invocation(held, sleep=self.slot_wait)))
                await held.reached.wait()                       # it has read the answer as failed
                self.first.hold = True
                rerun = asyncio.create_task(self.rerun())       # and a run takes the answer meanwhile
                await self.idle()
                self.assertEqual(self.first.in_flight(), 1)
                if landing.startswith("after"):
                    self.first.end()
                    await rerun
                    marked = await self.stored()
                held.go.set()
                got = await retry
                self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "not_needed"}))
                if landing.startswith("after"):
                    self.assertEqual(await self.stored(), marked)
                else:
                    self.first.end()
                    await rerun
                self.first.hold = False
                self.assertEqual(await self.state(aid), [("marked", 3, None)])
                self.assertEqual(len(self.first.calls), calls + 1)
                self.assertEqual(await self.counts(aid), [(None, 0)])
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)

    async def test_a_double_press_in_history_gives_one_retry_per_answer(self):
        aid = await self.given_up(3, levels=[4, 3, 1])
        ids = await self.ids(aid)
        calls = len(self.first.calls)
        held = [HeldD1(self.db) for _ in range(2)]
        presses = [asyncio.create_task(self.retry(aid, api=self.invocation(db, sleep=self.slot_wait))) for db in held]
        for db in held:
            await db.reached.wait()
        for db in held:
            db.go.set()
        got = await asyncio.gather(*presses)
        self.assertEqual(sorted(r["waiting_again"] for r in got), [[], sorted(ids)])
        self.assertEqual([r["refused"] for r in got if r["refused"]], [{str(qid): "not_needed" for qid in ids}])
        self.assertEqual(len(self.first.calls), calls + 3)
        self.assertEqual(await self.state(aid), [("marked", 4, None), ("marked", 3, None), ("marked", 1, None)])
        self.assertEqual(await self.counts(aid), [(self.today(), 1)] * 3)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 8)
        # And a press after that finds nothing to ask for.
        got = await self.retry(aid)
        self.assertEqual((got["waiting_again"], got["refused"], len(self.first.calls)), ([], {}, calls + 3))


class SeparateConnectionsTest(RetryCase, FileCase):
    """The same, with the requests on their own threads and their own connections to one
    database file, truly at once: the database orders their statements."""

    def press(self, aid: str, qid: int | None, who):
        path = f"/attempts/{aid}/retry-marking" if qid is None else f"/attempts/{aid}/answers/{qid}/retry-marking"

        async def job(db):
            return await self.invocation(db, sleep=self.slot_wait).handle("POST", P + path, None, who)
        return job

    async def sweep_job(self, db):
        """The every-minute trigger firing a few times in a row. An idle sweep only reads,
        so a write that changes nothing comes first: the job starts with the others."""
        await db.prepare("UPDATE attempts SET status = status WHERE id = 'nobody'").run()
        return 200, [await self.invocation(db, sleep=self.slot_wait).sweep() for _ in range(3)]

    async def rerun_job(self, db):
        return await self.invocation(db, sleep=self.slot_wait).handle("POST", f"{P}/admin/evaluations/rerun", None, ADMIN)

    async def test_two_tabs_and_history_at_the_same_moment_give_one_retry_and_one_call_per_answer(self):
        sid = await self.publish(2)
        for round_ in range(4):
            who = taker(round_)
            aid = await self.given_up(2, who, [3, 1], sid)
            first, second = await self.ids(aid, who)
            before = len(self.first.calls)
            jobs = [self.press(aid, first, who), self.press(aid, first, who), self.press(aid, None, who),
                    self.press(aid, second, who), self.press(aid, None, who)]
            results = self.at_the_same_moment(jobs)
            with self.subTest(round=round_):
                self.assertEqual([status for status, _ in results], [200] * len(jobs))
                accepted = sorted(qid for _, body in results for qid in body["waiting_again"])
                self.assertEqual(accepted, sorted([first, second]))     # each answer accepted by exactly one request
                sent = sorted(call.item.answer[0] for call, _ in self.first.calls[before:])
                self.assertEqual(sent, ["1", "3"])
                self.assertEqual(await self.state(aid), [("marked", 3, None), ("marked", 1, None)])
                self.assertEqual(await self.counts(aid), [(self.today(), 1)] * 2)
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)

    async def test_retries_a_sweep_and_an_admins_rerun_at_the_same_moment_make_one_call_per_answer(self):
        sid = await self.publish(2)
        for round_ in range(4):
            who = taker(round_)
            aid = await self.given_up(2, who, [4, 2], sid)
            first, second = await self.ids(aid, who)
            before = len(self.first.calls)
            jobs = [self.press(aid, first, who), self.sweep_job, self.rerun_job, self.press(aid, None, who),
                    self.sweep_job, self.press(aid, second, who)]
            results = self.at_the_same_moment(jobs)
            with self.subTest(round=round_):
                self.assertEqual([status for status, _ in results], [200] * len(jobs))
                sent = sorted(call.item.answer[0] for call, _ in self.first.calls[before:])
                self.assertEqual(sent, ["2", "4"])              # whoever took each answer, it was called for once
                self.assertEqual(await self.state(aid), [("marked", 4, None), ("marked", 2, None)])
                # A retry is counted exactly when a request was told the answer waits again.
                accepted = [qid for _, body in results if isinstance(body, dict)
                            for qid in body.get("waiting_again", [])]
                self.assertEqual(await self.counts(aid), [
                    (self.today(), 1) if accepted.count(qid) else (None, 0) for qid in (first, second)])
                self.assertLessEqual(max(accepted.count(first), accepted.count(second)), 1)
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)


# -- History: one press for the attempt --------------------------------------------------------

class HistoryTest(RetryCase):
    async def four_answers(self) -> tuple[str, list[int]]:
        """An attempt of four written answers none of which has a mark: three after three
        unusable replies each, the fourth too long to send. Then the taker uses up today's
        retries of the first, which no reply is usable for."""
        aid = await self.answer(await self.publish(4), ME, [1, 2, 3, 4])
        await self.db.prepare(
            "UPDATE attempt_questions SET model_answer = ? WHERE attempt_id = ? AND prompt LIKE 'Written question 3:%'"
        ).bind("a" * (MAX_CALL_CHARS + 1), aid).run()
        self.first.answer = always(NOT_A_VERDICT)
        await self.submit(aid, ME, self.invocation(sleep=self.slot_wait))
        await self.minutes(9)
        ids = await self.ids(aid)
        self.assertEqual(await self.can_ask(), {aid: 3})
        for _ in range(TAKER_RETRIES_PER_DAY):
            await self.retry(aid, ids[0])
            await self.minutes(9)
        self.first.answer = unusable_for(1)
        return aid, ids

    async def test_history_is_told_how_many_answers_a_retry_can_be_asked_for_now(self):
        aid, ids = await self.four_answers()
        marked = await self.take(1)
        still_open = await self.answer(await self.publish(1), ME)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX, CHOICE_MAX + 16, 0, 4, True))
        midnight = (self.clock.now_ms() // DAY + 1) * DAY
        self.assertEqual(await self.left(aid), [
            {**FULL, "left": 0, "back_at": midnight}, FULL, FULL, {**FULL, "left": 0, "too_long": True}])
        # Two of the four: one has no retry left today, one is too long.
        self.assertEqual(await self.can_ask(), {aid: 2, marked: 0, still_open: 0})
        self.assertEqual(await self.can_ask(OTHER_TAKER), {})
        self.clock.advance(midnight - self.clock.now_ms())      # tomorrow the first has its five again
        self.assertEqual(await self.can_ask(), {aid: 3, marked: 0, still_open: 0})

    async def test_one_press_retries_every_answer_that_can_be_and_leaves_the_rest_alone(self):
        aid, ids = await self.four_answers()
        skipped = await self.rows(
            "SELECT * FROM attempt_text_marks WHERE attempt_question_id IN (?, ?) ORDER BY 2", ids[0], ids[3])
        calls = len(self.first.calls)
        got = await self.retry(aid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), (sorted(ids[1:3]), {}))
        self.assertEqual(got["marking"], await self.marking(aid))
        self.assertEqual(len(self.first.calls), calls)          # it answered first
        self.assertEqual(await self.counts(aid), [(self.today(), TAKER_RETRIES_PER_DAY), (self.today(), 1),
                                                  (self.today(), 1), (None, 0)])
        [head_start] = self.after_response                      # one head start for the attempt
        await head_start
        self.assertEqual(len(self.first.calls), calls + 2)
        self.assertEqual(await self.state(aid), [("awaiting", 0, "invalid reply"), ("marked", 2, None),
                                                 ("marked", 3, None), ("awaiting", 0, "too long to evaluate")])
        self.assertEqual(await self.rows(
            "SELECT * FROM attempt_text_marks WHERE attempt_question_id IN (?, ?) ORDER BY 2", ids[0], ids[3]), skipped)
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 5, CHOICE_MAX + 16, 0, 2, True))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 5)
        # Nothing of the attempt can be retried now: History shows no button, and a press
        # that arrives anyway does nothing.
        self.assertEqual(await self.can_ask(), {aid: 0})
        before = await self.stored()
        got = await self.retry(aid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {}))
        self.assertEqual((await self.stored(), len(self.first.calls), len(self.after_response)), (before, calls + 2, 1))

    async def test_when_marking_cannot_run_now_a_press_writes_nothing_and_says_so_for_each_answer(self):
        aid = await self.given_up(2)
        ids = await self.ids(aid)
        await self.pause_the_endpoint()
        before, calls = await self.stored(), len(self.first.calls)
        got = await self.retry(aid, api=self.answering_first())
        self.assertEqual((got["waiting_again"], got["refused"]), ([], {str(qid): "paused" for qid in ids}))
        self.assertEqual([a["ask_again"] for a in got["marking"]["answers"]], [FULL, FULL])
        self.assertEqual((await self.stored(), len(self.first.calls), self.after_response), (before, calls, []))
        self.assertEqual(await self.can_ask(), {aid: 2})


# -- the admin's list and retry ----------------------------------------------------------------

class AdminTest(RetryCase):
    async def test_the_list_names_every_answer_that_couldnt_be_marked_newest_first(self):
        older = await self.given_up(1)
        await self.minutes(1)
        newer = await self.given_up(2, OTHER_TAKER)
        marked = await self.take(1, taker(2))
        queue = (await self.page())["queue"]
        self.assertEqual((queue["unmarked"], queue["unmarked_reasons"]), (3, {"invalid reply": 3}))
        expected = await self.rows(
            "SELECT m.attempt_id, m.attempt_question_id AS question_id, a.user_email AS taker, "
            "u.display_name AS taker_name, aq.position + 1 AS question_number, aq.prompt, m.failed_at AS since, "
            "m.reason, m.tries AS calls FROM attempt_text_marks m JOIN attempts a ON a.id = m.attempt_id "
            "JOIN attempt_questions aq ON aq.id = m.attempt_question_id LEFT JOIN users u ON u.email = a.user_email "
            "WHERE m.failed_at IS NOT NULL ORDER BY m.failed_at DESC, m.attempt_id, aq.position")
        names = {row["id"]: row["name"] for who in (ME, OTHER_TAKER)
                 for row in (await self.ok(self.api, "GET", "/attempts", ident=who))["attempts"]}
        self.assertEqual(queue["unmarked_answers"],
                         [{**row, "quiz": names[row["attempt_id"]], "too_long": False} for row in expected])
        self.assertEqual([(a["attempt_id"], a["taker"], a["reason"], a["calls"]) for a in queue["unmarked_answers"]],
                         [(newer, OTHER_TAKER.email, "invalid reply", 3)] * 2 + [(older, ME.email, "invalid reply", 3)])
        self.assertGreater(queue["unmarked_answers"][0]["since"], queue["unmarked_answers"][2]["since"])
        self.assertNotIn(marked, {a["attempt_id"] for a in queue["unmarked_answers"]})
        # With none there is no list, and no read for one.
        for answer in queue["unmarked_answers"]:
            await self.admin_retry(answer["attempt_id"], answer["question_id"])
        queue = (await self.page())["queue"]
        self.assertEqual((queue["unmarked"], queue["unmarked_answers"]), (0, []))

    async def test_an_admins_retry_has_no_daily_count_and_leaves_the_takers_alone(self):
        aid = await self.given_up(1, levels=[4])
        [qid] = await self.ids(aid)
        self.first.answer = always(NOT_A_VERDICT)
        calls = len(self.first.calls)
        for _ in range(TAKER_RETRIES_PER_DAY + 2):
            page = await self.admin_retry(aid, qid)
            self.assertEqual(page["retry"], {"attempt_id": aid, "question_id": qid, "refused": None, "waits_for": None})
            await self.minutes(9)
            calls += BAD_REPLY_LIMIT
            self.assertEqual((len(self.first.calls), (await self.standing(aid))[3]), (calls, 1))
        self.assertEqual(await self.counts(aid), [(None, 0)])
        self.assertEqual(await self.left(aid), [FULL])
        self.first.answer = works
        page = await self.admin_retry(aid, qid, api=self.answering_first())
        self.assertEqual((page["retry"]["refused"], page["queue"]["unmarked"], page["queue"]["awaiting"]), (None, 0, 1))
        self.assertEqual(len(self.first.calls), calls)          # it answered first
        await self.after_response.pop()
        self.assertEqual(await self.state(aid), [("marked", 4, None)])
        self.assertEqual(await self.standing(aid), (CHOICE_MAX + 4, CHOICE_MAX + 4, 0, 0, False))
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4)
        self.assertEqual({line for line in self.logs if "evaluation_retry" in line},
                         {'{"event": "evaluation_retry", "by": "admin"}'})

    async def test_an_admins_retry_is_accepted_while_marking_cannot_run_and_says_what_it_waits_for(self):
        aid = await self.given_up(1, levels=[3])
        [qid] = await self.ids(aid)
        await self.pause_the_endpoint()
        calls = len(self.first.calls)
        page = await self.admin_retry(aid, qid)
        self.assertEqual(page["retry"], {"attempt_id": aid, "question_id": qid, "refused": None, "waits_for": "paused"})
        self.assertEqual((len(self.first.calls), page["queue"]["unmarked"]), (calls, 0))
        self.assertEqual(await self.shown(aid), [MARKING_PAUSED])
        self.assertEqual(await self.counts(aid), [(None, 0)])
        await self.minutes(16)                                  # the pause ends and the trigger marks it
        self.assertEqual(await self.state(aid), [("marked", 3, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3)

    async def test_only_an_admin_may_use_it_and_what_does_not_exist_is_not_found(self):
        aid = await self.given_up(1)
        [qid] = await self.ids(aid)
        before, calls = await self.stored(), len(self.first.calls)
        for who in (ME, OTHER_TAKER):                           # not even for an answer of one's own
            self.assertEqual(await self.admin_retry(aid, qid, who, status=403), {"error": "admin only"})
            self.assertEqual(await self.admin_retry("nope", qid, who, status=403), {"error": "admin only"})
            self.assertEqual(await self.ok(self.api, "GET", "/admin/evaluators", ident=who, status=403),
                             {"error": "admin only"})
        self.assertEqual(await self.admin_retry("nope", qid, status=404), {"error": "answer not found"})
        self.assertEqual(await self.admin_retry(aid, 987_654, status=404), {"error": "answer not found"})
        self.assertEqual((await self.stored(), len(self.first.calls)), (before, calls))


# -- what one invocation may spend ----------------------------------------------------------------

class SubrequestBudgetTest(RetryCase):
    """A retry's head start runs in the retry's own invocation, after the response, so the
    two are counted together, as a submit and its head start are. Reading the caller's
    identity from Cloudflare Access is outside what is counted; five are left spare for it."""

    REST = 12

    async def counted(self, send) -> tuple[int, int]:
        """(subrequests the request made, model calls among them)."""
        db = CountingD1(self.db)
        before = len(self.first.calls)
        await send(self.invocation(db, sleep=self.slot_wait))
        calls = len(self.first.calls) - before
        return db.subrequests + calls, calls

    async def test_a_retry_of_a_whole_attempt_with_its_head_start_fits_one_invocation(self):
        aid = await self.given_up(12)
        total, calls = await self.counted(lambda api: self.retry(aid, api=api))
        self.assertEqual(calls, SUBMIT_SUBREQUESTS // CALL_SUBREQUESTS)     # ten; the trigger marks the rest
        self.assertLessEqual(total, SUBMIT_SUBREQUESTS + self.REST)
        self.assertLessEqual(SUBMIT_SUBREQUESTS + self.REST + 5, FREE_PLAN_SUBREQUESTS)
        await self.minutes(1)
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})

    async def test_a_retry_of_one_answer_and_an_admins_retry(self):
        aid = await self.given_up(2)
        first, second = await self.ids(aid)
        total, calls = await self.counted(lambda api: self.retry(aid, first, api=api))
        self.assertEqual(calls, 1)
        self.assertLessEqual(total, CALL_SUBREQUESTS + self.REST)
        total, calls = await self.counted(lambda api: self.admin_retry(aid, second, api=api))
        self.assertEqual(calls, 1)
        self.assertLessEqual(total, CALL_SUBREQUESTS + self.REST + 5)       # and the admin page it answers with
        refused, calls = await self.counted(lambda api: self.retry(aid, first, api=api))
        self.assertEqual(calls, 0)
        self.assertLessEqual(refused, self.REST)


if __name__ == "__main__":
    unittest.main()
