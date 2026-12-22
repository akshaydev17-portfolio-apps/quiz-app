"""Authoring: import a set from JSON, then edit, save, publish, archive, clone or delete it,
set its visibility, or move it to another topic and subtopic. Admins only.

An edit replaces a set's settings and all its questions in place, whole or not at all
(ADR 0015); it does not move the set to another topic or subtopic, which is what a move
is for (ADR 0018). Clone is how a set is copied before a larger revision.

Every set carries a ``revision`` that each write here raises by one. A write may name
the revision its caller read, as ``"revision"`` in its body; it is then refused with
``StaleRevision``, having stored nothing, when the set has been written since (ADR 0015).
A write that names none is not checked, except a move, which has to name one.

A save stores only what changed (ADR 0024). Every question carries a ``version``: the
revision of its set at the write that last wrote or moved it. A save names each question
it replaces with the version its caller read, and is refused with ``StaleQuestions``,
having stored nothing, when one of them is no longer at it. So two saves to different
questions of one set both land, and two to the same question do not. A save that changes
the set's own fields, or adds or deletes a question, changes the whole quiz and must name
the set's revision as well.
"""

from __future__ import annotations

from dataclasses import replace

from ..clock import Clock
from ..errors import Forbidden, Invalid, NotFound, StaleRevision
from ..models import Moved, QuizSetInfo, TopicInfo, User
from ..ports import QuizAuthoring
from ..set_changes import parse_change, placed, revision_read
from ..validation import QuestionImport, QuizValidator, SetImport, parse_placement, parse_visibility


def _require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")


def _settings_of(info: QuizSetInfo) -> SetImport:
    """The set's own fields as they are stored now, in the shape a write of them takes.
    ``visibility`` is ``None``, which a write reads as "keep the current one"."""
    return SetImport(
        topic=("", ""), subtopic=None, difficulty=info.difficulty, style=info.style, title=info.title,
        description=info.description, time_limit_minutes=info.time_limit_minutes,
        scoring_policy=info.scoring_policy, shuffle_questions=info.shuffle_questions,
        shuffle_options=info.shuffle_options, reveal_answers=info.reveal_answers,
        max_attempts=info.max_attempts, visibility=None,
    )


class AuthoringService:
    def __init__(self, repo: QuizAuthoring, clock: Clock):
        self._repo = repo
        self._clock = clock

    async def import_set(self, user: User, payload: dict) -> QuizSetInfo:
        _require_admin(user)
        imp = QuizValidator.parse(payload)
        set_id = await self._repo.create_set(imp, user.email, self._clock.now_ms())
        return await self._existing(set_id)

    async def publish(self, user: User, set_id: int, payload: object = None) -> QuizSetInfo:
        return await self._set_status(user, set_id, "published", payload)

    async def archive(self, user: User, set_id: int, payload: object = None) -> QuizSetInfo:
        return await self._set_status(user, set_id, "archived", payload)

    async def set_visibility(self, user: User, set_id: int, payload: object) -> QuizSetInfo:
        """``{"visibility": "public" | "private"}``, with an optional ``"revision"``.
        Any status: a draft keeps it for publishing."""
        _require_admin(user)
        errors: list[str] = []
        visibility = parse_visibility(payload.get("visibility") if isinstance(payload, dict) else None, errors)
        if visibility is None:
            raise Invalid(errors[0] if errors else "visibility must be one of public, private")
        revision = revision_read(payload)
        await self._existing(set_id)
        return await self._written(set_id, await self._repo.set_visibility(set_id, visibility, revision))

    async def move(self, user: User, set_id: int, payload: object) -> tuple[QuizSetInfo, Moved]:
        """``{"topic": {"slug", "name"}, "subtopic": {"slug", "name"} | null, "revision": n}``:
        move the set under that topic and subtopic, each found by its slug or created
        (ADR 0018). Any status. Returns the set as it reads afterwards and what the move did.

        The revision is required here, where the other writes take it or leave it: this
        route has no older client to keep working, so no move goes unchecked."""
        _require_admin(user)
        topic, subtopic = parse_placement(payload)
        revision = revision_read(payload)
        if revision is None:
            raise Invalid("revision is required: the set's revision as it was last read")
        await self._existing(set_id)
        moved = await self._repo.move(set_id, topic, subtopic, self._clock.now_ms(), revision)
        return await self._written(set_id, moved.revision), moved

    async def topics(self, user: User) -> list[TopicInfo]:
        """Every topic and subtopic there is, with its slug: what a move chooses from."""
        _require_admin(user)
        return await self._repo.topics()

    async def clone(self, user: User, set_id: int) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        new_id = await self._repo.clone(set_id, user.email, self._clock.now_ms())
        return await self._existing(new_id)

    async def delete(self, user: User, set_id: int, payload: object = None) -> None:
        _require_admin(user)
        revision = revision_read(payload)
        await self._existing(set_id)
        await self._repo.delete(set_id, revision)

    async def update(self, user: User, set_id: int, payload: dict) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        imp = QuizValidator.parse_update(payload)
        revision = revision_read(payload)
        return await self._written(set_id, await self._repo.update(set_id, imp, self._clock.now_ms(), revision))

    async def save(self, user: User, set_id: int, payload: object) -> tuple[QuizSetInfo, tuple[int, ...]]:
        """Store only what ``payload`` names (``set_changes``): the set as it reads
        afterwards, at the revision this save made, and the positions (from 1, as the set
        stands afterwards) of the questions it wrote or moved. Each of those is now at
        that revision as its version; every other question kept the version it had."""
        _require_admin(user)
        info = await self._existing(set_id)
        change = parse_change(payload)
        written = tuple(sorted(edit.position for edit in change.edits))
        settings = None
        if change.whole_quiz:
            # Checked here so that what follows is about the set the caller read; the
            # write checks it again, as its first statement, and that is the check that
            # counts. A revision never goes back, so one the set has left stays left.
            if change.revision != info.revision:
                raise StaleRevision(change.revision)
            change, written = placed(change, info.question_count)
            if change.settings:
                settings = replace(_settings_of(info), **change.settings)
        revision = await self._repo.save(set_id, change, settings, self._clock.now_ms())
        return await self._written(set_id, revision), written

    async def detail(self, user: User, set_id: int) -> tuple[QuizSetInfo, list[QuestionImport], list[int], int, int]:
        """The set, its questions with their answer key, each question's version, how many
        attempts the set has, and how many of those are open (``QuizAuthoring.attempt_counts``)."""
        _require_admin(user)
        # The set row, and so the revision, is read before the questions. A write that
        # lands between the two reads then leaves this caller holding the older
        # revision beside the newer questions, and its next write is refused. Read the
        # other way round, it would hold the newer revision beside the older questions,
        # and its next write would pass the guard and undo the write it never saw.
        #
        # The questions and their versions come from one read, so each version is the
        # version of the text beside it. A save to one question that lands between the
        # two reads leaves this caller with that question as saved, at its new version.
        info = await self._existing(set_id)
        questions = await self._repo.questions(set_id)
        return (info, [question for question, _ in questions], [version for _, version in questions],
                *await self._repo.attempt_counts(set_id, self._clock.now_ms()))

    async def list_all(self, user: User) -> list[tuple[QuizSetInfo, int]]:
        _require_admin(user)
        return await self._repo.list_all()

    async def _set_status(self, user: User, set_id: int, status: str, payload: object) -> QuizSetInfo:
        _require_admin(user)
        revision = revision_read(payload)
        await self._existing(set_id)
        return await self._written(set_id, await self._repo.set_status(set_id, status, revision))

    async def _written(self, set_id: int, revision: int) -> QuizSetInfo:
        """The set as it reads after a write that raised it to ``revision``.

        The revision reported is the one that write made, not the one read back: a
        second write can land before the read, and a caller told that later number
        would hold it beside content it never saw."""
        return replace(await self._existing(set_id), revision=revision)

    async def _existing(self, set_id: int) -> QuizSetInfo:
        info = await self._repo.get(set_id)
        if info is None:
            raise NotFound("quiz set not found")
        return info
