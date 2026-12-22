"""Authoring and users: D1 repositories over SqliteD1, validation, services.

Run:  python3 test/test_authoring.py
"""

from __future__ import annotations

import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "test"))

from helpers import fresh_db, sample_import  # noqa: E402

from quiz_app.auth import Identity  # noqa: E402
from quiz_app.clock import FakeClock  # noqa: E402
from quiz_app.d1.authoring import D1QuizAuthoring  # noqa: E402
from quiz_app.d1.users import D1UserRepository  # noqa: E402
from quiz_app.errors import Conflict, Forbidden, Invalid, NotFound, StaleRevision  # noqa: E402
from quiz_app.models import User  # noqa: E402
from quiz_app.services.authoring import AuthoringService  # noqa: E402
from quiz_app.services.users import UserService  # noqa: E402
from quiz_app.validation import QuizValidator  # noqa: E402

ADMIN = User("admin@example.com", "Admin", "admin")
SOLVER = User("solver@example.com", "Sol", "solver")
START = 1_700_000_000_000

BASE = sample_import()


def q(**overrides) -> dict:
    """BASE with its first question replaced; ``options`` takes (body, correct) pairs."""
    question = {"prompt": "A prompt", "options": [("a", True), ("b", False)]}
    question.update(overrides)
    question["options"] = [{"body": b, "correct": c} for b, c in question["options"]]
    return dict(BASE, questions=[question])


class AuthoringCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = fresh_db()
        self.clock = FakeClock(START)
        self.users = D1UserRepository(self.db, self.clock)
        self.repo = D1QuizAuthoring(self.db, self.clock)
        self.service = AuthoringService(self.repo, self.clock)
        await self.users.get_or_create(ADMIN.email)

    async def rows(self, sql, *params):
        return (await self.db.prepare(sql).bind(*params).all()).results


class ImportTest(AuthoringCase):
    async def test_import_creates_topic_subtopic_and_seq_1(self):
        info = await self.service.import_set(ADMIN, sample_import())
        self.assertEqual(info.name, "Embeddings and vector space · Set 1")
        self.assertEqual(info.status, "draft")
        self.assertEqual((info.topic_name, info.subtopic_name, info.seq), ("RAG", "Embeddings and vector space", 1))
        self.assertEqual(info.question_count, 3)
        self.assertEqual(info.time_limit_minutes, 15)

    async def test_import_stores_questions_options_and_correctness(self):
        info = await self.service.import_set(ADMIN, sample_import())
        questions = await self.rows("SELECT * FROM questions WHERE set_id = ? ORDER BY position", info.id)
        self.assertEqual([r["position"] for r in questions], [0, 1, 2])
        self.assertEqual([r["points"] for r in questions], [1, 2, 1])
        self.assertIsNone(questions[2]["explanation"])
        options = await self.rows(
            "SELECT body, is_correct FROM options WHERE question_id = ? ORDER BY position", questions[0]["id"]
        )
        self.assertEqual([r["is_correct"] for r in options], [1, 1, 0, 1])
        self.assertEqual(options[2]["body"], "The chunking boundaries")

    async def test_second_import_same_bucket_gets_seq_2(self):
        await self.service.import_set(ADMIN, sample_import())
        second = await self.service.import_set(ADMIN, sample_import())
        self.assertEqual(second.seq, 2)
        self.assertEqual(second.name, "Embeddings and vector space · Set 2")

    async def test_different_difficulty_is_a_different_bucket(self):
        easy = await self.service.import_set(ADMIN, sample_import(difficulty="easy"))
        medium = await self.service.import_set(ADMIN, sample_import(difficulty="medium"))
        self.assertEqual((easy.seq, medium.seq), (1, 1))
        self.assertEqual(easy.name, "Embeddings and vector space · Easy · Set 1")
        self.assertEqual(medium.name, "Embeddings and vector space · Medium · Set 1")

    async def test_whole_topic_set_has_its_own_bucket(self):
        await self.service.import_set(ADMIN, sample_import())
        whole = await self.service.import_set(ADMIN, sample_import(subtopic=None))
        self.assertEqual(whole.seq, 1)
        self.assertIsNone(whole.subtopic_id)
        self.assertEqual(whole.name, "Set 1")

    async def test_existing_topic_found_by_slug_name_not_overwritten(self):
        first = await self.service.import_set(ADMIN, sample_import())
        other = sample_import(
            topic={"slug": "rag", "name": "Retrieval (renamed)"},
            subtopic={"slug": "embeddings", "name": "Other name"},
        )
        second = await self.service.import_set(ADMIN, other)
        self.assertEqual((second.topic_id, second.subtopic_id), (first.topic_id, first.subtopic_id))
        self.assertEqual(second.topic_name, "RAG")
        self.assertEqual(second.subtopic_name, "Embeddings and vector space")
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM topics"))[0]["n"], 1)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM subtopics"))[0]["n"], 1)

    async def test_blank_title_description_and_explanation_become_none(self):
        payload = sample_import(title="   ", description="")
        payload["questions"][0]["explanation"] = "  "
        imp = QuizValidator.parse(payload)
        self.assertIsNone(imp.title)
        self.assertIsNone(imp.description)
        self.assertIsNone(imp.questions[0].explanation)
        info = await self.service.import_set(ADMIN, payload)
        self.assertIsNone(info.title)
        self.assertEqual(info.name, "Embeddings and vector space · Set 1")

    async def test_rules_and_flags_are_stored(self):
        info = await self.service.import_set(ADMIN, sample_import(
            scoring_policy="partial", shuffle_options=False, reveal_answers=False,
            max_attempts=3, time_limit_minutes=None, title="Custom", description="About",
        ))
        self.assertEqual(
            (info.scoring_policy, info.shuffle_questions, info.shuffle_options, info.reveal_answers),
            ("partial", True, False, False),
        )
        self.assertEqual((info.max_attempts, info.time_limit_minutes), (3, None))
        self.assertEqual((info.title, info.description, info.name), ("Custom", "About", "Custom"))

    async def test_failed_option_insert_leaves_no_half_built_set(self):
        payload = sample_import()
        # Bypass the validator: a second correct flag of 2 violates the CHECK mid-import.
        imp = QuizValidator.parse(payload)
        bad = imp.questions[1].options + (("x", 2),)
        imp = replace(imp, questions=(imp.questions[0], replace(imp.questions[1], options=bad)))
        with self.assertRaises(sqlite3.IntegrityError):
            await self.repo.create_set(imp, ADMIN.email, START)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM quiz_sets"))[0]["n"], 0)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM questions"))[0]["n"], 0)


class ValidatorTest(unittest.TestCase):
    def test_validator_rejects(self):
        for bad, fragment in [
            (q(options=[("only", True)]), "at least 2 options"),
            (q(options=[("a", False), ("b", False)]), "at least 1 correct"),
            (q(prompt="  "), "empty prompt"),
            (dict(BASE, difficulty="insane"), "difficulty"),
            (dict(BASE, scoring_policy="negative"), "scoring_policy"),
            (dict(BASE, time_limit_minutes=0), "time_limit_minutes"),
            (dict(BASE, questions=[]), "at least 1 question"),
            (dict(BASE, topic={"slug": "Bad Slug", "name": "x"}), "slug"),
        ]:
            with self.subTest(fragment=fragment):
                with self.assertRaises(Invalid) as ctx:
                    QuizValidator.parse(bad)
                self.assertIn(fragment, str(ctx.exception.message))

    def test_all_messages_are_joined(self):
        with self.assertRaises(Invalid) as ctx:
            QuizValidator.parse(dict(BASE, difficulty="insane", scoring_policy="negative"))
        message = ctx.exception.message
        self.assertIn("difficulty", message)
        self.assertIn("scoring_policy", message)
        self.assertIn("; ", message)

    def test_defaults(self):
        imp = QuizValidator.parse({
            "topic": {"slug": "rag", "name": "RAG"},
            "questions": [{"prompt": "p", "options": [{"body": "a", "correct": True}, {"body": "b", "correct": False}]}],
        })
        self.assertEqual((imp.style, imp.scoring_policy), ("standard", "all_or_nothing"))
        self.assertEqual((imp.shuffle_questions, imp.shuffle_options, imp.reveal_answers), (True, True, True))
        self.assertEqual((imp.subtopic, imp.difficulty, imp.time_limit_minutes, imp.max_attempts), (None, None, None, None))
        self.assertEqual(imp.questions[0].points, 1)
        self.assertEqual(imp.questions[0].options, (("a", True), ("b", False)))

    def test_rejects_bad_types(self):
        for bad in [
            dict(BASE, time_limit_minutes=True),
            dict(BASE, time_limit_minutes=1.5),
            dict(BASE, max_attempts=0),
            dict(BASE, shuffle_options="yes"),
            dict(BASE, style="quiz"),
            dict(BASE, scoring_policy=[]),
            dict(BASE, scoring_policy={}),
            dict(BASE, difficulty=[]),
            dict(BASE, style={}),
            dict(BASE, topic={"slug": [], "name": {}}),
            dict(BASE, subtopic=[]),
            q(points=0),
            q(options=[("a", True), ("", False)]),
        ]:
            with self.subTest(bad=str(bad)[:60]):
                with self.assertRaises(Invalid):
                    QuizValidator.parse(bad)
        with self.assertRaises(Invalid):
            QuizValidator.parse([])


class PublishArchiveCloneTest(AuthoringCase):
    async def test_publish_and_archive_change_status(self):
        info = await self.service.import_set(ADMIN, sample_import())
        self.clock.advance(5000)
        self.assertEqual((await self.service.publish(ADMIN, info.id)).status, "published")
        self.assertEqual((await self.service.archive(ADMIN, info.id)).status, "archived")
        row = (await self.rows("SELECT updated_at FROM quiz_sets WHERE id = ?", info.id))[0]
        self.assertEqual(row["updated_at"], START + 5000)

    async def test_get_returns_drafts_and_none_for_missing(self):
        info = await self.service.import_set(ADMIN, sample_import())
        fetched = await self.repo.get(info.id)
        self.assertEqual((fetched.status, fetched.question_count), ("draft", 3))
        self.assertEqual(fetched, info)
        self.assertIsNone(await self.repo.get(999))

    async def test_missing_set_is_not_found(self):
        for call in (self.service.publish, self.service.archive, self.service.clone):
            with self.subTest(call=call.__name__):
                with self.assertRaises(NotFound):
                    await call(ADMIN, 999)

    async def test_clone_copies_questions_into_next_seq_draft(self):
        original = await self.service.import_set(ADMIN, sample_import(
            scoring_policy="partial", shuffle_options=True, max_attempts=2, description="About", title=None,
        ))
        await self.service.publish(ADMIN, original.id)
        copy = await self.service.clone(ADMIN, original.id)

        self.assertNotEqual(copy.id, original.id)
        self.assertEqual((copy.status, copy.seq), ("draft", 2))
        self.assertEqual(copy.name, "Embeddings and vector space · Set 2")
        self.assertEqual(
            (copy.scoring_policy, copy.shuffle_options, copy.max_attempts, copy.description, copy.time_limit_minutes),
            ("partial", True, 2, "About", 15),
        )
        self.assertEqual(copy.question_count, 3)

        def shape(set_id):
            return self.rows(
                "SELECT q.position, q.prompt, q.explanation, q.points, o.position AS opos, o.body, o.is_correct "
                "FROM questions q JOIN options o ON o.question_id = q.id WHERE q.set_id = ? "
                "ORDER BY q.position, o.position", set_id)

        self.assertEqual(await shape(copy.id), await shape(original.id))
        ids = lambda set_id: self.rows("SELECT id FROM questions WHERE set_id = ?", set_id)  # noqa: E731
        self.assertFalse({r["id"] for r in await ids(copy.id)} & {r["id"] for r in await ids(original.id)})
        # The original is untouched.
        self.assertEqual((await self.repo.get(original.id)).status, "published")

    async def test_clone_attributes_to_the_cloner(self):
        original = await self.service.import_set(ADMIN, sample_import())
        other_admin = User("other@example.com", None, "admin")
        await self.users.get_or_create(other_admin.email)
        copy = await self.service.clone(other_admin, original.id)
        row = (await self.rows("SELECT created_by FROM quiz_sets WHERE id = ?", copy.id))[0]
        self.assertEqual(row["created_by"], other_admin.email)

    async def test_list_all_includes_every_status_with_attempt_counts(self):
        a = await self.service.import_set(ADMIN, sample_import())
        b = await self.service.import_set(ADMIN, sample_import())
        await self.service.publish(ADMIN, b.id)
        await self.users.get_or_create(SOLVER.email)
        await self.db.prepare(
            "INSERT INTO attempts (id, set_id, user_email, topic_name, started_at) "
            "VALUES ('att-1', ?, ?, 'Topic', ?)"
        ).bind(b.id, SOLVER.email, START).run()

        listing = await self.service.list_all(ADMIN)
        self.assertEqual([(info.id, info.status, count) for info, count in listing],
                         [(b.id, "published", 1), (a.id, "draft", 0)])


class PermissionTest(AuthoringCase):
    async def test_solver_cannot_author(self):
        info = await self.service.import_set(ADMIN, sample_import())
        for call in (
            lambda: self.service.import_set(SOLVER, sample_import()),
            lambda: self.service.publish(SOLVER, info.id),
            lambda: self.service.archive(SOLVER, info.id),
            lambda: self.service.clone(SOLVER, info.id),
            lambda: self.service.delete(SOLVER, info.id),
            lambda: self.service.list_all(SOLVER),
        ):
            with self.assertRaises(Forbidden):
                await call()
        self.assertEqual((await self.repo.get(info.id)).status, "draft")


class DeleteTest(AuthoringCase):
    async def test_delete_removes_a_draft_and_cascades(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.delete(ADMIN, info.id)
        self.assertIsNone(await self.repo.get(info.id))
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM questions WHERE set_id = ?", info.id))[0]["n"], 0)

    async def test_delete_works_and_the_attempt_survives_unlinked(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.users.get_or_create(SOLVER.email)
        await self.db.prepare(
            "INSERT INTO attempts (id, set_id, user_email, topic_name, started_at) "
            "VALUES ('att-1', ?, ?, 'Topic', ?)"
        ).bind(info.id, SOLVER.email, START).run()

        await self.service.delete(ADMIN, info.id)

        self.assertIsNone(await self.repo.get(info.id))
        row = (await self.rows("SELECT set_id, topic_name FROM attempts WHERE id = 'att-1'"))[0]
        self.assertIsNone(row["set_id"])          # ON DELETE SET NULL
        self.assertEqual(row["topic_name"], "Topic")  # the label it was played under

    async def test_delete_missing_set_is_not_found(self):
        with self.assertRaises(NotFound):
            await self.service.delete(ADMIN, 999)


class UpdateTest(AuthoringCase):
    async def test_detail_returns_questions_with_correctness(self):
        info = await self.service.import_set(ADMIN, sample_import())
        detail, questions, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual(detail.id, info.id)
        self.assertEqual(len(questions), 3)
        self.assertEqual(len(questions[0].options), 4)
        self.assertEqual(sum(1 for _, correct in questions[0].options if correct), 3)

    async def test_update_replaces_props_and_questions(self):
        info = await self.service.import_set(ADMIN, sample_import())
        edited = sample_import(
            difficulty="hard",
            time_limit_minutes=5,
            questions=[{"prompt": "New prompt", "options": [
                {"body": "a", "correct": True}, {"body": "b", "correct": False},
            ]}],
        )
        updated = await self.service.update(ADMIN, info.id, edited)
        self.assertEqual(updated.difficulty, "hard")
        self.assertEqual(updated.time_limit_minutes, 5)
        self.assertEqual(updated.question_count, 1)
        _, questions, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual(questions[0].prompt, "New prompt")
        self.assertEqual(len(questions[0].options), 2)

    async def test_update_is_allowed_once_a_set_has_been_played(self):
        # The old behaviour refused here; attempts read their own paper now, so an
        # edit is invisible to them and the set stops being read-only for ever.
        info = await self.service.import_set(ADMIN, sample_import())
        await self.users.get_or_create(SOLVER.email)
        await self.db.prepare(
            "INSERT INTO attempts (id, set_id, user_email, topic_name, started_at) "
            "VALUES ('att-1', ?, ?, 'Topic', ?)"
        ).bind(info.id, SOLVER.email, START).run()

        edited = sample_import(difficulty="hard", questions=[{"prompt": "Fixed typo", "options": [
            {"body": "a", "correct": True}, {"body": "b", "correct": False},
        ]}])
        updated = await self.service.update(ADMIN, info.id, edited)

        self.assertEqual(updated.difficulty, "hard")
        _, questions, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual(questions[0].prompt, "Fixed typo")

    async def test_update_validates_the_payload(self):
        info = await self.service.import_set(ADMIN, sample_import())
        bad = sample_import(questions=[{"prompt": "Only one option", "options": [
            {"body": "a", "correct": True},
        ]}])
        with self.assertRaises(Invalid):
            await self.service.update(ADMIN, info.id, bad)

    async def test_solver_cannot_update(self):
        info = await self.service.import_set(ADMIN, sample_import())
        with self.assertRaises(Forbidden):
            await self.service.update(SOLVER, info.id, sample_import())


class _FlakyConnection(sqlite3.Connection):
    """Raises on the Nth statement after ``arm(n)``: the database failing part-way.

    Transaction control is not counted, so N walks the statements the repository sends.
    """

    _fail_at: int | None = None
    _seen = 0

    def arm(self, fail_at: int) -> None:
        self._fail_at, self._seen = fail_at, 0

    def disarm(self) -> None:
        self._fail_at = None

    def execute(self, sql, *args):
        if self._fail_at is not None and sql.split(None, 1)[0].upper() not in ("BEGIN", "COMMIT", "ROLLBACK"):
            self._seen += 1
            if self._seen == self._fail_at:
                raise RuntimeError(f"simulated database failure on statement {self._fail_at}")
        return super().execute(sql, *args)


async def _stored(db, set_id: int) -> dict:
    """Everything an edit can touch, ids included: the set row, its questions, their options."""
    async def rows(sql):
        return (await db.prepare(sql).bind(set_id).all()).results

    return {
        "set": await rows("SELECT * FROM quiz_sets WHERE id = ?"),
        "questions": await rows("SELECT * FROM questions WHERE set_id = ? ORDER BY position"),
        "options": await rows(
            "SELECT o.* FROM options o JOIN questions q ON q.id = o.question_id "
            "WHERE q.set_id = ? ORDER BY q.position, o.position"
        ),
    }


#: An edit that touches the title, the settings and every question, with a written
#: question (no options) in the middle.
EDIT = dict(
    title="Edited title", difficulty="hard", time_limit_minutes=5, visibility="private",
    questions=[
        {"prompt": "First, rewritten", "options": [
            {"body": "a", "correct": True}, {"body": "b", "correct": False}, {"body": "c", "correct": True},
        ]},
        {"type": "subjective", "prompt": "Explain.", "model_answer": "Because.", "key_points": ["One point"]},
        {"prompt": "Third, new", "options": [{"body": "x", "correct": False}, {"body": "y", "correct": True}]},
    ],
)


class AtomicUpdateTest(AuthoringCase):
    """An edit commits whole or not at all (ADR 0015)."""

    async def test_failed_option_insert_leaves_the_set_exactly_as_it_was(self):
        info = await self.service.import_set(ADMIN, sample_import())
        before = await _stored(self.db, info.id)
        # Bypass the validator: a correct flag of 2 violates the CHECK on the second
        # question's options, after the title and the first question have been written.
        imp = QuizValidator.parse_update(sample_import(title="Edited title"))
        bad = imp.questions[1].options + (("x", 2),)
        imp = replace(imp, questions=(imp.questions[0], replace(imp.questions[1], options=bad), imp.questions[2]))

        with self.assertRaises(sqlite3.IntegrityError):
            await self.repo.update(info.id, imp, START + 1000)

        self.assertEqual(await _stored(self.db, info.id), before)

    async def test_a_failure_at_any_statement_leaves_the_set_exactly_as_it_was(self):
        imp = QuizValidator.parse_update(sample_import(**EDIT))
        fail_at = 0
        while True:
            fail_at += 1
            conn = sqlite3.connect(":memory:", factory=_FlakyConnection)
            self.addCleanup(conn.close)
            db = fresh_db(conn)
            await D1UserRepository(db, self.clock).get_or_create(ADMIN.email)
            repo = D1QuizAuthoring(db, self.clock)
            set_id = await repo.create_set(QuizValidator.parse(sample_import()), ADMIN.email, START)
            before = await _stored(db, set_id)

            conn.arm(fail_at)
            try:
                await repo.update(set_id, imp, START + 1000)
            except RuntimeError:
                conn.disarm()
                with self.subTest(failed_statement=fail_at):
                    self.assertEqual(await _stored(db, set_id), before)
                continue
            conn.disarm()
            break

        # The walk reached past the last statement: the set row, the delete, three
        # questions and five options. Unarmed, the same edit is stored whole.
        self.assertGreater(fail_at, 10)
        after = await _stored(db, set_id)
        self.assertEqual((after["set"][0]["title"], after["set"][0]["updated_at"]), ("Edited title", START + 1000))
        self.assertEqual([q["prompt"] for q in after["questions"]], ["First, rewritten", "Explain.", "Third, new"])
        self.assertEqual([o["body"] for o in after["options"]], ["a", "b", "c", "x", "y"])

    async def test_an_edit_stores_every_kind_of_question_in_authored_order(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(**EDIT))

        updated, questions, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual((updated.title, updated.difficulty, updated.time_limit_minutes, updated.visibility),
                         ("Edited title", "hard", 5, "private"))
        self.assertEqual([(q.kind, q.prompt) for q in questions],
                         [("choice", "First, rewritten"), ("subjective", "Explain."), ("choice", "Third, new")])
        self.assertEqual(questions[0].options, (("a", True), ("b", False), ("c", True)))
        self.assertEqual((questions[1].options, questions[1].model_answer, questions[1].key_points),
                         ((), "Because.", ("One point",)))
        self.assertEqual(questions[2].options, (("x", False), ("y", True)))
        stored = await _stored(self.db, info.id)
        self.assertEqual([q["position"] for q in stored["questions"]], [0, 1, 2])
        self.assertEqual([o["position"] for o in stored["options"]], [0, 1, 2, 0, 1])

    async def test_an_edit_leaves_every_other_set_alone(self):
        info = await self.service.import_set(ADMIN, sample_import())
        other = await self.service.import_set(ADMIN, sample_import())
        before = await _stored(self.db, other.id)
        await self.service.update(ADMIN, info.id, sample_import(**EDIT))
        self.assertEqual(await _stored(self.db, other.id), before)

    async def test_an_edit_of_a_set_deleted_under_it_writes_nothing(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.repo.delete(info.id)
        # The service checks the set exists, then writes: a delete can land in between.
        with self.assertRaises(NotFound):
            await self.repo.update(info.id, QuizValidator.parse_update(sample_import(**EDIT)), START)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM questions"))[0]["n"], 0)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM options"))[0]["n"], 0)

    async def test_an_edit_that_loses_the_race_with_a_delete_is_not_found(self):
        class DeletedJustBeforeTheWrite(D1QuizAuthoring):
            async def update(self, set_id, imp, now_ms, revision=None):
                await self.delete(set_id)
                return await super().update(set_id, imp, now_ms, revision)

        info = await self.service.import_set(ADMIN, sample_import())
        service = AuthoringService(DeletedJustBeforeTheWrite(self.db, self.clock), self.clock)
        with self.assertRaises(NotFound):
            await service.update(ADMIN, info.id, sample_import(**EDIT))
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM questions"))[0]["n"], 0)


class GroupChangeTest(AuthoringCase):
    """An edit that changes difficulty or style moves the set to another numbering
    group; it takes the next number there (ADR 0016)."""

    async def edit(self, info, **changes):
        return await self.service.update(ADMIN, info.id, sample_import(**changes))

    async def test_moving_into_a_group_where_its_number_is_taken_takes_the_next_one(self):
        plain = await self.service.import_set(ADMIN, sample_import())
        hard = await self.service.import_set(ADMIN, sample_import(difficulty="hard"))
        self.assertEqual((plain.seq, hard.seq), (1, 1))

        moved = await self.edit(plain, difficulty="hard")

        self.assertEqual((moved.difficulty, moved.seq), ("hard", 2))
        self.assertEqual(moved.name, "Embeddings and vector space · Hard · Set 2")
        self.assertEqual((await self.repo.get(hard.id)).seq, 1)

    async def test_the_only_set_of_its_new_group_is_set_1(self):
        await self.service.import_set(ADMIN, sample_import())
        second = await self.service.import_set(ADMIN, sample_import())
        self.assertEqual(second.seq, 2)

        moved = await self.edit(second, difficulty="easy")

        self.assertEqual(moved.seq, 1)
        self.assertEqual(moved.name, "Embeddings and vector space · Easy · Set 1")

    async def test_a_style_change_is_a_group_change_too(self):
        await self.service.import_set(ADMIN, sample_import())
        second = await self.service.import_set(ADMIN, sample_import())
        scenario = await self.service.import_set(ADMIN, sample_import(style="scenario"))

        moved = await self.edit(second, style="scenario")

        self.assertEqual((moved.style, moved.seq), ("scenario", 2))
        self.assertEqual(moved.name, "Embeddings and vector space · Scenario · Set 2")
        self.assertEqual((await self.repo.get(scenario.id)).seq, 1)

    async def test_the_sets_left_behind_are_not_renumbered(self):
        first = await self.service.import_set(ADMIN, sample_import())
        second = await self.service.import_set(ADMIN, sample_import())
        third = await self.service.import_set(ADMIN, sample_import())

        await self.edit(second, difficulty="medium")

        self.assertEqual([(await self.repo.get(s.id)).seq for s in (first, third)], [1, 3])

    async def test_an_edit_that_keeps_the_group_keeps_the_number(self):
        first = await self.service.import_set(ADMIN, sample_import(difficulty="hard"))
        second = await self.service.import_set(ADMIN, sample_import(difficulty="hard"))
        await self.service.delete(ADMIN, first.id)  # a gap below it must not pull it down

        kept = await self.edit(second, difficulty="hard", title="Renamed", time_limit_minutes=9)

        self.assertEqual((kept.seq, kept.title), (2, "Renamed"))

    async def test_the_new_number_is_counted_within_the_sets_own_topic_and_subtopic(self):
        # Same difficulty, other subtopic and whole-topic: neither is the destination group.
        other = sample_import(subtopic={"slug": "chunking", "name": "Chunking"}, difficulty="hard")
        await self.service.import_set(ADMIN, other)
        await self.service.import_set(ADMIN, other)
        await self.service.import_set(ADMIN, sample_import(subtopic=None, difficulty="hard"))
        plain = await self.service.import_set(ADMIN, sample_import())

        self.assertEqual((await self.edit(plain, difficulty="hard")).seq, 1)

    async def test_a_whole_topic_set_is_numbered_among_whole_topic_sets(self):
        await self.service.import_set(ADMIN, sample_import(difficulty="hard"))  # under the subtopic
        await self.service.import_set(ADMIN, sample_import(subtopic=None, difficulty="hard"))
        whole = await self.service.import_set(ADMIN, sample_import(subtopic=None))

        moved = await self.edit(whole, difficulty="hard")

        self.assertEqual((moved.seq, moved.name), (2, "Hard · Set 2"))

    async def test_clearing_the_difficulty_is_a_group_change(self):
        await self.service.import_set(ADMIN, sample_import())
        hard = await self.service.import_set(ADMIN, sample_import(difficulty="hard"))

        moved = await self.edit(hard, difficulty=None)

        self.assertEqual((moved.difficulty, moved.seq), (None, 2))

    async def test_a_number_still_taken_is_a_conflict_and_nothing_is_written(self):
        info = await self.service.import_set(ADMIN, sample_import())
        # The one way the index can still be violated: a rival row holding, in the
        # destination group, the very number this edit takes. A trigger writes it
        # inside the edit's own statement, so the error is the database's own.
        self.db.executescript(
            "CREATE TRIGGER rival_set AFTER UPDATE OF difficulty ON quiz_sets BEGIN "
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, created_by, created_at, updated_at) "
            "VALUES (NEW.topic_id, NEW.subtopic_id, NEW.difficulty, NEW.style, NEW.seq, NEW.created_by, 0, 0); END;"
        )
        before = await _stored(self.db, info.id)

        with self.assertRaises(Conflict) as caught:
            await self.edit(info, difficulty="hard", title="Edited title")

        self.assertIn("number", caught.exception.message)
        self.assertEqual(await _stored(self.db, info.id), before)
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM quiz_sets"))[0]["n"], 1)


ONE_QUESTION = [{"prompt": "The second editor's question", "options": [
    {"body": "a", "correct": True}, {"body": "b", "correct": False},
]}]


class LostUpdateTest(AuthoringCase):
    """Two editors read the same set and each writes it back (ADR 0015, the revision guard)."""

    async def test_the_second_of_two_editors_who_read_the_same_set_is_refused(self):
        info = await self.service.import_set(ADMIN, sample_import())
        # Both open the set and read the same revision.
        first, _, _ = await self.service.detail(ADMIN, info.id)
        second, _, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual(first.revision, second.revision)

        await self.service.update(ADMIN, info.id, sample_import(title="The first editor's title", revision=first.revision))
        saved = await _stored(self.db, info.id)

        # The second editor never saw that title. Writing its own copy back would undo it.
        with self.assertRaises(Conflict) as caught:
            await self.service.update(
                ADMIN, info.id, sample_import(revision=second.revision, questions=ONE_QUESTION))

        self.assertIsInstance(caught.exception, StaleRevision)
        self.assertIn("nothing was saved", caught.exception.message)
        self.assertEqual(await _stored(self.db, info.id), saved)
        self.assertEqual((await self.repo.get(info.id)).title, "The first editor's title")

    async def test_the_refused_editor_gets_through_once_it_has_read_the_set_again(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(title="Theirs", revision=info.revision))
        with self.assertRaises(StaleRevision):
            await self.service.update(ADMIN, info.id, sample_import(title="Mine", revision=info.revision))

        current, _, _ = await self.service.detail(ADMIN, info.id)
        saved = await self.service.update(ADMIN, info.id, sample_import(title="Mine", revision=current.revision))

        self.assertEqual((saved.title, saved.revision), ("Mine", current.revision + 1))

    async def test_two_writers_with_the_same_revision_cannot_both_get_past_the_check(self):
        # Straight at the repository, as two requests that have both already passed
        # every check the service makes: the guard is in the write, so there is no gap
        # between checking and writing for the second one to slip through.
        info = await self.service.import_set(ADMIN, sample_import())
        first = QuizValidator.parse_update(sample_import(title="First"))
        second = QuizValidator.parse_update(sample_import(title="Second", questions=ONE_QUESTION))

        self.assertEqual(await self.repo.update(info.id, first, START, info.revision), info.revision + 1)
        saved = await _stored(self.db, info.id)
        with self.assertRaises(StaleRevision):
            await self.repo.update(info.id, second, START, info.revision)

        self.assertEqual(await _stored(self.db, info.id), saved)

    async def test_the_guard_is_the_first_statement_of_the_edit_so_a_stale_one_touches_nothing(self):
        conn = sqlite3.connect(":memory:", factory=_FlakyConnection)
        self.addCleanup(conn.close)
        db = fresh_db(conn)
        await D1UserRepository(db, self.clock).get_or_create(ADMIN.email)
        repo = D1QuizAuthoring(db, self.clock)
        set_id = await repo.create_set(QuizValidator.parse(sample_import()), ADMIN.email, START)
        before = await _stored(db, set_id)

        # Were the batch to get as far as its second statement, this would raise
        # RuntimeError instead: the stale revision has to stop it at the first.
        conn.arm(2)
        with self.assertRaises(StaleRevision):
            await repo.update(set_id, QuizValidator.parse_update(sample_import(**EDIT)), START, 7)
        conn.disarm()

        self.assertEqual(await _stored(db, set_id), before)

    async def test_an_edit_that_fails_part_way_leaves_the_revision_where_it_was(self):
        info = await self.service.import_set(ADMIN, sample_import())
        imp = QuizValidator.parse_update(sample_import(title="Edited title"))
        bad = imp.questions[1].options + (("x", 2),)  # violates the CHECK on is_correct
        imp = replace(imp, questions=(imp.questions[0], replace(imp.questions[1], options=bad), imp.questions[2]))

        with self.assertRaises(sqlite3.IntegrityError):
            await self.repo.update(info.id, imp, START, info.revision)

        # The set row's write, and with it the raise, was rolled back with the rest, so
        # the same revision is still the one to send.
        self.assertEqual((await self.repo.get(info.id)).revision, info.revision)
        saved = await self.service.update(ADMIN, info.id, sample_import(title="Again", revision=info.revision))
        self.assertEqual(saved.title, "Again")

    async def test_a_read_that_an_edit_lands_in_the_middle_of_cannot_be_written_back(self):
        # The detail is two reads: the set row, then the questions. A write that lands
        # between them must leave the caller with a revision its next write is refused
        # for, never one that lets it overwrite the write it did not see.
        class EditedBetweenTheTwoReads(D1QuizAuthoring):
            rival = None

            async def questions(self, set_id):
                if self.rival is not None:
                    rival, self.rival = self.rival, None
                    await self.update(set_id, rival, START)
                return await super().questions(set_id)

        repo = EditedBetweenTheTwoReads(self.db, self.clock)
        service = AuthoringService(repo, self.clock)
        info = await service.import_set(ADMIN, sample_import())
        repo.rival = QuizValidator.parse_update(sample_import(title="Landed mid-read", questions=ONE_QUESTION))

        read, questions, _ = await service.detail(ADMIN, info.id)

        self.assertEqual(len(questions), 1)  # the caller holds the rival's questions
        saved = await _stored(self.db, info.id)
        with self.assertRaises(StaleRevision):
            await service.update(ADMIN, info.id, sample_import(revision=read.revision))
        self.assertEqual(await _stored(self.db, info.id), saved)


class RevisionTest(AuthoringCase):
    """What raises a set's revision, what a write reports, and where the check applies."""

    async def revision(self, set_id: int) -> int:
        return (await self.repo.get(set_id)).revision

    async def test_a_new_set_starts_at_1_and_every_write_raises_it_by_one(self):
        info = await self.service.import_set(ADMIN, sample_import())
        self.assertEqual(info.revision, 1)

        seen = [
            (await self.service.update(ADMIN, info.id, sample_import(title="T"))).revision,
            (await self.service.publish(ADMIN, info.id)).revision,
            (await self.service.archive(ADMIN, info.id)).revision,
            (await self.service.set_visibility(ADMIN, info.id, {"visibility": "private"})).revision,
        ]

        self.assertEqual(seen, [2, 3, 4, 5])
        self.assertEqual(await self.revision(info.id), 5)

    async def test_a_write_that_changes_nothing_still_raises_it(self):
        # Simpler to state and to rely on: every accepted write is a new revision. An
        # edit with the same content still replaces every question and option row.
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.publish(ADMIN, info.id)
        self.assertEqual((await self.service.publish(ADMIN, info.id)).revision, 3)
        self.assertEqual((await self.service.set_visibility(ADMIN, info.id, {"visibility": "public"})).revision, 4)
        self.assertEqual((await self.service.update(ADMIN, info.id, sample_import())).revision, 5)

    async def test_each_write_stamps_the_time_it_was_made(self):
        info = await self.service.import_set(ADMIN, sample_import())
        self.clock.advance(5000)
        await self.service.publish(ADMIN, info.id)
        self.assertEqual((await self.rows("SELECT updated_at FROM quiz_sets"))[0]["updated_at"], START + 5000)

    async def test_a_clone_starts_at_1_and_leaves_its_source_where_it_was(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.publish(ADMIN, info.id)
        clone = await self.service.clone(ADMIN, info.id)
        self.assertEqual((clone.revision, await self.revision(info.id)), (1, 2))

    async def test_writes_to_one_set_leave_every_other_sets_revision_alone(self):
        info = await self.service.import_set(ADMIN, sample_import())
        other = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(**EDIT))
        await self.service.publish(ADMIN, info.id)
        self.assertEqual(await self.revision(other.id), 1)

    async def test_an_attempt_does_not_raise_it(self):
        # The revision is the version of what an author wrote. Taking the quiz changes
        # the attempt count beside it and nothing of the set.
        info = await self.service.import_set(ADMIN, sample_import())
        await self.users.get_or_create(SOLVER.email)
        await self.db.prepare(
            "INSERT INTO attempts (id, set_id, user_email, topic_name, started_at) VALUES ('att-1', ?, ?, 'Topic', ?)"
        ).bind(info.id, SOLVER.email, START).run()

        read, _, attempt_count = await self.service.detail(ADMIN, info.id)

        self.assertEqual((read.revision, attempt_count), (1, 1))

    async def test_a_write_reports_the_revision_it_made_not_one_read_back_later(self):
        # A second write lands after this one commits and before the service reads the
        # set back. Told that later revision, the caller would hold it beside content it
        # never saw, and its next write would undo the second one.
        class WrittenAgainStraightAfter(D1QuizAuthoring):
            async def update(self, set_id, imp, now_ms, revision=None):
                made = await super().update(set_id, imp, now_ms, revision)
                await self.set_status(set_id, "published")
                return made

            async def set_visibility(self, set_id, visibility, revision=None):
                made = await super().set_visibility(set_id, visibility, revision)
                await self.set_status(set_id, "published")
                return made

        service = AuthoringService(WrittenAgainStraightAfter(self.db, self.clock), self.clock)
        info = await service.import_set(ADMIN, sample_import())

        self.assertEqual((await service.update(ADMIN, info.id, sample_import(title="T"))).revision, 2)
        self.assertEqual(await self.revision(info.id), 3)
        self.assertEqual((await service.set_visibility(ADMIN, info.id, {"visibility": "private"})).revision, 4)
        self.assertEqual(await self.revision(info.id), 5)

    async def test_publish_archive_and_visibility_check_the_revision_they_are_sent(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(title="Edited since"))  # now at 2
        before = await _stored(self.db, info.id)
        stale = {"revision": info.revision}

        with self.assertRaises(StaleRevision):
            await self.service.publish(ADMIN, info.id, stale)
        with self.assertRaises(StaleRevision):
            await self.service.archive(ADMIN, info.id, stale)
        with self.assertRaises(StaleRevision):
            await self.service.set_visibility(ADMIN, info.id, {"visibility": "private", **stale})
        self.assertEqual(await _stored(self.db, info.id), before)

        self.assertEqual((await self.service.publish(ADMIN, info.id, {"revision": 2})).status, "published")
        self.assertEqual((await self.service.set_visibility(ADMIN, info.id, {"visibility": "private", "revision": 3})).visibility, "private")
        self.assertEqual((await self.service.archive(ADMIN, info.id, {"revision": 4})).revision, 5)

    async def test_a_delete_checks_the_revision_it_is_sent(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(title="Edited since"))
        before = await _stored(self.db, info.id)

        with self.assertRaises(StaleRevision):
            await self.service.delete(ADMIN, info.id, {"revision": info.revision})
        self.assertEqual(await _stored(self.db, info.id), before)  # not even its revision moved

        await self.service.delete(ADMIN, info.id, {"revision": 2})
        self.assertIsNone(await self.repo.get(info.id))
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM questions"))[0]["n"], 0)

    async def test_a_write_that_sends_no_revision_is_not_checked(self):
        # What the admin page and the upload script sent before the revision existed.
        info = await self.service.import_set(ADMIN, sample_import())
        await self.service.update(ADMIN, info.id, sample_import(title="One"))
        await self.service.update(ADMIN, info.id, sample_import(title="Two"))
        await self.service.publish(ADMIN, info.id)
        await self.service.publish(ADMIN, info.id, {})
        await self.service.set_visibility(ADMIN, info.id, {"visibility": "private"})
        await self.service.update(ADMIN, info.id, sample_import(title="Three", revision=None))
        self.assertEqual(((await self.repo.get(info.id)).title, await self.revision(info.id)), ("Three", 7))
        await self.service.delete(ADMIN, info.id)
        self.assertIsNone(await self.repo.get(info.id))

    async def test_a_revision_must_be_a_positive_whole_number(self):
        info = await self.service.import_set(ADMIN, sample_import())
        before = await _stored(self.db, info.id)
        for bad in (0, -1, "1", 1.0, True, [1], {"n": 1}):
            with self.subTest(revision=bad):
                with self.assertRaises(Invalid) as caught:
                    await self.service.update(ADMIN, info.id, sample_import(revision=bad))
                self.assertIn("revision", caught.exception.message)
                with self.assertRaises(Invalid):
                    await self.service.publish(ADMIN, info.id, {"revision": bad})
                with self.assertRaises(Invalid):
                    await self.service.set_visibility(ADMIN, info.id, {"visibility": "private", "revision": bad})
                with self.assertRaises(Invalid):
                    await self.service.delete(ADMIN, info.id, {"revision": bad})
        self.assertEqual(await _stored(self.db, info.id), before)

    async def test_a_revision_ahead_of_the_set_is_stale_too(self):
        info = await self.service.import_set(ADMIN, sample_import())
        with self.assertRaises(StaleRevision):
            await self.service.update(ADMIN, info.id, sample_import(revision=99))

    async def test_a_solver_is_refused_before_the_revision_is_looked_at(self):
        info = await self.service.import_set(ADMIN, sample_import())
        for call in (
            self.service.publish(SOLVER, info.id, {"revision": "bad"}),
            self.service.delete(SOLVER, info.id, {"revision": 99}),
            self.service.update(SOLVER, info.id, sample_import(revision=99)),
        ):
            with self.assertRaises(Forbidden):
                await call

    async def test_a_missing_set_is_not_found_whatever_revision_is_sent(self):
        for call in (
            self.service.publish(ADMIN, 999, {"revision": 1}),
            self.service.set_visibility(ADMIN, 999, {"visibility": "private", "revision": 1}),
            self.service.delete(ADMIN, 999, {"revision": 1}),
            self.service.update(ADMIN, 999, sample_import(revision=1)),
        ):
            with self.assertRaises(NotFound):
                await call

    async def test_a_status_change_that_loses_the_race_with_a_delete_is_not_found(self):
        info = await self.service.import_set(ADMIN, sample_import())
        await self.repo.delete(info.id)
        with self.assertRaises(NotFound):
            await self.repo.set_status(info.id, "published", 1)
        with self.assertRaises(NotFound):
            await self.repo.set_visibility(info.id, "private")

    async def test_the_admin_reads_carry_the_revision_and_the_slugs(self):
        info = await self.service.import_set(ADMIN, sample_import())
        whole = await self.service.import_set(ADMIN, sample_import(subtopic=None))
        await self.service.publish(ADMIN, info.id)

        read, _, _ = await self.service.detail(ADMIN, info.id)
        self.assertEqual((read.revision, read.topic_slug, read.subtopic_slug), (2, "rag", "embeddings"))
        read, _, _ = await self.service.detail(ADMIN, whole.id)
        self.assertEqual((read.revision, read.topic_slug, read.subtopic_slug), (1, "rag", None))
        self.assertEqual({i.id: i.revision for i, _ in await self.service.list_all(ADMIN)}, {info.id: 2, whole.id: 1})


class UserServiceTest(AuthoringCase):
    def service_for(self, admins=("admin@example.com",)):
        return UserService(self.users, frozenset(admins))

    async def test_display_name_rules(self):
        users = self.service_for()
        who = Identity("solver@example.com")
        self.assertIsNone((await users.me(who)).display_name)
        self.assertEqual((await users.rename(who, "  Akshay  ")).display_name, "Akshay")
        self.assertEqual((await users.me(who)).display_name, "Akshay")
        for bad in ("", "   ", "x" * 61):
            with self.subTest(length=len(bad)):
                with self.assertRaises(Invalid):
                    await users.rename(who, bad)
        self.assertEqual((await users.rename(who, "x" * 60)).display_name, "x" * 60)
        self.assertEqual((await users.me(who)).display_name, "x" * 60)

    async def test_admin_role_comes_from_admin_emails(self):
        users = self.service_for(admins=("Boss@Example.com", "other@example.com"))
        self.assertEqual((await users.me(Identity("BOSS@example.com"))).role, "admin")
        self.assertEqual((await users.me(Identity("someone@example.com"))).role, "solver")
        self.assertEqual((await users.rename(Identity("boss@example.com"), "Boss")).role, "admin")

    async def test_stored_role_is_overridden_both_ways(self):
        await self.db.prepare("UPDATE users SET role = 'admin' WHERE email = ?").bind(ADMIN.email).run()
        self.assertEqual((await self.service_for(admins=()).me(Identity(ADMIN.email))).role, "solver")

    async def test_get_or_create_is_idempotent(self):
        await self.users.get_or_create("new@example.com")
        again = await self.users.get_or_create("new@example.com")
        self.assertEqual(again, User("new@example.com", None, "solver"))
        self.assertEqual((await self.rows("SELECT COUNT(*) AS n FROM users WHERE email = 'new@example.com'"))[0]["n"], 1)


class SqliteD1Test(AuthoringCase):
    async def test_batch_is_atomic(self):
        insert = "INSERT INTO topics (slug, name, created_at) VALUES (?, ?, 0)"
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.batch([
                self.db.prepare(insert).bind("a", "A"),
                self.db.prepare(insert).bind("b", "B"),
                self.db.prepare(insert).bind("a", "dup"),
            ])
        self.assertEqual(await self.rows("SELECT * FROM topics"), [])
        # The binding is still usable after a rollback, and a good batch commits.
        await self.db.batch([self.db.prepare(insert).bind("a", "A"), self.db.prepare(insert).bind("b", "B")])
        self.assertEqual(len(await self.rows("SELECT * FROM topics")), 2)

    async def test_run_outside_a_batch_autocommits(self):
        await self.db.prepare("INSERT INTO topics (slug, name, created_at) VALUES ('a', 'A', 0)").run()
        self.assertFalse(self.db._conn.in_transaction)

    async def test_foreign_keys_are_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.prepare(
                "INSERT INTO subtopics (topic_id, slug, name, created_at) VALUES (99, 's', 'S', 0)"
            ).run()

    async def test_first_and_all_shapes(self):
        self.assertIsNone(await self.db.prepare("SELECT * FROM topics").first())
        self.assertEqual((await self.db.prepare("SELECT * FROM topics").all()).results, [])
        row = await self.db.prepare("SELECT ? AS x").bind(5).first()
        self.assertEqual(row, {"x": 5})


if __name__ == "__main__":
    unittest.main()
