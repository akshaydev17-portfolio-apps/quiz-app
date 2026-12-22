"""Moving a set to another topic and subtopic, and the admin's list of topics (ADR 0018).

The repository and the service over SqliteD1, then the two routes through the API:
what a move creates and reuses, the number the set takes, what it leaves behind, the
revision it has to name, what it does to the questions' versions (none of them changes),
and that an attempt keeps the names it was started under.

Run:  python3 test/test_move.py
"""

from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "test"))

from helpers import FlakyConnection, fresh_db, sample_import  # noqa: E402
from test_api import ADMIN as ADMIN_ID, ALICE, BOB, ApiCase  # noqa: E402

from quiz_app.clock import FakeClock  # noqa: E402
from quiz_app.d1.authoring import D1QuizAuthoring  # noqa: E402
from quiz_app.d1.users import D1UserRepository  # noqa: E402
from quiz_app.errors import Conflict, Forbidden, Invalid, NotFound, StaleRevision  # noqa: E402
from quiz_app.models import Moved, SubtopicInfo, TopicInfo, User  # noqa: E402
from quiz_app.services.authoring import AuthoringService  # noqa: E402
from quiz_app.validation import QuizValidator, parse_placement  # noqa: E402

ADMIN = User("admin@example.com", "Admin", "admin")
SOLVER = User("solver@example.com", "Sol", "solver")
START = 1_700_000_000_000

RAG = {"slug": "rag", "name": "RAG"}
EMBEDDINGS = {"slug": "embeddings", "name": "Embeddings and vector space"}
RAFT = {"slug": "raft", "name": "Raft"}
LOGS = {"slug": "logs", "name": "Log replication"}


def to(topic: dict, subtopic: dict | None, revision: int | None = 1) -> dict:
    """A move's body. ``revision=None`` leaves the revision out."""
    return {"topic": topic, "subtopic": subtopic, **({} if revision is None else {"revision": revision})}


async def everything(db) -> dict:
    """Every row a move could touch, ids included: all topics, subtopics, sets, questions and options."""
    async def rows(sql):
        return (await db.prepare(sql).all()).results

    return {
        "topics": await rows("SELECT * FROM topics ORDER BY id"),
        "subtopics": await rows("SELECT * FROM subtopics ORDER BY id"),
        "sets": await rows("SELECT * FROM quiz_sets ORDER BY id"),
        "questions": await rows("SELECT * FROM questions ORDER BY id"),
        "options": await rows("SELECT * FROM options ORDER BY id"),
    }


class MoveCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = fresh_db()
        self.clock = FakeClock(START)
        self.repo = D1QuizAuthoring(self.db, self.clock)
        self.service = AuthoringService(self.repo, self.clock)
        await D1UserRepository(self.db, self.clock).get_or_create(ADMIN.email)

    async def rows(self, sql, *params):
        return (await self.db.prepare(sql).bind(*params).all()).results

    async def make(self, **overrides):
        return await self.service.import_set(ADMIN, sample_import(**overrides))

    async def move(self, info, topic, subtopic, revision: int | None = None):
        """Moves ``info`` at the revision it is at now, unless one is given."""
        if revision is None:
            revision = (await self.repo.get(info.id)).revision
        return await self.service.move(ADMIN, info.id, to(topic, subtopic, revision))

    async def names(self) -> dict:
        topics = {r["slug"]: r["name"] for r in await self.rows("SELECT slug, name FROM topics")}
        subtopics = {(r["topic"], r["slug"]): r["name"] for r in await self.rows(
            "SELECT t.slug AS topic, st.slug, st.name FROM subtopics st JOIN topics t ON t.id = st.topic_id")}
        return {"topics": topics, "subtopics": subtopics}


class WhereItGoesTest(MoveCase):
    """The topic and the subtopic are the caller's to choose: each an existing one or a new one."""

    async def test_a_new_topic_and_a_new_subtopic_are_created(self):
        info = await self.make()
        self.clock.advance(1000)

        after, moved = await self.move(info, RAFT, LOGS)

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=True, subtopic_created=True))
        self.assertEqual((after.topic_slug, after.topic_name), ("raft", "Raft"))
        self.assertEqual((after.subtopic_slug, after.subtopic_name), ("logs", "Log replication"))
        self.assertEqual((after.seq, after.revision, after.name), (1, 2, "Log replication · Set 1"))
        [row] = await self.rows("SELECT * FROM quiz_sets WHERE id = ?", info.id)
        [topic] = await self.rows("SELECT * FROM topics WHERE slug = 'raft'")
        [subtopic] = await self.rows("SELECT * FROM subtopics WHERE slug = 'logs'")
        self.assertEqual((row["topic_id"], row["subtopic_id"], row["updated_at"]), (topic["id"], subtopic["id"], START + 1000))
        self.assertEqual((subtopic["topic_id"], topic["created_at"], subtopic["created_at"]), (topic["id"], START + 1000, START + 1000))

    async def test_an_existing_topic_and_subtopic_are_reused_and_keep_their_names(self):
        there = await self.make(topic=RAFT, subtopic=LOGS)
        info = await self.make()
        before = await self.names()

        after, moved = await self.move(info, {"slug": "raft", "name": "Raft, respelled"},
                                       {"slug": "logs", "name": "Logs, respelled"})

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=False, subtopic_created=False))
        self.assertEqual((after.topic_name, after.subtopic_name), ("Raft", "Log replication"))
        self.assertEqual((after.topic_id, after.subtopic_id), (there.topic_id, there.subtopic_id))
        self.assertEqual(await self.names(), before)  # no row made, no name overwritten

    async def test_a_new_subtopic_under_an_existing_topic(self):
        info = await self.make()

        after, moved = await self.move(info, RAG, {"slug": "chunking", "name": "Chunking"})

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=False, subtopic_created=True))
        self.assertEqual((after.topic_id, after.topic_name, after.subtopic_name), (info.topic_id, "RAG", "Chunking"))
        self.assertEqual(len(await self.rows("SELECT id FROM topics")), 1)

    async def test_an_existing_subtopic_under_its_own_topic(self):
        there = await self.make(subtopic={"slug": "chunking", "name": "Chunking"})
        info = await self.make()

        after, moved = await self.move(info, RAG, {"slug": "chunking", "name": "anything"})

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=False, subtopic_created=False))
        self.assertEqual((after.subtopic_id, after.subtopic_name, after.seq), (there.subtopic_id, "Chunking", 2))

    async def test_no_subtopic_makes_it_a_whole_topic_set(self):
        info = await self.make()

        after, moved = await self.move(info, RAG, None)

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=False, subtopic_created=False))
        self.assertEqual((after.topic_name, after.subtopic_id, after.subtopic_name, after.name), ("RAG", None, None, "Set 1"))

    async def test_no_subtopic_under_a_new_topic(self):
        info = await self.make()

        after, moved = await self.move(info, RAFT, None)

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=True, subtopic_created=False))
        self.assertEqual((after.topic_name, after.subtopic_id), ("Raft", None))
        self.assertEqual(await self.rows("SELECT id FROM subtopics WHERE slug <> 'embeddings'"), [])

    async def test_a_whole_topic_set_can_be_given_a_subtopic(self):
        info = await self.make(subtopic=None)

        after, moved = await self.move(info, RAG, EMBEDDINGS)

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=False, subtopic_created=True))
        self.assertEqual(after.name, "Embeddings and vector space · Set 1")

    async def test_a_subtopic_slug_belongs_to_one_topic_so_another_topic_gets_its_own(self):
        info = await self.make()  # rag › embeddings

        after, moved = await self.move(info, RAFT, {"slug": "embeddings", "name": "Embeddings, in Raft"})

        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=True, subtopic_created=True))
        self.assertNotEqual(after.subtopic_id, info.subtopic_id)
        self.assertEqual((after.topic_name, after.subtopic_name), ("Raft", "Embeddings, in Raft"))
        self.assertEqual((await self.names())["subtopics"], {
            ("rag", "embeddings"): "Embeddings and vector space", ("raft", "embeddings"): "Embeddings, in Raft"})

    async def test_a_move_changes_where_the_set_is_and_nothing_else_of_it(self):
        info = await self.make(difficulty="hard", style="scenario", title="Kept", visibility="private")
        await self.service.publish(ADMIN, info.id)
        other = await self.make()
        before = await everything(self.db)
        self.clock.advance(1000)

        await self.move(info, RAFT, LOGS)

        after = await everything(self.db)
        self.assertEqual((after["questions"], after["options"]), (before["questions"], before["options"]))
        was, now = before["sets"][0], after["sets"][0]
        changed = {name for name in was if was[name] != now[name]}
        self.assertEqual(changed, {"topic_id", "subtopic_id", "revision", "updated_at"})  # seq 1 there as here
        self.assertEqual(after["sets"][1], before["sets"][1])
        self.assertEqual((await self.repo.get(other.id)).revision, 1)


class NumberingTest(MoveCase):
    """The moved set takes the next free number where it lands; what it leaves keeps its numbers (ADR 0016)."""

    async def test_it_takes_one_past_the_highest_number_in_the_group_it_joins(self):
        for _ in range(2):
            await self.make(topic=RAFT, subtopic=LOGS)
        info = await self.make()
        self.assertEqual(info.seq, 1)

        after, _ = await self.move(info, RAFT, LOGS)

        self.assertEqual((after.seq, after.name), (3, "Log replication · Set 3"))

    async def test_a_gap_in_the_destination_is_not_filled(self):
        there = [await self.make(topic=RAFT, subtopic=LOGS) for _ in range(3)]
        await self.service.delete(ADMIN, there[1].id)  # the group now holds 1 and 3
        info = await self.make()

        after, _ = await self.move(info, RAFT, LOGS)

        self.assertEqual(after.seq, 4)
        self.assertEqual([(await self.repo.get(s.id)).seq for s in (there[0], there[2])], [1, 3])

    async def test_a_number_vacated_at_the_top_of_the_destination_is_handed_out_again(self):
        there = [await self.make(topic=RAFT, subtopic=LOGS) for _ in range(3)]
        await self.service.delete(ADMIN, there[2].id)  # the group now holds 1 and 2
        info = await self.make()

        self.assertEqual((await self.move(info, RAFT, LOGS))[0].seq, 3)

    async def test_the_first_set_of_an_empty_group_is_set_1_whatever_number_it_had(self):
        for _ in range(3):
            info = await self.make()
        self.assertEqual(info.seq, 3)

        self.assertEqual((await self.move(info, RAFT, LOGS))[0].seq, 1)

    async def test_the_number_is_counted_among_sets_of_its_own_difficulty_and_style(self):
        for _ in range(2):
            await self.make(topic=RAFT, subtopic=LOGS, difficulty="hard")
        await self.make(topic=RAFT, subtopic=LOGS, style="scenario")
        await self.make(topic=RAFT, subtopic=None)                      # whole-topic: another group
        await self.make(topic=RAFT, subtopic={"slug": "elections", "name": "Elections"})
        plain = await self.make()
        hard = await self.make(difficulty="hard")

        self.assertEqual((await self.move(plain, RAFT, LOGS))[0].seq, 1)
        after, _ = await self.move(hard, RAFT, LOGS)
        self.assertEqual((after.seq, after.difficulty, after.name), (3, "hard", "Log replication · Hard · Set 3"))

    async def test_a_whole_topic_set_is_numbered_among_whole_topic_sets(self):
        await self.make(topic=RAFT, subtopic=LOGS)
        await self.make(topic=RAFT, subtopic=LOGS)
        await self.make(topic=RAFT, subtopic=None)
        info = await self.make()

        after, _ = await self.move(info, RAFT, None)

        self.assertEqual((after.seq, after.name), (2, "Set 2"))

    async def test_the_sets_left_behind_are_not_renumbered(self):
        first, second, third = [await self.make() for _ in range(3)]

        await self.move(second, RAFT, LOGS)

        self.assertEqual([(await self.repo.get(s.id)).seq for s in (first, third)], [1, 3])
        self.assertEqual((await self.make()).seq, 4)  # and the gap is not handed out

    async def test_moving_back_gives_a_new_number_not_the_old_one(self):
        first, second = [await self.make() for _ in range(2)]

        await self.move(first, RAFT, LOGS)
        back, moved = await self.move(first, RAG, EMBEDDINGS)

        self.assertEqual((back.seq, moved.moved, back.revision), (3, True, 3))
        self.assertEqual((await self.repo.get(second.id)).seq, 2)

    async def test_an_edit_after_a_move_numbers_the_set_in_its_new_topic(self):
        await self.make(topic=RAFT, subtopic=LOGS, difficulty="hard")
        info = await self.make()
        await self.move(info, RAFT, LOGS)

        edited = await self.service.update(ADMIN, info.id, sample_import(difficulty="hard"))

        self.assertEqual((edited.topic_name, edited.seq), ("Raft", 2))

    async def test_a_number_still_taken_is_a_conflict_and_nothing_is_written(self):
        info = await self.make()
        # The one way the index can still be violated: a rival row holding, in the
        # destination group, the very number this move takes. A trigger writes it inside
        # the move's own statement, so the error is the database's own.
        self.db.executescript(
            "CREATE TRIGGER rival_set AFTER UPDATE OF topic_id ON quiz_sets BEGIN "
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, created_by, created_at, updated_at) "
            "VALUES (NEW.topic_id, NEW.subtopic_id, NEW.difficulty, NEW.style, NEW.seq, NEW.created_by, 0, 0); END;"
        )
        before = await everything(self.db)

        with self.assertRaises(Conflict) as caught:
            await self.move(info, RAFT, LOGS)

        self.assertIn("nothing was moved", caught.exception.message)
        self.assertIsNone(caught.exception.code)  # not the stale-revision refusal
        self.assertEqual(await everything(self.db), before)  # not even the new topic


class LeftBehindTest(MoveCase):
    async def test_a_topic_and_a_subtopic_left_empty_stay(self):
        info = await self.make()

        await self.move(info, RAFT, LOGS)

        self.assertEqual((await self.names()), {
            "topics": {"rag": "RAG", "raft": "Raft"},
            "subtopics": {("rag", "embeddings"): "Embeddings and vector space", ("raft", "logs"): "Log replication"}})
        self.assertEqual(await self.service.topics(ADMIN), [
            TopicInfo("rag", "RAG", 0, (SubtopicInfo("embeddings", "Embeddings and vector space", 0),)),
            TopicInfo("raft", "Raft", 1, (SubtopicInfo("logs", "Log replication", 1),)),
        ])

    async def test_a_slug_left_empty_keeps_its_name_for_the_next_set_that_names_it(self):
        info = await self.make()
        await self.move(info, RAFT, LOGS)

        again = await self.make(topic={"slug": "rag", "name": "Retrieval, respelled"})

        self.assertEqual((again.topic_name, again.seq), ("RAG", 1))


class SamePlaceTest(MoveCase):
    """A move to where the set already is: accepted, the set keeps its number, and its
    revision goes up as it does for every accepted write (ADR 0018)."""

    async def test_it_keeps_its_number_and_raises_the_revision(self):
        first, second, third = [await self.make() for _ in range(3)]
        before = await everything(self.db)
        self.clock.advance(1000)

        after, moved = await self.move(second, RAG, EMBEDDINGS)

        self.assertEqual(moved, Moved(revision=2, moved=False, topic_created=False, subtopic_created=False))
        self.assertEqual((after.seq, after.revision, after.name), (2, 2, "Embeddings and vector space · Set 2"))
        now = await everything(self.db)
        self.assertEqual(now["sets"][1], {**before["sets"][1], "revision": 2, "updated_at": START + 1000})
        self.assertEqual({**now, "sets": None}, {**before, "sets": None})
        self.assertEqual([now["sets"][0], now["sets"][2]], [before["sets"][0], before["sets"][2]])

    async def test_a_whole_topic_set_moved_to_its_own_topic_with_no_subtopic_stays_put(self):
        await self.make(subtopic=None)
        info = await self.make(subtopic=None)

        after, moved = await self.move(info, RAG, None)

        self.assertEqual((moved.moved, after.seq, after.revision), (False, 2, 2))

    async def test_another_spelling_of_the_names_is_still_the_same_place_and_renames_nothing(self):
        info = await self.make()
        before = await self.names()

        after, moved = await self.move(info, {"slug": "rag", "name": "Retrieval"}, {"slug": "embeddings", "name": "Vectors"})

        self.assertEqual((moved.moved, after.topic_name, after.subtopic_name), (False, "RAG", "Embeddings and vector space"))
        self.assertEqual(await self.names(), before)

    async def test_it_is_checked_against_the_revision_like_any_other_move(self):
        info = await self.make()
        await self.service.publish(ADMIN, info.id)  # now at 2

        with self.assertRaises(StaleRevision):
            await self.move(info, RAG, EMBEDDINGS, revision=1)

        self.assertEqual((await self.repo.get(info.id)).revision, 2)


class RevisionTest(MoveCase):
    """A move is a write to the whole set: it names the revision it read, and raises it (ADR 0015)."""

    async def test_a_move_that_read_an_older_revision_is_refused_and_nothing_is_written(self):
        info = await self.make()
        await self.service.update(ADMIN, info.id, sample_import(title="Edited meanwhile"))  # now at 2
        before = await everything(self.db)

        with self.assertRaises(StaleRevision) as caught:
            await self.move(info, RAFT, LOGS, revision=1)

        self.assertEqual(caught.exception.code, "stale_revision")
        self.assertIn("since revision 1 of it was read, so nothing was saved", caught.exception.message)
        self.assertEqual(await everything(self.db), before)  # no topic, no subtopic, and the set where it was

    async def test_a_revision_ahead_of_the_set_is_stale_too(self):
        info = await self.make()
        before = await everything(self.db)

        with self.assertRaises(StaleRevision):
            await self.move(info, RAFT, LOGS, revision=2)

        self.assertEqual(await everything(self.db), before)

    async def test_two_moves_that_read_the_same_revision_cannot_both_land(self):
        info = await self.make()
        raft = QuizValidator.parse(sample_import(topic=RAFT, subtopic=LOGS))

        first = await self.repo.move(info.id, raft.topic, raft.subtopic, START, 1)
        with self.assertRaises(StaleRevision):
            await self.repo.move(info.id, ("paxos", "Paxos"), None, START, 1)

        self.assertEqual((first.revision, (await self.repo.get(info.id)).topic_slug), (2, "raft"))
        self.assertEqual(await self.rows("SELECT id FROM topics WHERE slug = 'paxos'"), [])

    async def test_the_revision_is_required(self):
        info = await self.make()
        before = await everything(self.db)

        for body in (to(RAFT, LOGS, revision=None), {**to(RAFT, LOGS), "revision": None}):
            with self.assertRaises(Invalid) as caught:
                await self.service.move(ADMIN, info.id, body)
            self.assertEqual(caught.exception.message, "revision is required: the set's revision as it was last read")

        self.assertEqual(await everything(self.db), before)

    async def test_a_revision_must_be_a_positive_whole_number(self):
        info = await self.make()
        for bad in (0, -1, 1.5, 1.0, "1", True, [1]):
            with self.subTest(revision=bad), self.assertRaises(Invalid) as caught:
                await self.service.move(ADMIN, info.id, {**to(RAFT, LOGS), "revision": bad})
            self.assertEqual(caught.exception.message, "revision must be a positive whole number")
        self.assertEqual((await self.repo.get(info.id)).topic_slug, "rag")

    async def test_every_move_raises_the_revision_by_one_and_reports_the_one_it_made(self):
        info = await self.make()

        revisions = [(await self.move(info, *place))[0].revision
                     for place in ((RAFT, LOGS), (RAFT, None), (RAFT, None), (RAG, EMBEDDINGS))]

        self.assertEqual(revisions, [2, 3, 4, 5])
        self.assertEqual((await self.repo.get(info.id)).revision, 5)

    async def test_a_move_refuses_an_editor_that_read_the_set_before_it(self):
        info = await self.make()
        await self.move(info, RAFT, LOGS)

        with self.assertRaises(StaleRevision):
            await self.service.update(ADMIN, info.id, sample_import(title="From an editor opened before the move", revision=1))


class RefusalTest(MoveCase):
    async def test_a_body_that_does_not_say_where_is_invalid_and_nothing_is_written(self):
        info = await self.make()
        before = await everything(self.db)
        cases = [
            ({"subtopic": None, "revision": 1}, "topic is required"),
            ({"topic": None, "subtopic": None, "revision": 1}, "topic is required"),
            ({"topic": "raft", "subtopic": None, "revision": 1}, "topic must be an object with slug and name"),
            (to({"slug": "Raft", "name": "Raft"}, None), "topic slug must be lowercase letters, digits and hyphens"),
            (to({"slug": "raft consensus", "name": "Raft"}, None), "topic slug must be lowercase letters, digits and hyphens"),
            (to({"slug": "raft", "name": "  "}, None), "topic name must not be empty"),
            (to({"slug": "raft"}, None), "topic name must not be empty"),
            (to(RAFT, {"slug": "-logs", "name": "Logs"}), "subtopic slug must be lowercase letters, digits and hyphens"),
            (to(RAFT, {"slug": "logs", "name": ""}), "subtopic name must not be empty"),
            (to(RAFT, "logs"), "subtopic must be an object with slug and name"),
            ({"topic": RAFT, "revision": 1},
             "subtopic is required: an object with slug and name, or null for a set that spans the whole topic"),
            ({"revision": 1}, "topic is required; subtopic is required: an object with slug and name, or null for a set "
                              "that spans the whole topic"),
            (to({"slug": "", "name": ""}, {"slug": 1, "name": 2}),
             "topic slug must be lowercase letters, digits and hyphens; topic name must not be empty; "
             "subtopic slug must be lowercase letters, digits and hyphens; subtopic name must not be empty"),
            (None, "request body must be a JSON object"),
            ([RAFT], "request body must be a JSON object"),
        ]
        for body, message in cases:
            with self.subTest(body=body), self.assertRaises(Invalid) as caught:
                await self.service.move(ADMIN, info.id, body)
            self.assertEqual(caught.exception.message, message)
        self.assertEqual(await everything(self.db), before)

    async def test_names_are_trimmed_as_an_import_trims_them(self):
        self.assertEqual(parse_placement(to({"slug": "raft", "name": " Raft "}, {"slug": "logs", "name": "\tLogs\n"})),
                         (("raft", "Raft"), ("logs", "Logs")))
        self.assertEqual(parse_placement(to(RAFT, None)), (("raft", "Raft"), None))

    async def test_a_solver_is_refused_before_the_body_is_looked_at_and_nothing_is_written(self):
        info = await self.make()
        before = await everything(self.db)

        for body in (to(RAFT, LOGS), {"nonsense": True}, None):
            with self.assertRaises(Forbidden):
                await self.service.move(SOLVER, info.id, body)
        with self.assertRaises(Forbidden):
            await self.service.topics(SOLVER)

        self.assertEqual(await everything(self.db), before)

    async def test_a_missing_set_is_not_found_and_no_topic_is_made_for_it(self):
        await self.make()
        before = await everything(self.db)

        with self.assertRaises(NotFound):
            await self.service.move(ADMIN, 999, to(RAFT, LOGS))

        self.assertEqual(await everything(self.db), before)

    async def test_a_move_that_loses_the_race_with_a_delete_is_not_found_and_makes_no_topic(self):
        info = await self.make()
        await self.repo.delete(info.id)

        with self.assertRaises(NotFound):
            await self.repo.move(info.id, ("raft", "Raft"), ("logs", "Log replication"), START, 1)

        self.assertEqual(await self.names(), {"topics": {"rag": "RAG"},
                                              "subtopics": {("rag", "embeddings"): "Embeddings and vector space"}})


class AtomicMoveTest(unittest.IsolatedAsyncioTestCase):
    """A move commits whole or not at all: the revision, the new topic and subtopic, and the set's place."""

    async def test_a_failure_at_any_statement_leaves_everything_exactly_as_it_was(self):
        clock = FakeClock(START)
        fail_at = 0
        while True:
            fail_at += 1
            conn = sqlite3.connect(":memory:", factory=FlakyConnection)
            self.addCleanup(conn.close)
            db = fresh_db(conn)
            await D1UserRepository(db, clock).get_or_create(ADMIN.email)
            repo = D1QuizAuthoring(db, clock)
            set_id = await repo.create_set(QuizValidator.parse(sample_import()), ADMIN.email, START)
            before = await everything(db)

            conn.arm(fail_at)
            try:
                moved = await repo.move(set_id, ("raft", "Raft"), ("logs", "Log replication"), START + 1000, 1)
            except RuntimeError:
                conn.disarm()
                with self.subTest(failed_statement=fail_at):
                    self.assertEqual(await everything(db), before)
                continue
            conn.disarm()
            break

        # The walk reached past the last statement: the guard, the topic, the subtopic, the move.
        self.assertEqual(fail_at, 5)
        self.assertEqual(moved, Moved(revision=2, moved=True, topic_created=True, subtopic_created=True))
        self.assertEqual((await repo.get(set_id)).topic_slug, "raft")


class TopicsTest(MoveCase):
    async def test_every_topic_and_subtopic_is_listed_with_its_slug_and_how_many_sets_it_holds(self):
        draft = await self.make()                                            # rag › embeddings, a draft
        live = await self.make()
        await self.service.publish(ADMIN, live.id)
        gone = await self.make(subtopic={"slug": "chunking", "name": "Chunking"})
        await self.service.archive(ADMIN, gone.id)
        await self.make(subtopic=None, visibility="private")                  # rag, whole-topic
        await self.make(topic=RAFT, subtopic=None)
        self.assertEqual(draft.status, "draft")

        self.assertEqual(await self.service.topics(ADMIN), [
            TopicInfo("rag", "RAG", 4, (
                SubtopicInfo("embeddings", "Embeddings and vector space", 2), SubtopicInfo("chunking", "Chunking", 1))),
            TopicInfo("raft", "Raft", 1, ()),
        ])

    async def test_an_app_with_no_set_has_no_topic(self):
        self.assertEqual(await self.service.topics(ADMIN), [])

    async def test_topics_and_subtopics_come_in_display_order(self):
        await self.make(topic=RAFT, subtopic=LOGS)
        await self.make(topic=RAFT, subtopic={"slug": "elections", "name": "Elections"})
        await self.make()
        await self.db.prepare("UPDATE topics SET position = 1 WHERE slug = 'raft'").run()
        await self.db.prepare("UPDATE subtopics SET position = 1 WHERE slug = 'logs'").run()

        listed = await self.service.topics(ADMIN)

        self.assertEqual([t.slug for t in listed], ["rag", "raft"])
        self.assertEqual([s.slug for s in listed[1].subtopics], ["elections", "logs"])


def _cards(topics: dict) -> dict[int, tuple]:
    return {card["id"]: (topic["name"], group["subtopic"] and group["subtopic"]["name"], card["name"])
            for topic in topics["topics"] for group in topic["groups"] for card in group["sets"]}


class MoveApiTest(ApiCase):
    """``POST /admin/sets/{id}/topic`` and ``GET /admin/topics`` on the wire."""

    async def test_a_move_answers_with_where_the_set_is_now(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)

        answer = await self.ok("POST", f"/admin/sets/{made['id']}/topic", to(RAFT, LOGS), ADMIN_ID)

        self.assertEqual(answer, {
            "id": made["id"], "name": "Log replication · Set 1", "revision": 2,
            "topic": "Raft", "topic_slug": "raft", "subtopic": "Log replication", "subtopic_slug": "logs", "seq": 1,
            "moved": True, "topic_created": True, "subtopic_created": True})
        detail = await self.ok("GET", f"/admin/sets/{made['id']}", ident=ADMIN_ID)
        self.assertEqual({name: detail[name] for name in answer if name in detail},
                         {name: value for name, value in answer.items() if name in detail})
        [listed] = (await self.ok("GET", "/admin/sets", ident=ADMIN_ID))["sets"]
        self.assertEqual((listed["topic"], listed["subtopic"], listed["revision"]), ("Raft", "Log replication", 2))

    async def test_a_move_to_no_subtopic_and_one_to_the_same_place(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)
        path = f"/admin/sets/{made['id']}/topic"

        whole = await self.ok("POST", path, to(RAG, None), ADMIN_ID)
        again = await self.ok("POST", path, to({"slug": "rag", "name": "another spelling"}, None, revision=2), ADMIN_ID)

        self.assertEqual((whole["topic"], whole["subtopic"], whole["subtopic_slug"], whole["name"], whole["moved"]),
                         ("RAG", None, None, "Set 1", True))
        self.assertEqual(again, {**whole, "revision": 3, "moved": False})

    async def test_a_stale_move_is_409_with_the_code_and_writes_nothing(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)
        await self.ok("POST", f"/admin/sets/{made['id']}/publish", None, ADMIN_ID)  # now at 2
        before = await everything(self.db)

        status, body = await self.call("POST", f"/admin/sets/{made['id']}/topic", to(RAFT, LOGS, revision=1), ADMIN_ID)

        self.assertEqual((status, body["code"]), (409, "stale_revision"))
        self.assertEqual(await everything(self.db), before)
        self.assertEqual([t["slug"] for t in (await self.ok("GET", "/admin/topics", ident=ADMIN_ID))["topics"]], ["rag"])

    async def test_what_a_move_refuses(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)
        path = f"/admin/sets/{made['id']}/topic"
        before = await everything(self.db)

        self.assertEqual(await self.call("POST", path, to(RAFT, LOGS, revision=None), ADMIN_ID),
                         (422, {"error": "revision is required: the set's revision as it was last read"}))
        self.assertEqual(await self.call("POST", path, {"topic": RAFT, "revision": 1}, ADMIN_ID), (422, {
            "error": "subtopic is required: an object with slug and name, or null for a set that spans the whole topic"}))
        self.assertEqual((await self.call("POST", path, None, ADMIN_ID))[0], 422)
        self.assertEqual(await self.call("POST", "/admin/sets/999/topic", to(RAFT, LOGS), ADMIN_ID),
                         (404, {"error": "quiz set not found"}))
        for method in ("GET", "PUT", "PATCH", "DELETE"):  # the route is a POST and nothing else
            self.assertEqual(await self.call(method, path, to(RAFT, LOGS), ADMIN_ID), (404, {"error": "not found"}), method)
        self.assertEqual(await everything(self.db), before)

    async def test_someone_who_is_not_an_admin_can_neither_move_a_set_nor_list_the_topics(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)
        before = await everything(self.db)

        for method, path, body in (("POST", f"/admin/sets/{made['id']}/topic", to(RAFT, LOGS)),
                                   ("POST", f"/admin/sets/{made['id']}/topic", None),
                                   ("GET", "/admin/topics", None)):
            self.assertEqual(await self.call(method, path, body, ALICE), (403, {"error": "admin only"}), path)
            self.assertEqual(await self.call(method, path, body, None), (401, {"error": "sign-in required"}), path)

        self.assertEqual(await everything(self.db), before)

    async def test_the_topics_read_gives_slugs_names_and_counts(self):
        await self.publish()
        await self.ok("POST", "/admin/sets", sample_import(subtopic=None), ADMIN_ID, 201)
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201)
        await self.ok("POST", f"/admin/sets/{made['id']}/topic", to(RAFT, LOGS), ADMIN_ID)

        self.assertEqual(await self.ok("GET", "/admin/topics", ident=ADMIN_ID), {"topics": [
            {"slug": "rag", "name": "RAG", "set_count": 2, "subtopics": [
                {"slug": "embeddings", "name": "Embeddings and vector space", "set_count": 1}]},
            {"slug": "raft", "name": "Raft", "set_count": 1, "subtopics": [
                {"slug": "logs", "name": "Log replication", "set_count": 1}]},
        ]})
        self.assertEqual((await self.call("POST", "/admin/topics", {"slug": "x", "name": "X"}, ADMIN_ID))[0], 404)

    async def test_a_published_set_shows_under_its_new_topic_to_solvers_and_to_visitors(self):
        sid = await self.publish()
        self.assertEqual(_cards(await self.ok("GET", "/topics"))[sid], ("RAG", "Embeddings and vector space", "Embeddings and vector space · Set 1"))

        await self.ok("POST", f"/admin/sets/{sid}/topic", to(RAFT, None, revision=2), ADMIN_ID)

        for catalogue in (await self.ok("GET", "/topics"), (await self.api.handle("GET", "/quiz/api/public/topics", None, None))[1]):
            self.assertEqual(_cards(catalogue), {sid: ("Raft", None, "Set 1")})  # and RAG, left empty, is not listed
        view = (await self.api.handle("GET", f"/quiz/api/public/sets/{sid}", None, None))[1]
        self.assertEqual((view["set"]["topic"], view["set"]["subtopic"]), ("Raft", None))


class AttemptsKeepTheirNamesTest(ApiCase):
    """A move must not rewrite history: an attempt shows the topic, subtopic and name the
    quiz had when it was started (ADR 0005)."""

    async def test_open_and_finished_attempts_keep_what_they_were_started_under(self):
        sid = await self.publish()
        finished = (await self.start(sid, ALICE))["attempt"]["id"]
        await self.ok("POST", f"/attempts/{finished}/submit", None, ALICE)
        open_ = (await self.start(sid, BOB))["attempt"]["id"]
        attempts = lambda: self.db.prepare("SELECT * FROM attempts ORDER BY id").all()  # noqa: E731
        papers = lambda: self.db.prepare("SELECT * FROM attempt_questions ORDER BY id").all()  # noqa: E731
        rows_before, papers_before = (await attempts()).results, (await papers()).results
        results_before = await self.ok("GET", f"/attempts/{finished}/results", ident=ALICE)
        session_before = await self.ok("GET", f"/attempts/{open_}", ident=BOB)

        moved = await self.ok("POST", f"/admin/sets/{sid}/topic", to(RAFT, LOGS, revision=2), ADMIN_ID)
        self.assertEqual((moved["topic"], moved["subtopic"], moved["name"]), ("Raft", "Log replication", "Log replication · Set 1"))

        # Not a column of either attempt changed, nor a row of either paper.
        self.assertEqual((await attempts()).results, rows_before)
        self.assertEqual((await papers()).results, papers_before)
        self.assertEqual({(r["topic_name"], r["subtopic_name"], r["set_id"]) for r in rows_before},
                         {("RAG", "Embeddings and vector space", sid)})
        # What each solver is shown is what it was: results, the open session, history.
        self.assertEqual(await self.ok("GET", f"/attempts/{finished}/results", ident=ALICE), results_before)
        self.assertEqual(results_before["set"]["topic"], "RAG")
        session = await self.ok("GET", f"/attempts/{open_}", ident=BOB)
        self.assertEqual(session["set"], {"name": "Embeddings and vector space · Set 1", "topic": "RAG",
                                          "subtopic": "Embeddings and vector space"})
        self.assertEqual({**session, "server_now": None}, {**session_before, "server_now": None})
        [past] = (await self.ok("GET", "/attempts", ident=ALICE))["attempts"]
        self.assertEqual((past["topic"], past["name"], past["set_id"]), ("RAG", "Embeddings and vector space · Set 1", sid))
        # The open attempt still submits, against its own paper, and keeps its names.
        await self.ok("POST", f"/attempts/{open_}/submit", None, BOB)
        self.assertEqual((await self.ok("GET", f"/attempts/{open_}/results", ident=BOB))["set"]["topic"], "RAG")

    async def test_an_attempt_started_after_the_move_carries_the_new_names(self):
        sid = await self.publish()
        before = (await self.start(sid, ALICE))["attempt"]["id"]
        await self.ok("POST", f"/attempts/{before}/submit", None, ALICE)
        await self.ok("POST", f"/admin/sets/{sid}/topic", to(RAFT, LOGS, revision=2), ADMIN_ID)

        after = await self.start(sid, ALICE)

        self.assertEqual(after["set"], {"name": "Log replication · Set 1", "topic": "Raft", "subtopic": "Log replication"})
        history = {a["id"]: a["topic"] for a in (await self.ok("GET", "/attempts", ident=ALICE))["attempts"]}
        self.assertEqual(history, {before: "RAG", after["attempt"]["id"]: "Raft"})

    async def test_the_attempt_count_follows_the_set_to_its_new_topic(self):
        sid = await self.publish()
        await self.start(sid, ALICE)

        await self.ok("POST", f"/admin/sets/{sid}/topic", to(RAFT, None, revision=2), ADMIN_ID)

        self.assertEqual((await self.ok("GET", f"/admin/sets/{sid}", ident=ADMIN_ID))["attempt_count"], 1)


class QuestionVersionsTest(ApiCase):
    """A move is a change to the whole quiz (ADR 0024): it is checked against the set's
    revision and raises it, and it writes no question, so no question's version changes."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sid = (await self.ok("POST", "/admin/sets", sample_import(), ADMIN_ID, 201))["id"]
        self.path = f"/admin/sets/{self.sid}"

    async def read(self) -> dict:
        return await self.ok("GET", self.path, ident=ADMIN_ID)

    def edit_of(self, read: dict, position: int, prompt: str) -> dict:
        """A save of one question as ``read`` showed it, with a new prompt."""
        return {"questions": [{"position": position, "version": read["question_versions"][position - 1],
                               "question": {**read["questions"][position - 1], "prompt": prompt}}]}

    async def test_a_move_changes_no_questions_version(self):
        first = await self.read()
        await self.ok("PATCH", self.path, self.edit_of(first, 2, "Second, reworded"), ADMIN_ID)  # set at 2, question 2 at 2
        before = await self.read()
        self.assertEqual((before["revision"], before["question_versions"]), (2, [1, 2, 1]))
        rows = (await self.db.prepare("SELECT * FROM questions ORDER BY id").all()).results

        moved = await self.ok("POST", f"{self.path}/topic", to(RAFT, LOGS, revision=2), ADMIN_ID)

        after = await self.read()
        self.assertEqual((moved["revision"], after["revision"], after["topic"]), (3, 3, "Raft"))
        self.assertEqual(after["question_versions"], [1, 2, 1])  # none took the new revision
        self.assertEqual(after["questions"], before["questions"])
        self.assertEqual((await self.db.prepare("SELECT * FROM questions ORDER BY id").all()).results, rows)

    async def test_a_move_to_the_same_place_changes_no_version_either(self):
        await self.ok("POST", f"{self.path}/topic", to(RAG, EMBEDDINGS), ADMIN_ID)

        after = await self.read()
        self.assertEqual((after["revision"], after["question_versions"]), (2, [1, 1, 1]))

    async def test_a_question_save_read_before_a_move_still_lands_after_it(self):
        """The question was not written or moved within its set, so its version is the one read."""
        read = await self.read()
        await self.ok("POST", f"{self.path}/topic", to(RAFT, LOGS), ADMIN_ID)  # set at 2

        saved = await self.ok("PATCH", self.path, self.edit_of(read, 3, "Third, reworded"), ADMIN_ID)

        self.assertEqual((saved["revision"], saved["questions"]), (3, [{"position": 3, "version": 3}]))
        after = await self.read()
        self.assertEqual((after["topic"], after["subtopic"], after["seq"]), ("Raft", "Log replication", 1))  # the move stands
        self.assertEqual((after["questions"][2]["prompt"], after["question_versions"]), ("Third, reworded", [1, 1, 3]))

    async def test_a_move_read_before_a_question_save_is_refused_and_makes_no_topic(self):
        """A per-question save raises the set's revision, so a whole-quiz change from an older read is stale."""
        read = await self.read()
        await self.ok("PATCH", self.path, self.edit_of(read, 1, "First, reworded"), ADMIN_ID)  # set at 2
        before = await everything(self.db)

        status, body = await self.call("POST", f"{self.path}/topic", to(RAFT, LOGS, revision=read["revision"]), ADMIN_ID)

        self.assertEqual((status, body["code"]), (409, "stale_revision"))
        self.assertEqual(await everything(self.db), before)
        again = await self.read()
        moved = await self.ok("POST", f"{self.path}/topic", to(RAFT, LOGS, revision=again["revision"]), ADMIN_ID)
        self.assertEqual((moved["revision"], (await self.read())["question_versions"]), (3, [2, 1, 1]))

    async def test_a_whole_quiz_change_read_before_a_move_is_refused(self):
        read = await self.read()
        await self.ok("POST", f"{self.path}/topic", to(RAFT, LOGS), ADMIN_ID)  # set at 2
        before = await everything(self.db)

        for body in ({"revision": read["revision"], "settings": {"title": "Renamed from an older read"}},
                     {"revision": read["revision"], "delete": [1]},
                     {"revision": read["revision"], "add": [{"question": read["questions"][0]}]}):
            status, answer = await self.call("PATCH", self.path, body, ADMIN_ID)
            self.assertEqual((status, answer["code"]), (409, "stale_revision"), body)

        self.assertEqual(await everything(self.db), before)

    async def test_a_whole_set_edit_after_a_move_restamps_the_questions_and_keeps_the_topic(self):
        await self.ok("POST", f"{self.path}/topic", to(RAFT, LOGS), ADMIN_ID)  # set at 2

        await self.ok("PUT", self.path, sample_import(revision=2), ADMIN_ID)  # names RAG; an edit moves no set

        after = await self.read()
        self.assertEqual((after["revision"], after["question_versions"], after["topic"]), (3, [3, 3, 3], "Raft"))


if __name__ == "__main__":
    unittest.main()
