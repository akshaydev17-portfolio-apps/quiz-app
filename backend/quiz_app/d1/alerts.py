"""D1-backed alerts to a quiz's taker (``marking_alerts``, ADR 0033): which quiz has a
problem standing, whether its alert has been raised, what its email came to, and whether
its banner was dismissed.

An alert is about one quiz (an attempt) and one kind of problem, and is raised once:

* ``paused``: marking has stopped before it finished the quiz. In stored terms, an answer
  of it is still to be marked (``awaiting``, not given up on) and waits for a later time
  (``next_try_at`` ahead) either for a reason about marking as a whole (the reasons the
  service names: no evaluator, a limit, a paused endpoint, a marked key) or while a model
  endpoint is paused (``evaluation_endpoints.paused_until`` ahead). The second half is for
  an answer whose own call was lost in the failure that paused the endpoint: its stored
  reason is its own, and its taker is told "Marking paused" all the same (ADR 0031);
* ``could_not_be_marked``: an answer of it was given up on (``failed_at``).

Only a quiz finished after alerts went live can have one (``marking_alert_start``).

``step`` is the whole of a scheduled run's writing, in one batch, which D1 runs as one
transaction with nothing of another invocation in between:

1. every quiz whose problem stands now is noticed, or seen again (``seen_at``);
2. a row not yet raised and not seen for ``grace_ms`` is deleted: the problem went away;
3. the rows that are due are claimed: ``raised_at`` and this run's token are written by
   one ``UPDATE`` whose ``WHERE`` holds everything that decides it (not raised yet, seen
   standing by this very batch, and waited long enough). A second run finds ``raised_at``
   set and changes nothing, so an alert is raised by exactly one run;
4. the claimed rows are read back with what their emails say.

The claim comes before the send, so the worst a cut-off run leaves is an alert whose email
may not have gone out, never one that goes out twice. Nothing here touches a mark, an
attempt or the ledger.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..models import AWAITING, COULD_NOT_BE_MARKED, MARKING_PAUSED, set_name

KINDS = (MARKING_PAUSED, COULD_NOT_BE_MARKED)
"""The kinds of problem an alert is about, as stored (``marking_alerts.kind``) and as the
taker's banner is given them."""

ACCEPTED, FAILED, NO_SENDER = "accepted", "failed", "none"
"""What an alert's email came to (``marking_alerts.mail``): Cloudflare took the message;
it was refused or brought no answer in time; this deployment has no email binding."""

#: An answer still to be marked, and one given up on, as SQL over ``attempt_text_marks m``.
_IN_FLIGHT = f"m.status = '{AWAITING}' AND m.failed_at IS NULL"
_FAILED = f"m.status = '{AWAITING}' AND m.failed_at IS NOT NULL"
#: A quiz that may raise an alert, as SQL over ``attempts a``.
_ELIGIBLE = ("a.status <> 'in_progress' "
             "AND a.finished_at > (SELECT finished_after FROM marking_alert_start WHERE id = 1)")
_COUNT = "(SELECT COUNT(*) FROM attempt_text_marks m WHERE m.attempt_id = al.attempt_id AND {})"
_QUIZ = "a.topic_name, a.subtopic_name, a.difficulty, a.style, a.seq, a.title"


@dataclass(frozen=True)
class RaisedAlert:
    """One alert a run has just raised, with what its email says: whose quiz it is (the
    only address it goes to), the quiz as it was named when it was taken, its score as it
    stands, and how many of its written answers are still to be marked (``waiting``) and
    how many couldn't be (``unmarked``)."""

    attempt_id: str
    kind: str
    user_email: str
    topic: str
    quiz: str
    score: float
    max_score: float
    waiting: int
    unmarked: int

    @property
    def answers(self) -> int:
        """How many answers the alert is about."""
        return self.waiting if self.kind == MARKING_PAUSED else self.unmarked


@dataclass(frozen=True)
class MailOutcome:
    """What a raised alert's email came to, to record on its row."""

    attempt_id: str
    kind: str
    mail: str
    message_id: str | None = None
    failure: str | None = None


@dataclass(frozen=True)
class Banner:
    """One alert a taker is shown: which quiz, what it is about, and how many of its
    answers that is right now."""

    attempt_id: str
    kind: str
    quiz: str
    answers: int


class D1AlertRepository:
    def __init__(self, db, stopped_reasons: tuple[str, ...], recheck_reasons: tuple[str, ...]):
        """``stopped_reasons`` are the reasons marking stores on an answer that waits for
        something about marking as a whole (``services.alerts`` names them), and
        ``recheck_reasons`` those of them that are not about a paused endpoint."""
        self._db = db
        self._reasons = tuple(stopped_reasons)
        self._recheck_reasons = tuple(recheck_reasons)

    def _stopped(self, now: int) -> tuple[str, list]:
        """An answer whose marking has stopped at ``now``, as SQL over ``attempt_text_marks
        m``, with its binds. The literals of ``_IN_FLIGHT`` match
        ``idx_attempt_text_marks_due``, which serves the range on ``next_try_at``."""
        marks = ", ".join("?" * len(self._reasons))
        return (f"{_IN_FLIGHT} AND m.next_try_at > ? AND (m.reason IN ({marks}) OR EXISTS "
                "(SELECT 1 FROM evaluation_endpoints e WHERE e.paused_until > ?))"), [now, *self._reasons, now]

    def _still_stopped(self, now: int, grace_ms: int) -> tuple[str, list]:
        """``_stopped`` as the banner reads it: a wait that ended less than ``grace_ms`` ago
        still counts, until a try has shown whether marking is back.

        After a pause that is until an endpoint answers, which clears its ``paused_until``;
        so an answer a run holds counts too, if it was claimed after the pause ended (one
        claimed earlier had been woken). After any other wait it is until a run takes the
        answer. A woken answer has ``next_try_at`` 0 or none, and does not count."""
        reasons = ", ".join("?" * len(self._reasons))
        rechecks = ", ".join("?" * len(self._recheck_reasons))
        since = now - grace_ms
        return (f"{_IN_FLIGHT} AND ((m.next_try_at > ? AND m.reason IN ({reasons})) OR (m.next_try_at > ? AND ("
                f"(m.claim IS NULL AND m.reason IN ({rechecks})) OR EXISTS "
                "(SELECT 1 FROM evaluation_endpoints e WHERE e.paused_until > ? "
                "AND (m.claim IS NULL OR e.paused_until <= m.next_try_at)))))",
                [now, *self._reasons, since, *self._recheck_reasons, since])

    def _standing(self, kind: str, now: int) -> tuple[str, list]:
        return self._stopped(now) if kind == MARKING_PAUSED else (_FAILED, [])

    async def work(self, now: int) -> bool:
        """Is there anything for ``step`` to do at ``now``: a row not yet raised, or a quiz
        whose problem stands and has no row? One read, and the whole of an idle run."""
        clauses, binds = ["EXISTS (SELECT 1 FROM marking_alerts WHERE raised_at IS NULL)"], []
        for kind in KINDS:
            standing, its_binds = self._standing(kind, now)
            clauses.append(
                "EXISTS (SELECT 1 FROM attempt_text_marks m JOIN attempts a ON a.id = m.attempt_id "
                f"WHERE {standing} AND {_ELIGIBLE} AND NOT EXISTS (SELECT 1 FROM marking_alerts al "
                "WHERE al.attempt_id = m.attempt_id AND al.kind = ?))")
            binds += [*its_binds, kind]
        row = await self._db.prepare(f"SELECT {' OR '.join(clauses)} AS work").bind(*binds).first()
        return bool(row["work"])

    async def step(self, now: int, token: str, wait_ms: int, grace_ms: int, limit: int) -> list[RaisedAlert]:
        """Notice, forget and claim, in one transaction (see the module's text): the alerts
        this call raised, ``limit`` at most, the one noticed first coming first.

        A ``paused`` alert is due once its problem has been standing since ``wait_ms`` ago.
        A ``could_not_be_marked`` one is due as soon as nothing else of the quiz is still to
        be marked, so that its email counts every such answer, and after ``wait_ms`` in any
        case."""
        statements = []
        for kind in KINDS:
            standing, binds = self._standing(kind, now)
            statements.append(self._db.prepare(
                "INSERT INTO marking_alerts (attempt_id, kind, noticed_at, seen_at) "
                "SELECT DISTINCT m.attempt_id, ?, ?, ? FROM attempt_text_marks m "
                f"JOIN attempts a ON a.id = m.attempt_id WHERE {standing} AND {_ELIGIBLE} "
                "ON CONFLICT(attempt_id, kind) DO UPDATE SET seen_at = excluded.seen_at "
                "WHERE marking_alerts.raised_at IS NULL"
            ).bind(kind, now, now, *binds))
        statements.append(self._db.prepare(
            "DELETE FROM marking_alerts WHERE raised_at IS NULL AND seen_at < ?"
        ).bind(now - grace_ms))
        settled = "NOT EXISTS (SELECT 1 FROM attempt_text_marks m WHERE m.attempt_id = al.attempt_id AND {})"
        statements.append(self._db.prepare(
            "UPDATE marking_alerts SET raised_at = ?, claim = ? "
            "WHERE raised_at IS NULL AND seen_at = ? AND rowid IN ("
            " SELECT al.rowid FROM marking_alerts al WHERE al.raised_at IS NULL AND al.seen_at = ?"
            f" AND (al.noticed_at <= ? OR (al.kind = ? AND {settled.format(_IN_FLIGHT)}))"
            " ORDER BY al.noticed_at, al.attempt_id, al.kind LIMIT ?)"
        ).bind(now, token, now, now, now - wait_ms, COULD_NOT_BE_MARKED, limit))
        statements.append(self._db.prepare(
            f"SELECT al.attempt_id, al.kind, a.user_email, a.score, a.max_score, {_QUIZ}, "
            f"{_COUNT.format(_IN_FLIGHT)} AS waiting, {_COUNT.format(_FAILED)} AS unmarked "
            "FROM marking_alerts al JOIN attempts a ON a.id = al.attempt_id WHERE al.claim = ? "
            "ORDER BY al.noticed_at, al.attempt_id, al.kind"
        ).bind(token))
        results = await self._db.batch(statements)
        return [
            RaisedAlert(
                attempt_id=row["attempt_id"], kind=row["kind"], user_email=row["user_email"],
                topic=row["topic_name"], quiz=_quiz(row), score=row["score"] or 0,
                max_score=row["max_score"] or 0, waiting=row["waiting"], unmarked=row["unmarked"],
            )
            for row in results[-1].results
        ]

    async def record(self, token: str, outcomes: list[MailOutcome], now: int) -> None:
        """Write what each email of this run came to, under the run's claim, in one
        transaction."""
        if not outcomes:
            return
        await self._db.batch([
            self._db.prepare(
                "UPDATE marking_alerts SET mail = ?, mail_at = ?, message_id = ?, failure = ? "
                "WHERE attempt_id = ? AND kind = ? AND claim = ?"
            ).bind(o.mail, now, o.message_id, o.failure, o.attempt_id, o.kind, token)
            for o in outcomes
        ])

    async def banners(self, email: str, now: int, grace_ms: int, limit: int) -> list[Banner]:
        """The alerts raised for this person's quizzes that they have not dismissed and
        whose problem still stands at ``now`` (for ``paused``, see ``_still_stopped``), the
        one raised last coming first, ``limit`` at most. A read: it writes nothing, so an
        alert whose problem is over is simply not among them, and is among them again if the
        problem comes back."""
        stopped, binds = self._still_stopped(now, grace_ms)
        rows = (await self._db.prepare(
            f"SELECT al.attempt_id, al.kind, {_QUIZ}, "
            f"{_COUNT.format(_IN_FLIGHT)} AS waiting, {_COUNT.format(_FAILED)} AS unmarked "
            "FROM attempts a JOIN marking_alerts al ON al.attempt_id = a.id "
            "WHERE a.user_email = ? AND al.raised_at IS NOT NULL AND al.dismissed_at IS NULL "
            "AND EXISTS (SELECT 1 FROM attempt_text_marks m WHERE m.attempt_id = al.attempt_id "
            f"AND ((al.kind = ? AND {stopped}) OR (al.kind = ? AND {_FAILED}))) "
            "ORDER BY al.raised_at DESC, al.attempt_id, al.kind LIMIT ?"
        ).bind(email, MARKING_PAUSED, *binds, COULD_NOT_BE_MARKED, limit).all()).results
        return [
            Banner(row["attempt_id"], row["kind"], _quiz(row),
                   row["waiting"] if row["kind"] == MARKING_PAUSED else row["unmarked"])
            for row in rows
        ]

    async def dismiss(self, email: str, attempt_id: str, kind: str, now: int) -> bool:
        """Note that this person dismissed the banner of their quiz's alert. ``False``, with
        nothing written, when the quiz is not theirs. Dismissing twice, or an alert that
        was never raised, changes nothing."""
        mine = "EXISTS (SELECT 1 FROM attempts a WHERE a.id = ? AND a.user_email = ?)"
        results = await self._db.batch([
            self._db.prepare(
                "UPDATE marking_alerts SET dismissed_at = ? WHERE attempt_id = ? AND kind = ? "
                f"AND raised_at IS NOT NULL AND dismissed_at IS NULL AND {mine}"
            ).bind(now, attempt_id, kind, attempt_id, email),
            self._db.prepare(f"SELECT {mine} AS mine").bind(attempt_id, email),
        ])
        return bool(results[1].results[0]["mine"])


def _quiz(row: dict) -> str:
    return set_name(row["subtopic_name"], row["difficulty"], row["style"], row["seq"], row["title"])
