"""Alerts to a quiz's taker (ADR 0033): one email and one banner per quiz and kind of
problem, when marking has stopped before it finished the quiz (``paused``) or an answer of
it couldn't be marked (``could_not_be_marked``).

``run`` is the alerts' part of the every-minute trigger. It comes after marking's own run
has ended and is contained: whatever happens here, the scheduled run has already marked
what it could, and nothing here can start a marking run, make a model call, or touch a
mark, an attempt or the ledger. The service is not given the evaluator, the key ring or the
marking repository at all.

When an alert is raised (``d1.alerts`` has the statements):

* ``paused``: the quiz has been seen stopped by the scheduled runs for ``wait_ms``. The
  wait is what keeps a short failure quiet: a model endpoint that fails pauses for 1, 2, 4
  and 8 minutes before the fifth try (ADR 0030), so a pause that has lasted 15 minutes has
  outlived four tries in a row, and one that clears before that sends nothing.
* ``could_not_be_marked``: as soon as no other answer of the quiz is still to be marked, so
  that answers failing one after another make one email that counts them all, and after
  ``wait_ms`` in any case.

Raising is one guarded write, made before anything is sent. The email follows, to the
quiz's taker and nobody else: the address is the one stored on the attempt, and no other
address is read here. What the send came to is recorded; a send that is refused, or brings
no answer within ``send_timeout_s``, is recorded as failed and is not tried again, so an
alert can never go out twice. The banner needs no email: it shows from the moment the alert
is raised.

The banner is a read (``banners``): the alerts raised for the reader's own quizzes whose
problem still stands and that they have not dismissed. It stores nothing, so it is gone by
itself once the problem is over. ``dismiss`` is the one write a taker can make here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from ..clock import Clock
from ..d1.alerts import ACCEPTED, FAILED, KINDS, NO_SENDER, Banner, D1AlertRepository, MailOutcome, RaisedAlert
from ..errors import Invalid, NotFound
from ..mail import MailSend, failure_text
from ..models import LIMIT_REACHED, MARKING_PAUSED, NOT_SET_UP, User
from .evaluation import ENTRY_REFUSED, PAUSED, PROVIDER_DOWN, RATE_LIMITED, TAKER_STATUS

STOPPED = (MARKING_PAUSED, LIMIT_REACHED, NOT_SET_UP)
"""The statuses of a waiting answer (ADR 0031) that count as "marking has stopped" for an
alert. All three tell the taker the same thing: the answer is saved, it is not marked yet,
and it will be marked without them doing anything."""

STOPPED_REASONS = tuple(sorted(reason for reason, status in TAKER_STATUS.items() if status in STOPPED))
"""The reasons marking stores on such an answer."""

RECHECK_REASONS = tuple(
    reason for reason in STOPPED_REASONS if reason not in (RATE_LIMITED, PROVIDER_DOWN, ENTRY_REFUSED, PAUSED))
"""Those of them that are not about a paused endpoint: the answer is looked at again at a set
time (a limit, nothing set up, a refused key)."""

ALERT_SUBREQUESTS = 5
"""What the alerts add to a scheduled run at most, counted as the platform counts
subrequests: the read that asks whether there is anything to do, the one transaction that
notices and claims, ``per_run`` sends, and the one transaction that records them."""


@dataclass(frozen=True)
class AlertSettings:
    wait_ms: int = 15 * 60_000
    """How long marking must have been stopped for a quiz before its taker is told."""
    grace_ms: int = 5 * 60_000
    """How long a problem not yet told may go unseen before it counts as over. A run sees
    no problem in the moments an answer is due again but not yet tried. A banner stays for
    as long after a wait has ended, until marking has been tried again."""
    per_run: int = 2
    """The most alerts one scheduled run raises. The rest are raised by the next runs."""
    send_timeout_s: float = 5.0
    """How long a send may take before it counts as failed."""
    banners: int = 3
    """The most banners a page shows, the newest alerts first."""


def _compose(alert: RaisedAlert) -> dict:
    """An alert's email, as the ``send_email`` binding takes a message."""
    # Imported here, not at the top: only a deployment that sends needs Jinja (ADR 0028).
    from ..mail_templates import marking_alert

    return marking_alert(alert)


class AlertService:
    def __init__(
        self,
        repo: D1AlertRepository,
        clock: Clock,
        send: MailSend | None = None,
        settings: AlertSettings | None = None,
        log: Callable[[str], None] = print,
    ):
        self._repo = repo
        self._clock = clock
        self._send = send
        self._settings = settings or AlertSettings()
        self._log = log

    # -- the every-minute trigger -------------------------------------------------

    async def run(self) -> int:
        """Raise the alerts that are due and send their emails. Returns how many were
        raised. Never raises."""
        try:
            return await self._run()
        except Exception as e:  # contained: the scheduled run has done its marking already
            self._log(json.dumps({"event": "alert_error", "error_class": type(e).__name__}))
            return 0

    async def _run(self) -> int:
        now = self._clock.now_ms()
        if not await self._repo.work(now):
            return 0
        token = uuid4().hex
        settings = self._settings
        raised = await self._repo.step(now, token, settings.wait_ms, settings.grace_ms, settings.per_run)
        if not raised:
            return 0
        outcomes = await asyncio.gather(*(self._deliver(alert) for alert in raised))
        await self._repo.record(token, list(outcomes), self._clock.now_ms())
        for outcome in outcomes:
            # No address and no failure text: a refusal's message can name the recipient.
            self._log(json.dumps({"event": "alert_raised", "kind": outcome.kind, "mail": outcome.mail}))
        return len(raised)

    async def _deliver(self, alert: RaisedAlert) -> MailOutcome:
        """Send one alert's email to its quiz's taker. Never raises: whatever goes wrong is
        the outcome."""
        if self._send is None:
            return MailOutcome(alert.attempt_id, alert.kind, NO_SENDER)
        try:
            message = _compose(alert)
            message_id = await asyncio.wait_for(self._send(message), self._settings.send_timeout_s)
        except TimeoutError:
            failure = f"no answer within {self._settings.send_timeout_s:g} s"
            return MailOutcome(alert.attempt_id, alert.kind, FAILED, failure=failure)
        except Exception as e:  # noqa: BLE001 - a refused send is an outcome, not an error
            return MailOutcome(alert.attempt_id, alert.kind, FAILED, failure=failure_text(e))
        return MailOutcome(alert.attempt_id, alert.kind, ACCEPTED, message_id=str(message_id))

    # -- the banner ---------------------------------------------------------------

    async def banners(self, user: User) -> list[Banner]:
        """The alerts this person is shown right now, for their own quizzes only. A read."""
        settings = self._settings
        return await self._repo.banners(user.email, self._clock.now_ms(), settings.grace_ms, settings.banners)

    async def dismiss(self, user: User, attempt_id: str, kind: object) -> list[Banner]:
        """Dismiss the banner of one alert of this person's quiz, and give what is still
        shown. A quiz that is not theirs reads as one that does not exist."""
        if kind not in KINDS:
            raise Invalid(f"kind must be one of: {', '.join(KINDS)}")
        if not await self._repo.dismiss(user.email, attempt_id, kind, self._clock.now_ms()):
            raise NotFound("attempt not found")
        return await self.banners(user)
