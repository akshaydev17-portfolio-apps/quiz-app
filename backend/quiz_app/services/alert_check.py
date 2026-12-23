"""The test alert: proof that the deployed app can send email itself (ADR 0027).

Two paths send the same message from The Quiz Room's fixed sender:

* ``send_now``: an admin presses "Send test alert" on the admin page. It goes to that
  admin's own address, the one they are signed in with, never one named in the request.
* ``run_scheduled``: the Worker's scheduled job, with nobody clicking. It goes to the one
  address in the ``ADMIN_EMAILS`` secret, **once**: the tick claims a single row before it
  sends, and no tick after it sends again, across cron ticks and redeploys, whether that
  send was accepted, failed, or was cut off before its outcome was recorded. A failure is
  recorded with its exact text for the admin page; it is not retried.

Every send gets a send id made here, and a time. The email's subject carries the id, and its
body the id, the time and how it was sent; the admin page shows the same three, so an email
in the inbox can be matched to the send that made it.

"Accepted" means Cloudflare took the message. Neither path can see whether it reached the
inbox, and neither says it did.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from ..clock import Clock
from ..d1.alert_check import ACCEPTED, FAILED, D1ScheduledTestAlert
from ..errors import Forbidden
from ..mail import FROM_BUTTON, FROM_SCHEDULE, MailSend, failure_text, new_send_id
from ..models import User

NO_BINDING = "this server has no email binding, so it cannot send"

#: The states of the scheduled test, as the admin page is told them, beside the two
#: outcomes ``accepted`` and ``failed``.
NOT_RUN = "not_run"      # the job has not reached it yet
WAITING = "waiting"      # it cannot run as things are; ``error`` says why
STARTED = "started"      # claimed, with no outcome recorded; it is not sent again


@dataclass(frozen=True)
class Sent:
    """One send as the admin page shows it: its id, its path and its time, which the email
    states too, then what Cloudflare said. ``to`` is told only for the button's send."""

    send_id: str
    path: str
    at: int
    accepted: bool
    message_id: str | None
    error: str | None
    to: str | None = None


@dataclass(frozen=True)
class ScheduledState:
    """``state`` is :data:`NOT_RUN`, :data:`WAITING`, :data:`STARTED`, ``accepted`` or
    ``failed``. From :data:`STARTED` on, ``send_id`` and ``at`` are the id and the time the
    email states. ``error`` is the exact failure, or why it is waiting."""

    state: str
    send_id: str | None = None
    at: int | None = None
    message_id: str | None = None
    error: str | None = None


class AlertCheckService:
    def __init__(
        self,
        runs: D1ScheduledTestAlert,
        mail: MailSend | None,
        admin_emails: frozenset[str],
        clock: Clock,
        log: Callable[[str], None] = print,
        new_id: Callable[[], str] = new_send_id,
    ):
        self._runs = runs
        self._mail = mail
        self._admins = frozenset(admin_emails)
        self._clock = clock
        self._log = log
        self._new_id = new_id

    async def send_now(self, user: User) -> Sent:
        """Send the test alert to the signed-in admin's own address."""
        _require_admin(user)
        send_id, at = self._new_id(), self._clock.now_ms()
        message_id, error = await self._send(user.email, FROM_BUTTON, at, send_id)
        return Sent(send_id=send_id, path=FROM_BUTTON, at=at, accepted=error is None,
                    message_id=message_id, error=error, to=user.email)

    async def scheduled_state(self, user: User) -> ScheduledState:
        _require_admin(user)
        run = await self._runs.get()
        if run is None:
            blocker = self._blocker()
            return ScheduledState(WAITING, error=blocker) if blocker else ScheduledState(NOT_RUN)
        return ScheduledState(run.outcome or STARTED, send_id=run.send_id, at=run.started_at,
                              message_id=run.message_id, error=run.error)

    async def run_scheduled(self) -> str:
        """One tick of the scheduled job. Sends the test alert if it has never been
        claimed and there is exactly one admin address to send it to; otherwise does
        nothing. Returns what it did, and logs it without any address."""
        if await self._runs.get() is not None:
            return "done-before"
        blocker = self._blocker()
        if blocker:
            return self._logged("waiting", error=blocker)
        send_id, at = self._new_id(), self._clock.now_ms()
        if not await self._runs.claim(send_id, at):
            return "claimed-by-another-tick"
        [to] = self._admins
        message_id, error = await self._send(to, FROM_SCHEDULE, at, send_id)
        outcome = ACCEPTED if error is None else FAILED
        # Logged before it is recorded: if the write below fails, the log still has it.
        self._logged(outcome, send_id=send_id, message_id=message_id,
                     error=error.replace(to, "<recipient>") if error else None)
        await self._runs.finish(outcome, self._clock.now_ms(), message_id, error)
        return outcome

    def _blocker(self) -> str | None:
        """Why the scheduled test cannot be sent as things are, or ``None``. Checked before
        the claim, so a misconfiguration does not use up the one test."""
        if self._mail is None:
            return NO_BINDING
        if len(self._admins) != 1:
            return (
                f"ADMIN_EMAILS holds {len(self._admins)} addresses; the scheduled test alert "
                "is sent only when it holds exactly one"
            )
        return None

    async def _send(self, to: str, path: str, at: int, send_id: str) -> tuple[str | None, str | None]:
        """(message id, ``None``) when Cloudflare accepted it, else (``None``, exact failure)."""
        if self._mail is None:
            return None, NO_BINDING
        try:
            # Imported here, not at the top: it is the one module that needs Jinja, and a
            # server that cannot send (the local one) must run without it. The Worker has
            # loaded it at start (``entry.py``), so this costs a request nothing.
            from ..mail_templates import test_alert

            return await self._mail(test_alert(to, path, at, send_id)), None
        except Exception as e:  # noqa: BLE001 - whatever rendering or the binding raises is the failure to show
            return None, failure_text(e)

    def _logged(self, outcome: str, **fields) -> str:
        self._log(json.dumps({"event": "scheduled_test_alert", "outcome": outcome,
                              **{k: v for k, v in fields.items() if v is not None}}))
        return outcome


def _require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")
