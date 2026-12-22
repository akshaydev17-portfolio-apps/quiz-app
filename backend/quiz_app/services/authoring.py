"""Authoring: import a set from JSON, then edit, publish, archive, clone or delete it, or set
its visibility. Admins only.

An edit replaces a set's settings and all its questions in place, whole or not at all
(ADR 0015); it does not move the set to another topic or subtopic. Clone is how a set is
copied before a larger revision.

Every set carries a ``revision`` that each write here raises by one. A write may name
the revision its caller read, as ``"revision"`` in its body; it is then refused with
``StaleRevision``, having stored nothing, when the set has been written since (ADR 0015).
A write that names none is not checked.
"""

from __future__ import annotations

from dataclasses import replace

from ..clock import Clock
from ..errors import Forbidden, Invalid, NotFound
from ..models import QuizSetInfo, User
from ..ports import QuizAuthoring
from ..validation import QuestionImport, QuizValidator, parse_visibility


def _require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")


def _revision_read(payload: object) -> int | None:
    """The revision a write's body says its caller read, or ``None`` when it names none.

    No body names none: publish, archive and delete have always been sent with no body
    or an empty object. A body that is there but is not a JSON object is refused rather
    than read as "no revision", so a caller that meant to be checked never goes unchecked."""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise Invalid("request body must be a JSON object")
    value = payload.get("revision")
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise Invalid("revision must be a positive whole number")
    return value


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
        revision = _revision_read(payload)
        await self._existing(set_id)
        return await self._written(set_id, await self._repo.set_visibility(set_id, visibility, revision))

    async def clone(self, user: User, set_id: int) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        new_id = await self._repo.clone(set_id, user.email, self._clock.now_ms())
        return await self._existing(new_id)

    async def delete(self, user: User, set_id: int, payload: object = None) -> None:
        _require_admin(user)
        revision = _revision_read(payload)
        await self._existing(set_id)
        await self._repo.delete(set_id, revision)

    async def update(self, user: User, set_id: int, payload: dict) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        imp = QuizValidator.parse_update(payload)
        revision = _revision_read(payload)
        return await self._written(set_id, await self._repo.update(set_id, imp, self._clock.now_ms(), revision))

    async def detail(self, user: User, set_id: int) -> tuple[QuizSetInfo, list[QuestionImport], int]:
        """The set, its questions with their answer key, and how many attempts it has."""
        _require_admin(user)
        # The set row, and so the revision, is read before the questions. A write that
        # lands between the two reads then leaves this caller holding the older
        # revision beside the newer questions, and its next write is refused. Read the
        # other way round, it would hold the newer revision beside the older questions,
        # and its next write would pass the guard and undo the write it never saw.
        info = await self._existing(set_id)
        questions = await self._repo.questions(set_id)
        return info, questions, await self._repo.attempt_count(set_id)

    async def list_all(self, user: User) -> list[tuple[QuizSetInfo, int]]:
        _require_admin(user)
        return await self._repo.list_all()

    async def _set_status(self, user: User, set_id: int, status: str, payload: object) -> QuizSetInfo:
        _require_admin(user)
        revision = _revision_read(payload)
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
