"""D1-backed evaluation state: the admin's keys and ordered entries, the spend ledger,
and the claims and marks on ``attempt_text_marks``.

One model call marks one answer (ADR 0029). Four guards hold under concurrent requests,
each a single conditional statement or one batch. D1 is one single-threaded SQLite per
database: it runs one statement, and one batch, at a time, so nothing another invocation
sends can land in the middle of one.

* ``claim`` stamps a request's token on awaiting answers that nobody holds, then reads back
  only the rows carrying that token. Two requests can never both send the same answer.
* ``reserve`` inserts the call's ledger row only if this month's spend of the entry plus
  the reservation stays within the entry's cap (when it has one), the daily quotas still
  have room, and fewer than the cap of calls are in flight at the call's model endpoint. A
  refused insert writes nothing. The row is the slot: a ledger row with no outcome yet is a
  call in flight, settling it frees the slot, and a row whose holder was cut off stops
  counting once it is older than the lease.
* ``save_mark`` is the only writer of a written mark. In one transaction it writes that
  answer's mark, under the claim (a row whose claim moved on is left alone), and re-totals
  the attempt's score from every stored row. Marks of one attempt that finish at the same
  time therefore each total over all the rows stored before them, and the last one stored
  totals over all of them, in any order.
* ``release`` hands a claimed answer back, still awaiting, also under the claim.

Key values reach this module only sealed (``keycipher``); it never sees a plaintext key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from ..errors import Conflict, NotFound
from ..models import AWAITING, FLAGGED, MARKED
from ._rows import key_points_from_json


@dataclass(frozen=True)
class StoredBalance:
    limit_micros: int
    spent_micros: int
    currency: str
    source: str

    @property
    def remaining_micros(self) -> int:
        return self.limit_micros - self.spent_micros


@dataclass(frozen=True)
class EvaluatorKey:
    id: int
    provider: str
    label: str
    sealed_key: str
    hint: str
    settings: dict[str, str]
    sealed_billing: str | None
    billing_settings: dict[str, str] | None
    unusable: str | None
    unusable_at: int | None
    checked_at: int | None
    check_result: str | None
    balance: StoredBalance | None
    balance_at: int | None
    balance_error: str | None
    created_at: int


@dataclass(frozen=True)
class EvaluatorEntry:
    id: int
    key_id: int
    provider: str
    key_label: str
    model: str
    position: int
    monthly_cap_micros: int | None
    input_price_per_mtok: float
    output_price_per_mtok: float


@dataclass(frozen=True)
class ClaimedAnswer:
    """One awaiting answer a request holds, with what marking it needs from its attempt."""

    attempt_id: str
    question_id: int
    user_email: str
    reveal_answers: bool
    max_marks: float
    prompt: str
    model_answer: str
    key_points: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Reservation:
    """One call's ledger row. ``endpoint`` is the model endpoint it goes to
    (``evaluators.model_endpoint``), which the cap of calls in flight is kept for;
    ``question_id`` is the answer a marking call is for (``None`` for a probe)."""

    token: str
    entry_id: int | None
    key_id: int
    provider: str
    model: str
    endpoint: str
    attempt_id: str | None
    question_id: int | None
    user_email: str
    trigger: str
    day: str
    month: str
    reserved_micros: int
    rubric: str
    created_at: int


@dataclass(frozen=True)
class Routing:
    """What one marking run routes by, read together: the entries in the admin's order, the
    keys, this month's tracked spend by entry, and today's attempts evaluated (everyone's
    and one person's, see ``calls_today``)."""

    entries: list[EvaluatorEntry]
    keys: list[EvaluatorKey]
    spend: dict[int, int]
    evaluated_today: int
    evaluated_today_by_user: int


@dataclass(frozen=True)
class KeyMark:
    """A key to mark refused for credit or refused outright (``unusable``, at ``at``), or
    whose mark to clear (``unusable`` ``None``)."""

    key_id: int
    unusable: str | None
    at: int | None


@dataclass(frozen=True)
class MarkToSave:
    """One answer's mark, for ``save_mark``: ``status`` is ``marked`` (with its level, award
    and feedback) or ``flagged`` (0, with the reason), written only while ``claim`` still
    holds the answer. ``provider`` and ``model`` are who marked it (``None`` when no model
    was called)."""

    attempt_id: str
    question_id: int
    claim: str
    status: str
    awarded: float
    at: int
    level: int | None = None
    feedback: str | None = None
    reason: str | None = None
    provider: str | None = None
    model: str | None = None


#: Why ``reserve`` refused a call.
REFUSED_QUOTA_GLOBAL, REFUSED_QUOTA_USER, REFUSED_CAP, REFUSED_BUSY = "quota_global", "quota_user", "cap", "busy"


@dataclass(frozen=True)
class Settlement:
    cost_micros: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    http_status: int | None
    request_id: str | None
    outcome: str


#: ``update_key``'s billing argument: leave the billing credential as it is.
KEEP = object()

_KEY_COLUMNS = (
    "id, provider, label, sealed_key, hint, settings, sealed_billing, billing_settings, unusable, "
    "unusable_at, checked_at, check_result, balance_limit_micros, balance_spent_micros, "
    "balance_currency, balance_source, balance_at, balance_error, created_at"
)
_ENTRY_COLUMNS = (
    "e.id, e.key_id, k.provider, k.label AS key_label, e.model, e.position, e.monthly_cap_micros, "
    "e.input_price_per_mtok, e.output_price_per_mtok"
)
_ENTRIES = "FROM evaluator_entries e JOIN evaluator_keys k ON k.id = e.key_id"
#: The ledger rows that count toward the daily quotas: marking calls, not probes, and not
#: calls the provider refused with an HTTP error, for credit, for the key or otherwise
#: (nobody was marked or billed). The quotas count the distinct attempts among them, so one
#: attempt is one unit however many entries it tries.
_MARKING = ("trigger <> 'check' AND "
            "(outcome IS NULL OR outcome NOT IN ('out_of_credit', 'key_refused', 'http_error'))")
#: Attempts evaluated on a UTC day, everyone's and one person's. Binds: email, day, and an
#: attempt to leave out (or NULL).
_CALLS_TODAY = (
    "SELECT COUNT(DISTINCT attempt_id) AS everyone, "
    "COUNT(DISTINCT CASE WHEN user_email = ? THEN attempt_id END) AS mine "
    f"FROM evaluation_calls WHERE day = ? AND {_MARKING} AND attempt_id IS NOT ?"
)


def _settings(raw: str | None) -> dict[str, str] | None:
    if raw is None:
        return None
    data = json.loads(raw)
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _key(row: dict) -> EvaluatorKey:
    balance = None
    if row["balance_limit_micros"] is not None and row["balance_spent_micros"] is not None:
        balance = StoredBalance(row["balance_limit_micros"], row["balance_spent_micros"],
                                row["balance_currency"] or "USD", row["balance_source"] or "")
    return EvaluatorKey(
        id=row["id"], provider=row["provider"], label=row["label"], sealed_key=row["sealed_key"],
        hint=row["hint"], settings=_settings(row["settings"]) or {}, sealed_billing=row["sealed_billing"],
        billing_settings=_settings(row["billing_settings"]), unusable=row["unusable"],
        unusable_at=row["unusable_at"], checked_at=row["checked_at"], check_result=row["check_result"],
        balance=balance, balance_at=row["balance_at"], balance_error=row["balance_error"],
        created_at=row["created_at"],
    )


def _entry(row: dict) -> EvaluatorEntry:
    return EvaluatorEntry(
        id=row["id"], key_id=row["key_id"], provider=row["provider"], key_label=row["key_label"],
        model=row["model"], position=row["position"], monthly_cap_micros=row["monthly_cap_micros"],
        input_price_per_mtok=row["input_price_per_mtok"], output_price_per_mtok=row["output_price_per_mtok"],
    )


def _placeholders(n: int) -> str:
    return ", ".join("?" for _ in range(n))


def _unique_clash(error: Exception) -> bool:
    return "UNIQUE constraint failed" in str(error)


class D1EvaluationRepository:
    def __init__(self, db):
        self._db = db

    # -- keys ----------------------------------------------------------------

    async def list_keys(self) -> list[EvaluatorKey]:
        rows = (await self._db.prepare(f"SELECT {_KEY_COLUMNS} FROM evaluator_keys ORDER BY id").all()).results
        return [_key(row) for row in rows]

    async def get_key(self, key_id: int) -> EvaluatorKey:
        row = await self._db.prepare(f"SELECT {_KEY_COLUMNS} FROM evaluator_keys WHERE id = ?").bind(key_id).first()
        if row is None:
            raise NotFound("key not found")
        return _key(row)

    async def add_key(
        self, provider: str, label: str, sealed_key: str, hint: str, settings: dict[str, str],
        sealed_billing: str | None, billing_settings: dict[str, str] | None, now: int,
    ) -> int:
        try:
            row = await self._db.prepare(
                "INSERT INTO evaluator_keys (provider, label, sealed_key, hint, settings, sealed_billing, "
                "billing_settings, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id"
            ).bind(
                provider, label, sealed_key, hint, json.dumps(settings), sealed_billing,
                json.dumps(billing_settings) if billing_settings is not None else None, now, now,
            ).first()
        except Exception as e:
            if _unique_clash(e):
                raise Conflict("another key already has that label") from None
            raise
        return row["id"]

    async def update_key(
        self, key_id: int, now: int, label: str | None = None,
        key: tuple[str, str, dict[str, str]] | None = None, billing=KEEP,
    ) -> None:
        """Change the label; replace the key (sealed value, hint, settings), which clears its
        "unusable" mark; and replace (sealed value, settings) or remove (``None``) the billing
        credential, which clears the last reading. Unnamed parts stay as they are."""
        await self.get_key(key_id)
        sets: list[str] = []
        values: list = []
        if label is not None:
            sets.append("label = ?")
            values.append(label)
        if key is not None:
            sealed, hint, settings = key
            sets += ["sealed_key = ?", "hint = ?", "settings = ?", "unusable = NULL", "unusable_at = NULL"]
            values += [sealed, hint, json.dumps(settings)]
        if billing is not KEEP:
            sealed_billing, billing_settings = billing if billing is not None else (None, None)
            sets += ["sealed_billing = ?", "billing_settings = ?", "balance_limit_micros = NULL",
                     "balance_spent_micros = NULL", "balance_currency = NULL", "balance_source = NULL",
                     "balance_at = NULL", "balance_error = NULL"]
            values += [sealed_billing, json.dumps(billing_settings) if billing_settings is not None else None]
        sets.append("updated_at = ?")
        values.append(now)
        try:
            await self._db.prepare(
                f"UPDATE evaluator_keys SET {', '.join(sets)} WHERE id = ?"
            ).bind(*values, key_id).run()
        except Exception as e:
            if _unique_clash(e):
                raise Conflict("another key already has that label") from None
            raise

    async def delete_key(self, key_id: int) -> None:
        """The key and every entry that uses it. Their ledger rows stay."""
        await self.get_key(key_id)
        await self._db.batch([
            self._db.prepare("DELETE FROM evaluator_entries WHERE key_id = ?").bind(key_id),
            self._db.prepare("DELETE FROM evaluator_keys WHERE id = ?").bind(key_id),
        ])

    async def mark_key(self, key_id: int, unusable: str | None, at: int | None) -> None:
        """Mark the key refused for credit or refused outright (``unusable``), or clear the
        mark (``None``)."""
        await self._db.prepare(
            "UPDATE evaluator_keys SET unusable = ?, unusable_at = ? WHERE id = ?"
        ).bind(unusable, at if unusable else None, key_id).run()

    async def record_check(self, key_id: int, at: int, result: str) -> None:
        await self._db.prepare(
            "UPDATE evaluator_keys SET checked_at = ?, check_result = ? WHERE id = ?"
        ).bind(at, result, key_id).run()

    async def record_balance(self, key_id: int, at: int, reading: StoredBalance | None, error: str | None) -> None:
        """Store a reading of the provider's budget, or why it failed (keeping the last good
        reading's figures so the page can still show them, dated)."""
        if reading is None:
            await self._db.prepare(
                "UPDATE evaluator_keys SET balance_error = ? WHERE id = ?"
            ).bind(error, key_id).run()
            return
        await self._db.prepare(
            "UPDATE evaluator_keys SET balance_limit_micros = ?, balance_spent_micros = ?, balance_currency = ?, "
            "balance_source = ?, balance_at = ?, balance_error = NULL WHERE id = ?"
        ).bind(reading.limit_micros, reading.spent_micros, reading.currency, reading.source, at, key_id).run()

    # -- entries -------------------------------------------------------------

    async def list_entries(self) -> list[EvaluatorEntry]:
        rows = (await self._db.prepare(
            f"SELECT {_ENTRY_COLUMNS} {_ENTRIES} ORDER BY e.position, e.id"
        ).all()).results
        return [_entry(row) for row in rows]

    async def get_entry(self, entry_id: int) -> EvaluatorEntry:
        row = await self._db.prepare(f"SELECT {_ENTRY_COLUMNS} {_ENTRIES} WHERE e.id = ?").bind(entry_id).first()
        if row is None:
            raise NotFound("evaluator not found")
        return _entry(row)

    async def add_entry(
        self, key_id: int, model: str, cap_micros: int | None, input_price: float, output_price: float, now: int
    ) -> int:
        await self.get_key(key_id)
        try:
            row = await self._db.prepare(
                "INSERT INTO evaluator_entries (key_id, model, position, monthly_cap_micros, "
                "input_price_per_mtok, output_price_per_mtok, created_at, updated_at) "
                "SELECT ?, ?, COALESCE(MAX(position), -1) + 1, ?, ?, ?, ?, ? FROM evaluator_entries "
                "RETURNING id"
            ).bind(key_id, model, cap_micros, input_price, output_price, now, now).first()
        except Exception as e:
            if _unique_clash(e):
                raise Conflict("that key and model are already in the list") from None
            raise
        return row["id"]

    async def update_entry(
        self, entry_id: int, cap_micros: int | None, input_price: float, output_price: float, now: int
    ) -> None:
        await self.get_entry(entry_id)
        await self._db.prepare(
            "UPDATE evaluator_entries SET monthly_cap_micros = ?, input_price_per_mtok = ?, "
            "output_price_per_mtok = ?, updated_at = ? WHERE id = ?"
        ).bind(cap_micros, input_price, output_price, now, entry_id).run()

    async def delete_entry(self, entry_id: int) -> None:
        await self.get_entry(entry_id)
        await self._db.prepare("DELETE FROM evaluator_entries WHERE id = ?").bind(entry_id).run()

    async def reorder(self, ids: list[int], now: int) -> None:
        await self._db.batch([
            self._db.prepare(
                "UPDATE evaluator_entries SET position = ?, updated_at = ? WHERE id = ?"
            ).bind(position, now, entry_id)
            for position, entry_id in enumerate(ids)
        ])

    # -- the ledger ----------------------------------------------------------

    async def month_spend(self, month: str) -> tuple[dict[int, int], dict[int, int]]:
        """This month's tracked spend in micro-dollars: (by entry, by key). A key's figure
        includes probes of it that no entry took."""
        rows = (await self._db.prepare(
            "SELECT entry_id, key_id, SUM(COALESCE(cost_micros, reserved_micros)) AS spent "
            "FROM evaluation_calls WHERE month = ? GROUP BY entry_id, key_id"
        ).bind(month).all()).results
        by_entry: dict[int, int] = {}
        by_key: dict[int, int] = {}
        for row in rows:
            spent = row["spent"] or 0
            if row["entry_id"] is not None:
                by_entry[row["entry_id"]] = by_entry.get(row["entry_id"], 0) + spent
            by_key[row["key_id"]] = by_key.get(row["key_id"], 0) + spent
        return by_entry, by_key

    async def calls_today(self, day: str, email: str, other_than: str | None = None) -> tuple[int, int]:
        """(attempts evaluated today, this person's attempts evaluated today), leaving out
        the attempt ``other_than`` when given."""
        row = await self._db.prepare(_CALLS_TODAY).bind(email, day, other_than).first()
        return row["everyone"], row["mine"]

    async def routing(self, month: str, day: str, email: str, other_than: str | None) -> Routing:
        """Everything a marking run routes by, in one batch (one round trip to D1)."""
        # Read by position, as every other batch here is: the binding's result is not unpacked.
        results = await self._db.batch([
            self._db.prepare(f"SELECT {_ENTRY_COLUMNS} {_ENTRIES} ORDER BY e.position, e.id"),
            self._db.prepare(f"SELECT {_KEY_COLUMNS} FROM evaluator_keys ORDER BY id"),
            self._db.prepare(
                "SELECT entry_id, SUM(COALESCE(cost_micros, reserved_micros)) AS spent "
                "FROM evaluation_calls WHERE month = ? AND entry_id IS NOT NULL GROUP BY entry_id"
            ).bind(month),
            self._db.prepare(_CALLS_TODAY).bind(email, day, other_than),
        ])
        today = results[3].results[0]
        return Routing(
            entries=[_entry(row) for row in results[0].results],
            keys=[_key(row) for row in results[1].results],
            spend={row["entry_id"]: row["spent"] or 0 for row in results[2].results},
            evaluated_today=today["everyone"],
            evaluated_today_by_user=today["mine"],
        )

    async def reserve(
        self, r: Reservation, cap_micros: int | None, global_limit: int | None, user_limit: int | None,
        slot_limit: int, in_flight_since: int,
    ) -> str | None:
        """Reserve one call: its ledger row, which is also its slot at the model endpoint.

        The row is inserted only if the entry's cap and the daily quotas allow it (a ``None``
        cap or limit is not enforced; the quotas count other attempts than this one) and
        fewer than ``slot_limit`` calls are in flight at ``r.endpoint``: ledger rows of that
        endpoint with no outcome yet, created after ``in_flight_since`` (now minus the
        lease). The count and the insert are one statement, so two requests can never both
        take the last slot. In the same transaction a marking call is counted on its answer
        (``tries``).

        ``None`` when the call was reserved; else why not, one of ``REFUSED_*``. A quota is
        named before the cap and the cap before a full endpoint, because only a full
        endpoint is worth waiting for."""
        in_flight = ("(SELECT COUNT(*) FROM evaluation_calls "
                     "WHERE endpoint = ? AND outcome IS NULL AND created_at > ?)")
        spent = ("(SELECT COALESCE(SUM(COALESCE(cost_micros, reserved_micros)), 0) FROM evaluation_calls "
                 "WHERE entry_id = ? AND month = ?)")
        everyone = ("(SELECT COUNT(DISTINCT attempt_id) FROM evaluation_calls "
                    f"WHERE day = ? AND {_MARKING} AND attempt_id IS NOT ?)")
        mine = ("(SELECT COUNT(DISTINCT attempt_id) FROM evaluation_calls "
                f"WHERE day = ? AND user_email = ? AND {_MARKING} AND attempt_id IS NOT ?)")
        statements = [
            self._db.prepare(
                "INSERT INTO evaluation_calls (token, entry_id, key_id, provider, model, endpoint, attempt_id, "
                "attempt_question_id, user_email, trigger, day, month, reserved_micros, rubric, created_at) "
                "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE "
                f"(? IS NULL OR {spent} + ? <= ?) "
                f"AND (? IS NULL OR {everyone} < ?) "
                f"AND (? IS NULL OR {mine} < ?) "
                f"AND {in_flight} < ? "
                "RETURNING id"
            ).bind(
                r.token, r.entry_id, r.key_id, r.provider, r.model, r.endpoint, r.attempt_id, r.question_id,
                r.user_email, r.trigger, r.day, r.month, r.reserved_micros, r.rubric, r.created_at,
                cap_micros, r.entry_id, r.month, r.reserved_micros, cap_micros,
                global_limit, r.day, r.attempt_id, global_limit,
                user_limit, r.day, r.user_email, r.attempt_id, user_limit,
                r.endpoint, in_flight_since, slot_limit,
            ),
            # Read only when the insert was refused, to say why.
            self._db.prepare(
                f"SELECT {spent} AS spent, {everyone} AS everyone, {mine} AS mine, {in_flight} AS in_flight"
            ).bind(r.entry_id, r.month, r.day, r.attempt_id, r.day, r.user_email, r.attempt_id,
                   r.endpoint, in_flight_since),
        ]
        if r.attempt_id is not None and r.question_id is not None:
            statements.append(self._db.prepare(
                "UPDATE attempt_text_marks SET tries = tries + 1 WHERE attempt_id = ? AND attempt_question_id = ? "
                "AND EXISTS (SELECT 1 FROM evaluation_calls WHERE token = ?)"
            ).bind(r.attempt_id, r.question_id, r.token))
        results = await self._db.batch(statements)
        if results[0].results:
            return None
        seen = results[1].results[0]
        if global_limit is not None and seen["everyone"] >= global_limit:
            return REFUSED_QUOTA_GLOBAL
        if user_limit is not None and seen["mine"] >= user_limit:
            return REFUSED_QUOTA_USER
        if cap_micros is not None and seen["spent"] + r.reserved_micros > cap_micros:
            return REFUSED_CAP
        return REFUSED_BUSY

    def _settle(self, token: str, s: Settlement):
        return self._db.prepare(
            "UPDATE evaluation_calls SET cost_micros = ?, input_tokens = ?, output_tokens = ?, "
            "latency_ms = ?, http_status = ?, request_id = ?, outcome = ? WHERE token = ?"
        ).bind(
            s.cost_micros, s.input_tokens, s.output_tokens, s.latency_ms, s.http_status,
            s.request_id, s.outcome, token,
        )

    def _mark_key(self, mark: KeyMark):
        return self._db.prepare(
            "UPDATE evaluator_keys SET unusable = ?, unusable_at = ? WHERE id = ?"
        ).bind(mark.unusable, mark.at if mark.unusable else None, mark.key_id)

    async def settle(self, token: str, s: Settlement, key_mark: KeyMark | None = None) -> None:
        """Record how a call ended, which frees its slot; with ``key_mark``, mark or clear
        its key in the same transaction."""
        await self._db.batch([self._settle(token, s)] + ([self._mark_key(key_mark)] if key_mark else []))

    # -- awaiting answers --------------------------------------------------

    async def claim(
        self, token: str, now: int, limit: int, attempt_id: str | None = None, stale_before: int | None = None
    ) -> list[ClaimedAnswer]:
        """Take up to ``limit`` awaiting answers of closed attempts that nobody holds (or,
        with ``stale_before``, whose holder claimed them before that time and never
        finished): one attempt's, in served order, or with no ``attempt_id`` anyone's, the
        attempt that closed first coming first. Each answer is claimed on its own row, so
        each is later saved or released on its own."""
        results = await self._db.batch([
            self._db.prepare(
                "UPDATE attempt_text_marks SET claim = ?, claimed_at = ? WHERE rowid IN ("
                " SELECT m.rowid FROM attempt_text_marks m"
                " JOIN attempts a ON a.id = m.attempt_id"
                " JOIN attempt_questions aq ON aq.id = m.attempt_question_id"
                " WHERE m.status = ? AND a.status <> 'in_progress'"
                " AND (m.claim IS NULL OR (? IS NOT NULL AND m.claimed_at < ?))"
                " AND (? IS NULL OR m.attempt_id = ?)"
                " ORDER BY a.finished_at, a.id, aq.position LIMIT ?)"
            ).bind(token, now, AWAITING, stale_before, stale_before, attempt_id, attempt_id, limit),
            self._db.prepare(
                "SELECT m.attempt_id, m.attempt_question_id, m.max_marks, a.user_email, a.reveal_answers, "
                "aq.prompt, aq.model_answer, aq.key_points, t.body "
                "FROM attempt_text_marks m "
                "JOIN attempts a ON a.id = m.attempt_id "
                "JOIN attempt_questions aq ON aq.id = m.attempt_question_id "
                "JOIN attempt_text_answers t ON t.attempt_id = m.attempt_id "
                " AND t.attempt_question_id = m.attempt_question_id "
                "WHERE m.claim = ? AND m.status = ? ORDER BY a.finished_at, a.id, aq.position"
            ).bind(token, AWAITING),
        ])
        return [
            ClaimedAnswer(
                attempt_id=row["attempt_id"], question_id=row["attempt_question_id"],
                user_email=row["user_email"], reveal_answers=bool(row["reveal_answers"]),
                max_marks=row["max_marks"], prompt=row["prompt"], model_answer=row["model_answer"] or "",
                key_points=key_points_from_json(row["key_points"]), text=row["body"],
            )
            for row in results[1].results
        ]

    async def release(self, token: str, answers: list[tuple[str, int, str | None]]) -> None:
        """Hand claimed answers (attempt id, question id, why) back, still awaiting, each
        noting why for admins. One transaction; an answer this token no longer holds, or
        that has been marked, is left alone."""
        if not answers:
            return
        await self._db.batch([
            self._db.prepare(
                "UPDATE attempt_text_marks SET claim = NULL, claimed_at = NULL, reason = ? "
                "WHERE attempt_id = ? AND attempt_question_id = ? AND claim = ? AND status = ?"
            ).bind(reason, attempt_id, question_id, token, AWAITING)
            for attempt_id, question_id, reason in answers
        ])

    async def save_mark(
        self, mark: MarkToSave, call: tuple[str, Settlement] | None = None, key_mark: KeyMark | None = None
    ) -> None:
        """Save one answer's mark: the only writer of a written mark (ADR 0029).

        One transaction writes the mark, only while ``mark.claim`` still holds the answer
        and it still awaits, and then re-totals the attempt's score from every stored row:
        its choice results plus every written award. Because the total is recomputed from
        the rows and never added to, marks of one attempt saved at the same time, in any
        order, leave a score equal to the sum of the stored rows.

        ``call`` settles the model call that produced the mark (freeing its slot) and
        ``key_mark`` clears its key's mark, in the same transaction."""
        m = mark
        statements = []
        if call is not None:
            statements.append(self._settle(*call))
        if key_mark is not None:
            statements.append(self._mark_key(key_mark))
        statements.append(self._db.prepare(
            "UPDATE attempt_text_marks SET status = ?, level = ?, awarded = ?, feedback = ?, reason = ?, "
            "provider = ?, model = ?, claim = NULL, claimed_at = NULL, marked_at = ? "
            "WHERE attempt_id = ? AND attempt_question_id = ? AND claim = ? AND status = ?"
        ).bind(
            m.status, m.level if m.status == MARKED else None, m.awarded if m.status == MARKED else 0,
            m.feedback if m.status == MARKED else None, None if m.status == MARKED else m.reason,
            m.provider, m.model, m.at, m.attempt_id, m.question_id, m.claim, AWAITING,
        ))
        statements.append(self._db.prepare(
            "UPDATE attempts SET score = "
            "(SELECT COALESCE(SUM(awarded_points), 0) FROM attempt_results WHERE attempt_id = ?) + "
            "(SELECT COALESCE(SUM(awarded), 0) FROM attempt_text_marks WHERE attempt_id = ?) "
            "WHERE id = ? AND status <> 'in_progress'"
        ).bind(m.attempt_id, m.attempt_id, m.attempt_id))
        await self._db.batch(statements)

    async def queue(self) -> tuple[int, int, dict[str, int]]:
        """(answers awaiting, answers flagged, awaiting by reason)."""
        rows = (await self._db.prepare(
            "SELECT status, COALESCE(reason, 'not yet tried') AS reason, COUNT(*) AS n "
            "FROM attempt_text_marks WHERE status IN (?, ?) GROUP BY status, reason"
        ).bind(AWAITING, FLAGGED).all()).results
        awaiting = sum(r["n"] for r in rows if r["status"] == AWAITING)
        flagged = sum(r["n"] for r in rows if r["status"] == FLAGGED)
        reasons: dict[str, int] = {}
        for r in rows:
            if r["status"] == AWAITING:
                reasons[r["reason"]] = reasons.get(r["reason"], 0) + r["n"]
        return awaiting, flagged, reasons
