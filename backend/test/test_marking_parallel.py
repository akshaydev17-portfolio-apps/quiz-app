"""Marking one answer per call, several at a time (ADR 0029): what must hold when marks of
one attempt finish together, when two requests go for the same answer, and when more
answers wait than a model endpoint may be called for at once.

Marking runs in the background (ADR 0030): a submit's head start once the response has
gone, the every-minute sweep, an admin re-run. Here a submit's head start runs before the
request returns (no ``after`` is given), which changes when it runs and nothing else; what
waits, pauses, recovers and is cut off is ``test_marking_recovery.py``'s subject.

The backend is the real one, in this process, over a real SQLite database: the same ``Api``,
services and SQL the Worker runs. Nothing of the store is mocked. Two kinds of "at the same
time" are tested, because they fail differently:

* inside one request, the way the Worker does it: several answers of a run are marked side
  by side on one event loop, and a stand-in endpoint holds each call open so the test
  decides which finishes first;
* from separate requests that share only the database: separate connections on separate
  threads, all made to wait at the database's write lock and then let go at once, so their
  statements really are sent at the same moment and SQLite, like D1, has to put them in
  some order.

THE EVALUATOR HERE IS A STAND-IN. ``StandInEndpoint`` and ``FakeEvaluator`` are not models
and call nothing: no test here makes a network call, uses a key, or shows that a real model
marks an answer. Live marking stays unproven until a real key has marked a real answer.

Run:  python3 test/test_marking_parallel.py
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401  (sys.path)

from helpers import fresh_db

from test_evaluation import ADMIN, P, START, RecordingSend, StandInCipher, written_set  # noqa: E402

from quiz_app.auth import Identity
from quiz_app.clock import FakeClock
from quiz_app.composition import build_api
from quiz_app.d1.attempts import D1AttemptRepository
from quiz_app.d1.authoring import D1QuizAuthoring
from quiz_app.d1.evaluations import (
    REFUSED_BUSY,
    D1EvaluationRepository,
    MarkToSave,
    Reservation,
    Settlement,
)
from quiz_app.d1.sqlite_binding import SqliteD1
from quiz_app.evaluators import (
    FAKE,
    PROVIDERS,
    Evaluator,
    EvaluatorReply,
    FakeEvaluator,
    HttpResponse,
    fake_provider,
    model_endpoint,
)
from quiz_app.models import MARKED
from quiz_app.rubric import TIMEOUT_S
from quiz_app.services import evaluation
from quiz_app.services.alerts import ALERT_SUBREQUESTS
from quiz_app.services.evaluation import (
    CALL_SUBREQUESTS,
    RERUN_SUBREQUESTS,
    SLOT_LEASE_MS,
    SLOT_LIMIT,
    SLOT_TRIES,
    SUBMIT_SUBREQUESTS,
    SWEEP_SUBREQUESTS,
    EvaluationSettings,
)
from quiz_app.validation import QuestionImport

OTHER = "fake2"
CHOICE_MAX = 2 * (3 + 2 + 1)
FREE_PLAN_SUBREQUESTS = 50
"""Subrequests one Worker invocation may make on the Workers Free plan, D1 queries and
batches included: https://developers.cloudflare.com/workers/platform/limits/"""


def taker(n: int) -> Identity:
    return Identity(f"taker{n}@example.com")


def written(n: int) -> tuple[QuestionImport, ...]:
    return tuple(
        QuestionImport(kind="subjective", prompt=f"Written question {i}: why?",
                       model_answer=f"Because of reason number {i}.")
        for i in range(n)
    )


def verdict(level: int, feedback: str = "Stand-in feedback.") -> EvaluatorReply:
    text = json.dumps({"marks": [{"id": "Q1", "analysis": "a", "level": level, "feedback": feedback}]})
    return EvaluatorReply("ok", text=text, http_status=200, input_tokens=100, output_tokens=20)


def level_typed(request) -> EvaluatorReply:
    """The stand-in's marking rule: an answer is typed as "<level> ...", and that is its level."""
    return verdict(int(request.item.answer[0]))


class StandInEndpoint(Evaluator):
    """A STAND-IN for a model endpoint, not a model. It marks nothing by judgment: a call is
    answered by ``answer`` (by default the level the answer text starts with).

    It counts the calls in flight at once (``in_flight``, and the most there ever were,
    ``peak``, per model). While ``hold`` is on it keeps every call open until the test ends
    it (``end``), which is how a test chooses the order calls finish in; with ``hold`` off
    a call is answered once ``turn`` is over: by default as soon as the other tasks have
    had a turn, or after a time of the test's choosing (``StandInTime``)."""

    def __init__(self, answer=level_typed, hold: bool = True):
        self.answer = answer
        self.hold = hold
        self.turn = lambda: asyncio.sleep(0)
        self.open: list[tuple[object, str, asyncio.Future]] = []
        self.calls: list[tuple[object, str]] = []
        self.peak: dict[str, int] = {}

    def in_flight(self, model: str | None = None) -> int:
        return sum(1 for _, m, _ in self.open if model is None or m == model)

    async def _serve(self, request, model: str) -> EvaluatorReply:
        self.calls.append((request, model))
        entry = (request, model, asyncio.get_running_loop().create_future())
        self.open.append(entry)
        self.peak[model] = max(self.peak.get(model, 0), self.in_flight(model))
        try:
            if not self.hold:
                await self.turn()
                return self.answer(request)
            return await entry[2]
        finally:
            self.open.remove(entry)

    async def evaluate(self, request, model: str) -> EvaluatorReply:
        return await self._serve(request, model)

    async def probe(self, model: str) -> EvaluatorReply:
        return await self._serve(None, model)

    def end(self, which=0, reply: EvaluatorReply | None = None) -> None:
        """End one open call: the ``which``-th of those not yet ended, or the one for the
        question ``which``."""
        unended = [entry for entry in self.open if not entry[2].done()]
        if isinstance(which, str):
            which = next(i for i, (request, _, _) in enumerate(unended) if request.item.question == which)
        request, _, gate = unended[which]
        gate.set_result(reply if reply is not None else self.answer(request))


class StandInTime:
    """Time that passes only when every task is waiting for it, so a test of calls lasting
    seconds takes none and always runs the same way. Calls and waits for a slot both sleep
    on it, and it moves the app's clock along."""

    def __init__(self, clock: FakeClock):
        self._clock = clock
        self._sleepers: list[tuple[float, int, asyncio.Future]] = []
        self._order = itertools.count()
        self.now = 0.0

    async def sleep(self, seconds: float) -> None:
        wake = asyncio.get_running_loop().create_future()
        self._sleepers.append((self.now + seconds, next(self._order), wake))
        await wake

    async def pass_until_done(self, idle, *requests: asyncio.Task) -> None:
        await idle()
        while not all(request.done() for request in requests):
            self._sleepers.sort(key=lambda sleeper: sleeper[:2])
            at, _, wake = self._sleepers.pop(0)
            self._clock.advance(round((at - self.now) * 1000))
            self.now = at
            wake.set_result(None)
            await idle()
        await asyncio.gather(*requests)


class FailingD1:
    """The database binding, failing the ``nth`` batch sent through it (from 0) as D1 does
    when it cannot be reached: the batch raises and nothing of it is written."""

    def __init__(self, db, nth: int):
        self._db = db
        self._nth = nth
        self._batches = itertools.count()

    def prepare(self, sql: str):
        return self._db.prepare(sql)

    async def batch(self, statements):
        if next(self._batches) == self._nth:
            raise RuntimeError("stand-in for a D1 failure")
        return await self._db.batch(statements)


class CountingD1:
    """The database binding, counting what a Worker invocation would be charged for: one
    subrequest per statement run on its own and one per batch, however long."""

    def __init__(self, db):
        self._db = db
        self.subrequests = 0

    def prepare(self, sql: str):
        return _CountedStatement(self, self._db.prepare(sql))

    async def batch(self, statements):
        self.subrequests += 1
        return await self._db.batch([s.inner for s in statements])


class _CountedStatement:
    def __init__(self, owner: CountingD1, inner):
        self._owner = owner
        self.inner = inner

    def bind(self, *params):
        return _CountedStatement(self._owner, self.inner.bind(*params))

    async def first(self):
        self._owner.subrequests += 1
        return await self.inner.first()

    async def all(self):
        self._owner.subrequests += 1
        return await self.inner.all()

    async def run(self):
        self._owner.subrequests += 1
        return await self.inner.run()


class Case(unittest.IsolatedAsyncioTestCase):
    """One database, any number of "requests" over it. ``invocation()`` builds a fresh object
    graph the way the Worker does for every request, so two of them share nothing but the
    database: not the run's own gate on its calls, not any in-memory count."""

    settings = EvaluationSettings(user_daily=1_000, global_daily=1_000)

    async def asyncSetUp(self):
        self.db = self.open_db()
        self.clock = FakeClock(START)
        self.first = StandInEndpoint()
        self.second = StandInEndpoint()
        self.cipher = StandInCipher()
        self.send = RecordingSend()
        self.logs: list[str] = []
        self.freed = asyncio.Semaphore(0)
        self.slot_waits = 0
        self.slot_waiters = 0
        self.api = self.invocation()
        self.authoring = D1QuizAuthoring(self.db, self.clock)
        self.repo = D1EvaluationRepository(self.db)
        await self.ok(self.api, "GET", "/me", ident=ADMIN)

    def open_db(self):
        return fresh_db()

    def providers(self) -> dict:
        return {
            FAKE: fake_provider(self.first),
            OTHER: dataclasses.replace(fake_provider(self.second), id=OTHER, label="Second stand-in"),
        }

    async def wait_for_slot(self, seconds: float) -> None:
        """In place of the real wait: an answer that found its endpoint full sleeps here
        until the test lets it ask again (``let_waiting_ask_again``)."""
        self.slot_waits += 1
        self.slot_waiters += 1
        try:
            await self.freed.acquire()
        finally:
            self.slot_waiters -= 1

    async def a_turn(self, seconds: float) -> None:
        """In place of the real wait, for a run the test does not steer: the answer asks
        again as soon as the other tasks have had a turn."""
        await asyncio.sleep(0)

    def sweep(self, db=None):
        """One tick of the every-minute trigger, as its own invocation."""
        return self.invocation(db, sleep=self.a_turn).sweep()

    async def let_waiting_ask_again(self, how_many: int | None = None) -> None:
        """Wake answers waiting for a slot: ``how_many`` of them, or all there are."""
        for _ in range(self.slot_waiters if how_many is None else min(how_many, self.slot_waiters)):
            self.freed.release()
        await self.idle()

    async def assert_the_ledger_agrees(self, *endpoints: "StandInEndpoint") -> None:
        """The database's count of calls in flight is the stand-ins' own, and no model
        endpoint has more than five."""
        rows = await self.rows(
            "SELECT model, COUNT(*) AS n FROM evaluation_calls WHERE outcome IS NULL GROUP BY model")
        mine: dict[str, int] = {}
        for endpoint in endpoints:
            for _, model, _ in endpoint.open:
                mine[model] = mine.get(model, 0) + 1
        self.assertEqual({r["model"]: r["n"] for r in rows}, mine)
        self.assertLessEqual(max(mine.values(), default=0), SLOT_LIMIT)

    def invocation(self, db=None, sleep=None, after=None):
        return build_api(
            db or self.db, [ADMIN.email], self.clock, cipher=self.cipher, providers=self.providers(),
            send=self.send, settings=self.settings, log=self.logs.append, sleep=sleep or self.wait_for_slot,
            after=after,
        )

    async def ok(self, api, method, path, body=None, ident=ADMIN, status=200):
        got, payload = await api.handle(method, P + path, body, ident)
        self.assertEqual(got, status, payload)
        return payload

    async def add_entry(self, provider=FAKE, model="stand-in-model", label=None, cap=None, fields=None) -> None:
        label = label or f"{provider} key"
        keys = (await self.ok(self.api, "GET", "/admin/evaluators"))["keys"]
        key_id = next((k["id"] for k in keys if k["label"] == label), None)
        if key_id is None:
            page = await self.ok(self.api, "POST", "/admin/evaluators/keys",
                                 {"provider": provider, "label": label, "fields": fields or {}}, status=201)
            key_id = next(k["id"] for k in page["keys"] if k["label"] == label)
        await self.ok(self.api, "POST", "/admin/evaluators", {
            "key_id": key_id, "model": model, "monthly_cap_usd": cap,
            "input_price_per_mtok": 0.10, "output_price_per_mtok": 0.50,
        }, status=201)

    async def publish(self, questions: int, **overrides) -> int:
        sid = await self.authoring.create_set(written_set(*written(questions), **overrides), ADMIN.email, START)
        await self.ok(self.api, "POST", f"/admin/sets/{sid}/publish")
        return sid

    async def answer(self, sid: int, who: Identity, levels: list[int] | None = None, api=None) -> str:
        """Start an attempt, type every written answer as "<level> ..." (level 2 unless
        ``levels`` says otherwise, in the set's authored order) and tick every correct
        option. Not submitted."""
        api = api or self.api
        session = await self.ok(api, "POST", f"/sets/{sid}/attempts", None, who, 201)
        aid = session["attempt"]["id"]
        for q in session["questions"]:
            if q["kind"] == "subjective":
                n = int(q["prompt"].split()[2].rstrip(":"))
                level = levels[n] if levels else 2
                got, body = await api.handle("PUT", f"{P}/attempts/{aid}/answers/{q['id']}",
                                             {"text": f"{level} is what answer {n} is worth."}, who)
                self.assertEqual(got, 204, body)
        for key in await D1AttemptRepository(self.db).answer_key(aid):
            await api.handle("PUT", f"{P}/attempts/{aid}/answers/{key.question_id}",
                             {"option_ids": sorted(key.correct)}, who)
        return aid

    def submit(self, aid: str, who: Identity, api=None):
        return self.ok(api or self.invocation(), "POST", f"/attempts/{aid}/submit", None, who)

    def close_only(self, aid: str, who: Identity):
        """Submit, and lose the head start before it claims anything (as when the Worker is
        cut off right after the response): the attempt is closed, every answer due at once."""
        return self.ok(self.invocation(after=lambda work: work.close()), "POST", f"/attempts/{aid}/submit", None, who)

    async def idle(self) -> None:
        """Let every task run until each is waiting on something the test controls."""
        for _ in range(300):
            await asyncio.sleep(0)

    async def rows(self, sql: str, *params) -> list[dict]:
        return [dict(r) for r in (await self.db.prepare(sql).bind(*params).all()).results]

    async def marks(self, aid: str) -> list[dict]:
        return await self.rows(
            "SELECT m.status, m.awarded, m.reason, m.tries, m.claim, m.bad_replies, m.lost_calls, m.cut_offs, m.failed_at, "
            "m.next_try_at, aq.prompt FROM attempt_text_marks m "
            "JOIN attempt_questions aq ON aq.id = m.attempt_question_id WHERE m.attempt_id = ? "
            "ORDER BY aq.prompt", aid)

    async def assert_total_is_the_sum_of_the_stored_rows(self, aid: str) -> float:
        [attempt] = await self.rows("SELECT score FROM attempts WHERE id = ?", aid)
        [choice] = await self.rows(
            "SELECT COALESCE(SUM(awarded_points), 0) AS n FROM attempt_results WHERE attempt_id = ?", aid)
        [text] = await self.rows(
            "SELECT COALESCE(SUM(awarded), 0) AS n FROM attempt_text_marks WHERE attempt_id = ?", aid)
        self.assertEqual(attempt["score"], choice["n"] + text["n"])
        return attempt["score"]

    async def in_flight_in_ledger(self) -> int:
        [row] = await self.rows("SELECT COUNT(*) AS n FROM evaluation_calls WHERE outcome IS NULL")
        return row["n"]


class FileCase(Case):
    """The same, over a database file, so that other threads can open their own connections
    to it. Write-ahead logging, so a writer that finds the write lock taken waits its turn,
    as a statement sent to D1 does."""

    def open_db(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = Path(self._dir.name) / "quiz.db"
        self._conn = sqlite3.connect(str(self.path), timeout=30)
        self.addCleanup(self._conn.close)
        self._conn.execute("PRAGMA journal_mode = WAL")
        return fresh_db(self._conn)

    def at_the_same_moment(self, jobs) -> list:
        """Run each job (an ``async`` function of a database binding) on its own thread and
        its own connection, truly at once.

        The write lock is taken first. Every job's first statement is a write, so every
        thread stops inside its job, waiting for the lock: at that point all the jobs are in
        flight together, which is checked. Then the lock is let go and the database has to
        order them. Returns each job's result; a job's exception is raised here."""
        blocker = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        results: list = [None] * len(jobs)
        errors: list = []
        ready = [threading.Event() for _ in jobs]

        def run(index: int, job) -> None:
            conn = sqlite3.connect(str(self.path), timeout=30)
            try:
                db = SqliteD1(conn)
                ready[index].set()
                results[index] = asyncio.run(job(db))
            except BaseException as e:  # noqa: BLE001 - reported on the test's thread
                errors.append(e)
            finally:
                conn.close()

        blocker.execute("BEGIN IMMEDIATE")
        threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
        try:
            for thread in threads:
                thread.start()
            for event in ready:
                self.assertTrue(event.wait(10))
            time.sleep(0.15)
            self.assertTrue(all(t.is_alive() for t in threads), "every job must be waiting at the lock")
            self.assertEqual(errors, [])
        finally:
            blocker.execute("COMMIT")
            blocker.close()
            for thread in threads:
                thread.join(60)
        if errors:
            raise errors[0]
        self.assertFalse(any(t.is_alive() for t in threads))
        return results


# -- the total, when marks of one attempt finish together ------------------------------

class SaveTotalsTest(Case):
    LEVELS = [4, 3, 1, 2]

    async def test_in_every_finishing_order_the_total_is_the_sum_of_the_stored_rows(self):
        await self.add_entry()
        sid = await self.publish(len(self.LEVELS))
        prompts = [q.prompt for q in written(len(self.LEVELS))]
        for n, order in enumerate(itertools.permutations(range(len(self.LEVELS)))):
            with self.subTest(order=order):
                aid = await self.answer(sid, taker(n), self.LEVELS)
                request = asyncio.create_task(self.submit(aid, taker(n)))
                await self.idle()
                # All four calls are in flight at once, one per answer, before any is saved.
                self.assertEqual(self.first.in_flight(), len(self.LEVELS))
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX)
                expected = CHOICE_MAX
                for question in order:
                    self.first.end(prompts[question])
                    await self.idle()
                    expected += self.LEVELS[question]
                    self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), expected)
                await request
                self.assertEqual([(m["status"], m["awarded"], m["tries"], m["claim"]) for m in await self.marks(aid)],
                                 [("marked", level, 1, None) for level in self.LEVELS])
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid),
                                 CHOICE_MAX + sum(self.LEVELS))

    async def test_calls_that_end_in_the_same_instant_total_to_the_sum(self):
        await self.add_entry()
        sid = await self.publish(5)
        levels = [4, 0, 3, 1, 2]
        aid = await self.answer(sid, taker(0), levels)
        request = asyncio.create_task(self.submit(aid, taker(0)))
        await self.idle()
        for n in range(5):  # every call ends before any save has run, in no particular order
            self.first.end(-1 if n % 2 else 0)
        await request
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + sum(levels))
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})

    async def test_an_unusable_reply_and_a_failure_beside_marks_leave_the_total_the_sum_of_the_rows(self):
        await self.add_entry()
        sid = await self.publish(4)
        aid = await self.answer(sid, taker(0), [4, 3, 2, 1])
        prompts = [q.prompt for q in written(4)]
        request = asyncio.create_task(self.submit(aid, taker(0)))
        await self.idle()
        self.first.end(prompts[2], EvaluatorReply("http_error", http_status=500))   # waits for the endpoint
        self.first.end(prompts[0])                                                   # marked 4
        self.first.end(prompts[3], EvaluatorReply("ok", text="not a verdict", http_status=200))  # waits, counted
        self.first.end(prompts[1])                                                   # marked 3
        await request
        # Neither is scored: a 0 here is the row's unset award, not a mark, and nothing is flagged.
        self.assertEqual([(m["status"], m["awarded"], m["bad_replies"]) for m in await self.marks(aid)],
                         [("marked", 4, 0), ("marked", 3, 0), ("awaiting", 0, 0), ("awaiting", 0, 1)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 7)
        # Once their waits are over, a sweep marks both, and the total follows.
        self.first.hold = False
        self.clock.advance(2 * 60_000)
        await self.sweep()
        self.assertEqual([(m["status"], m["awarded"]) for m in await self.marks(aid)],
                         [("marked", 4), ("marked", 3), ("marked", 2), ("marked", 1)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 10)

    async def test_a_save_writes_only_under_its_own_claim(self):
        await self.add_entry()
        sid = await self.publish(1)
        aid = await self.answer(sid, taker(0), [4])
        request = asyncio.create_task(self.submit(aid, taker(0)))
        await self.idle()
        # As if the request had been given up for lost and a re-run had taken the answer over.
        await self.db.prepare("UPDATE attempt_text_marks SET claim = 'another-request'").run()
        self.first.end(0)
        await request
        self.assertEqual([(m["status"], m["awarded"], m["claim"]) for m in await self.marks(aid)],
                         [("awaiting", 0, "another-request")])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX)


class OverlappingSavesTest(FileCase):
    ANSWERS = 8

    async def test_saves_sent_at_the_same_moment_from_separate_connections_total_to_the_sum(self):
        sid = await self.publish(self.ANSWERS)
        shuffler = random.Random(29)
        for round_ in range(6):
            who = taker(round_)
            aid = await self.answer(sid, who)
            await self.submit(aid, who, self.api)  # no evaluator yet: closed, every answer awaiting
            # Taken as a re-run takes them: with no evaluator they wait for a later time.
            claimed = await self.repo.claim("the-run", START, self.ANSWERS, aid, rerun=True)
            self.assertEqual(len(claimed), self.ANSWERS)
            levels = [shuffler.randrange(5) for _ in claimed]

            def save(answer, level):
                async def job(db):
                    await D1EvaluationRepository(db).save_mark(MarkToSave(
                        answer.attempt_id, answer.question_id, "the-run", MARKED, float(level), START,
                        level=level, feedback="Stand-in feedback."))
                return job

            jobs = [save(answer, level) for answer, level in zip(claimed, levels)]
            shuffler.shuffle(jobs)
            self.at_the_same_moment(jobs)
            with self.subTest(round=round_, levels=levels):
                self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})
                self.assertEqual(sorted(m["awarded"] for m in await self.marks(aid)), sorted(map(float, levels)))
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + sum(levels))


# -- one answer, two requests ----------------------------------------------------------

class ClaimRaceTest(Case):
    async def test_two_requests_racing_for_an_attempts_answers_send_each_once(self):
        await self.add_entry()
        sid = await self.publish(3)
        aid = await self.answer(sid, taker(0), [1, 2, 3])
        racers = [asyncio.create_task(self.submit(aid, taker(0))) for _ in range(3)]
        racers.append(asyncio.create_task(self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")))
        await self.idle()
        self.assertEqual(self.first.in_flight(), 3)
        self.assertEqual(sorted(request.item.question for request, _ in self.first.calls),
                         sorted(q.prompt for q in written(3)))
        while self.first.in_flight():
            self.first.end(0)
            await self.idle()
        await asyncio.gather(*racers)
        self.assertEqual(len(self.first.calls), 3)
        self.assertEqual([(m["status"], m["awarded"], m["tries"]) for m in await self.marks(aid)],
                         [("marked", 1, 1), ("marked", 2, 1), ("marked", 3, 1)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 6)

    async def test_a_request_that_arrives_mid_call_leaves_the_held_answer_alone(self):
        await self.add_entry()
        sid = await self.publish(1)
        aid = await self.answer(sid, taker(0), [3])
        first = asyncio.create_task(self.submit(aid, taker(0)))
        await self.idle()
        await self.submit(aid, taker(0))                                    # finds nothing to claim
        await self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")  # nor does a re-run: not stale
        self.assertEqual(len(self.first.calls), 1)
        self.first.end(0)
        await first
        self.assertEqual([(m["status"], m["awarded"]) for m in await self.marks(aid)], [("marked", 3)])


class FailedRunTest(Case):
    """A run that fails part-way hands back every answer it claimed and has not marked, so
    the next run can take it at once."""

    CLOSE, CLAIM, ROUTING, FIRST_RESERVE = range(4)   # the batches a submit sends, in order

    async def assert_all_handed_back_then_marked(self, aids: list[str], statuses: list[str]) -> None:
        for aid in aids:
            self.assertEqual({(m["status"], m["claim"], m["reason"], m["tries"]) for m in await self.marks(aid)},
                             {("awaiting", None, "not reached in this run", 0)})
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX)
        self.assertEqual(self.first.calls, [])
        self.first.hold = False
        await self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")
        marks = [m for aid in aids for m in await self.marks(aid)]
        self.assertEqual(sorted(m["status"] for m in marks), statuses)

    async def test_a_submit_that_cannot_read_the_routing(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(3), taker(0))
        await self.submit(aid, taker(0), self.invocation(FailingD1(self.db, self.ROUTING)))
        self.assertIn("RuntimeError", self.logs[-1])
        await self.assert_all_handed_back_then_marked([aid], ["marked"] * 3)

    async def test_a_rerun_that_cannot_read_the_routing(self):
        sid = await self.publish(3)
        aids = [await self.answer(sid, taker(n)) for n in range(2)]
        for n, aid in enumerate(aids):
            await self.submit(aid, taker(n))
        await self.add_entry()
        await self.ok(self.invocation(FailingD1(self.db, 1)), "POST", "/admin/evaluations/rerun")
        self.assertIn("RuntimeError", self.logs[-1])
        await self.assert_all_handed_back_then_marked(aids, ["marked"] * 6)

    async def test_a_submit_whose_first_reservation_cannot_be_written(self):
        await self.add_entry()
        aid = await self.answer(await self.publish(3), taker(0))
        self.first.hold = False
        await self.submit(aid, taker(0), self.invocation(FailingD1(self.db, self.FIRST_RESERVE)))
        self.assertTrue(any("RuntimeError" in line for line in self.logs))
        # The answer whose reservation failed made no call, and is handed back with the
        # failure counted on it, so that whatever it was cannot repeat without end.
        self.assertEqual(sorted((m["status"], m["claim"], m["reason"], m["tries"], m["lost_calls"])
                                for m in await self.marks(aid)),
                         [("awaiting", None, "provider error", 0, 1), ("marked", None, None, 1, 0),
                          ("marked", None, None, 1, 0)])
        self.assertEqual(len(self.first.calls), 2)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2 * 2)
        await self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 3 * 2)


class OverlappingClaimsTest(FileCase):
    async def test_requests_on_separate_connections_at_the_same_moment_mark_each_answer_once(self):
        stand_in = FakeEvaluator()  # the deterministic stand-in: answers at once, counts its calls
        providers = {FAKE: fake_provider(stand_in)}
        self.providers = lambda: providers
        self.api = self.invocation()
        sid = await self.publish(3)
        for round_ in range(5):
            who = taker(round_)
            aid = await self.answer(sid, who)
            if round_ == 0:
                await self.submit(aid, who, self.api)  # closed with its answers awaiting; then the entry
                await self.add_entry(model="fake-overlap")
            before = len(stand_in.calls)

            def request(aid=aid, who=who):
                async def job(db):
                    api = self.invocation(db)
                    return await api.handle("POST", f"{P}/attempts/{aid}/submit", None, who)
                return job

            # Round 0 races over an attempt already closed; later rounds race to close it too.
            results = self.at_the_same_moment([request() for _ in range(4)])
            with self.subTest(round=round_):
                self.assertEqual([status for status, _ in results], [200] * 4)
                sent = [call.item.question for call, _ in stand_in.calls[before:]]
                self.assertEqual(sorted(sent), sorted(q.prompt for q in written(3)))
                self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(aid)], [("marked", 1)] * 3)
                await self.assert_total_is_the_sum_of_the_stored_rows(aid)


# -- at most five calls at a time per model endpoint -------------------------------------

class CapTest(Case):
    async def waiting(self, takers: int, answers: int, sid=None):
        """``takers`` people, each with ``answers`` typed written answers, not yet submitted."""
        sid = sid or await self.publish(answers)
        return [(await self.answer(sid, taker(n)), taker(n)) for n in range(takers)]

    async def test_five_at_a_time_across_attempts_takers_and_requests_and_slots_refill(self):
        await self.add_entry()
        attempts = await self.waiting(takers=3, answers=4)
        # Three people submit at once: three requests, twelve answers, one endpoint.
        requests = [asyncio.create_task(self.submit(aid, who)) for aid, who in attempts]
        await self.idle()
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
        self.assertEqual(len(self.first.calls), SLOT_LIMIT)
        self.assertEqual(self.slot_waiters, 12 - SLOT_LIMIT)     # the other seven wait for a slot
        await self.assert_the_ledger_agrees(self.first)
        # Asking again while all five are held gets nobody a sixth.
        await self.let_waiting_ask_again(2)
        self.assertEqual((self.first.in_flight(), len(self.first.calls)), (SLOT_LIMIT, SLOT_LIMIT))
        for finished in range(1, 13):
            self.first.end(0)
            await self.idle()
            self.assertEqual(self.first.in_flight(), min(SLOT_LIMIT - 1, 12 - finished))
            await self.assert_the_ledger_agrees(self.first)
            await self.let_waiting_ask_again(1)
            # The freed slot is taken again at once, and never a sixth.
            self.assertEqual(self.first.in_flight(), min(SLOT_LIMIT, 12 - finished))
            await self.assert_the_ledger_agrees(self.first)
        await asyncio.gather(*requests)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        self.assertEqual(len(self.first.calls), 12)
        for aid, _ in attempts:
            self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(aid)], [("marked", 1)] * 4)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4 * 2)

    async def test_one_request_with_more_than_five_answers_keeps_five_in_flight(self):
        await self.add_entry()
        [(aid, who)] = await self.waiting(takers=1, answers=9)
        request = asyncio.create_task(self.submit(aid, who))
        await self.idle()
        # Its sixth answer does not ask for a slot it could not get: it starts as one finishes.
        self.assertEqual((self.first.in_flight(), self.slot_waits), (SLOT_LIMIT, 0))
        for finished in range(1, 10):
            self.first.end(0)
            await self.idle()
            self.assertEqual(self.first.in_flight(), min(SLOT_LIMIT, 9 - finished))
            await self.assert_the_ledger_agrees(self.first)
        await request
        self.assertEqual((self.first.peak, self.slot_waits), ({"stand-in-model": SLOT_LIMIT}, 0))
        self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(aid)], [("marked", 1)] * 9)

    async def test_a_lone_attempt_never_competes_with_itself_however_long_its_calls_take(self):
        # A head start starts no call later than 8 s after it began (the runtime ends it 30 s
        # after the response); what it has not started by then is handed back, and the
        # sweep marks it. Either way its own answers never ask for a slot they cannot get.
        await self.add_entry()
        cases = (([4.5] * 10, 10), ([17.4] * 10, 5), ([4.1, 17.4, 6, 9, 12, 5, 4.2, 17, 8, 4.3], 7))
        for n, (durations, by_head_start) in enumerate(cases):
            with self.subTest(durations=durations):
                [(aid, who)] = [(await self.answer(await self.publish(10), taker(n)), taker(n))]
                stand_in_time, lasting = StandInTime(self.clock), iter(durations)
                self.first.hold = False
                self.first.turn = lambda: stand_in_time.sleep(next(lasting))
                self.first.peak.clear()
                slot_waits: list[float] = []

                async def wait_for_slot(seconds: float) -> None:
                    slot_waits.append(seconds)
                    await stand_in_time.sleep(seconds)

                request = asyncio.create_task(self.submit(aid, who, self.invocation(sleep=wait_for_slot)))
                await stand_in_time.pass_until_done(self.idle, request)
                self.assertEqual(slot_waits, [])      # no reservation was ever refused for a full endpoint
                self.assertEqual(sorted((m["status"], m["reason"] or "", m["tries"]) for m in await self.marks(aid)),
                                 [("awaiting", "not reached in this run", 0)] * (10 - by_head_start)
                                 + [("marked", "", 1)] * by_head_start)
                self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
                if by_head_start == 10:
                    self.assertAlmostEqual(stand_in_time.now, 2 * durations[0])   # two waves of five
                sweep = asyncio.create_task(self.invocation(sleep=wait_for_slot).sweep())
                await stand_in_time.pass_until_done(self.idle, sweep)
                self.assertEqual(slot_waits, [])
                self.assertEqual([(m["status"], m["reason"], m["tries"]) for m in await self.marks(aid)],
                                 [("marked", None, 1)] * 10)
                self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
                self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 10 * 2)

    async def test_answers_beyond_the_five_wait_for_a_slot_while_their_head_start_has_time(self):
        # Three head starts, twelve answers, calls of 4.5 s. Five go at once; the seven that
        # found the endpoint full ask again at 5 s, when five slots are free. The two still
        # refused would ask next at 10 s, past a head start's time: they are handed back,
        # and the sweep marks them.
        await self.add_entry()
        attempts = await self.waiting(takers=3, answers=4)
        stand_in_time = StandInTime(self.clock)
        self.first.hold = False
        self.first.turn = lambda: stand_in_time.sleep(4.5)
        requests = [asyncio.create_task(self.submit(aid, who, self.invocation(sleep=stand_in_time.sleep)))
                    for aid, who in attempts]
        await stand_in_time.pass_until_done(self.idle, *requests)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        marks = [m for aid, _ in attempts for m in await self.marks(aid)]
        self.assertEqual(sorted((m["status"], m["tries"], m["reason"] or "") for m in marks),
                         [("awaiting", 0, "all 5 marking slots busy")] * 2 + [("marked", 1, "")] * 10)
        sweep = asyncio.create_task(self.invocation(sleep=stand_in_time.sleep).sweep())
        await stand_in_time.pass_until_done(self.idle, sweep)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        for aid, _ in attempts:
            self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(aid)], [("marked", 1)] * 4)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4 * 2)

    async def test_a_sweep_outwaits_the_longest_call_of_another_run(self):
        # A head start holds all five slots with calls that take the longest a call may. A
        # sweep that finds the endpoint full asks again every five seconds, and its fifth
        # ask comes after those calls have ended. Each refused ask spends one of the
        # sweep's subrequests, and it has room for all of them.
        await self.add_entry()
        sid = await self.publish(5)
        stand_in_time = StandInTime(self.clock)
        self.first.hold = False
        self.first.turn = lambda: stand_in_time.sleep(TIMEOUT_S)
        left_waiting = await self.answer(sid, taker(1))
        await self.close_only(left_waiting, taker(1))
        aid = await self.answer(sid, taker(0))
        head_start = asyncio.create_task(self.submit(aid, taker(0), self.invocation(sleep=stand_in_time.sleep)))
        await self.idle()
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
        db = CountingD1(self.db)
        sweep = asyncio.create_task(self.invocation(db, sleep=stand_in_time.sleep).sweep())
        await stand_in_time.pass_until_done(self.idle, head_start, sweep)
        self.assertAlmostEqual(stand_in_time.now, 20 + TIMEOUT_S)   # reserved at the fifth ask, at 20 s
        for attempt in (aid, left_waiting):
            self.assertEqual([(m["status"], m["tries"]) for m in await self.marks(attempt)], [("marked", 1)] * 5)
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(attempt), CHOICE_MAX + 5 * 2)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        # due, claim, routing; five answers refused four times each; five reserves and five
        # saves; and the alerts' one read (ADR 0033), which finds nothing to do.
        self.assertEqual(db.subrequests + 5, 3 + 5 * 4 + 5 * CALL_SUBREQUESTS + 1)
        self.assertLessEqual(db.subrequests + 5, FREE_PLAN_SUBREQUESTS)

    async def test_a_call_that_ends_badly_frees_its_slot(self):
        await self.add_entry()
        attempts = await self.waiting(takers=2, answers=4)
        requests = [asyncio.create_task(self.submit(aid, who)) for aid, who in attempts]
        await self.idle()
        self.assertEqual((self.first.in_flight(), self.slot_waiters), (SLOT_LIMIT, 3))
        unusable = [
            EvaluatorReply("truncated", text="{", http_status=200),          # a reply cut off
            EvaluatorReply("refusal", http_status=200),                      # the model declined
            EvaluatorReply("ok", text="not a verdict", http_status=200),     # no valid verdict
        ]
        for reply in unusable:
            with self.subTest(reply=reply.outcome):
                self.first.end(0, reply)
                await self.idle()
                self.assertEqual(self.first.in_flight(), SLOT_LIMIT - 1)
                await self.assert_the_ledger_agrees(self.first)
                # The slot it held is free: a waiting answer that asks again gets it.
                await self.let_waiting_ask_again(1)
                self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
                await self.assert_the_ledger_agrees(self.first)
        # A call the provider fails, and one that times out, free their slots as well. They
        # also pause the endpoint, so nothing new is reserved there (test_marking_recovery).
        for n, failure in enumerate((EvaluatorReply("http_error", http_status=529),
                                     EvaluatorReply("timeout", usage_unknown=True)), start=1):
            self.first.end(0, failure)
            await self.idle()
            self.assertEqual(self.first.in_flight(), SLOT_LIMIT - n)
            await self.assert_the_ledger_agrees(self.first)
        while self.first.in_flight():
            self.first.end(0)
            await self.idle()
        await asyncio.gather(*requests)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})
        self.assertEqual(await self.in_flight_in_ledger(), 0)
        marks = [m for aid, _ in attempts for m in await self.marks(aid)]
        self.assertEqual(sorted(m["status"] for m in marks), ["awaiting"] * 5 + ["marked"] * 3)
        self.assertEqual(sorted(m["reason"] for m in marks if m["status"] == "awaiting"),
                         ["invalid reply", "model declined", "provider error", "provider failing, marking paused",
                          "reply cut off"])
        self.assertEqual({m["tries"] for m in marks}, {1})
        self.assertEqual((sum(m["bad_replies"] for m in marks), sum(m["lost_calls"] for m in marks)), (3, 1))
        self.assertEqual({m["failed_at"] for m in marks}, {None})
        for aid, _ in attempts:
            await self.assert_total_is_the_sum_of_the_stored_rows(aid)

    async def test_a_call_passed_down_the_list_takes_a_slot_at_the_next_endpoint(self):
        # The first entry's key is refused on every call; each call is passed to the second
        # entry, at another endpoint, whose calls the test holds open.
        self.first.hold = False
        self.first.answer = lambda request: EvaluatorReply("key_refused", http_status=401)
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        attempts = await self.waiting(takers=2, answers=4)
        requests = [asyncio.create_task(self.submit(aid, who)) for aid, who in attempts]
        await self.idle()
        # Eight answers went for the first endpoint: five were sent, refused, and passed
        # on; three found it full and wait.
        self.assertEqual((len(self.first.calls), self.second.in_flight(), self.slot_waiters), (5, 5, 3))
        await self.let_waiting_ask_again()
        # Those three ask again: the key is marked by now, so they pass the first entry over
        # with no call, and find the second endpoint full.
        self.assertEqual((len(self.first.calls), self.second.in_flight(), self.slot_waiters), (5, 5, 3))
        while self.second.in_flight():
            self.second.end(0)
            await self.idle()
            await self.assert_the_ledger_agrees(self.first, self.second)
            await self.let_waiting_ask_again(1)
            await self.assert_the_ledger_agrees(self.first, self.second)
        await asyncio.gather(*requests)
        self.assertEqual(self.first.peak, {"first-model": SLOT_LIMIT})
        self.assertEqual(self.second.peak, {"second-model": SLOT_LIMIT})
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (5, 8))
        marks = [m for aid, _ in attempts for m in await self.marks(aid)]
        self.assertEqual(sorted((m["status"], m["tries"]) for m in marks), [("marked", 1)] * 3 + [("marked", 2)] * 5)
        for aid, _ in attempts:
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4 * 2)

    async def test_each_model_endpoint_has_its_own_five(self):
        self.first.hold = False
        self.first.answer = lambda request: EvaluatorReply("http_error", http_status=500)
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(OTHER, "second-model")
        [(aid, who)] = await self.waiting(takers=1, answers=5)
        # Five unsettled calls at the first endpoint, as another request's calls in flight.
        for n in range(SLOT_LIMIT):
            await self.reserve(f"held-{n}", "fake:first-model")
        request = asyncio.create_task(self.submit(aid, who))
        for _ in range(SLOT_TRIES):
            await self.idle()
            await self.let_waiting_ask_again()
        # Full is not failed: the answers wait for the first endpoint, and none is passed on.
        await request
        self.assertEqual((len(self.first.calls), len(self.second.calls)), (0, 0))
        self.assertEqual({(m["status"], m["reason"], m["tries"]) for m in await self.marks(aid)},
                         {("awaiting", "all 5 marking slots busy", 0)})
        # The second endpoint's slots were free all along: a reservation there is taken.
        self.assertIsNone(await self.reserve("elsewhere", "fake2:second-model"))

    async def reserve(self, token: str, endpoint: str, key_id: int = 1, now: int | None = None):
        now = self.clock.now_ms() if now is None else now
        return await self.repo.reserve(
            Reservation(token=token, entry_id=None, key_id=key_id, provider="p", model="m", endpoint=endpoint,
                        attempt_id=None, question_id=None, user_email="someone@example.com", trigger="check",
                        day="d", month="m", reserved_micros=0, rubric="r", created_at=now),
            None, None, None, SLOT_LIMIT, now - SLOT_LEASE_MS)

    async def test_the_sixth_reservation_at_an_endpoint_is_refused_until_one_is_settled(self):
        endpoint = model_endpoint("anthropic", {}, "claude-haiku-5-5")
        for n in range(SLOT_LIMIT):
            self.assertIsNone(await self.reserve(f"t{n}", endpoint))
        self.assertEqual(await self.reserve("t5", endpoint), REFUSED_BUSY)
        self.assertEqual(await self.rows("SELECT token FROM evaluation_calls WHERE token = 't5'"), [])
        await self.repo.settle("t2", Settlement(0, 0, 0, 0, 500, None, "http_error"))
        self.assertIsNone(await self.reserve("t5", endpoint))
        self.assertEqual(await self.reserve("t6", endpoint), REFUSED_BUSY)

    async def test_two_keys_for_one_provider_endpoint_and_model_share_the_five(self):
        self.assertEqual(model_endpoint("anthropic", {}, "claude-haiku-5-5"),
                         "claude-haiku-5-5@https://api.anthropic.com/v1/messages")
        endpoint = model_endpoint("bedrock", {"region": "us-east-1"}, "anthropic.claude-haiku-5-5")
        self.assertEqual(endpoint, "anthropic.claude-haiku-5-5@"
                         "https://bedrock-mantle.us-east-1.api.aws/anthropic/v1/messages")
        for n in range(SLOT_LIMIT):
            self.assertIsNone(await self.reserve(f"t{n}", endpoint, key_id=1 + n % 2))
        self.assertEqual(await self.reserve("another-key", endpoint, key_id=2), REFUSED_BUSY)
        # Another region, another model or another provider is another endpoint.
        for n, other in enumerate((
            model_endpoint("bedrock", {"region": "eu-west-1"}, "anthropic.claude-haiku-5-5"),
            model_endpoint("bedrock", {"region": "us-east-1"}, "anthropic.claude-sonnet-5-5"),
            model_endpoint("azure", {"endpoint": "https://a.services.ai.azure.com/anthropic"}, "haiku"),
            model_endpoint("azure", {"endpoint": "https://b.services.ai.azure.com/anthropic"}, "haiku"),
        )):
            self.assertIsNone(await self.reserve(f"other-{n}", other))

    async def test_two_keys_that_write_one_url_differently_share_the_five(self):
        # The provider specs are the real ones; what they send goes to a stand-in for HTTP,
        # which holds every call open. The key values are not keys.
        reply = json.dumps({"content": [{"type": "text", "text": verdict(3).text}], "stop_reason": "end_turn",
                            "usage": {"input_tokens": 100, "output_tokens": 20}})
        sent: list[str] = []
        gate = asyncio.Event()

        async def stand_in_http(method, url, headers, body, timeout_s):
            sent.append(url)
            await gate.wait()
            return HttpResponse(200, {}, reply)

        self.send = stand_in_http
        self.providers = lambda: PROVIDERS
        self.api = self.invocation()
        forms = ["https://r.services.ai.azure.com/anthropic", "https://r.services.ai.azure.com/anthropic/v1/messages",
                 "https://R.Services.AI.Azure.com/anthropic/", "https://r.services.ai.azure.com:443/anthropic"]

        async def add(n: int) -> None:
            await self.add_entry("azure", "a-deployment", label=f"form {n}",
                                 fields={"api_key": "not-a-real-key", "endpoint": forms[n]})

        await add(0)
        [(aid, who)] = await self.waiting(takers=1, answers=5)
        request = asyncio.create_task(self.submit(aid, who))
        await self.idle()
        self.assertEqual(len(sent), SLOT_LIMIT)
        for n in range(1, len(forms)):
            await add(n)
        keys = (await self.ok(self.api, "GET", "/admin/evaluators"))["keys"]
        for key in keys:
            with self.subTest(key=key["label"]):
                check = asyncio.create_task(
                    self.ok(self.invocation(), "POST", f"/admin/evaluators/keys/{key['id']}/check"))
                await self.idle()
                self.assertEqual(len(sent), SLOT_LIMIT)    # no sixth call at that URL
                self.assertIn("busy: 5 calls are in flight", (await check)["check"]["result"])
        gate.set()
        await request
        for key in keys:
            page = await self.ok(self.invocation(), "POST", f"/admin/evaluators/keys/{key['id']}/check")
            self.assertEqual(page["check"]["result"], "working")
        self.assertEqual(set(sent), {"https://r.services.ai.azure.com/anthropic/v1/messages"})
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})

    async def test_a_slot_whose_holder_was_cut_off_is_given_up_after_the_lease(self):
        await self.add_entry()
        [(aid, who)] = await self.waiting(takers=1, answers=2)
        # Five calls whose request was cut off before it could settle them.
        for n in range(SLOT_LIMIT):
            await self.reserve(f"cut-off-{n}", "fake:stand-in-model")
        self.first.hold = False

        async def no_wait(seconds: float) -> None:
            pass

        await self.submit(aid, who, self.invocation(sleep=no_wait))
        self.assertEqual(len(self.first.calls), 0)
        self.assertEqual({(m["status"], m["reason"]) for m in await self.marks(aid)},
                         {("awaiting", "all 5 marking slots busy")})
        self.clock.advance(SLOT_LEASE_MS - 1)
        await self.submit(aid, who, self.invocation(sleep=no_wait))
        self.assertEqual(len(self.first.calls), 0)       # one millisecond short of the lease
        self.clock.advance(1)
        await self.submit(aid, who)
        self.assertEqual(len(self.first.calls), 2)
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})
        # The rows cut off are still unsettled; they have only stopped counting.
        self.assertEqual(await self.in_flight_in_ledger(), SLOT_LIMIT)

    async def test_an_answer_gives_up_waiting_after_its_tries_and_is_never_scored_zero(self):
        await self.add_entry()
        [(aid, who)] = await self.waiting(takers=1, answers=1)
        for n in range(SLOT_LIMIT):
            await self.reserve(f"busy-{n}", "fake:stand-in-model")
        waits: list[float] = []

        async def no_wait(seconds: float) -> None:
            waits.append(seconds)

        await self.submit(aid, who, self.invocation(sleep=no_wait))
        self.assertEqual(waits, [evaluation.SLOT_WAIT_S] * (SLOT_TRIES - 1))
        self.assertEqual([(m["status"], m["awarded"], m["reason"], m["tries"], m["claim"]) for m in await self.marks(aid)],
                         [("awaiting", 0, "all 5 marking slots busy", 0, None)])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX)
        self.assertEqual(await self.in_flight_in_ledger(), SLOT_LIMIT)   # no row was added for it

    async def test_check_now_takes_a_slot_and_is_refused_when_all_five_are_busy(self):
        await self.add_entry()
        [key] = (await self.ok(self.api, "GET", "/admin/evaluators"))["keys"]
        [(aid, who)] = await self.waiting(takers=1, answers=5)
        request = asyncio.create_task(self.submit(aid, who))
        await self.idle()
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)
        page = await self.ok(self.invocation(), "POST", f"/admin/evaluators/keys/{key['id']}/check")
        self.assertIn("busy: 5 calls are in flight", page["check"]["result"])
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)             # the probe was not sent
        self.first.end(0)
        await self.idle()
        probe = asyncio.create_task(self.ok(self.invocation(), "POST", f"/admin/evaluators/keys/{key['id']}/check"))
        await self.idle()
        self.assertEqual(self.first.in_flight(), SLOT_LIMIT)             # four answers and the probe
        self.assertEqual(await self.in_flight_in_ledger(), SLOT_LIMIT)
        while self.first.in_flight():
            self.first.end(0, verdict(2))
            await self.idle()
        await asyncio.gather(request, probe)
        self.assertEqual(self.first.peak, {"stand-in-model": SLOT_LIMIT})


class OverlappingReservationsTest(FileCase):
    async def test_of_reservations_sent_at_the_same_moment_exactly_five_are_taken(self):
        for round_, contenders in enumerate((6, 12, 20)):
            endpoint = f"anthropic:model-{round_}"

            def ask(n):
                async def job(db):
                    return await D1EvaluationRepository(db).reserve(
                        Reservation(token=f"r{round_}-{n}", entry_id=None, key_id=1, provider="anthropic",
                                    model="m", endpoint=endpoint, attempt_id=None, question_id=None,
                                    user_email="someone@example.com", trigger="check", day="d", month="m",
                                    reserved_micros=0, rubric="r", created_at=START),
                        None, None, None, SLOT_LIMIT, START - SLOT_LEASE_MS)
                return job

            answers = self.at_the_same_moment([ask(n) for n in range(contenders)])
            with self.subTest(contenders=contenders):
                self.assertEqual(answers.count(None), SLOT_LIMIT)
                self.assertEqual(answers.count(REFUSED_BUSY), contenders - SLOT_LIMIT)
                [row] = await self.rows("SELECT COUNT(*) AS n FROM evaluation_calls WHERE endpoint = ?", endpoint)
                self.assertEqual(row["n"], SLOT_LIMIT)


# -- one writer ----------------------------------------------------------------------------

class WatchingD1:
    """The database binding, looking at the stored rows after every round trip a request
    makes (a statement run on its own, or a batch, which is one transaction).

    It records, in ``broken``, any round trip that leaves a closed attempt's score different
    from the sum of its stored rows, and any that changes a written mark without being a
    transaction. ``mark_writes`` counts the marks it saw change. So a mark written anywhere
    but in a transaction that also re-totals the score is caught the moment it happens,
    whichever part of the backend did it."""

    MARKS = ("SELECT attempt_id, attempt_question_id, status, awarded, level, feedback "
             "FROM attempt_text_marks")
    OFF = ("SELECT a.id FROM attempts a WHERE a.status <> 'in_progress' AND a.subjective_marks IS NOT NULL "
           "AND a.score IS NOT "
           "(SELECT COALESCE(SUM(awarded_points), 0) FROM attempt_results WHERE attempt_id = a.id) + "
           "(SELECT COALESCE(SUM(awarded), 0) FROM attempt_text_marks WHERE attempt_id = a.id)")

    def __init__(self, db):
        self._db = db
        self._marks: dict | None = None
        self.round_trips = 0
        self.mark_writes = 0
        self.broken: list[str] = []

    async def _snapshot(self) -> dict:
        rows = (await self._db.prepare(self.MARKS).all()).results
        return {(r["attempt_id"], r["attempt_question_id"]): (r["status"], r["awarded"], r["level"], r["feedback"])
                for r in rows}

    async def look(self, kind: str, sql: str) -> None:
        self.round_trips += 1
        before, now = self._marks, await self._snapshot()
        self._marks = now
        changed = [key for key in now if before is not None and key in before and before[key] != now[key]]
        self.mark_writes += len(changed)
        if changed and kind != "batch":
            self.broken.append(f"a mark changed outside a transaction: {sql}")
        off = (await self._db.prepare(self.OFF).all()).results
        if off:
            self.broken.append(f"score is not the sum of the rows for {[r['id'] for r in off]} after: {sql}")

    def prepare(self, sql: str):
        return _WatchedStatement(self, self._db.prepare(sql), sql)

    async def batch(self, statements):
        if self._marks is None:
            self._marks = await self._snapshot()
        results = await self._db.batch([s.inner for s in statements])
        await self.look("batch", "; ".join(s.sql for s in statements))
        return results


class _WatchedStatement:
    def __init__(self, owner: WatchingD1, inner, sql: str):
        self._owner = owner
        self.inner = inner
        self.sql = sql

    def bind(self, *params):
        return _WatchedStatement(self._owner, self.inner.bind(*params), self.sql)

    async def _run(self, how: str):
        if self._owner._marks is None:
            self._owner._marks = await self._owner._snapshot()
        result = await getattr(self.inner, how)()
        await self._owner.look("statement", self.sql)
        return result

    async def first(self):
        return await self._run("first")

    async def all(self):
        return await self._run("all")

    async def run(self):
        return await self._run("run")


class OneWriterTest(Case):
    """Every invocation of this test goes through ``WatchingD1``: submits whose calls mark,
    come back unusable and fail, in several finishing orders; a sweep; a re-run; an attempt
    closed by a read; the reads of results, history and the admin page; and "check now"."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.watch = WatchingD1(self.db)

    def watched(self):
        return self.invocation(self.watch)

    async def test_a_mark_is_only_ever_written_with_its_total_in_one_transaction(self):
        api = self.watched()
        await self.add_entry()
        sid = await self.publish(4, time_limit_minutes=5)
        prompts = [q.prompt for q in written(4)]
        replies = [None, EvaluatorReply("ok", text="not a verdict", http_status=200),
                   EvaluatorReply("truncated", text="{", http_status=200), None]
        attempts = []
        for n, order in enumerate(((0, 1, 2, 3), (3, 2, 1, 0), (2, 0, 3, 1))):
            aid = await self.answer(sid, taker(n), [4, 3, 2, 1], api=api)
            attempts.append((aid, taker(n)))
            request = asyncio.create_task(self.submit(aid, taker(n), api=self.watched()))
            await self.idle()
            for question in order:
                self.first.end(prompts[question], replies[question])
                await self.idle()
            await request
            await self.ok(self.watched(), "GET", f"/attempts/{aid}/results", ident=taker(n))
        # One whose call the provider fails: its endpoint pauses and its answer waits.
        paused = await self.answer(sid, taker(8), [1, 1, 1, 1], api=api)
        request = asyncio.create_task(self.submit(paused, taker(8), api=self.watched()))
        await self.idle()
        self.first.end(0, EvaluatorReply("http_error", http_status=503))
        while self.first.in_flight():
            self.first.end(0)
            await self.idle()
        await request
        # One more is left open past its deadline and closed by a read; a sweep, by then
        # past every wait, marks it with everything the calls above left.
        late = await self.answer(sid, taker(9), [2, 2, 2, 2], api=api)
        self.clock.advance(6 * 60_000)
        self.first.hold = False
        await self.ok(self.watched(), "GET", f"/attempts/{late}/results", ident=taker(9))
        await self.sweep(self.watch)
        # A re-run finds nothing left, and the pages that only read are read.
        await self.ok(self.watched(), "POST", "/admin/evaluations/rerun")
        page = await self.ok(self.watched(), "GET", "/admin/evaluators")
        await self.ok(self.watched(), "POST", f"/admin/evaluators/keys/{page['keys'][0]['id']}/check")
        everyone = attempts + [(paused, taker(8)), (late, taker(9))]
        for aid, who in everyone:
            await self.ok(self.watched(), "GET", f"/attempts/{aid}/results", ident=who)
            await self.ok(self.watched(), "GET", "/attempts", ident=who)
        self.assertEqual(self.watch.broken, [])
        # Twenty answers, each marked and written once: nothing is flagged, and an answer
        # that waits is never written as a mark.
        self.assertEqual(self.watch.mark_writes, 20)
        statuses = [m["status"] for aid, _ in everyone for m in await self.marks(aid)]
        self.assertEqual(statuses, ["marked"] * 20)
        self.assertGreater(self.watch.round_trips, 150)
        for aid, _ in attempts:
            self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 4 + 3 + 2 + 1)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(paused), CHOICE_MAX + 4)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(late), CHOICE_MAX + 8)

    async def test_the_watch_catches_a_mark_written_any_other_way(self):
        # What the test above would report if some other statement wrote a mark: here one
        # does, on its own, without the total.
        await self.add_entry()
        sid = await self.publish(1)
        aid = await self.answer(sid, taker(0), [3])
        self.first.hold = False
        self.first.answer = lambda request: EvaluatorReply("http_error", http_status=500)
        await self.submit(aid, taker(0))  # the stand-in fails the call: the answer is left awaiting
        await self.watch.prepare(
            "UPDATE attempt_text_marks SET status = 'marked', awarded = 3, level = 3 WHERE attempt_id = ?"
        ).bind(aid).run()
        self.assertEqual(len(self.watch.broken), 2)
        self.assertIn("a mark changed outside a transaction", self.watch.broken[0])
        self.assertIn("score is not the sum of the rows", self.watch.broken[1])


# -- inside the Free plan's fifty subrequests ----------------------------------------------

class SubrequestBudgetTest(Case):
    """One model call costs a run three subrequests (the reserve, the call, the save), and a
    Worker invocation on the Free plan may make fifty. These count what a submit with its
    head start, a sweep and a re-run really send to the database and to the endpoint: a
    head start runs in the submit's own invocation, after the response, so the two are
    counted together. Reading the caller's identity from Cloudflare Access (tried at most
    twice, and possibly a subrequest) is outside what is counted here; five are left spare
    for it. A sweep has no caller, so no identity is read in it: there the room goes to the
    alerts that follow the marking (``ALERT_SUBREQUESTS``, ADR 0033; ``test_alerts`` counts
    them)."""

    SUBMIT_REST, SWEEP_REST, RERUN_REST = 14, 4, 6

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.first.hold = False
        self.second.hold = False

    async def counted(self, method: str, path: str, who: Identity) -> tuple[int, int]:
        """(subrequests the request made, model calls among them)."""
        db = CountingD1(self.db)
        before = len(self.first.calls) + len(self.second.calls)
        await self.ok(self.invocation(db), method, path, None, who)
        calls = len(self.first.calls) + len(self.second.calls) - before
        return db.subrequests + calls, calls

    def test_the_room_for_calls_leaves_the_rest_of_the_request_and_five_spare(self):
        self.assertEqual(CALL_SUBREQUESTS, 3)
        self.assertLessEqual(SUBMIT_SUBREQUESTS + self.SUBMIT_REST + 5, FREE_PLAN_SUBREQUESTS)
        self.assertLessEqual(SWEEP_SUBREQUESTS + self.SWEEP_REST + ALERT_SUBREQUESTS, FREE_PLAN_SUBREQUESTS)
        self.assertLessEqual(RERUN_SUBREQUESTS + self.RERUN_REST + 5, FREE_PLAN_SUBREQUESTS)
        # The ten answers a submit's invocation marks is ADR 0029's number, unchanged.
        self.assertEqual(SUBMIT_SUBREQUESTS // CALL_SUBREQUESTS, 10)

    async def test_a_sweep_marks_thirteen_answers_and_an_idle_one_makes_two_reads(self):
        await self.add_entry()
        sid = await self.publish(14)
        aid = await self.answer(sid, taker(0))
        await self.close_only(aid, taker(0))
        db = CountingD1(self.db)
        await self.sweep(db)
        calls = len(self.first.calls)
        self.assertEqual(calls, SWEEP_SUBREQUESTS // CALL_SUBREQUESTS)
        # Nothing to hand back; the one more is the alerts' read, which finds nothing to do.
        self.assertEqual(db.subrequests + calls, calls * CALL_SUBREQUESTS + self.SWEEP_REST - 1 + 1)
        self.assertLessEqual(db.subrequests + calls, FREE_PLAN_SUBREQUESTS)
        self.assertEqual(sorted(m["status"] for m in await self.marks(aid)), ["awaiting"] + ["marked"] * 13)
        db = CountingD1(self.db)
        await self.sweep(db)                       # the next minute: the one that was left
        self.assertEqual((db.subrequests, len(self.first.calls)), (3 + 2 + 1, 14))
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})
        db = CountingD1(self.db)
        await self.sweep(db)                       # and with nothing due: marking's read, and the alerts'
        self.assertEqual((db.subrequests, len(self.first.calls)), (2, 14))

    async def test_a_submit_marks_ten_answers_and_leaves_the_rest_awaiting(self):
        await self.add_entry()
        sid = await self.publish(14)
        aid = await self.answer(sid, taker(0))
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual(calls, SUBMIT_SUBREQUESTS // CALL_SUBREQUESTS)
        self.assertEqual(total, calls * CALL_SUBREQUESTS + self.SUBMIT_REST - 1)  # nothing to release
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        marks = await self.marks(aid)
        self.assertEqual(sorted(m["status"] for m in marks), ["awaiting"] * 4 + ["marked"] * 10)
        # The four it had no room for were never claimed, tried or given a reason: they are
        # due, and the next sweep takes them (test_marking_recovery).
        self.assertEqual({(m["claim"], m["reason"], m["tries"], m["next_try_at"]) for m in marks
                          if m["status"] == "awaiting"}, {(None, None, 0, None)})
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 10 * 2)
        # So does another submit of the attempt: nothing was lost.
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual(calls, 4)
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        self.assertEqual({m["status"] for m in await self.marks(aid)}, {"marked"})

    async def test_an_eleventh_answer_waits_and_one_rerun_marks_it(self):
        await self.add_entry()
        levels = [4, 1, 3, 2, 4, 1, 3, 2, 4, 1, 3]
        worth = {q.prompt: level for q, level in zip(written(11), levels)}
        aid = await self.answer(await self.publish(11), taker(0), levels)

        async def shown() -> tuple[float, int]:
            attempt = (await self.ok(self.invocation(), "GET", f"/attempts/{aid}/results", ident=taker(0)))["attempt"]
            return attempt["score"], attempt["awaiting_count"]

        await self.submit(aid, taker(0))
        marks = await self.marks(aid)
        self.assertEqual(sorted(m["status"] for m in marks), ["awaiting"] + ["marked"] * 10)
        [left] = [m for m in marks if m["status"] == "awaiting"]
        self.assertEqual(left["claim"], None)
        so_far = CHOICE_MAX + sum(levels) - worth[left["prompt"]]
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), so_far)
        self.assertEqual(await shown(), (so_far, 1))     # shown as waiting, not as a 0

        got = await self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")
        self.assertEqual(got, {"attempts_tried": 1, "still_awaiting": 0, "unmarked": 0})
        self.assertEqual([(m["prompt"], m["status"], m["awarded"], m["tries"]) for m in await self.marks(aid)],
                         [(prompt, "marked", level, 1) for prompt, level in sorted(worth.items())])
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + sum(levels))
        self.assertEqual(await shown(), (CHOICE_MAX + sum(levels), 0))
        self.assertEqual(len(self.first.calls), 11)

    async def test_an_answer_starts_only_while_there_is_room_for_its_whole_walk(self):
        # Two entries whose keys are refused before one that answers: until the refusals
        # have marked those keys, an answer needs three calls. Were every claimed answer
        # started regardless, ten calls would go to the two that refuse and nothing would
        # be marked.
        self.first.answer = lambda request: EvaluatorReply("key_refused", http_status=401)
        await self.add_entry(FAKE, "first-model", label="first key")
        await self.add_entry(FAKE, "second-model", label="second key")
        await self.add_entry(OTHER, "third-model")
        sid = await self.publish(14)
        aid = await self.answer(sid, taker(0))
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual((calls, len(self.second.calls)), (9, 3))
        self.assertEqual(total, calls * CALL_SUBREQUESTS + self.SUBMIT_REST)
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        marks = await self.marks(aid)
        self.assertEqual({m["claim"] for m in marks}, {None})          # every claimed answer was handed back
        self.assertEqual(sorted((m["status"], m["tries"], m["reason"]) for m in marks if m["tries"] or m["reason"]),
                         [("awaiting", 0, "not reached in this run")] * 7 + [("marked", 3, None)] * 3)
        self.assertEqual(await self.assert_total_is_the_sum_of_the_stored_rows(aid), CHOICE_MAX + 2 * 3)

    async def test_once_an_entry_has_answered_the_room_is_kept_only_as_far_as_it(self):
        # The first of three entries answers: after the first answers of the run have shown
        # that, one call's room is kept per answer, and all ten the request claimed are marked.
        await self.add_entry(FAKE, "first-model")
        await self.add_entry(FAKE, "second-model")
        await self.add_entry(OTHER, "third-model")
        sid = await self.publish(14)
        aid = await self.answer(sid, taker(0))
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual((calls, len(self.second.calls)), (10, 0))
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        self.assertEqual(sorted(m["status"] for m in await self.marks(aid)), ["awaiting"] * 4 + ["marked"] * 10)

    async def test_a_list_longer_than_the_room_is_still_tried_from_the_top(self):
        self.first.answer = lambda request: EvaluatorReply("key_refused", http_status=401)
        for n in range(12):
            await self.add_entry(FAKE, f"model-{n}", label=f"key {n}")
        sid = await self.publish(2)
        aid = await self.answer(sid, taker(0))
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual(calls, SUBMIT_SUBREQUESTS // CALL_SUBREQUESTS)
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        self.assertEqual(sorted((m["status"], m["tries"], m["reason"]) for m in await self.marks(aid)),
                         [("awaiting", 0, "not reached in this run"), ("awaiting", 10, "key refused by provider")])

    async def test_a_rerun_marks_twelve_answers_of_any_attempts(self):
        sid = await self.publish(5)
        attempts = []
        for n in range(4):  # twenty answers awaiting, closed with no evaluator configured
            aid = await self.answer(sid, taker(n))
            await self.submit(aid, taker(n), self.api)
            self.clock.advance(1_000)
            attempts.append(aid)
        await self.add_entry()
        total, calls = await self.counted("POST", "/admin/evaluations/rerun", ADMIN)
        self.assertEqual(calls, RERUN_SUBREQUESTS // CALL_SUBREQUESTS)
        self.assertEqual(total, calls * CALL_SUBREQUESTS + self.RERUN_REST - 1)
        self.assertLessEqual(total, FREE_PLAN_SUBREQUESTS)
        # The attempts that closed first come first: two whole attempts and two answers of the third.
        self.assertEqual([sum(m["status"] == "marked" for m in await self.marks(aid)) for aid in attempts],
                         [5, 5, 2, 0])
        got = await self.ok(self.invocation(), "POST", "/admin/evaluations/rerun")
        self.assertEqual(got, {"attempts_tried": 2, "still_awaiting": 0, "unmarked": 0})

    async def test_an_attempt_with_nothing_awaiting_costs_a_submit_one_query(self):
        await self.add_entry()
        sid = await self.publish(2)
        aid = await self.answer(sid, taker(0))
        await self.submit(aid, taker(0))
        total, calls = await self.counted("POST", f"/attempts/{aid}/submit", taker(0))
        self.assertEqual((total, calls), (2 + 1 + 1, 0))  # who, the attempt, the empty claim


if __name__ == "__main__":
    unittest.main()
