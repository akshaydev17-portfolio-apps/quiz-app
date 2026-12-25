"""D1-backed evaluation state: the admin's keys and ordered entries, the spend ledger,
the claims and marks on ``attempt_text_marks``, and how each model endpoint that has failed
stands (``evaluation_endpoints``).

One model call marks one answer (ADR 0029), in the background, by a run that anything may
cut off (ADR 0030). Five guards hold under concurrent runs, each a single conditional
statement or one batch. D1 is one single-threaded SQLite per database: it runs one
statement, and one batch, at a time, so nothing another invocation sends can land in the
middle of one.

* ``claim`` stamps a run's token on awaiting answers that nobody holds (or whose holder
  claimed them too long ago to still be running), then reads back only the rows carrying
  that token. Two runs can never both send the same answer. A background run takes only
  answers that are due (``next_try_at``) and have not failed for good (``failed_at``); an
  admin re-run takes those too, and starts a failed answer's counts again. How long a claim
  must have stood before it counts as left behind is one rule (``_FREE``).
* ``reserve`` inserts the call's ledger row only if this month's spend of the entry plus
  the reservation stays within the entry's cap (when it has one), the daily quotas still
  have room, and fewer than the cap of calls are in flight at the call's model endpoint. A
  marking call (``Gate``) is also refused while its endpoint is paused or its key is
  marked and not yet due its one test call, and an endpoint that has failed takes one call
  at a time. A refused insert writes nothing. The row is the slot: a ledger row with no
  outcome yet is a call in flight, settling it frees the slot, and a row whose holder was
  cut off stops counting once it is older than the lease.
* ``save_mark`` is the only writer of a written mark. In one transaction it writes that
  answer's mark, under the claim (a row whose claim moved on is left alone), and re-totals
  the attempt's score from every stored row. Marks of one attempt that finish at the same
  time therefore each total over all the rows stored before them, and the last one stored
  totals over all of them, in any order.
* ``retry`` makes an answer that "couldn't be marked" wait again, in one statement that
  also counts the retry against its taker's five a day (ADR 0032). It changes nothing unless
  the answer is still given up on and nobody holds it, so two retries of one answer, or a
  retry of an answer a run has taken, leave one waiting answer and one count.
* ``release`` and ``settle`` hand a claimed answer back, still awaiting, also under the
  claim, with when it may be tried again, its counts of failed calls, and ``failed_at``
  once it "couldn't be marked". Neither ever writes an award, and neither undoes a wake
  (``wake_waiting``, or a key's mark cleared) that came while the answer was held.

Key values reach this module only sealed (``keycipher``); it never sees a plaintext key.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..errors import Conflict, NotFound
from ..models import AWAITING, FLAGGED, MARKED, set_name
from ..rubric import shorten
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
    """One awaiting answer, with what marking it needs from its attempt: one a run holds, or
    one read without a claim (``awaiting_answers``)."""

    attempt_id: str
    question_id: int
    user_email: str
    reveal_answers: bool
    max_marks: float
    prompt: str
    model_answer: str
    key_points: tuple[str, ...]
    text: str
    #: Unusable replies and calls with no usable response so far (``bad_replies``,
    #: ``lost_calls``): what the run adds one to, since only the claim's holder writes them.
    bad_replies: int = 0
    lost_calls: int = 0


@dataclass(frozen=True)
class HandBack:
    """One claimed answer handed back, still awaiting. ``next_try_at`` is when background
    marking may try it again (``None``: at the next run), and never sooner than the end of
    ``endpoint``'s pause as it is stored when this is written, or than ``sooner_at`` when
    that comes first: an entry before the paused one is worth another look then.
    ``bad_replies`` and ``lost_calls`` replace the stored counts (``None``: unchanged).
    ``failed_at`` set means the answer "couldn't be marked": no award is written and
    background marking leaves it alone."""

    attempt_id: str
    question_id: int
    reason: str | None
    next_try_at: int | None = None
    endpoint: str | None = None
    sooner_at: int | None = None
    bad_replies: int | None = None
    lost_calls: int | None = None
    failed_at: int | None = None


@dataclass(frozen=True)
class EndpointState:
    """How a model endpoint that has failed stands: paused until when and why, how many
    failures in a row (``streak``; above 0 it takes one call at a time), and since when."""

    endpoint: str
    paused_until: int | None
    reason: str | None
    streak: int
    failing_since: int | None


@dataclass(frozen=True)
class Backoff:
    """How long an endpoint pauses after a failure: ``first_ms``, doubling with each
    failure in a row up to ``max_ms``; once it has been failing for ``long_after_ms``,
    ``long_wait_ms``. Never less than the provider's own ``retry-after``. Failures are in a
    row only while the endpoint is being tried: one that comes ``max_ms`` or more after the
    last pause ended is the first of a new run."""

    first_ms: int
    max_ms: int
    long_after_ms: int
    long_wait_ms: int


@dataclass(frozen=True)
class EndpointFailure:
    """A call to ``endpoint`` failed at ``at`` in a way that pauses the endpoint for
    everyone. ``retry_after_ms`` is what the provider asked for (0 when it named nothing)."""

    endpoint: str
    reason: str
    at: int
    retry_after_ms: int
    backoff: Backoff


@dataclass(frozen=True)
class EndpointOk:
    """``endpoint`` answered a call at ``at``: its failures are over, unless a pause that
    began while the call was in flight still runs."""

    endpoint: str
    at: int


@dataclass(frozen=True)
class Gate:
    """What a marking call must also pass to be reserved (ADR 0030), judged at ``now``: its
    endpoint is not paused, and its key is not marked, or was marked no later than
    ``key_marked_until``, so that it is due its one test call. An endpoint that has failed
    takes one call at a time. A probe passes no gate."""

    now: int
    key_marked_until: int


@dataclass(frozen=True)
class Queue:
    """Written answers not yet marked: ``awaiting`` (still to be tried), ``failed``
    ("couldn't be marked"), each by reason, and ``flagged`` (scored 0 before ADR 0030)."""

    awaiting: int
    failed: int
    flagged: int
    reasons: dict[str, int]
    failed_reasons: dict[str, int]


@dataclass(frozen=True)
class Reservation:
    """One call's ledger row. ``endpoint`` is the model endpoint it goes to
    (``evaluators.model_endpoint``), which the cap of calls in flight is kept for;
    ``question_id`` is the answer a marking call is counted on (``None`` for a probe); it
    is not part of the row."""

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
    keys, this month's tracked spend by entry, today's attempts evaluated (everyone's and
    one person's, see ``calls_today``), and the endpoints that have failed."""

    entries: list[EvaluatorEntry]
    keys: list[EvaluatorKey]
    spend: dict[int, int]
    evaluated_today: int
    evaluated_today_by_user: int
    endpoints: dict[str, EndpointState] = field(default_factory=dict)


@dataclass(frozen=True)
class KeyMark:
    """A key to mark refused for credit or refused outright (``unusable``, at ``at``), or
    whose mark to clear (``unusable`` ``None``). It applies only while the key is still the
    one that was used (``sealed_key``): one replaced since is left alone."""

    key_id: int
    sealed_key: str
    unusable: str | None
    at: int | None


@dataclass(frozen=True)
class MarkToSave:
    """One answer's mark, for ``save_mark``: ``status`` is ``marked`` (with its level, award
    and feedback), written only while ``claim`` still holds the answer. ``provider`` and
    ``model`` are who marked it. (``flagged``, 0 with a reason, is what marking wrote for an
    unusable reply before ADR 0030; nothing writes it now, and the rows that have it keep
    it.)"""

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


@dataclass(frozen=True)
class TakerRetry:
    """Whose retry it is and what it is counted against (``retry``): the person, the UTC
    ``day``, and how many retries of one answer a day may hold."""

    email: str
    day: str
    limit: int


@dataclass(frozen=True)
class FailedAnswer:
    """One answer that "couldn't be marked", as the admin's list shows it: whose, of which
    quiz (the name its attempt started under), which question (``position`` from 0, in the
    order it was served), since when, why (the stored reason) and after how many calls."""

    attempt_id: str
    question_id: int
    user_email: str
    display_name: str | None
    quiz: str
    position: int
    prompt: str
    failed_at: int
    reason: str | None
    tries: int


#: Why ``retry`` changed nothing: no such answer (or not this person's); it is not one that
#: "couldn't be marked" (it is marked, waiting again, or a run holds it); its taker has had
#: every retry of the day.
RETRY_NO_ANSWER, RETRY_NOT_FAILED, RETRY_NONE_LEFT = "no_answer", "not_failed", "none_left"

#: Why ``reserve`` refused a call.
REFUSED_QUOTA_GLOBAL, REFUSED_QUOTA_USER, REFUSED_CAP, REFUSED_BUSY = "quota_global", "quota_user", "cap", "busy"
#: A marking call only (``Gate``): its key is marked and not due a test call; its endpoint is paused.
REFUSED_KEY, REFUSED_PAUSED = "key", "paused"


@dataclass(frozen=True)
class Settlement:
    cost_micros: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    http_status: int | None
    request_id: str | None
    outcome: str


LOST_CALL_LIMIT = 6
"""Calls lost (no usable response) one answer may have. The sixth makes it "couldn't be
marked". An answer that failed with this many is one that a wake by the admin revives."""

_MINUTE_MS = 60 * 1000
CUT_OFF_WAITS_MS = tuple(minutes * _MINUTE_MS for minutes in (3, 6, 12, 24, 48, 60))
"""How old a claim must be before it is taken for one whose run never finished (the Worker
was cut off) and any run may take it over: by how often the answer's run was cut off before
(``cut_offs``), the last for every time after. The first is longer than any run can hold a
claim. A late reply from the run that lost the claim cannot save or hand back: both are
written under the claim."""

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


def _unique_clash(error: Exception) -> bool:
    return "UNIQUE constraint failed" in str(error)


def _endpoint(row: dict) -> EndpointState:
    return EndpointState(row["endpoint"], row["paused_until"], row["reason"], row["streak"], row["failing_since"])


_ENDPOINT_COLUMNS = "endpoint, paused_until, reason, streak, failing_since"

FEEDBACK_COLUMN_MAX = 400
"""The most characters the ``feedback`` column holds: its CHECK in migration 0009, which
cannot be widened without rebuilding the table."""


def _feedback_columns(feedback: str | None) -> tuple[str | None, str | None]:
    """A mark's feedback as its two columns hold it, ``feedback`` and ``feedback_full``
    (migration 0017). Feedback that fits the first is stored there alone. Longer feedback
    is stored whole in ``feedback_full``, which readers prefer, and ``feedback`` holds the
    sentences of it that fit: what a Worker from before 0017 shows, and what keeps that
    column's CHECK from ever failing the save of a mark."""
    if feedback is None or len(feedback) <= FEEDBACK_COLUMN_MAX:
        return feedback, None
    return shorten(feedback, FEEDBACK_COLUMN_MAX), feedback


#: Answers a background run may take, as SQL over ``attempt_text_marks`` (alias ``m`` or
#: none). The literals match ``idx_attempt_text_marks_due``, so the index serves it.
_OPEN = f"status = '{AWAITING}' AND failed_at IS NULL"
#: Answers no run holds: unclaimed, or claimed longer ago than ``CUT_OFF_WAITS_MS`` allows.
#: Binds: now.
_FREE = ("(claim IS NULL OR claimed_at < ? - CASE cut_offs "
         + " ".join(f"WHEN {n} THEN {wait}" for n, wait in enumerate(CUT_OFF_WAITS_MS[:-1]))
         + f" ELSE {CUT_OFF_WAITS_MS[-1]} END)")


_ANSWERS = (
    "SELECT m.attempt_id, m.attempt_question_id, m.max_marks, m.bad_replies, m.lost_calls, "
    "a.user_email, a.reveal_answers, aq.prompt, aq.model_answer, aq.key_points, t.body "
    "FROM attempt_text_marks m "
    "JOIN attempts a ON a.id = m.attempt_id "
    "JOIN attempt_questions aq ON aq.id = m.attempt_question_id "
    "JOIN attempt_text_answers t ON t.attempt_id = m.attempt_id "
    " AND t.attempt_question_id = m.attempt_question_id"
)


def _answer(row: dict) -> ClaimedAnswer:
    return ClaimedAnswer(
        attempt_id=row["attempt_id"], question_id=row["attempt_question_id"],
        user_email=row["user_email"], reveal_answers=bool(row["reveal_answers"]),
        max_marks=row["max_marks"], prompt=row["prompt"], model_answer=row["model_answer"] or "",
        key_points=key_points_from_json(row["key_points"]), text=row["body"],
        bad_replies=row["bad_replies"], lost_calls=row["lost_calls"],
    )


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
        credential, which clears the last reading. Unnamed parts stay as they are. The same
        transaction wakes the waiting answers (``wake_waiting``)."""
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
            await self._db.batch([
                self._db.prepare(f"UPDATE evaluator_keys SET {', '.join(sets)} WHERE id = ?").bind(*values, key_id),
                self._wake_waiting(),
            ])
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

    async def mark_key(self, mark: KeyMark) -> None:
        """Mark the key refused, as an admin's check of it found."""
        await self._mark_key(mark).run()

    async def check_passed(self, key_id: int, sealed_key: str, endpoint: str, now: int) -> None:
        """The key and the endpoint answered an admin's check: in one transaction, clear the
        key's mark, end the endpoint's pause and failures, and wake the waiting answers."""
        await self._db.batch([
            self._mark_key(KeyMark(key_id, sealed_key, None, None)),
            self._db.prepare(
                "UPDATE evaluation_endpoints SET paused_until = NULL, reason = NULL, streak = 0, "
                "failing_since = NULL, updated_at = ? WHERE endpoint = ?"
            ).bind(now, endpoint),
            self._wake_waiting(),
        ])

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
            self._db.prepare(f"SELECT {_ENDPOINT_COLUMNS} FROM evaluation_endpoints"),
        ])
        today = results[3].results[0]
        return Routing(
            entries=[_entry(row) for row in results[0].results],
            keys=[_key(row) for row in results[1].results],
            spend={row["entry_id"]: row["spent"] or 0 for row in results[2].results},
            evaluated_today=today["everyone"],
            evaluated_today_by_user=today["mine"],
            endpoints={row["endpoint"]: _endpoint(row) for row in results[4].results},
        )

    async def reserve(
        self, r: Reservation, cap_micros: int | None, global_limit: int | None, user_limit: int | None,
        slot_limit: int, in_flight_since: int, gate: Gate | None = None,
    ) -> str | None:
        """Reserve one call: its ledger row, which is also its slot at the model endpoint.

        The row is inserted only if the entry's cap and the daily quotas allow it (a ``None``
        cap or limit is not enforced; the quotas count other attempts than this one) and
        fewer than ``slot_limit`` calls are in flight at ``r.endpoint``: ledger rows of that
        endpoint with no outcome yet, created after ``in_flight_since`` (now minus the
        lease). The count and the insert are one statement, so two requests can never both
        take the last slot. In the same transaction a marking call is counted on its answer
        (``tries``).

        With ``gate`` (every marking call, ADR 0030) the row is also not inserted while the
        endpoint is paused, or while the key is marked and was marked after
        ``gate.key_marked_until``; and an endpoint that has failed and whose pause is over
        takes one call at a time, not ``slot_limit``. A call reserved on a marked key is
        that key's test call: the same transaction moves the key's mark time to now, so the
        next one is not due until the retry time has passed again, whoever asks.

        ``None`` when the call was reserved; else why not, one of ``REFUSED_*``. A quota is
        named before the cap, the cap before a marked key or a paused endpoint, and a full
        endpoint last, because only a full endpoint is worth waiting for."""
        in_flight = ("(SELECT COUNT(*) FROM evaluation_calls "
                     "WHERE endpoint = ? AND outcome IS NULL AND created_at > ?)")
        spent = ("(SELECT COALESCE(SUM(COALESCE(cost_micros, reserved_micros)), 0) FROM evaluation_calls "
                 "WHERE entry_id = ? AND month = ?)")
        everyone = ("(SELECT COUNT(DISTINCT attempt_id) FROM evaluation_calls "
                    f"WHERE day = ? AND {_MARKING} AND attempt_id IS NOT ?)")
        mine = ("(SELECT COUNT(DISTINCT attempt_id) FROM evaluation_calls "
                f"WHERE day = ? AND user_email = ? AND {_MARKING} AND attempt_id IS NOT ?)")
        paused_until = "(SELECT paused_until FROM evaluation_endpoints WHERE endpoint = ?)"
        key_marked_at = "(SELECT unusable_at FROM evaluator_keys WHERE id = ? AND unusable IS NOT NULL)"
        failing = "EXISTS (SELECT 1 FROM evaluation_endpoints WHERE endpoint = ? AND streak > 0)"
        binds = [
            r.token, r.entry_id, r.key_id, r.provider, r.model, r.endpoint, r.attempt_id,
            r.user_email, r.trigger, r.day, r.month, r.reserved_micros, r.rubric, r.created_at,
            cap_micros, r.entry_id, r.month, r.reserved_micros, cap_micros,
            global_limit, r.day, r.attempt_id, global_limit,
            user_limit, r.day, r.user_email, r.attempt_id, user_limit,
        ]
        if gate is None:
            gated = f"AND {in_flight} < ? "
            binds += [r.endpoint, in_flight_since, slot_limit]
        else:
            key_marked_since = ("EXISTS (SELECT 1 FROM evaluator_keys WHERE id = ? AND unusable IS NOT NULL "
                                "AND unusable_at > ?)")
            gated = (f"AND COALESCE({paused_until}, 0) <= ? "
                     f"AND NOT {key_marked_since} "
                     f"AND {in_flight} < CASE WHEN {failing} THEN 1 ELSE ? END ")
            binds += [r.endpoint, gate.now, r.key_id, gate.key_marked_until,
                      r.endpoint, in_flight_since, r.endpoint, slot_limit]
        statements = [
            self._db.prepare(
                "INSERT INTO evaluation_calls (token, entry_id, key_id, provider, model, endpoint, attempt_id, "
                "user_email, trigger, day, month, reserved_micros, rubric, created_at) "
                "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE "
                f"(? IS NULL OR {spent} + ? <= ?) "
                f"AND (? IS NULL OR {everyone} < ?) "
                f"AND (? IS NULL OR {mine} < ?) "
                f"{gated}"
                "RETURNING id"
            ).bind(*binds),
            # Read only when the insert was refused, to say why.
            self._db.prepare(
                f"SELECT {spent} AS spent, {everyone} AS everyone, {mine} AS mine, {in_flight} AS in_flight, "
                f"{paused_until} AS paused_until, {key_marked_at} AS key_marked_at"
            ).bind(r.entry_id, r.month, r.day, r.attempt_id, r.day, r.user_email, r.attempt_id,
                   r.endpoint, in_flight_since, r.endpoint, r.key_id),
        ]
        reserved = "EXISTS (SELECT 1 FROM evaluation_calls WHERE token = ?)"
        if r.attempt_id is not None and r.question_id is not None:
            statements.append(self._db.prepare(
                "UPDATE attempt_text_marks SET tries = tries + 1 WHERE attempt_id = ? AND attempt_question_id = ? "
                f"AND {reserved}"
            ).bind(r.attempt_id, r.question_id, r.token))
        if gate is not None:
            statements.append(self._db.prepare(
                f"UPDATE evaluator_keys SET unusable_at = ? WHERE id = ? AND unusable IS NOT NULL AND {reserved}"
            ).bind(gate.now, r.key_id, r.token))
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
        if gate is not None and seen["key_marked_at"] is not None and seen["key_marked_at"] > gate.key_marked_until:
            return REFUSED_KEY
        if gate is not None and (seen["paused_until"] or 0) > gate.now:
            return REFUSED_PAUSED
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
            "UPDATE evaluator_keys SET unusable = ?, unusable_at = ? WHERE id = ? AND sealed_key = ?"
        ).bind(mark.unusable, mark.at if mark.unusable else None, mark.key_id, mark.sealed_key)

    def _endpoint_failed(self, f: EndpointFailure):
        """Pause the endpoint. A first failure, or one after its pause had ended (the test
        call's), adds one to the streak and pauses for the wait that streak has earned, or
        for the provider's ``retry-after`` when that is longer. When that pause ended
        ``max_ms`` ago or more, nothing was tried in between, so this is a first failure
        again: the time in which there was nothing to do is not time spent failing. A
        failure that arrives while the endpoint is already paused belongs to a call that was
        in flight when the pause began: it is the same failure seen again, so the streak
        stays and the pause is only made to last at least its ``retry-after``."""
        b = f.backoff
        paused = "paused_until IS NOT NULL AND paused_until > excluded.updated_at"
        idle = "paused_until IS NOT NULL AND excluded.updated_at - paused_until >= ?"
        return self._db.prepare(
            "INSERT INTO evaluation_endpoints (endpoint, paused_until, reason, streak, failing_since, updated_at) "
            "VALUES (?, ? + MAX(?, ?), ?, 1, ?, ?) "
            "ON CONFLICT(endpoint) DO UPDATE SET "
            f"paused_until = CASE WHEN {paused} THEN MAX(paused_until, excluded.updated_at + ?) "
            f" WHEN {idle} THEN excluded.updated_at + MAX(?, ?) "
            " WHEN streak > 0 AND failing_since IS NOT NULL AND excluded.updated_at - failing_since >= ? "
            "  THEN excluded.updated_at + MAX(?, ?) "
            " ELSE excluded.updated_at + MAX(?, MIN(? << MIN(streak, 20), ?)) END, "
            f"streak = CASE WHEN {paused} THEN streak WHEN {idle} THEN 1 ELSE streak + 1 END, "
            f"failing_since = CASE WHEN streak = 0 OR failing_since IS NULL OR ({idle}) THEN excluded.updated_at "
            " ELSE failing_since END, "
            f"reason = CASE WHEN {paused} THEN reason ELSE excluded.reason END, "
            "updated_at = excluded.updated_at"
        ).bind(
            f.endpoint, f.at, f.retry_after_ms, b.first_ms, f.reason, f.at, f.at,
            f.retry_after_ms,
            b.max_ms, f.retry_after_ms, b.first_ms,
            b.long_after_ms, f.retry_after_ms, b.long_wait_ms,
            f.retry_after_ms, b.first_ms, b.max_ms,
            b.max_ms, b.max_ms,
        )

    def _endpoint_ok(self, ok: EndpointOk):
        return self._db.prepare(
            "UPDATE evaluation_endpoints SET paused_until = NULL, reason = NULL, streak = 0, "
            "failing_since = NULL, updated_at = ? "
            "WHERE endpoint = ? AND streak > 0 AND (paused_until IS NULL OR paused_until <= ?)"
        ).bind(ok.at, ok.endpoint, ok.at)

    def _endpoint_statement(self, endpoint: EndpointFailure | EndpointOk):
        return self._endpoint_failed(endpoint) if isinstance(endpoint, EndpointFailure) else self._endpoint_ok(endpoint)

    def _hand_back(self, claim: str, b: HandBack):
        """Hand one answer back under the claim. ``claim`` set ``next_try_at`` to the time of
        the claim, so an earlier time or none means the answer was woken while it was held:
        it stays due at once, whatever the run decided before it could know. When the admin
        woke it (none) and its calls lost have just reached the limit, it is revived, as it
        would have been had it failed a moment sooner."""
        woken = "COALESCE(next_try_at, 0) < claimed_at"
        revived = f"next_try_at IS NULL AND ? >= {LOST_CALL_LIMIT}"
        return self._db.prepare(
            "UPDATE attempt_text_marks SET claim = NULL, claimed_at = NULL, reason = ?, "
            f"next_try_at = CASE WHEN {woken} THEN NULL ELSE NULLIF(MAX(COALESCE(?, 0), COALESCE("
            "(SELECT MIN(paused_until, COALESCE(?, paused_until)) FROM evaluation_endpoints WHERE endpoint = ?), "
            "0)), 0) END, "
            "bad_replies = COALESCE(?, bad_replies), "
            f"lost_calls = CASE WHEN {revived} THEN 0 ELSE COALESCE(?, lost_calls) END, "
            f"failed_at = CASE WHEN {revived} THEN NULL ELSE ? END "
            f"WHERE attempt_id = ? AND attempt_question_id = ? AND claim = ? AND status = '{AWAITING}'"
        ).bind(b.reason, b.next_try_at, b.sooner_at, b.endpoint, b.bad_replies, b.lost_calls, b.lost_calls,
               b.lost_calls, b.failed_at, b.attempt_id, b.question_id, claim)

    def _wake_for_key(self, own: HandBack | None = None):
        """A key's mark was cleared by a call that worked: every waiting answer is due now,
        except ``own``, the one that made the call, which waits as its own reply decides. The
        time is set to 0, not to none: due all the same, but not the admin's doing, so it
        revives nothing (``_hand_back``)."""
        return self._db.prepare(
            f"UPDATE attempt_text_marks SET next_try_at = 0 WHERE {_OPEN} AND next_try_at IS NOT NULL "
            "AND NOT (attempt_id = ? AND attempt_question_id = ?)"
        ).bind(own.attempt_id if own else "", own.question_id if own else 0)

    async def settle(
        self, token: str, s: Settlement, key_mark: KeyMark | None = None,
        endpoint: EndpointFailure | EndpointOk | None = None, back: tuple[str, HandBack] | None = None,
    ) -> None:
        """Record how a call ended, which frees its slot. In the same transaction: with
        ``key_mark``, mark its key, or clear it and wake the answers waiting; with
        ``endpoint``, pause its endpoint or end the endpoint's failures; with ``back`` (the
        claim and the hand-back), hand its answer back under the claim, after the endpoint's
        pause is stored so that the answer can wait for it."""
        statements = [self._settle(token, s)]
        if key_mark is not None:
            statements.append(self._mark_key(key_mark))
            if key_mark.unusable is None:
                statements.append(self._wake_for_key(back[1] if back else None))
        if endpoint is not None:
            statements.append(self._endpoint_statement(endpoint))
        if back is not None:
            statements.append(self._hand_back(*back))
        await self._db.batch(statements)

    # -- endpoints -----------------------------------------------------------

    async def list_endpoints(self) -> dict[str, EndpointState]:
        """Every endpoint that has failed and not answered since, by endpoint."""
        rows = (await self._db.prepare(
            f"SELECT {_ENDPOINT_COLUMNS} FROM evaluation_endpoints WHERE streak > 0 OR paused_until IS NOT NULL"
        ).all()).results
        return {row["endpoint"]: _endpoint(row) for row in rows}

    # -- awaiting answers --------------------------------------------------

    async def due(self, now: int) -> bool:
        """Is any answer waiting for a background run at ``now``: awaiting, not failed for
        good, due, and held by no run (``_FREE``)? Two probes of
        ``idx_attempt_text_marks_due``, so it reads no row when nothing is due."""
        row = await self._db.prepare(
            f"SELECT EXISTS (SELECT 1 FROM attempt_text_marks WHERE {_OPEN} AND next_try_at IS NULL AND {_FREE}) "
            f"OR EXISTS (SELECT 1 FROM attempt_text_marks WHERE {_OPEN} AND next_try_at <= ? AND {_FREE}) AS due"
        ).bind(now, now, now).first()
        return bool(row["due"])

    async def claim(
        self, token: str, now: int, limit: int, attempt_id: str | None = None, rerun: bool = False,
    ) -> list[ClaimedAnswer]:
        """Take up to ``limit`` awaiting answers of closed attempts that no run holds
        (``_FREE``: nobody, or a run that never finished): one attempt's, in served order,
        or with no ``attempt_id`` anyone's, the attempt that closed first coming first. Each
        answer is claimed on its own row, so each is later saved or handed back on its own.

        A background run takes only answers that are due at ``now`` and have not failed for
        good. An admin re-run (``rerun``) takes those too, due or not, and a failed answer
        it takes starts again: ``failed_at`` cleared and both counts back to 0. Taking over
        a claim adds one to the answer's ``cut_offs``, which only ever lengthens the wait
        before the next one is taken over. ``next_try_at`` becomes the time of the claim, so
        that a wake while the answer is held can be told (``_hand_back``)."""
        if rerun:
            sets = (", bad_replies = CASE WHEN failed_at IS NULL THEN bad_replies ELSE 0 END, "
                    "lost_calls = CASE WHEN failed_at IS NULL THEN lost_calls ELSE 0 END, failed_at = NULL")
            which, binds = f"m.status = '{AWAITING}'", []
        else:
            sets = ""
            which = f"m.status = '{AWAITING}' AND m.failed_at IS NULL AND (m.next_try_at IS NULL OR m.next_try_at <= ?)"
            binds = [now]
        results = await self._db.batch([
            self._db.prepare(
                f"UPDATE attempt_text_marks SET claim = ?, claimed_at = ?, next_try_at = ?, "
                f"cut_offs = cut_offs + (claim IS NOT NULL){sets} WHERE rowid IN ("
                " SELECT m.rowid FROM attempt_text_marks m"
                " JOIN attempts a ON a.id = m.attempt_id"
                " JOIN attempt_questions aq ON aq.id = m.attempt_question_id"
                f" WHERE {which} AND a.status <> 'in_progress'"
                f" AND {_FREE}"
                " AND (? IS NULL OR m.attempt_id = ?)"
                " ORDER BY a.finished_at, a.id, aq.position LIMIT ?)"
            ).bind(token, now, now, *binds, now, attempt_id, attempt_id, limit),
            self._db.prepare(
                f"{_ANSWERS} WHERE m.claim = ? AND m.status = ? ORDER BY a.finished_at, a.id, aq.position"
            ).bind(token, AWAITING),
        ])
        return [_answer(row) for row in results[1].results]

    async def awaiting_answers(self, attempt_id: str) -> list[ClaimedAnswer]:
        """One attempt's answers without a mark, with everything a call for each would send.
        A read: it claims none of them."""
        rows = (await self._db.prepare(
            f"{_ANSWERS} WHERE m.attempt_id = ? AND m.status = ?"
        ).bind(attempt_id, AWAITING).all()).results
        return [_answer(row) for row in rows]

    async def release(self, token: str, answers: list[HandBack]) -> None:
        """Hand claimed answers back, still awaiting, each noting why for admins and when it
        may be tried again. One transaction; an answer this token no longer holds, or that
        has been marked, is left alone."""
        if not answers:
            return
        await self._db.batch([self._hand_back(token, answer) for answer in answers])

    async def wake_waiting(self) -> None:
        """Make every answer that is waiting for a later time due now: the admin has added
        or changed a key, an entry or a cap, so whatever each was waiting for may be over.
        An answer a run holds is woken too: its hand-back keeps it due. An answer that
        "couldn't be marked" because its calls were lost is revived, with that count back
        to 0; one that failed for its replies or its length stays so. A paused endpoint
        stays paused."""
        await self._wake_waiting().run()

    def _wake_waiting(self):
        lost = f"failed_at IS NOT NULL AND lost_calls >= {LOST_CALL_LIMIT}"
        return self._db.prepare(
            "UPDATE attempt_text_marks SET next_try_at = NULL, "
            f"lost_calls = CASE WHEN {lost} THEN 0 ELSE lost_calls END, failed_at = NULL "
            f"WHERE status = '{AWAITING}' AND ((failed_at IS NULL AND next_try_at IS NOT NULL) OR ({lost}))"
        )

    async def retry(
        self, attempt_id: str, question_ids: list[int], reason: str, taker: TakerRetry | None = None,
    ) -> dict[int, str | None]:
        """Make answers of one attempt that "couldn't be marked" wait again, due at once,
        with their full count of tries, as an answer waiting for its first call is
        (ADR 0032). By question id: ``None`` when this call did it; else why not, one of
        ``RETRY_*``, and then that answer's row has not changed.

        One statement per answer decides and writes: the row is that answer's, still
        awaiting, given up on (``failed_at``) and held by no run. With ``taker`` it must
        also belong to an attempt of that person's, and that person must have a retry left
        for it today: the same statement counts the retry (``retry_day``, ``retry_count``).
        D1 runs one statement at a time, so of two retries sent together the second finds
        ``failed_at`` empty and changes nothing. Without ``taker`` (an admin) there is no
        count, and the taker's is left as it is. The statements of one call are one
        transaction.

        It writes no mark and no award, and nothing but those rows. A run takes each answer
        from here by claiming it, as it does any other (``claim``)."""
        if not question_ids:
            return {}
        counted = int(taker is not None)
        day = taker.day if taker else None
        statements = []
        for question_id in question_ids:
            statements.append(self._db.prepare(
                "UPDATE attempt_text_marks SET failed_at = NULL, bad_replies = 0, lost_calls = 0, "
                "next_try_at = NULL, reason = ?, "
                "retry_count = CASE WHEN ? = 0 THEN retry_count WHEN retry_day IS ? THEN retry_count + 1 ELSE 1 END, "
                "retry_day = CASE WHEN ? = 0 THEN retry_day ELSE ? END "
                f"WHERE attempt_id = ? AND attempt_question_id = ? AND status = '{AWAITING}' "
                "AND failed_at IS NOT NULL AND claim IS NULL "
                "AND (? = 0 OR EXISTS (SELECT 1 FROM attempts a WHERE a.id = attempt_text_marks.attempt_id "
                " AND a.user_email = ? AND a.status <> 'in_progress')) "
                "AND (? = 0 OR retry_day IS NOT ? OR retry_count < ?) "
                "RETURNING attempt_question_id"
            ).bind(
                reason, counted, day, counted, day, attempt_id, question_id,
                counted, taker.email if taker else None, counted, day, taker.limit if taker else None,
            ))
        # Read only for an answer that was not changed, to say why. It follows every write,
        # so an answer just made to wait is told from one that was waiting already by the
        # write's own result, never by this.
        statements.append(self._db.prepare(
            "SELECT m.attempt_question_id, m.status, m.failed_at, m.claim, a.user_email "
            "FROM attempt_text_marks m JOIN attempts a ON a.id = m.attempt_id WHERE m.attempt_id = ?"
        ).bind(attempt_id))
        results = await self._db.batch(statements)
        seen = {row["attempt_question_id"]: row for row in results[-1].results}
        outcome: dict[int, str | None] = {}
        for question_id, written in zip(question_ids, results):
            row = seen.get(question_id)
            if written.results:
                outcome[question_id] = None
            elif row is None or (taker is not None and row["user_email"] != taker.email):
                outcome[question_id] = RETRY_NO_ANSWER
            elif row["status"] != AWAITING or row["failed_at"] is None or row["claim"] is not None:
                outcome[question_id] = RETRY_NOT_FAILED
            else:
                outcome[question_id] = RETRY_NONE_LEFT
        return outcome

    async def failed_answers(self, limit: int) -> list[FailedAnswer]:
        """The answers that "couldn't be marked", anyone's, the one given up on last coming
        first, ``limit`` at most. For admins only."""
        rows = (await self._db.prepare(
            "SELECT m.attempt_id, m.attempt_question_id, m.failed_at, m.reason, m.tries, "
            "a.user_email, u.display_name, a.subtopic_name, a.difficulty, a.style, a.seq, a.title, "
            "aq.position, aq.prompt "
            "FROM attempt_text_marks m "
            "JOIN attempts a ON a.id = m.attempt_id "
            "JOIN attempt_questions aq ON aq.id = m.attempt_question_id "
            "LEFT JOIN users u ON u.email = a.user_email "
            f"WHERE m.status = '{AWAITING}' AND m.failed_at IS NOT NULL "
            "ORDER BY m.failed_at DESC, m.attempt_id, aq.position LIMIT ?"
        ).bind(limit).all()).results
        return [
            FailedAnswer(
                attempt_id=row["attempt_id"], question_id=row["attempt_question_id"],
                user_email=row["user_email"], display_name=row["display_name"],
                quiz=set_name(row["subtopic_name"], row["difficulty"], row["style"], row["seq"], row["title"]),
                position=row["position"], prompt=row["prompt"], failed_at=row["failed_at"],
                reason=row["reason"], tries=row["tries"],
            )
            for row in rows
        ]

    async def save_mark(
        self, mark: MarkToSave, call: tuple[str, Settlement] | None = None, key_mark: KeyMark | None = None,
        endpoint: EndpointOk | None = None,
    ) -> None:
        """Save one answer's mark: the only writer of a written mark (ADR 0029).

        One transaction writes the mark, only while ``mark.claim`` still holds the answer
        and it still awaits, and then re-totals the attempt's score from every stored row:
        its choice results plus every written award. Because the total is recomputed from
        the rows and never added to, marks of one attempt saved at the same time, in any
        order, leave a score equal to the sum of the stored rows.

        ``call`` settles the model call that produced the mark (freeing its slot),
        ``key_mark`` clears its key's mark and wakes the answers waiting, and ``endpoint``
        ends its endpoint's failures, in the same transaction."""
        m = mark
        statements = []
        if call is not None:
            statements.append(self._settle(*call))
        if key_mark is not None:
            statements += [self._mark_key(key_mark), self._wake_for_key()]
        if endpoint is not None:
            statements.append(self._endpoint_ok(endpoint))
        feedback, feedback_full = _feedback_columns(m.feedback if m.status == MARKED else None)
        statements.append(self._db.prepare(
            "UPDATE attempt_text_marks SET status = ?, level = ?, awarded = ?, feedback = ?, feedback_full = ?, "
            "reason = ?, provider = ?, model = ?, claim = NULL, claimed_at = NULL, marked_at = ?, next_try_at = NULL "
            "WHERE attempt_id = ? AND attempt_question_id = ? AND claim = ? AND status = ?"
        ).bind(
            m.status, m.level if m.status == MARKED else None, m.awarded if m.status == MARKED else 0,
            feedback, feedback_full, None if m.status == MARKED else m.reason,
            m.provider, m.model, m.at, m.attempt_id, m.question_id, m.claim, AWAITING,
        ))
        statements.append(self._db.prepare(
            "UPDATE attempts SET score = "
            "(SELECT COALESCE(SUM(awarded_points), 0) FROM attempt_results WHERE attempt_id = ?) + "
            "(SELECT COALESCE(SUM(awarded), 0) FROM attempt_text_marks WHERE attempt_id = ?) "
            "WHERE id = ? AND status <> 'in_progress'"
        ).bind(m.attempt_id, m.attempt_id, m.attempt_id))
        await self._db.batch(statements)

    async def queue(self) -> Queue:
        """The written answers not yet marked, counted (``Queue``)."""
        rows = (await self._db.prepare(
            "SELECT status, failed_at IS NOT NULL AS failed, COALESCE(reason, 'not yet tried') AS reason, "
            "COUNT(*) AS n FROM attempt_text_marks WHERE status IN (?, ?) "
            "GROUP BY status, failed_at IS NOT NULL, reason"
        ).bind(AWAITING, FLAGGED).all()).results
        reasons: dict[str, int] = {}
        failed_reasons: dict[str, int] = {}
        flagged = 0
        for r in rows:
            if r["status"] == FLAGGED:
                flagged += r["n"]
            else:
                into = failed_reasons if r["failed"] else reasons
                into[r["reason"]] = into.get(r["reason"], 0) + r["n"]
        return Queue(awaiting=sum(reasons.values()), failed=sum(failed_reasons.values()), flagged=flagged,
                     reasons=reasons, failed_reasons=failed_reasons)
