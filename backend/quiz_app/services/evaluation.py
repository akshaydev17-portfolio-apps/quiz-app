"""Marking written answers: who evaluates, within what limits, and what is recorded
(ADR 0030 for marking in the background and recovering by itself; ADR 0029 for one call
per answer and the cap of calls in flight; ADR 0010 for the scheme; keys and money:
ADR 0011).

A marking run is the only path to a model. No request waits for one, and no read starts
one: what a taker is told about an answer without a mark (``taker_statuses``) and whether
marking could take a call right now (``marking_now``) are read from what the runs have
stored, with no call, no claim and no write (ADR 0031). There are three kinds of run:

* the **head start** (``evaluate``): a submit saves the answers, responds, and the same
  invocation goes on to mark that attempt's answers for a few seconds after the response
  (``AttemptService.submit`` hands the run to the runtime);
* the **sweep** (``sweep``): the every-minute cron trigger marks whatever is due, anyone's,
  the attempt that closed first coming first. It is what finishes an attempt longer than a
  head start has room for, picks up a run that was cut off, and resumes when the cause of
  a wait is gone. With nothing due it is one read;
* the admin **re-run** (``rerun``): the same, on a click, and it also takes answers that
  are waiting for a later time or "couldn't be marked".

A **retry** (``retry``, ADR 0032) is not a run and calls nothing. It makes one answer that
"couldn't be marked" wait again, due at once, and the runs above take it from there: its
taker may ask five times a day for each answer, an admin without a count.

One run:

1. claims answers (``D1EvaluationRepository.claim``), each on its own row, so two runs
   never send the same answer. It claims no more than it has room to mark (``_BUDGET``);
   the rest stay as they were. A claim whose run never finished can be taken over after
   3 minutes, and after longer each time it happens to the same answer
   (``CUT_OFF_WAITS_MS``); that never counts towards "couldn't be marked";
2. reads the routing state once: the admin's ordered entries (a key and a model each),
   the keys, this month's spend, today's count for the daily quotas, and which endpoints
   are paused;
3. marks the answers one model call each, at most ``LOCAL_CALLS`` of them at a time,
   starting one only while the run has room for its whole walk (``_Run``) and its time is
   not up (``_DEADLINE_MS``). For each answer it walks the entries in order. An entry is
   passed over, with no call, while its key is marked out of credit or refused and not due
   its hourly test call, when its key cannot be opened, or when its monthly cap has no
   room for the call's conservative estimate. The first entry that can take the call
   reserves it in the ledger, atomically with the cap, the quotas, the cap of calls in
   flight at that model endpoint (``SLOT_LIMIT``), the endpoint's pause and the key's mark;
4. settles each call to its real token cost, logs one line, and in the same transaction
   records what the call means for the answer, the key and the endpoint (the table below);
5. hands back every answer it did not mark, still *awaiting*, with why and with when it may
   be tried again (``next_try_at``).

What a call's result does (ADR 0030):

=============================================  =====================  ===================
Result                                         The answer             The endpoint or key
=============================================  =====================  ===================
A valid verdict                                marked                 failures over
Unusable reply: declined, cut off at           counted                failures over
``max_tokens``, no valid verdict               (``BAD_REPLY_LIMIT``)
429, or 500 to 599                             waits, not counted     endpoint paused
No connection or a lost one, 404 or another    waits, not counted     endpoint paused
status about the entry
Timeout, unreadable body, a status about the   counted                endpoint paused
request (400, 413, 422)                        (``LOST_CALL_LIMIT``)
Key refused (401, 403), no credit (402, the    goes to the next       key marked
spend-limit 429)                               entry, not counted
=============================================  =====================  ===================

An answer that reaches a limit "couldn't be marked" (``failed_at``): no award is written,
it is never scored 0, and background marking leaves it alone. When the admin saves a key or
an entry, or a check passes, one that failed for its calls lost is tried again. A paused endpoint takes no
marking call from any run, and its answers wait for it: they do not go to the next entry
(but an entry before it that they passed over is looked at again when its own time comes).
After its pause it takes one call at a time until one succeeds. A marked key takes one
test call an hour, and only while an answer is waiting for it. Nothing here calls a model
without an answer to mark, and every call, first or retry, passes the same reservation.

Every exception is contained: marking can never fail a submit or a scheduled run.
"""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from uuid import uuid4

from ..clock import Clock
from ..d1.evaluations import (
    CUT_OFF_WAITS_MS,
    LOST_CALL_LIMIT,
    REFUSED_BUSY,
    REFUSED_CAP,
    REFUSED_KEY,
    REFUSED_PAUSED,
    REFUSED_QUOTA_GLOBAL,
    REFUSED_QUOTA_USER,
    RETRY_NONE_LEFT,
    Backoff,
    ClaimedAnswer,
    D1EvaluationRepository,
    EndpointFailure,
    EndpointOk,
    EndpointState,
    EvaluatorEntry,
    EvaluatorKey,
    Gate,
    HandBack,
    KeyMark,
    MarkToSave,
    Queue,
    Reservation,
    Settlement,
    TakerRetry,
)
from ..errors import Forbidden
from ..evaluators import (
    HTTP_ERROR,
    KEY_REFUSED,
    NETWORK,
    OUT_OF_CREDIT,
    REFUSAL,
    TRUNCATED,
    Evaluator,
    EvaluatorReply,
    model_endpoint,
)
from ..models import (
    AWAITING,
    BEING_MARKED,
    COULD_NOT_BE_MARKED,
    LIMIT_REACHED,
    MARKED,
    MARKING_PAUSED,
    NONE_LEFT,
    NOT_NEEDED,
    NOT_SET_UP,
    TOO_LONG_TO_SEND,
    UNMARKED,
    AskAgain,
    Attempt,
    ReviewQuestion,
    TextMark,
    User,
    text_answer_limit,
)
from ..rubric import (
    RUBRIC_VERSION,
    EvaluationItem,
    EvaluationRequest,
    award,
    build_request,
    fits,
    hide_answer_terms,
    parse_reply,
)
from .keyring import BAD_KEY_VALUES, KEY_UNREADABLE, NO_KEY_STORAGE, UNKNOWN_PROVIDER, KeyRing

SUBMIT, RERUN, CHECK = "submit", "rerun", "check"
"""What a ledger row records as its trigger (the ``trigger`` CHECK allows only these)."""

SWEEP = "sweep"
"""The sweep, as a kind of run. Its calls are recorded with trigger ``submit``: a call the
taker's submit caused, made after the response."""

RETRY_UNUSABLE_MS = 60 * 60 * 1000
"""A key marked out of credit or refused is passed over for this long, then takes one test
call from the next answer that reaches it (``D1EvaluationRepository.reserve`` lets one
through and moves the mark's time); a "check now" tries it at once. The app cannot see a
top-up, so this is how marking resumes with nobody touching it."""

SLOT_LIMIT = 5
"""Calls in flight at one model endpoint, at most, across every run, attempt and taker; a
retry or a call passed down the list is a call like any other, and so is a "check now"
probe (ADR 0029). Enforced in the ledger (``D1EvaluationRepository.reserve``)."""

SLOT_LEASE_MS = 60 * 1000
"""How long an unsettled ledger row holds its slot. A call that ends, well or badly, is
settled at once and frees its slot then. A row still unsettled after this long belongs to
a run that was cut off before it could settle, and stops counting. It must outlast the
longest call (``rubric.TIMEOUT_S``) with room to spare, or a slow call would lose its slot
while still in flight."""

SLOT_WAIT_S = 5.0
SLOT_TRIES = 5
"""When the endpoint is full, an answer waits ``SLOT_WAIT_S`` and asks again, up to
``SLOT_TRIES`` times in all, about 20 seconds: longer than one call may run
(``rubric.TIMEOUT_S``), so the calls it found in flight have ended by its last ask. Then it
is handed back, due at the next sweep. Each ask is one query."""

LOCAL_CALLS = 5
"""Answers one run marks at the same time. Not the cap (that is ``SLOT_LIMIT``, in the
database, and holds whatever this is): this keeps one run from asking for slots it could
never hold at once, and keeps its open connections under the six a Worker invocation may
have."""

CALL_SUBREQUESTS = 3
"""What one model call costs a run: the reserve, the call, and the save or settle (each a
single query or batch)."""

SUBMIT_SUBREQUESTS = 30
SWEEP_SUBREQUESTS = 39
RERUN_SUBREQUESTS = 36
"""How many subrequests a head start, a sweep and an admin re-run may spend on model
calls: 10, 13 and 12 calls. On the Workers Free plan an invocation may make 50
subrequests, and every D1 query or batch is one
(https://developers.cloudflare.com/workers/platform/limits/). A head start shares its
invocation with the submit request, which with the run's own claim, routing read and
hand-back makes 14 at most; a sweep's own are 4 (is anything due, claim, routing,
hand-back), and the alerts after it add up to 5 (``alerts.ALERT_SUBREQUESTS``); the rest
of a re-run is 6 (``test_marking_parallel.SubrequestBudgetTest`` and
``test_marking_recovery`` count them). A run claims no more answers than this pays for;
when calls are passed down the list it runs out before every claimed answer is reached,
and those are handed back, due at the next sweep."""

_BUDGET = {SUBMIT: SUBMIT_SUBREQUESTS, SWEEP: SWEEP_SUBREQUESTS, RERUN: RERUN_SUBREQUESTS}

HEAD_START_DEADLINE_MS = 8_000
SWEEP_DEADLINE_MS = 35_000
RERUN_DEADLINE_MS = 60_000
"""How long after it began a run may still start a call (reserve one). The runtime cancels
work that outlives the response 30 seconds after it
(https://developers.cloudflare.com/workers/runtime-apis/context/), so a head start's last
call starts by 8 s and has ended, and been saved, by about 26 s. A sweep must be over before
the next but one begins; a re-run before its claims could be taken for left behind
(``CUT_OFF_WAITS_MS``, 3 minutes at first: a run starts no call after its deadline, and a
call ends within ``rubric.TIMEOUT_S``)."""

_DEADLINE_MS = {SUBMIT: HEAD_START_DEADLINE_MS, SWEEP: SWEEP_DEADLINE_MS, RERUN: RERUN_DEADLINE_MS}

BAD_REPLY_LIMIT = 3
"""Unusable replies one answer may get. The third makes it "couldn't be marked"."""

BAD_REPLY_WAITS_MS = (60_000, 5 * 60_000)
"""How long an answer waits after its first and its second unusable reply."""

REQUEST_REFUSED = (400, 413, 422)
"""Statuses that refuse the request itself, so perhaps this one answer: counted on it as a
call lost, so that it can neither loop nor hold the others up for good. Every other refusal
that is not for the key or for credit is about the entry or the provider."""

LOST_CALL_WAITS_MS = (60_000, 2 * 60_000, 4 * 60_000, 8 * 60_000, 16 * 60_000)
"""How long an answer waits after each call lost, at least: its endpoint's pause, when longer,
is waited out too, unless an entry before it is worth another look sooner. The sixth
(``LOST_CALL_LIMIT``) makes it "couldn't be marked"."""

ENDPOINT_BACKOFF = Backoff(
    first_ms=60_000, max_ms=60 * 60_000, long_after_ms=24 * 60 * 60_000, long_wait_ms=6 * 60 * 60_000,
)
"""An endpoint's pause after a failure: 1, 2, 4, 8, 16, 32, then 60 minutes, by failures in
a row, and never less than the provider's ``retry-after``. After each pause it takes one
call; a success ends the failures. Once it has failed for 24 hours without one success the
pause is 6 hours: four test calls a day, for as long as an answer is waiting for it. Only
time in which it was tried counts: a failure an hour or more after the last pause ended is a
first failure again."""

RECHECK_MS = 60 * 60 * 1000
"""How long an answer waits when nothing can take its call and no call was made: no entry,
every cap reached, a key that cannot be opened, a daily limit. It is looked at again after
this long, at the next UTC midnight if that is sooner (the day and the month roll over
then), and at once when the admin saves a key, an entry or a cap
(``D1EvaluationRepository.wake_waiting``)."""

#: Why answers still await evaluation, as recorded for admins (``attempt_text_marks.reason``).
NO_EVALUATOR = "no evaluator configured"
CAP_REACHED = "monthly cap reached"
OUT_OF_CREDIT_REASON = "out of credit at provider"
KEY_REFUSED_REASON = "key refused by provider"
QUOTA_USER = "daily limit per person reached"
QUOTA_GLOBAL = "daily limit for the site reached"
PROVIDER_ERROR = "provider error"
RATE_LIMITED = "provider rate limit, marking paused"
PROVIDER_DOWN = "provider failing, marking paused"
ENTRY_REFUSED = "entry refused by provider (check its model and address), marking paused"
PAUSED = "marking paused at this model"
CUT_OFF = "reply cut off"
BUSY = "all 5 marking slots busy"
NOT_REACHED = "not reached in this run"
INVALID_REPLY = "invalid reply"
REFUSED = "model declined"
TOO_LONG = "too long to evaluate"

UNUSABLE_REASONS = {OUT_OF_CREDIT: OUT_OF_CREDIT_REASON, KEY_REFUSED: KEY_REFUSED_REASON}
_QUOTAS = {REFUSED_QUOTA_GLOBAL: QUOTA_GLOBAL, REFUSED_QUOTA_USER: QUOTA_USER}

TAKER_STATUS: dict[str, str] = {
    # Nothing that could take a call exists, or its key cannot be opened: the owner's to set up.
    NO_EVALUATOR: NOT_SET_UP,
    NO_KEY_STORAGE: NOT_SET_UP,
    KEY_UNREADABLE: NOT_SET_UP,
    UNKNOWN_PROVIDER: NOT_SET_UP,
    BAD_KEY_VALUES: NOT_SET_UP,
    # The app's own limits.
    CAP_REACHED: LIMIT_REACHED,
    QUOTA_USER: LIMIT_REACHED,
    QUOTA_GLOBAL: LIMIT_REACHED,
    # The endpoint is paused for everyone after a failure.
    RATE_LIMITED: MARKING_PAUSED,
    PROVIDER_DOWN: MARKING_PAUSED,
    ENTRY_REFUSED: MARKING_PAUSED,
    PAUSED: MARKING_PAUSED,
    # The provider refuses the key or has no credit for it: "pause and resume once fixed"
    # (the plan's words for item 2). The key is tested again every hour.
    OUT_OF_CREDIT_REASON: MARKING_PAUSED,
    KEY_REFUSED_REASON: MARKING_PAUSED,
}
"""What an answer that waits for a later time tells its taker, by the reason marking stored
for admins when it handed the answer back (ADR 0031): the reasons that are about marking as
a whole. The taker gets the status, never the reason. After any other reason
(``PROVIDER_ERROR``, ``INVALID_REPLY``, ``REFUSED``, ``CUT_OFF``) the wait is that one
answer's own and says nothing about marking now, so it reads as a due answer does
(``taker_statuses``)."""

_DAY_MS = 24 * 60 * 60 * 1000

TAKER_RETRIES_PER_DAY = 5
"""How many times a day a taker may ask for one answer that "couldn't be marked" to be marked
again (ADR 0032). A day is the UTC day, as for the daily limits; only a retry the server
accepted counts (``D1EvaluationRepository.retry``). An admin's retries are not counted."""

RETRY_REQUESTED = "retry requested"
"""The reason stored on an answer that a retry has made wait again, until a run takes it."""


@dataclass(frozen=True)
class Retried:
    """What a retry did. ``refused`` is ``None`` when the answer waits again, else why not
    (one of ``models.MARKING_UNAVAILABLE``, ``NONE_LEFT``, ``NOT_NEEDED``, ``TOO_LONG_TO_SEND``).
    For an answer that waits again, ``waits_for`` is why marking cannot take it at this
    moment (one of ``models.MARKING_UNAVAILABLE``), or ``None`` when it can: only an admin's
    retry is accepted while it cannot."""

    refused: str | None
    waits_for: str | None = None


@dataclass(frozen=True)
class EvaluationSettings:
    """The numbers the owner has not settled yet, kept as configuration (``settings_from``)
    with these defaults: daily evaluations (attempts evaluated, each one unit however many
    answers it has or entries it tries) that submits may cause, per person and site-wide
    (admins are exempt from the per-person limit, admin re-runs from both); and the cap
    prefilled for a new entry."""

    user_daily: int = 20
    global_daily: int = 300
    default_cap_usd: float = 5.0


def utc_day(now_ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now_ms // 1000))


def utc_month(now_ms: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(now_ms // 1000))


def next_utc_day(now_ms: int) -> int:
    """The next UTC midnight: when a day's count of retries, like the daily limits, starts
    again."""
    return (now_ms // _DAY_MS + 1) * _DAY_MS


def recheck_at(now_ms: int) -> int:
    """When an answer that nothing can take, and that made no call, is looked at again:
    ``RECHECK_MS`` from now, or the next UTC midnight when that is sooner."""
    return min(now_ms + RECHECK_MS, next_utc_day(now_ms))


def estimate_micros(entry: EvaluatorEntry, request: EvaluationRequest) -> int:
    """A ceiling on one call's cost: input tokens taken as one per two characters (English
    runs nearer one per four) and the full ``max_tokens`` of output."""
    input_tokens = math.ceil((len(request.system) + len(request.user)) / 2)
    return math.ceil(input_tokens * entry.input_price_per_mtok
                     + request.max_output_tokens * entry.output_price_per_mtok)


def cost_micros(entry: EvaluatorEntry, input_tokens: int, output_tokens: int) -> int:
    """Micro-dollars: a price per million tokens is micro-dollars per token."""
    return math.ceil(input_tokens * entry.input_price_per_mtok + output_tokens * entry.output_price_per_mtok)


def unusable_now(key: EvaluatorKey, now: int) -> bool:
    """Is the key marked out of credit or refused, and not yet due its test call?"""
    return bool(key.unusable) and key.unusable_at is not None and now < key.unusable_at + RETRY_UNUSABLE_MS


def require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")


@dataclass
class _Walk:
    """One answer's walk down the entries: the room the run keeps back for it."""

    hold: int


@dataclass
class _Passed:
    """What one walk passed over without a call: the last reason, the earliest time worth
    looking again, and the marked keys among them."""

    reason: str | None = None
    until: int | None = None
    keys: tuple[int, ...] = ()

    def over(self, reason: str, until: int | None = None, key: int | None = None) -> None:
        self.reason = reason
        if until is not None:
            self.until = until if self.until is None else min(self.until, until)
        if key is not None:
            self.keys += (key,)


@dataclass(frozen=True)
class _Back:
    """Why a claimed answer is handed back, and when it may be tried again: not before
    ``until`` (``None``: at the next run), and when ``endpoint``'s pause ends or an entry it
    ``passed`` over is worth another look, whichever is first. One woken while the run held
    it is due at once whatever this says (``D1EvaluationRepository.release``)."""

    reason: str
    until: int | None = None
    endpoint: str | None = None
    passed: _Passed | None = None
    lost_calls: int | None = None
    failed_at: int | None = None


@dataclass
class _Run:
    """One marking run's shared state: its kind, the claim it holds its answers under, when
    it stops starting calls, the routing it read once (the keys and endpoints are updated
    as calls mark, clear or pause them, so the answers marked side by side see each other's
    findings), the answers it will hand back, with why, and the room it has left.

    Room is counted in subrequests (``left``). An answer starts its walk only when the run
    can keep back (``held``) a call for every entry the walk may have to try: all of them,
    or as far as the first entry this run has already seen answer (``proven``, a position
    in ``entries``). Without that, answers marked side by side could each spend the room on
    refused calls to the first entries and none would reach one that works. What a walk
    does not use goes back when it ends, so the answers behind it can start."""

    kind: str
    token: str
    left: int
    deadline: int
    entries: list[EvaluatorEntry]
    keys: dict[int, EvaluatorKey]
    spend: dict[int, int]
    endpoints: dict[str, EndpointState]
    global_limit: int | None
    handed_back: dict[tuple[str, int], _Back]
    held: int = 0
    proven: int | None = None
    opened: dict[int, Evaluator | str] = field(default_factory=dict)

    @property
    def trigger(self) -> str:
        """What this run's calls are recorded as in the ledger."""
        return RERUN if self.kind == RERUN else SUBMIT

    def start(self, alone: bool) -> _Walk | None:
        """Keep back the room for one more answer's walk, or ``None`` when there is not
        enough (yet: the walks under way may give some back). While no entry has answered,
        an answer that would be the only one walking (``alone``) starts with whatever is
        left, as long as it is one call: a list longer than a run has room for is still
        tried from the top."""
        depth = len(self.entries) if self.proven is None else self.proven + 1
        want, free = CALL_SUBREQUESTS * max(1, depth), self.left - self.held
        if free < want and not (alone and self.proven is None and free >= CALL_SUBREQUESTS):
            return None
        walk = _Walk(min(want, free))
        self.held += walk.hold
        return walk

    def take_call(self, walk: _Walk) -> bool:
        """Spend one call's worth from the walk's hold, or, when the walk has gone further
        than was kept back for it, from room nobody holds."""
        if walk.hold < CALL_SUBREQUESTS and self.left - self.held + walk.hold < CALL_SUBREQUESTS:
            return False
        used = min(walk.hold, CALL_SUBREQUESTS)
        walk.hold -= used
        self.held -= used
        self.left -= CALL_SUBREQUESTS
        return True

    def give_back(self, walk: _Walk, subrequests: int) -> None:
        """Return what a refused reserve did not spend, to the walk that will ask again."""
        self.left += subrequests
        self.held += subrequests
        walk.hold += subrequests

    def end(self, walk: _Walk) -> None:
        self.held -= walk.hold
        walk.hold = 0

    def answered(self, entry: EvaluatorEntry) -> None:
        position = self.entries.index(entry)
        self.proven = position if self.proven is None else min(self.proven, position)

    def look_again_at(self, passed: _Passed) -> int | None:
        """The earliest time an entry that was passed over is worth another look: the marked
        keys' test calls included, as the answers marked beside this one have left them."""
        times = [self.keys[k].unusable_at + RETRY_UNUSABLE_MS for k in passed.keys
                 if self.keys[k].unusable_at is not None]
        return min(times if passed.until is None else [*times, passed.until], default=None)

    def paused(self, endpoint: str, now: int) -> EndpointState | None:
        """The endpoint's state if it is paused at ``now``, as far as this run knows."""
        state = self.endpoints.get(endpoint)
        return state if state and state.paused_until is not None and now < state.paused_until else None

    def pause(self, endpoint: str, reason: str, now: int, retry_after_ms: int) -> None:
        """Note, for the answers beside this one, that a call just paused the endpoint. The
        time is the least the stored pause can be; answers handed back wait for the stored
        one (``HandBack.endpoint``)."""
        if self.paused(endpoint, now) is None:
            before = self.endpoints.get(endpoint)
            self.endpoints[endpoint] = EndpointState(
                endpoint, now + max(retry_after_ms, ENDPOINT_BACKOFF.first_ms), reason,
                (before.streak if before else 0) + 1, before.failing_since if before and before.streak else now)

    def resumed(self, endpoint: str, now: int) -> None:
        """A call to the endpoint just succeeded: unless a pause still runs, it is healthy."""
        if endpoint in self.endpoints and self.paused(endpoint, now) is None:
            del self.endpoints[endpoint]


class EvaluationService:
    def __init__(
        self,
        repo: D1EvaluationRepository,
        ring: KeyRing,
        clock: Clock,
        settings: EvaluationSettings | None = None,
        log: Callable[[str], None] = print,
        nonce: Callable[[], str] = lambda: secrets.token_hex(8),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        exempt: Callable[[str], bool] = lambda email: False,
    ):
        """``sleep`` is how an answer waits for a slot; tests replace it. ``exempt`` says
        whose answers the per-person daily limit does not apply to (admins), by email: a
        sweep has no signed-in user to ask."""
        self._repo = repo
        self._ring = ring
        self._clock = clock
        self._settings = settings or EvaluationSettings()
        self._log = log
        self._nonce = nonce
        self._sleep = sleep
        self._exempt = exempt

    # -- what a taker is told: reads only -----------------------------------------

    async def marking_now(
        self, email: str, requests: list[EvaluationRequest], other_than: str | None = None,
        *, count_due_key_test: bool = False,
    ) -> list[str | None]:
        """Could each of ``requests``, for answers of this person's, be sent right now?
        ``None`` when it could; else why not, as a taker is told: ``NOT_SET_UP``,
        ``MARKING_PAUSED`` or ``LIMIT_REACHED``. ``other_than`` is the attempt the answers
        belong to, if it exists yet: the daily limits count other attempts.

        One read of what marking has stored (``routing``: the entries, the keys, this
        month's spend, today's count, the endpoints' pauses), judged the way a run walks
        the entries, each request by the cost a run would reserve for it. It makes no model
        call, reserves and claims nothing and writes nothing; a key is opened only to see
        that it opens. One thing is read as stored and not as a run would act on it this
        minute: a key marked refused or out of credit is unusable even when its hourly test
        call is due. With ``count_due_key_test`` that is judged as a run does too
        (``unusable_now``): a retry asks so, since its answer can make the test call."""
        now = self._clock.now_ms()
        routing = await self._repo.routing(utc_month(now), utc_day(now), email, other_than)
        keys = {key.id: key for key in routing.keys}
        entries = [entry for entry in routing.entries if entry.key_id in keys]
        if not entries:
            return [NOT_SET_UP] * len(requests)
        if routing.evaluated_today >= self._settings.global_daily or (
                not self._exempt(email) and routing.evaluated_today_by_user >= self._settings.user_daily):
            return [LIMIT_REACHED] * len(requests)
        opens = {key_id: not isinstance(await self._ring.evaluator(keys[key_id]), str)
                 for key_id in {entry.key_id for entry in entries}}

        def why_not(request: EvaluationRequest) -> str | None:
            why = NOT_SET_UP
            for entry in entries:  # as ``_route_and_call`` passes them over; the last reason stands
                key = keys[entry.key_id]
                if unusable_now(key, now) or (key.unusable and not count_due_key_test):
                    why = MARKING_PAUSED
                    continue
                if not opens[key.id]:
                    why = NOT_SET_UP
                    continue
                cap = entry.monthly_cap_micros
                if cap is not None and routing.spend.get(entry.id, 0) + estimate_micros(entry, request) > cap:
                    why = LIMIT_REACHED
                    continue
                state = routing.endpoints.get(model_endpoint(entry.provider, key.settings, entry.model))
                if state is not None and state.paused_until is not None and now < state.paused_until:
                    return MARKING_PAUSED  # its answers wait for it; they do not move on
                return None
            return why

        return [why_not(request) for request in requests]

    async def start_notice(self, email: str, questions: list[ReviewQuestion]) -> str | None:
        """What the start page warns this person about, for a quiz with these written
        ``questions`` (ADR 0031): ``None`` when an answer to any of them could be marked now.

        Nothing is typed yet, so each question is judged by the most a run could reserve for
        it: the longest answer that may be typed, and the longer wording of the request
        (answers not revealed). At the edge of a cap it may warn slightly early; it is never
        silent when a call would be refused. A limit that stops any of them is named first."""
        found = await self.marking_now(email, [
            build_request(
                EvaluationItem(q.prompt, q.model_answer or "", q.key_points,
                               "x" * text_answer_limit(len(q.model_answer or ""))),
                False, self._nonce())
            for q in questions
        ])
        return LIMIT_REACHED if LIMIT_REACHED in found else next(filter(None, found), None)

    async def taker_statuses(self, attempt: Attempt, marks: dict[int, TextMark]) -> dict[int, str]:
        """What each written answer of ``attempt`` that has no mark tells its taker, by
        question id: one of the five statuses of ``models`` (ADR 0031). Answers that are
        marked, blank or flagged are left out.

        * "Couldn't be marked" (``failed_at``): ``COULD_NOT_BE_MARKED``.
        * Waiting for a later time (``next_try_at`` ahead) for a reason about marking as a
          whole: that reason, stored at its hand-back, decides (``TAKER_STATUS``). Whatever
          ends such a wait early also makes the answer due, so the reason is current.
        * Held by a run: ``BEING_MARKED``. Its call is out or about to be, so whether a new
          one could be made says nothing about it. A claim counts only while it is younger
          than the first of ``CUT_OFF_WAITS_MS``, which is longer than any run can hold one:
          an older one was left behind by a run that was cut off, and its answer reads as a
          due one does.
        * Waiting after a call of its own that was lost or brought no usable reply, or due:
          the stored reason says nothing about marking now. So it reads as what marking
          could do with this very answer right now (``marking_now``), and ``BEING_MARKED``
          when a call could be made: it is tried by itself at its own time.

        A read: no call, no claim, no write."""
        now = self._clock.now_ms()
        statuses: dict[int, str] = {}
        by_now: set[int] = set()
        for question_id, mark in marks.items():
            if mark.status != AWAITING:
                continue
            if mark.failed:
                statuses[question_id] = COULD_NOT_BE_MARKED
            elif mark.claimed_at is not None and now - mark.claimed_at < CUT_OFF_WAITS_MS[0]:
                statuses[question_id] = BEING_MARKED
            elif mark.next_try_at is not None and mark.next_try_at > now and mark.reason in TAKER_STATUS:
                statuses[question_id] = TAKER_STATUS[mark.reason]
            else:
                statuses[question_id] = BEING_MARKED
                by_now.add(question_id)
        if by_now:
            answers = [a for a in await self._repo.awaiting_answers(attempt.id) if a.question_id in by_now]
            found = await self.marking_now(attempt.user_email, [self._request(a) for a in answers], attempt.id)
            statuses.update({a.question_id: why for a, why in zip(answers, found) if why})
        return statuses

    def _request(self, answer: ClaimedAnswer) -> EvaluationRequest:
        """What a call for the answer sends, and what its cost is estimated from."""
        return build_request(_item(answer), answer.reveal_answers, self._nonce())

    # -- retry: an answer that "couldn't be marked" waits again ---------------------

    def ask_again(self, marks: dict[int, TextMark]) -> dict[int, AskAgain]:
        """What the taker may still do today about each answer that "couldn't be marked", by
        question id (ADR 0032): how many retries are left, and when they return once none
        is. An answer too long to send has none and is said to be so: no retry can change
        that. A read of the rows given; it asks the database nothing."""
        now = self._clock.now_ms()
        today = utc_day(now)
        found: dict[int, AskAgain] = {}
        for question_id, mark in marks.items():
            if mark.standing != UNMARKED:
                continue
            if mark.reason == TOO_LONG:
                found[question_id] = AskAgain(0, TAKER_RETRIES_PER_DAY, too_long=True)
                continue
            used = mark.retry_count if mark.retry_day == today else 0
            left = max(0, TAKER_RETRIES_PER_DAY - used)
            found[question_id] = AskAgain(left, TAKER_RETRIES_PER_DAY, None if left else next_utc_day(now))
        return found

    async def retry(self, attempt: Attempt, question_ids: list[int], by_admin: bool = False) -> dict[int, Retried]:
        """Make answers of ``attempt`` that "couldn't be marked" wait again, due at once and
        with item 2's full count of tries (ADR 0032): what each of ``question_ids`` came to.
        No model is called here and no run is started: the caller hands the attempt's head
        start to the runtime (``AttemptService``), and the every-minute sweep takes the
        answers otherwise.

        A taker's retry is refused, with nothing written and nothing counted, when marking
        could not take a call for that answer right now, by the read the taker's statuses
        use (``marking_now``): the answer would only wait, and refusing costs the taker no
        retry. Unlike a status, it counts a marked key whose hourly test call is due as
        usable: the head start makes that call with a retried answer, and if the key is
        still refused the retry is used and the answer waits.

        That read and the write are two steps, so marking may stop in between, and each
        answer is judged alone, so a cap with room for one call lets through every answer
        that would fit alone; the retry is then counted and the answer waits like any
        other. An admin's retry is accepted whatever marking could do now, has no daily
        count and leaves the taker's alone; ``Retried.waits_for`` says why the answer will
        wait. An answer too long to send is refused for both: no retry changes that.

        Whether an answer is still one to retry, whose it is and whether a retry is left
        are decided by the write itself (``D1EvaluationRepository.retry``), so two retries
        at once, or a retry of an answer a run has taken or marked, change a row once or
        not at all."""
        now = self._clock.now_ms()
        waiting = {a.question_id: a for a in await self._repo.awaiting_answers(attempt.id)}
        done: dict[int, Retried] = {}
        fit = []
        for question_id in question_ids:
            answer = waiting.get(question_id)
            if answer is None:  # marked, or never typed: nothing to retry
                done[question_id] = Retried(NOT_NEEDED)
            elif not fits(_item(answer)):
                done[question_id] = Retried(TOO_LONG_TO_SEND)
            else:
                fit.append(answer)
        if not fit:
            return done
        why = dict(zip((a.question_id for a in fit),
                       await self.marking_now(attempt.user_email, [self._request(a) for a in fit], attempt.id,
                                              count_due_key_test=True)))
        if not by_admin:
            done.update({qid: Retried(reason) for qid, reason in why.items() if reason is not None})
        asked = [a.question_id for a in fit if a.question_id not in done]
        taker = None if by_admin else TakerRetry(attempt.user_email, utc_day(now), TAKER_RETRIES_PER_DAY)
        for question_id, refused in (await self._repo.retry(attempt.id, asked, RETRY_REQUESTED, taker)).items():
            if refused is None:
                done[question_id] = Retried(None, why[question_id])
                # Who asked and nothing else: never the answer, an id or an email.
                self._log(json.dumps({"event": "evaluation_retry", "by": "admin" if by_admin else "taker"}))
            else:
                done[question_id] = Retried(NONE_LEFT if refused == RETRY_NONE_LEFT else NOT_NEEDED)
        return done

    # -- marking -------------------------------------------------------------

    async def evaluate(self, attempt: Attempt, quota_exempt: bool = False) -> None:
        """The head start: mark what the attempt has due, as far as one run has room and
        time. Never raises."""
        if attempt.subjective_marks is None or attempt.is_open:
            return
        await self._contained(SUBMIT, attempt, quota_exempt)

    async def sweep(self) -> int:
        """One tick of the every-minute trigger: mark whatever is due, anyone's, as far as
        one run has room and time. With nothing due it makes one read and no call. Returns
        how many attempts it claimed answers of. Never raises."""
        return await self._contained(SWEEP, None, False)

    async def rerun(self, user: User) -> tuple[int, Queue]:
        """Mark answers of any attempt that are not marked yet, waiting for a later time or
        "couldn't be marked" included (those start their counts again), the attempt that
        closed first coming first, as far as one run has room (``RERUN_SUBREQUESTS``).
        Exempt from the daily quotas; never from a cap, the cap of calls in flight, a
        paused endpoint or a marked key. Returns (attempts tried, what is still not
        marked)."""
        require_admin(user)
        tried = await self._contained(RERUN, None, True)
        return tried, await self._repo.queue()

    async def _contained(self, kind: str, attempt: Attempt | None, quota_exempt: bool) -> int:
        try:
            return await self._run(kind, attempt, quota_exempt)
        except Exception as e:  # contained: a submit and a scheduled run succeed whatever happens here
            self._log(json.dumps({"event": "evaluation_error", "error_class": type(e).__name__}))
            return 0

    async def _run(self, kind: str, attempt: Attempt | None, quota_exempt: bool) -> int:
        """One marking run. Returns how many attempts it claimed answers of."""
        now = self._clock.now_ms()
        if kind == SWEEP and not await self._repo.due(now):
            return 0
        token = uuid4().hex
        budget = _BUDGET[kind]
        claimed = await self._repo.claim(
            token, now, budget // CALL_SUBREQUESTS, attempt.id if attempt else None, rerun=kind == RERUN)
        if not claimed:
            return 0
        global_limit = None if kind == RERUN else self._settings.global_daily
        handed_back: dict[tuple[str, int], _Back] = {}
        run = None
        try:
            routing = await self._repo.routing(
                utc_month(now), utc_day(now), attempt.user_email if attempt else "", attempt.id if attempt else None)
            run = _Run(
                kind=kind, token=token, left=budget, deadline=now + _DEADLINE_MS[kind], entries=routing.entries,
                keys={k.id: k for k in routing.keys}, spend=routing.spend, endpoints=dict(routing.endpoints),
                global_limit=global_limit, handed_back=handed_back,
            )
            sendable = [answer for answer in claimed if self._can_be_sent(run, answer, now)]
            # One attempt's run knows its quota standing from the routing read; a sweep's
            # answers are several people's, so each call's reservation decides.
            quota = None
            if attempt is not None:
                user_limit = self._user_limit(run, attempt.user_email, quota_exempt)
                if global_limit is not None and routing.evaluated_today >= global_limit:
                    quota = QUOTA_GLOBAL
                elif user_limit is not None and routing.evaluated_today_by_user >= user_limit:
                    quota = QUOTA_USER
            if quota or not run.entries:
                for answer in sendable:
                    handed_back[(answer.attempt_id, answer.question_id)] = _Back(
                        quota or NO_EVALUATOR, recheck_at(now))
            else:
                await self._mark_side_by_side(run, sendable, quota_exempt)
        except BaseException:
            for answer in claimed:
                handed_back.setdefault((answer.attempt_id, answer.question_id), _Back(NOT_REACHED))
            raise
        finally:
            await self._repo.release(token, [
                self._hand_back(run, attempt_id, question_id, back)
                for (attempt_id, question_id), back in handed_back.items()
            ])
        return len({answer.attempt_id for answer in claimed})

    def _user_limit(self, run: _Run, email: str, quota_exempt: bool) -> int | None:
        if run.kind == RERUN or quota_exempt or self._exempt(email):
            return None
        return self._settings.user_daily

    def _can_be_sent(self, run: _Run, answer: ClaimedAnswer, now: int) -> bool:
        """True when a call may be made for the answer. One too large to ever send "couldn't
        be marked": it is handed back so, with no call."""
        if fits(_item(answer)):
            return True
        run.handed_back[(answer.attempt_id, answer.question_id)] = _Back(TOO_LONG, failed_at=now)
        self._gave_up(TOO_LONG)
        return False

    def _gave_up(self, reason: str) -> None:
        """One line when an answer "couldn't be marked". Never the answer, an id or an email."""
        self._log(json.dumps({"event": "evaluation_gave_up", "reason": reason}))

    def _hand_back(self, run: _Run | None, attempt_id: str, question_id: int, back: _Back) -> HandBack:
        """The hand-back to store, with its time settled now, at the end of the run: an
        answer that was passed over is due by the time one of those entries is worth another
        look. (A key cleared since has woken the answer in the store.)"""
        until, sooner = back.until, run.look_again_at(back.passed) if run and back.passed else None
        if back.endpoint is None and sooner is not None:
            until, sooner = sooner, None
        return HandBack(attempt_id, question_id, back.reason, next_try_at=until, endpoint=back.endpoint,
                        sooner_at=sooner, lost_calls=back.lost_calls, failed_at=back.failed_at)

    async def _mark_side_by_side(self, run: _Run, answers: list[ClaimedAnswer], quota_exempt: bool) -> None:
        """Mark the answers, at most ``LOCAL_CALLS`` at a time, in order. As one finishes,
        the next starts, if the run has room for it (``_Run.start``) and its time is not
        up; those it never starts are handed back, due at the next run."""
        waiting = answers[::-1]
        marking: set[asyncio.Task] = set()
        try:
            while waiting or marking:
                while waiting and len(marking) < LOCAL_CALLS and self._clock.now_ms() <= run.deadline:
                    walk = run.start(alone=not marking)
                    if walk is None:
                        break
                    marking.add(asyncio.ensure_future(self._mark(run, waiting.pop(), walk, quota_exempt)))
                if not marking:
                    break
                _, marking = await asyncio.wait(marking, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:  # the run itself was cancelled: its calls go with it
            for task in marking:
                task.cancel()
            raise
        for answer in waiting:
            run.handed_back[(answer.attempt_id, answer.question_id)] = _Back(NOT_REACHED)

    async def _mark(self, run: _Run, answer: ClaimedAnswer, walk: _Walk, quota_exempt: bool) -> None:
        """Mark one answer, or note why it is handed back. Never raises: one answer's
        failure never stops the others of the run. A failure nobody foresaw may have left a
        call made and not recorded, so it counts on the answer as a call lost: whatever it
        was, it cannot repeat without end."""
        try:
            back = await self._route_and_call(run, answer, walk, quota_exempt)
        except Exception as e:
            self._log(json.dumps({"event": "evaluation_error", "error_class": type(e).__name__}))
            back = self._lost(answer, self._clock.now_ms(), PROVIDER_ERROR, None)
        finally:
            run.end(walk)
        if back is not None:
            run.handed_back[(answer.attempt_id, answer.question_id)] = back

    def _lost(self, answer: ClaimedAnswer, now: int, reason: str, endpoint: str | None) -> _Back:
        """The hand-back after a call that brought no usable response: one more on the
        answer's count, a growing wait, and "couldn't be marked" at the limit."""
        count = answer.lost_calls + 1
        if count >= LOST_CALL_LIMIT:
            self._gave_up(reason)
            return _Back(reason, lost_calls=count, failed_at=now)
        return _Back(reason, now + LOST_CALL_WAITS_MS[count - 1], endpoint, lost_calls=count)

    async def _route_and_call(self, run: _Run, answer: ClaimedAnswer, walk: _Walk, quota_exempt: bool) -> _Back | None:
        """Walk the entries for one answer. ``None`` when it is settled (marked, or handed
        back in its call's own transaction); else why it is handed back and until when."""
        item = _item(answer)
        request = self._request(answer)
        user_limit = self._user_limit(run, answer.user_email, quota_exempt)
        passed = _Passed()
        for entry in run.entries:
            key = run.keys.get(entry.key_id)
            if key is None:
                continue
            now = self._clock.now_ms()
            if unusable_now(key, now):
                passed.over(UNUSABLE_REASONS[key.unusable], key=key.id)
                continue
            if key.id not in run.opened:
                run.opened[key.id] = await self._ring.evaluator(key)
                key = run.keys[key.id]
            evaluator = run.opened[key.id]
            if isinstance(evaluator, str):
                passed.over(evaluator, recheck_at(now))
                continue
            reserved = estimate_micros(entry, request)
            cap = entry.monthly_cap_micros
            if cap is not None and run.spend.get(entry.id, 0) + reserved > cap:
                passed.over(CAP_REACHED, recheck_at(now))
                continue
            endpoint = model_endpoint(entry.provider, key.settings, entry.model)
            state = run.paused(endpoint, now)
            if state is not None:  # paused for everyone; its answers wait, they do not move on
                return _Back(state.reason or PAUSED, endpoint=endpoint, passed=passed)
            if key.unusable:
                # Due its test call, and this answer makes it: the answers beside this one
                # see the key as marked just now and pass it over.
                run.keys[key.id] = replace(key, unusable_at=now)
            call, refused = await self._reserve(run, walk, answer, entry, key, endpoint, reserved, user_limit)
            if call is None:
                if key.unusable and refused != REFUSED_KEY and run.keys[key.id].unusable:
                    run.keys[key.id] = replace(run.keys[key.id], unusable_at=key.unusable_at)  # no test call was made
                if refused == REFUSED_CAP:  # a concurrent call took the last of this entry's cap
                    passed.over(CAP_REACHED, recheck_at(now))
                    continue
                if refused == REFUSED_KEY:  # marked since this run read it, or another run has its test call
                    current = run.keys[key.id]
                    if not current.unusable:  # which of the two refusals is not known here; it is marked
                        current = run.keys[key.id] = replace(current, unusable=KEY_REFUSED, unusable_at=now)
                    passed.over(UNUSABLE_REASONS[current.unusable], key=key.id)
                    continue
                if refused == REFUSED_PAUSED:
                    return _Back((run.endpoints[endpoint].reason if endpoint in run.endpoints else None) or PAUSED,
                                 endpoint=endpoint, passed=passed)
                if refused in _QUOTAS:
                    return _Back(_QUOTAS[refused], recheck_at(now))
                # A full endpoint, or no room or time left in this run: due at the next one.
                return _Back(BUSY if refused == REFUSED_BUSY else passed.reason or NOT_REACHED)
            reply = await self._call(evaluator, request, entry)
            now = self._clock.now_ms()
            cost = reserved if reply.usage_unknown else cost_micros(entry, reply.input_tokens, reply.output_tokens)
            settlement = Settlement(
                cost_micros=cost, input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                latency_ms=reply.latency_ms, http_status=reply.http_status, request_id=reply.request_id,
                outcome=reply.outcome,
            )
            # Only status, request id, provider, model, token counts, latency and cost: never the
            # prompt, an answer, a header, a key, an error body or anyone's email.
            self._log(json.dumps({
                "event": "evaluation_call", "provider": entry.provider, "model": entry.model,
                "outcome": reply.outcome, "status": reply.http_status, "request_id": reply.request_id,
                "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens,
                "latency_ms": reply.latency_ms, "cost_micros": cost,
            }))
            key = run.keys[key.id]  # as the answers marked beside this one have left it
            if reply.outcome in UNUSABLE_REASONS:
                # Refused for the key or for credit: nothing was billed. Mark the key and go
                # on down the list; the endpoint itself answered, so it is not paused.
                run.keys[key.id] = replace(key, unusable=reply.outcome, unusable_at=now)
                await self._repo.settle(call, settlement, KeyMark(key.id, key.sealed_key, reply.outcome, now))
                passed.over(UNUSABLE_REASONS[reply.outcome], key=key.id)
                continue
            if not reply.answered:
                await self._no_response(run, answer, call, settlement, reply, endpoint, passed, now)
                return None
            key_mark = None
            if key.unusable:  # the test call worked: the key has credit again
                key_mark = KeyMark(key.id, key.sealed_key, None, None)
                run.keys[key.id] = replace(key, unusable=None, unusable_at=None)
            run.answered(entry)
            run.resumed(endpoint, now)
            ok = EndpointOk(endpoint, now)
            verdict = parse_reply(reply.text) if reply.outcome not in (REFUSAL, TRUNCATED) else None
            if verdict is None:
                why = {REFUSAL: REFUSED, TRUNCATED: CUT_OFF}.get(reply.outcome, INVALID_REPLY)
                await self._repo.settle(call, settlement, key_mark, ok, (run.token, self._bad_reply(answer, now, why)))
                return None
            feedback = verdict.feedback
            if not answer.reveal_answers:
                feedback = hide_answer_terms(feedback, item, verdict.level)
            await self._repo.save_mark(
                MarkToSave(answer.attempt_id, answer.question_id, run.token, MARKED,
                           award(verdict.level, answer.max_marks), now, level=verdict.level, feedback=feedback,
                           provider=entry.provider, model=entry.model),
                (call, settlement), key_mark, ok)
            return None
        # Nothing could take the call and none was made: look again later, not every minute.
        if passed.reason is None:
            return _Back(NO_EVALUATOR, recheck_at(self._clock.now_ms()))
        return _Back(passed.reason, passed=passed)

    def _bad_reply(self, answer: ClaimedAnswer, now: int, why: str) -> HandBack:
        """The hand-back after a finished reply that cannot be used: one more on the
        answer's count, a wait, and "couldn't be marked" at the limit. Never a 0."""
        count = answer.bad_replies + 1
        if count >= BAD_REPLY_LIMIT:
            self._gave_up(why)
            return HandBack(answer.attempt_id, answer.question_id, why, bad_replies=count, failed_at=now)
        return HandBack(answer.attempt_id, answer.question_id, why, next_try_at=now + BAD_REPLY_WAITS_MS[count - 1],
                        bad_replies=count)

    async def _no_response(self, run: _Run, answer: ClaimedAnswer, call: str, settlement: Settlement,
                           reply: EvaluatorReply, endpoint: str, passed: _Passed, now: int) -> None:
        """Settle a call that brought nothing to judge, pause its endpoint for everyone and
        hand its answer back, in one transaction. When the provider is limiting, failing or
        out of reach, or refuses the entry (a wrong model or address), the answer is not at
        fault and waits for the endpoint, uncounted. A timeout, an unreadable body, an
        adapter that raised, or a refusal of the request itself (``REQUEST_REFUSED``) may
        be this answer's own doing, so it counts on the answer."""
        status = reply.http_status
        retry_after_ms = math.ceil((reply.retry_after_s or 0) * 1000)
        sooner = run.look_again_at(passed)
        if reply.outcome == NETWORK or (reply.outcome == HTTP_ERROR and status not in REQUEST_REFUSED):
            if status == 429:
                reason = RATE_LIMITED
            elif status is None or 500 <= status <= 599:
                reason = PROVIDER_DOWN
            else:
                reason = ENTRY_REFUSED
            back = HandBack(answer.attempt_id, answer.question_id, reason, endpoint=endpoint, sooner_at=sooner)
        else:
            reason = PROVIDER_ERROR
            lost = self._lost(answer, now, reason, endpoint)
            back = HandBack(answer.attempt_id, answer.question_id, reason, next_try_at=lost.until,
                            endpoint=lost.endpoint, sooner_at=sooner, lost_calls=lost.lost_calls,
                            failed_at=lost.failed_at)
        run.pause(endpoint, reason, now, retry_after_ms)
        await self._repo.settle(
            call, settlement, None, EndpointFailure(endpoint, reason, now, retry_after_ms, ENDPOINT_BACKOFF),
            (run.token, back))

    async def _reserve(self, run: _Run, walk: _Walk, answer: ClaimedAnswer, entry: EvaluatorEntry,
                       key: EvaluatorKey, endpoint: str, reserved: int,
                       user_limit: int | None) -> tuple[str | None, str | None]:
        """Reserve one call to ``entry`` for ``answer``: (its ledger token, ``None``), or
        (``None``, why not: one of ``REFUSED_*``). ``None`` twice when this run has no room
        or no time left for a call. When the endpoint is full it waits and asks again as
        slots free, ``SLOT_TRIES`` times in all or until the run has no room or time left
        to ask."""
        for attempt_no in range(SLOT_TRIES):
            if attempt_no:
                await self._sleep(SLOT_WAIT_S)
            now = self._clock.now_ms()
            if now > run.deadline or not run.take_call(walk):
                return None, REFUSED_BUSY if attempt_no else None
            token = uuid4().hex
            refused = await self._repo.reserve(
                Reservation(
                    token=token, entry_id=entry.id, key_id=key.id, provider=entry.provider, model=entry.model,
                    endpoint=endpoint, attempt_id=answer.attempt_id, question_id=answer.question_id,
                    user_email=answer.user_email, trigger=run.trigger, day=utc_day(now), month=utc_month(now),
                    reserved_micros=reserved, rubric=RUBRIC_VERSION, created_at=now,
                ),
                entry.monthly_cap_micros, run.global_limit, user_limit, SLOT_LIMIT, now - SLOT_LEASE_MS,
                Gate(now, now - RETRY_UNUSABLE_MS),
            )
            if refused is None:
                return token, None
            run.give_back(walk, CALL_SUBREQUESTS - 1)  # only the refused reserve was spent
            if refused != REFUSED_BUSY:
                return None, refused
        return None, REFUSED_BUSY

    async def _call(self, evaluator: Evaluator, request: EvaluationRequest, entry: EvaluatorEntry) -> EvaluatorReply:
        try:
            return await evaluator.evaluate(request, entry.model)
        except Exception:  # an adapter must not raise; if one does, treat it as no answer
            return EvaluatorReply("error", usage_unknown=True)


def _item(answer: ClaimedAnswer) -> EvaluationItem:
    return EvaluationItem(answer.prompt, answer.model_answer, answer.key_points, answer.text)
