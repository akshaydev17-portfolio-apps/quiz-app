"""D1-backed authoring: create (import), edit, save (only what changed), status and
visibility changes, a move to another topic and subtopic, clone, and the admin's lists of
sets and of topics."""

from __future__ import annotations

from ..clock import Clock
from ..errors import Conflict, NotFound, StaleQuestions, StaleRevision
from ..models import Moved, QuizSetInfo, SubtopicInfo, TopicInfo
from ..ports import QuizAuthoring
from ..set_changes import SetChange
from ..validation import QuestionImport, SetImport
from ._rows import (
    QUIZ_SET_COLUMNS,
    QUIZ_SET_FROM,
    QUIZ_SET_SELECT,
    key_points_from_json,
    key_points_to_json,
    quiz_set_from_row,
)

_NEXT_SEQ = (
    "SELECT COALESCE(MAX(seq), 0) + 1 AS seq FROM quiz_sets "
    "WHERE topic_id = ? AND COALESCE(subtopic_id, 0) = COALESCE(?, 0) "
    "AND COALESCE(difficulty, '') = COALESCE(?, '') AND style = ?"
)

#: The index that keeps "Set N" unique within a (topic, subtopic, difficulty, style) group.
_SEQ_INDEX = "uq_quiz_sets_bucket_seq"

# The revision guard and the raise, in one assignment (ADR 0015). Binds: the revision
# the caller read, twice.
#
# With none sent (NULL) the revision goes up by one. With one sent it goes up only if
# the set is still at it; otherwise the CASE has no branch and yields NULL, which the
# column's NOT NULL refuses, so the statement fails and takes its whole batch with it.
# The check is therefore made by the write itself, not by a read before it: of two
# writers who read the same revision, whichever runs second finds it already raised.
_RAISE_REVISION = "revision = CASE WHEN ? IS NULL OR revision = ? THEN revision + 1 END"

#: What the database says when that assignment refuses a stale write: sqlite3 raises
#: IntegrityError with this text, and D1 raises its own error with the same text in it.
_STALE = "NOT NULL constraint failed: quiz_sets.revision"


def _is_stale(error: Exception, revision: int | None) -> bool:
    return revision is not None and _STALE in str(error)


# A question's version is the revision of its set at the write that last wrote or moved
# the question (ADR 0024). Each write below raises the set's revision in its first
# statement, so a later statement of the same batch reads the new one here.
_STAMP = "(SELECT revision FROM quiz_sets WHERE id = questions.set_id)"

# A save's guard for one question it replaces. Binds: the question's position and the
# version the caller read for it, then the set id.
#
# It is the revision guard's trick, pointed at a question: when the set has a question
# at that position and that version, the set row is left as it is; when it has not (the
# question was written since, has moved, or is gone), the CASE yields NULL, NOT NULL
# refuses it, and the whole batch is rolled back. It runs after the statement that raised
# the revision, so what it leaves alone is the raised one.
_QUESTION_UNCHANGED = (
    "UPDATE quiz_sets SET revision = CASE WHEN EXISTS ("
    "SELECT 1 FROM questions q WHERE q.set_id = quiz_sets.id AND q.position = ? AND q.version = ?"
    ") THEN revision END WHERE id = ?"
)

_ADD_QUESTION = (
    "INSERT INTO questions "
    "(set_id, position, prompt, explanation, points, kind, model_answer, key_points, version) "
    "SELECT id, ?, ?, ?, ?, ?, ?, ?, revision FROM quiz_sets WHERE id = ?"
)
_ADD_OPTION = (
    "INSERT INTO options (question_id, position, body, is_correct) "
    "SELECT q.id, ?, ?, ? FROM questions q WHERE q.set_id = ? AND q.position = ?"
)


# An edit's write to the set row. Binds: difficulty, style, difficulty, style, then the
# assigned columns in order, the revision the caller read (twice), the time, then the
# set id. Returns the revision it raised the set to, or no row when the set is gone.
#
# `seq` is decided here, in the statement that changes the group, so no other write can
# land between reading the group's highest number and taking the next one (ADR 0016).
# Every right-hand side reads the row as it was before this statement, so the CASE
# compares the set's current difficulty and style with the new ones: unchanged, it keeps
# its number; changed, it takes one past the highest in the group it is joining, within
# its own topic and subtopic. The sets it leaves are not renumbered.
_UPDATE_SET = (
    "UPDATE quiz_sets SET "
    "seq = CASE WHEN COALESCE(difficulty, '') = COALESCE(?, '') AND style = ? THEN seq "
    "ELSE (SELECT COALESCE(MAX(g.seq), 0) + 1 FROM quiz_sets g "
    "WHERE g.topic_id = quiz_sets.topic_id "
    "AND COALESCE(g.subtopic_id, 0) = COALESCE(quiz_sets.subtopic_id, 0) "
    "AND COALESCE(g.difficulty, '') = COALESCE(?, '') AND g.style = ?) END, "
    "difficulty = ?, style = ?, title = ?, description = ?, "
    "time_limit_minutes = ?, scoring_policy = ?, shuffle_questions = ?, shuffle_options = ?, "
    "reveal_answers = ?, max_attempts = ?, visibility = COALESCE(?, visibility), "
    f"{_RAISE_REVISION}, updated_at = ? WHERE id = ? RETURNING revision"
)


# A move to another topic and subtopic (ADR 0018) is one batch of these, in this order.
#
# The guard, as in a delete: a move that names a revision the set has left fails here,
# before a topic has been made or the set touched. It returns where the set was, read
# inside the batch, so the caller can tell a move from a set that was already there.
_MOVE_GUARD = (
    f"UPDATE quiz_sets SET {_RAISE_REVISION}, updated_at = ? WHERE id = ? "
    "RETURNING revision, topic_id, subtopic_id, seq"
)

# The topic and the subtopic, found by slug or made, as an import does: a slug the app
# has keeps the name it has. Each selects from the set's own row, so a move of a set
# deleted in the meantime makes nothing. RETURNING gives a row only when one was made.
_MOVE_TOPIC = (
    "INSERT INTO topics (slug, name, created_at) SELECT ?, ?, ? FROM quiz_sets WHERE id = ? "
    "ON CONFLICT(slug) DO NOTHING RETURNING id"
)
_MOVE_SUBTOPIC = (
    "INSERT INTO subtopics (topic_id, slug, name, created_at) "
    "SELECT t.id, ?, ?, ? FROM topics t JOIN quiz_sets s ON s.id = ? WHERE t.slug = ? "
    "ON CONFLICT(topic_id, slug) DO NOTHING RETURNING id"
)

# The move itself. Binds: the subtopic's slug (NULL for none, which matches no row and
# so leaves subtopic_id NULL), the topic's slug, the set id.
#
# `seq` is decided here, in the statement that changes the group, as an edit decides it
# (ADR 0016): the set takes one past the highest number in the group it joins, which is
# the destination topic and subtopic with the set's own difficulty and style. Every
# right-hand side reads the row as it was before this statement, so the CASE compares
# where the set is with where it is going: already there, it keeps its number. The sets
# it leaves are not renumbered.
_MOVE_SET = (
    "UPDATE quiz_sets SET topic_id = d.topic_id, subtopic_id = d.subtopic_id, "
    "seq = CASE WHEN quiz_sets.topic_id = d.topic_id "
    "AND COALESCE(quiz_sets.subtopic_id, 0) = COALESCE(d.subtopic_id, 0) THEN quiz_sets.seq "
    "ELSE (SELECT COALESCE(MAX(g.seq), 0) + 1 FROM quiz_sets g "
    "WHERE g.topic_id = d.topic_id AND COALESCE(g.subtopic_id, 0) = COALESCE(d.subtopic_id, 0) "
    "AND COALESCE(g.difficulty, '') = COALESCE(quiz_sets.difficulty, '') AND g.style = quiz_sets.style) END "
    "FROM (SELECT t.id AS topic_id, st.id AS subtopic_id FROM topics t "
    "LEFT JOIN subtopics st ON st.topic_id = t.id AND st.slug = ? WHERE t.slug = ?) AS d "
    "WHERE quiz_sets.id = ? RETURNING topic_id, subtopic_id, seq"
)

# Every topic and subtopic there is, with how many sets each holds in any status. The
# rows come from topics and subtopics and the sets are counted in correlated subqueries,
# so one that no set is under is still listed, with 0: its slug stays taken. One row per
# topic (subtopic columns NULL) and one per subtopic.
_TOPICS = (
    "SELECT t.id AS topic_id, t.slug AS topic_slug, t.name AS topic_name, "
    "NULL AS subtopic_id, NULL AS subtopic_slug, NULL AS subtopic_name, "
    "(SELECT COUNT(*) FROM quiz_sets s WHERE s.topic_id = t.id) AS set_count, "
    "t.position AS topic_position, 0 AS is_subtopic, 0 AS subtopic_position "
    "FROM topics t "
    "UNION ALL "
    "SELECT t.id, t.slug, t.name, st.id, st.slug, st.name, "
    "(SELECT COUNT(*) FROM quiz_sets s WHERE s.subtopic_id = st.id), "
    "t.position, 1, st.position "
    "FROM subtopics st JOIN topics t ON t.id = st.topic_id "
    "ORDER BY topic_position, topic_id, is_subtopic, subtopic_position, subtopic_id"
)


class D1QuizAuthoring(QuizAuthoring):
    def __init__(self, db, clock: Clock):
        self._db = db
        self._clock = clock  # stamps updated_at on status changes (the port carries no time)

    async def create_set(self, imp: SetImport, created_by: str, now_ms: int) -> int:
        topic_slug, topic_name = imp.topic
        await self._db.prepare(
            "INSERT INTO topics (slug, name, created_at) VALUES (?, ?, ?) ON CONFLICT(slug) DO NOTHING"
        ).bind(topic_slug, topic_name, now_ms).run()
        topic_id = (await self._db.prepare("SELECT id FROM topics WHERE slug = ?").bind(topic_slug).first())["id"]

        subtopic_id = None
        if imp.subtopic is not None:
            sub_slug, sub_name = imp.subtopic
            await self._db.prepare(
                "INSERT INTO subtopics (topic_id, slug, name, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(topic_id, slug) DO NOTHING"
            ).bind(topic_id, sub_slug, sub_name, now_ms).run()
            subtopic_id = (await self._db.prepare(
                "SELECT id FROM subtopics WHERE topic_id = ? AND slug = ?"
            ).bind(topic_id, sub_slug).first())["id"]

        seq = (await self._db.prepare(_NEXT_SEQ).bind(topic_id, subtopic_id, imp.difficulty, imp.style).first())["seq"]
        set_id = (await self._db.prepare(
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, title, description, "
            "time_limit_minutes, scoring_policy, shuffle_questions, shuffle_options, reveal_answers, "
            "max_attempts, visibility, status, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?) RETURNING id"
        ).bind(
            topic_id, subtopic_id, imp.difficulty, imp.style, seq, imp.title, imp.description,
            imp.time_limit_minutes, imp.scoring_policy, int(imp.shuffle_questions),
            int(imp.shuffle_options), int(imp.reveal_answers), imp.max_attempts,
            imp.visibility or "public", created_by, now_ms, now_ms,
        ).first())["id"]

        try:
            await self._insert_questions(set_id, imp.questions)
        except BaseException:
            # Questions are inserted one by one (we need each id), so a failure part-way
            # would leave a half-built draft. Remove it; questions and options cascade.
            await self._db.prepare("DELETE FROM quiz_sets WHERE id = ?").bind(set_id).run()
            raise
        return set_id

    async def _insert_questions(self, set_id: int, questions) -> None:
        for position, question in enumerate(questions):
            question_id = (await self._db.prepare(
                "INSERT INTO questions "
                "(set_id, position, prompt, explanation, points, kind, model_answer, key_points) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id"
            ).bind(
                set_id, position, question.prompt, question.explanation, question.points,
                question.kind, question.model_answer, key_points_to_json(question.key_points),
            ).first())["id"]
            if not question.options:
                continue  # a subjective question has none, and D1 refuses an empty batch
            await self._db.batch([
                self._db.prepare(
                    "INSERT INTO options (question_id, position, body, is_correct) VALUES (?, ?, ?, ?)"
                ).bind(question_id, index, body, int(correct))
                for index, (body, correct) in enumerate(question.options)
            ])

    async def set_status(self, set_id: int, status: str, revision: int | None = None) -> int:
        return await self._set_column("status", status, set_id, revision)

    async def set_visibility(self, set_id: int, visibility: str, revision: int | None = None) -> int:
        return await self._set_column("visibility", visibility, set_id, revision)

    async def _set_column(self, column: str, value: str, set_id: int, revision: int | None) -> int:
        """Write one column of the set row and raise its revision, in one statement."""
        try:
            row = await self._db.prepare(
                f"UPDATE quiz_sets SET {column} = ?, {_RAISE_REVISION}, updated_at = ? "
                "WHERE id = ? RETURNING revision"
            ).bind(value, revision, revision, self._clock.now_ms(), set_id).first()
        except Exception as e:
            if not _is_stale(e, revision):
                raise
            raise StaleRevision(revision) from None
        if row is None:
            raise NotFound("quiz set not found")
        return row["revision"]

    async def move(
        self,
        set_id: int,
        topic: tuple[str, str],
        subtopic: tuple[str, str] | None,
        now_ms: int,
        revision: int,
    ) -> Moved:
        # Safe on a set that has been played: an attempt keeps the topic and subtopic
        # names, and the number, it started under (ADR 0005), and never reads these rows.
        #
        # One batch (ADR 0018): the guard, the topic and subtopic found or made, and the
        # move commit together or not at all.
        topic_slug, topic_name = topic
        sub_slug, sub_name = subtopic if subtopic is not None else (None, None)
        statements = [
            self._db.prepare(_MOVE_GUARD).bind(revision, revision, now_ms, set_id),
            self._db.prepare(_MOVE_TOPIC).bind(topic_slug, topic_name, now_ms, set_id),
        ]
        if subtopic is not None:
            statements.append(self._db.prepare(_MOVE_SUBTOPIC).bind(sub_slug, sub_name, now_ms, set_id, topic_slug))
        statements.append(self._db.prepare(_MOVE_SET).bind(sub_slug, topic_slug, set_id))
        try:
            results = await self._db.batch(statements)
        except Exception as e:
            if _is_stale(e, revision):
                raise StaleRevision(revision) from None
            # As in an edit: the number is taken in the statement that reads the group's
            # highest, so this needs a rival write inside that statement.
            if _SEQ_INDEX not in str(e):
                raise
            raise Conflict(
                "another set already has this set's number in the topic and subtopic it is "
                "moving to; nothing was moved, so move it again"
            ) from None
        was, now = results[0].results, results[-1].results
        if not was or not now:
            raise NotFound("quiz set not found")  # deleted in the meantime; no topic was made
        place = ("topic_id", "subtopic_id")
        return Moved(
            revision=was[0]["revision"],
            moved=[was[0][c] for c in place] != [now[0][c] for c in place],
            topic_created=bool(results[1].results),
            subtopic_created=subtopic is not None and bool(results[2].results),
        )

    async def topics(self) -> list[TopicInfo]:
        rows = (await self._db.prepare(_TOPICS).all()).results
        subtopics: dict[int, list[SubtopicInfo]] = {}
        for row in rows:
            if row["is_subtopic"]:
                subtopics.setdefault(row["topic_id"], []).append(
                    SubtopicInfo(row["subtopic_slug"], row["subtopic_name"], row["set_count"]))
        return [
            TopicInfo(row["topic_slug"], row["topic_name"], row["set_count"],
                      tuple(subtopics.get(row["topic_id"], ())))
            for row in rows if not row["is_subtopic"]
        ]

    async def clone(self, set_id: int, created_by: str, now_ms: int) -> int:
        source = await self._db.prepare("SELECT * FROM quiz_sets WHERE id = ?").bind(set_id).first()
        if source is None:
            raise NotFound("quiz set not found")
        seq = (await self._db.prepare(_NEXT_SEQ).bind(
            source["topic_id"], source["subtopic_id"], source["difficulty"], source["style"]
        ).first())["seq"]
        new_id = (await self._db.prepare(
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, title, description, "
            "time_limit_minutes, scoring_policy, shuffle_questions, shuffle_options, reveal_answers, "
            "max_attempts, visibility, status, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?) RETURNING id"
        ).bind(
            source["topic_id"], source["subtopic_id"], source["difficulty"], source["style"], seq,
            source["title"], source["description"], source["time_limit_minutes"],
            source["scoring_policy"], source["shuffle_questions"], source["shuffle_options"],
            source["reveal_answers"], source["max_attempts"], source["visibility"],
            created_by, now_ms, now_ms,
        ).first())["id"]

        try:
            questions = (await self._db.prepare(
                "SELECT id, position, prompt, explanation, points, kind, model_answer, key_points "
                "FROM questions WHERE set_id = ? ORDER BY position"
            ).bind(set_id).all()).results
            for question in questions:
                new_question_id = (await self._db.prepare(
                    "INSERT INTO questions "
                    "(set_id, position, prompt, explanation, points, kind, model_answer, key_points) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id"
                ).bind(new_id, question["position"], question["prompt"], question["explanation"],
                       question["points"], question["kind"], question["model_answer"],
                       question["key_points"]).first())["id"]
                await self._db.prepare(
                    "INSERT INTO options (question_id, position, body, is_correct) "
                    "SELECT ?, position, body, is_correct FROM options WHERE question_id = ?"
                ).bind(new_question_id, question["id"]).run()
        except BaseException:
            await self._db.prepare("DELETE FROM quiz_sets WHERE id = ?").bind(new_id).run()
            raise
        return new_id

    async def list_all(self) -> list[tuple[QuizSetInfo, int]]:
        rows = (await self._db.prepare(
            f"SELECT {QUIZ_SET_COLUMNS}, "
            "(SELECT COUNT(*) FROM attempts a WHERE a.set_id = s.id) AS attempt_count "
            f"{QUIZ_SET_FROM} ORDER BY s.created_at DESC, s.id DESC"
        ).all()).results
        return [(quiz_set_from_row(row), row["attempt_count"]) for row in rows]

    async def get(self, set_id: int) -> QuizSetInfo | None:
        row = await self._db.prepare(f"{QUIZ_SET_SELECT} WHERE s.id = ?").bind(set_id).first()
        return quiz_set_from_row(row) if row else None

    async def attempt_counts(self, set_id: int, now_ms: int) -> tuple[int, int]:
        # Open here is ``Attempt.is_open and not Attempt.is_due(now_ms)``, in SQL.
        row = await self._db.prepare(
            "SELECT COUNT(*) AS started, COUNT(CASE WHEN status = 'in_progress' "
            "AND (deadline_at IS NULL OR paused_at IS NOT NULL OR deadline_at > ?) THEN 1 END) AS still_open "
            "FROM attempts WHERE set_id = ?"
        ).bind(now_ms, set_id).first()
        return row["started"], row["still_open"]

    async def delete(self, set_id: int, revision: int | None = None) -> None:
        # A delete removes the catalogue and nothing else. Attempts keep their own copy
        # of what they were served and `attempts.set_id` is ON DELETE SET NULL, so their
        # score, name and per-question breakdown survive untouched — deleting a quiz is
        # an authoring act and must not rewrite a solver's record.
        # questions/options cascade; blobs are the caller's business.
        #
        # One batch: the first statement is the revision guard, so a delete that names a
        # revision the set has left fails there and removes nothing.
        try:
            await self._db.batch([
                self._db.prepare(f"UPDATE quiz_sets SET {_RAISE_REVISION} WHERE id = ?").bind(
                    revision, revision, set_id),
                self._db.prepare("DELETE FROM quiz_sets WHERE id = ?").bind(set_id),
            ])
        except Exception as e:
            if not _is_stale(e, revision):
                raise
            raise StaleRevision(revision) from None

    async def update(self, set_id: int, imp: SetImport, now_ms: int, revision: int | None = None) -> int:
        # Safe to edit a set that has been played: attempts read their own paper and
        # never these rows, so an edit is invisible to them and visible to the next one.
        #
        # One batch, which D1 runs as one transaction (ADR 0015): the set row, the
        # removal of its old questions (options cascade) and every new question and
        # option commit together or not at all. A failure part-way leaves the set as it
        # was, which matters because the set may be published and being served.
        #
        # The set row is written first, and that statement carries the revision guard:
        # an edit that names a revision the set has left fails there, before anything of
        # the set has been touched, and the batch ends with it.
        statements = [
            self._set_row(set_id, imp, now_ms, revision),
            # Replace the questions; options cascade. Only future attempts see this.
            self._db.prepare("DELETE FROM questions WHERE set_id = ?").bind(set_id),
            *self._question_statements(set_id, imp.questions),
        ]
        try:
            results = await self._db.batch(statements)
        except Exception as e:
            # sqlite3.IntegrityError locally; D1 raises its own error with the same message.
            if _is_stale(e, revision):
                raise StaleRevision(revision) from None
            # The number is taken in the same statement that reads the group's highest, so
            # this needs a rival write inside that statement; it is refused, not crashed on.
            if _SEQ_INDEX not in str(e):
                raise
            raise Conflict(
                "another set already has this set's number in its new difficulty and style "
                "group; nothing was saved, so save again"
            ) from None
        written = results[0].results
        if not written:
            raise NotFound("quiz set not found")  # deleted in the meantime; nothing was inserted
        return written[0]["revision"]

    def _set_row(self, set_id: int, settings: SetImport, now_ms: int, revision: int | None):
        """The write of a set's own row, which carries the revision guard and the raise."""
        return self._db.prepare(_UPDATE_SET).bind(
            settings.difficulty, settings.style, settings.difficulty, settings.style,
            settings.difficulty, settings.style, settings.title, settings.description,
            settings.time_limit_minutes, settings.scoring_policy, int(settings.shuffle_questions),
            int(settings.shuffle_options), int(settings.reveal_answers), settings.max_attempts,
            settings.visibility, revision, revision, now_ms, set_id,
        )

    def _question_statements(self, set_id: int, questions) -> list:
        """The inserts for a set's questions and options, for one batch.

        A batch cannot read an id back between statements, so nothing here needs one: a
        question takes its ``set_id`` from the set's own row (and so inserts nothing if
        the set was deleted in the meantime), and an option finds its question by
        ``(set_id, position)``, the row an earlier statement of the same batch inserted.
        A question also takes its version from that row: the revision this write made.
        """
        statements = []
        for position, question in enumerate(questions):
            statements.extend(self._add_statements(set_id, position, question))
        return statements

    def _add_statements(self, set_id: int, position: int, question: QuestionImport) -> list:
        """Insert ``question`` and its options at ``position``, which must be free."""
        return [
            self._db.prepare(_ADD_QUESTION).bind(
                position, question.prompt, question.explanation, question.points,
                question.kind, question.model_answer, key_points_to_json(question.key_points),
                set_id,
            ),
            *self._option_statements(set_id, position, question),
        ]

    def _option_statements(self, set_id: int, position: int, question: QuestionImport) -> list:
        return [
            self._db.prepare(_ADD_OPTION).bind(index, body, int(correct), set_id, position)
            for index, (body, correct) in enumerate(question.options)
        ]

    async def save(self, set_id: int, change: SetChange, settings: SetImport | None, now_ms: int) -> int:
        # One batch (ADR 0015), in this order:
        #   1. the set row: its settings if any changed, the revision guard if the caller
        #      named a revision, and the raise;
        #   2. a guard per replaced question: it must still be at the version the caller read;
        #   3. the replacements, in place, so every question they do not name keeps its row,
        #      its id and its version;
        #   4. the deletes, from the last one back, each closing the gap it leaves;
        #   5. the adds, in order, at the end.
        # A guard that fails ends the batch with nothing of it stored. Every question
        # written, and every one whose position moved, takes the revision this save made
        # as its version; the rest keep theirs (ADR 0024).
        db, revision = self._db, change.revision
        if settings is not None:
            head = self._set_row(set_id, settings, now_ms, revision)
        else:
            head = db.prepare(
                f"UPDATE quiz_sets SET {_RAISE_REVISION}, updated_at = ? WHERE id = ? RETURNING revision"
            ).bind(revision, revision, now_ms, set_id)
        statements = [head]
        statements.extend(
            db.prepare(_QUESTION_UNCHANGED).bind(edit.index, edit.version, set_id) for edit in change.edits
        )
        for edit in change.edits:
            question = edit.question
            statements.append(db.prepare(
                "UPDATE questions SET prompt = ?, explanation = ?, points = ?, kind = ?, model_answer = ?, "
                f"key_points = ?, version = {_STAMP} WHERE set_id = ? AND position = ?"
            ).bind(
                question.prompt, question.explanation, question.points, question.kind,
                question.model_answer, key_points_to_json(question.key_points), set_id, edit.index,
            ))
            statements.append(db.prepare(
                "DELETE FROM options WHERE question_id IN "
                "(SELECT id FROM questions WHERE set_id = ? AND position = ?)"
            ).bind(set_id, edit.index))
            statements.extend(self._option_statements(set_id, edit.index, question))
        for index in sorted(change.deletes, reverse=True):
            statements.append(db.prepare(
                "DELETE FROM questions WHERE set_id = ? AND position = ?").bind(set_id, index))
            statements.extend(self._close_gap_statements(set_id, index))
        for add in change.adds:
            statements.extend(self._add_statements(set_id, add.index, add.question))
        try:
            results = await db.batch(statements)
        except Exception as e:
            # sqlite3.IntegrityError locally; D1 raises its own error with the same message.
            if _STALE in str(e):
                raise await self._stale(set_id, change) from None
            if _SEQ_INDEX not in str(e):
                raise
            raise Conflict(
                "another set already has this set's number in its new difficulty and style "
                "group; nothing was saved, so save again"
            ) from None
        written = results[0].results
        if not written:
            raise NotFound("quiz set not found")  # deleted in the meantime; nothing was written
        return written[0]["revision"]

    def _close_gap_statements(self, set_id: int, index: int) -> list:
        """Move every question of the set after ``index`` up one place, and stamp it: its
        position is how a save names it, so a caller that read it at its old place must
        not land on it at its new one.

        Two statements, through the negative numbers. ``UNIQUE (set_id, position)`` is
        checked row by row, so moving the rows straight onto each other's places could
        fail part-way; no question is ever stored at a negative position, so the first
        statement cannot collide, and by the second the places it moves onto are free."""
        return [
            self._db.prepare(
                "UPDATE questions SET position = -position - 1 WHERE set_id = ? AND position > ?"
            ).bind(set_id, index),
            self._db.prepare(
                f"UPDATE questions SET position = -position - 2, version = {_STAMP} "
                "WHERE set_id = ? AND position < 0"
            ).bind(set_id),
        ]

    async def _stale(self, set_id: int, change: SetChange) -> Exception:
        """Why a save's guard refused it, read after the refusal: the set is gone, it has
        left the revision the caller named, or some of the questions named have changed.

        This read only words the answer. The refusal was made by the batch, and a version
        never goes back, so a question that failed its guard still reads as changed here."""
        row = await self._db.prepare("SELECT revision FROM quiz_sets WHERE id = ?").bind(set_id).first()
        if row is None:
            return NotFound("quiz set not found")
        if change.revision is not None and row["revision"] != change.revision:
            return StaleRevision(change.revision)
        rows = (await self._db.prepare(
            "SELECT position, version FROM questions WHERE set_id = ?").bind(set_id).all()).results
        now = {r["position"]: r["version"] for r in rows}
        return StaleQuestions(edit.position for edit in change.edits if now.get(edit.index) != edit.version)

    async def questions(self, set_id: int) -> list[tuple[QuestionImport, int]]:
        # LEFT JOIN: a subjective question has no options and must still be listed.
        rows = (await self._db.prepare(
            "SELECT q.id AS question_id, q.prompt, q.explanation, q.points, q.kind, q.model_answer, "
            "q.key_points, q.version, o.id AS option_id, o.body, o.is_correct "
            "FROM questions q LEFT JOIN options o ON o.question_id = q.id "
            "WHERE q.set_id = ? ORDER BY q.position, o.position"
        ).bind(set_id).all()).results
        heads: dict[int, dict] = {}
        options: dict[int, list[tuple[str, bool]]] = {}
        for row in rows:
            qid = row["question_id"]
            heads.setdefault(qid, row)
            options.setdefault(qid, [])
            if row["option_id"] is not None:
                options[qid].append((row["body"], bool(row["is_correct"])))
        return [
            (QuestionImport(prompt=head["prompt"], explanation=head["explanation"],
                            points=head["points"], options=tuple(options[qid]),
                            kind=head["kind"], model_answer=head["model_answer"],
                            key_points=key_points_from_json(head["key_points"])),
             head["version"])
            for qid, head in heads.items()
        ]
