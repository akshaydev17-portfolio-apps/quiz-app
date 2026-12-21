"""Authoring: import a set from JSON, then edit, publish, archive, clone or delete it, or set
its visibility. Admins only.

An edit replaces a set's settings and all its questions in place, whole or not at all
(ADR 0015); it does not move the set to another topic or subtopic. Clone is how a set is
copied before a larger revision.
"""

from __future__ import annotations

from ..clock import Clock
from ..errors import Forbidden, Invalid, NotFound
from ..models import QuizSetInfo, User
from ..ports import QuizAuthoring
from ..validation import QuestionImport, QuizValidator, parse_visibility


def _require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")


class AuthoringService:
    def __init__(self, repo: QuizAuthoring, clock: Clock):
        self._repo = repo
        self._clock = clock

    async def import_set(self, user: User, payload: dict) -> QuizSetInfo:
        _require_admin(user)
        imp = QuizValidator.parse(payload)
        set_id = await self._repo.create_set(imp, user.email, self._clock.now_ms())
        return await self._existing(set_id)

    async def publish(self, user: User, set_id: int) -> QuizSetInfo:
        return await self._set_status(user, set_id, "published")

    async def archive(self, user: User, set_id: int) -> QuizSetInfo:
        return await self._set_status(user, set_id, "archived")

    async def set_visibility(self, user: User, set_id: int, payload: object) -> QuizSetInfo:
        """``{"visibility": "public" | "private"}``. Any status: a draft keeps it for publishing."""
        _require_admin(user)
        errors: list[str] = []
        visibility = parse_visibility(payload.get("visibility") if isinstance(payload, dict) else None, errors)
        if visibility is None:
            raise Invalid(errors[0] if errors else "visibility must be one of public, private")
        await self._existing(set_id)
        await self._repo.set_visibility(set_id, visibility)
        return await self._existing(set_id)

    async def clone(self, user: User, set_id: int) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        new_id = await self._repo.clone(set_id, user.email, self._clock.now_ms())
        return await self._existing(new_id)

    async def delete(self, user: User, set_id: int) -> None:
        _require_admin(user)
        await self._existing(set_id)
        await self._repo.delete(set_id)

    async def update(self, user: User, set_id: int, payload: dict) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        imp = QuizValidator.parse_update(payload)
        await self._repo.update(set_id, imp, self._clock.now_ms())
        return await self._existing(set_id)

    async def detail(self, user: User, set_id: int) -> tuple[QuizSetInfo, list[QuestionImport]]:
        _require_admin(user)
        info = await self._existing(set_id)
        return info, await self._repo.questions(set_id)

    async def list_all(self, user: User) -> list[tuple[QuizSetInfo, int]]:
        _require_admin(user)
        return await self._repo.list_all()

    async def _set_status(self, user: User, set_id: int, status: str) -> QuizSetInfo:
        _require_admin(user)
        await self._existing(set_id)
        await self._repo.set_status(set_id, status)
        return await self._existing(set_id)

    async def _existing(self, set_id: int) -> QuizSetInfo:
        info = await self._repo.get(set_id)
        if info is None:
            raise NotFound("quiz set not found")
        return info
