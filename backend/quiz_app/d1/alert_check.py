"""D1-backed record of the scheduled test alert: one row, claimed once (ADR 0027)."""

from __future__ import annotations

from dataclasses import dataclass

ACCEPTED = "accepted"
FAILED = "failed"


@dataclass(frozen=True)
class ScheduledRun:
    """The one scheduled test: its send id, when it was claimed (the time its email
    states), and its outcome once recorded.

    ``outcome`` is :data:`ACCEPTED` (with ``message_id``), :data:`FAILED` (with ``error``)
    or ``None`` while a send was started and no outcome has been recorded."""

    send_id: str
    started_at: int
    outcome: str | None
    finished_at: int | None
    message_id: str | None
    error: str | None


class D1ScheduledTestAlert:
    def __init__(self, db):
        self._db = db

    async def get(self) -> ScheduledRun | None:
        row = await self._db.prepare(
            "SELECT send_id, started_at, outcome, finished_at, message_id, error FROM scheduled_test_alert WHERE id = 1"
        ).first()
        if row is None:
            return None
        return ScheduledRun(
            send_id=row["send_id"], started_at=row["started_at"], outcome=row["outcome"], finished_at=row["finished_at"],
            message_id=row["message_id"], error=row["error"],
        )

    async def claim(self, send_id: str, now_ms: int) -> bool:
        """Take the one scheduled test. True for the single caller whose insert made the
        row; False for every caller after it, for good. One statement, so two ticks that
        run at once cannot both be told True."""
        row = await self._db.prepare(
            "INSERT INTO scheduled_test_alert (id, send_id, started_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO NOTHING RETURNING id"
        ).bind(send_id, now_ms).first()
        return row is not None

    async def finish(self, outcome: str, now_ms: int, message_id: str | None, error: str | None) -> None:
        """Record the claimed test's outcome, once: a recorded outcome is never rewritten."""
        await self._db.prepare(
            "UPDATE scheduled_test_alert SET outcome = ?, finished_at = ?, message_id = ?, error = ? "
            "WHERE id = 1 AND outcome IS NULL"
        ).bind(outcome, now_ms, message_id, error).run()
