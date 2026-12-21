"""D1-backed authoring: create (import), edit, status and visibility changes, clone, admin listing."""

from __future__ import annotations

from ..clock import Clock
from ..errors import Conflict, NotFound
from ..models import QuizSetInfo
from ..ports import QuizAuthoring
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

# An edit's write to the set row. Binds: difficulty, style, difficulty, style, then the
# assigned columns in order, then the set id.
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
    "updated_at = ? WHERE id = ?"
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

    async def set_status(self, set_id: int, status: str) -> None:
        await self._db.prepare(
            "UPDATE quiz_sets SET status = ?, updated_at = ? WHERE id = ?"
        ).bind(status, self._clock.now_ms(), set_id).run()

    async def set_visibility(self, set_id: int, visibility: str) -> None:
        await self._db.prepare(
            "UPDATE quiz_sets SET visibility = ?, updated_at = ? WHERE id = ?"
        ).bind(visibility, self._clock.now_ms(), set_id).run()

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

    async def delete(self, set_id: int) -> None:
        # A delete removes the catalogue and nothing else. Attempts keep their own copy
        # of what they were served and `attempts.set_id` is ON DELETE SET NULL, so their
        # score, name and per-question breakdown survive untouched — deleting a quiz is
        # an authoring act and must not rewrite a solver's record.
        # questions/options cascade; blobs are the caller's business.
        await self._db.prepare("DELETE FROM quiz_sets WHERE id = ?").bind(set_id).run()

    async def update(self, set_id: int, imp: SetImport, now_ms: int) -> None:
        # Safe to edit a set that has been played: attempts read their own paper and
        # never these rows, so an edit is invisible to them and visible to the next one.
        #
        # One batch, which D1 runs as one transaction (ADR 0015): the set row, the
        # removal of its old questions (options cascade) and every new question and
        # option commit together or not at all. A failure part-way leaves the set as it
        # was, which matters because the set may be published and being served.
        statements = [
            self._db.prepare(_UPDATE_SET).bind(
                imp.difficulty, imp.style, imp.difficulty, imp.style,
                imp.difficulty, imp.style, imp.title, imp.description, imp.time_limit_minutes,
                imp.scoring_policy, int(imp.shuffle_questions), int(imp.shuffle_options),
                int(imp.reveal_answers), imp.max_attempts, imp.visibility, now_ms, set_id,
            ),
            # Replace the questions; options cascade. Only future attempts see this.
            self._db.prepare("DELETE FROM questions WHERE set_id = ?").bind(set_id),
            *self._question_statements(set_id, imp.questions),
        ]
        try:
            await self._db.batch(statements)
        except Exception as e:
            # sqlite3.IntegrityError locally; D1 raises its own error with the same message.
            # The number is taken in the same statement that reads the group's highest, so
            # this needs a rival write inside that statement; it is refused, not crashed on.
            if _SEQ_INDEX not in str(e):
                raise
            raise Conflict(
                "another set already has this set's number in its new difficulty and style "
                "group; nothing was saved, so save again"
            ) from None

    def _question_statements(self, set_id: int, questions) -> list:
        """The inserts for a set's questions and options, for one batch.

        A batch cannot read an id back between statements, so nothing here needs one: a
        question takes its ``set_id`` from the set's own row (and so inserts nothing if
        the set was deleted in the meantime), and an option finds its question by
        ``(set_id, position)``, the row an earlier statement of the same batch inserted.
        """
        statements = []
        for position, question in enumerate(questions):
            statements.append(self._db.prepare(
                "INSERT INTO questions "
                "(set_id, position, prompt, explanation, points, kind, model_answer, key_points) "
                "SELECT id, ?, ?, ?, ?, ?, ?, ? FROM quiz_sets WHERE id = ?"
            ).bind(
                position, question.prompt, question.explanation, question.points,
                question.kind, question.model_answer, key_points_to_json(question.key_points),
                set_id,
            ))
            for index, (body, correct) in enumerate(question.options):
                statements.append(self._db.prepare(
                    "INSERT INTO options (question_id, position, body, is_correct) "
                    "SELECT q.id, ?, ?, ? FROM questions q WHERE q.set_id = ? AND q.position = ?"
                ).bind(index, body, int(correct), set_id, position))
        return statements

    async def questions(self, set_id: int) -> list[QuestionImport]:
        # LEFT JOIN: a subjective question has no options and must still be listed.
        rows = (await self._db.prepare(
            "SELECT q.id AS question_id, q.prompt, q.explanation, q.points, q.kind, q.model_answer, "
            "q.key_points, o.id AS option_id, o.body, o.is_correct "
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
            QuestionImport(prompt=head["prompt"], explanation=head["explanation"],
                           points=head["points"], options=tuple(options[qid]),
                           kind=head["kind"], model_answer=head["model_answer"],
                           key_points=key_points_from_json(head["key_points"]))
            for qid, head in heads.items()
        ]
