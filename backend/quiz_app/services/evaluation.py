"""Marking written answers: who evaluates, within what limits, and what is recorded
(ADR 0029 for one call per answer and the cap; ADR 0010 for the scheme; keys and money:
ADR 0011).

A marking run is the only path to a model. It runs inside the request that asks for it and
only there: ``evaluate`` from a submit (``AttemptService.submit``), for that attempt's
answers, and ``rerun`` from the admin page, for anyone's. Never from a read. One run:

1. claims awaiting answers (``D1EvaluationRepository.claim``), each on its own row, so a
   second request finds nothing to send. It claims no more than it has room to mark
   (``SUBMIT_SUBREQUESTS``, ``RERUN_SUBREQUESTS``); the rest stay awaiting, unclaimed;
2. flags an answer too large to ever send;
3. reads the routing state once: the admin's ordered entries (a key and a model each),
   the keys, this month's spend, and today's count for the daily quotas (checked when the
   trigger is a submit);
4. marks the answers one model call each, at most ``LOCAL_CALLS`` of them at a time in
   this request, starting one only while the request has room for its whole walk (``_Run``).
   For each answer it walks the entries in order: an entry is skipped while
   its key is marked out of credit or refused (until a retry is due), when its key cannot
   be opened, or when its optional monthly cap has no room for the call's conservative
   estimate. The first entry that can take the call reserves it in the ledger, atomically
   with the cap, the quotas and the cap of calls in flight at that model endpoint
   (``SLOT_LIMIT``, shared by every request, attempt and taker). When the endpoint is full
   the answer waits and tries again as slots free (``SLOT_TRIES`` times, then it is left
   awaiting). A credit refusal or a refused key marks the key and moves on to the next
   entry; so does another HTTP error or a reply cut off at ``max_tokens``, without marking
   the key. A failure whose usage is unknown (a timeout or network failure, an unreadable
   body, an adapter that raised) may already have been processed and billed, so it ends
   that answer's walk, as does a reply the model finished;
5. settles each call to its real token cost, logs one line, and saves the answer as marked
   (level, award, feedback) or flagged (0, for review) through ``save_mark``, the only
   writer of a written mark, which re-totals the attempt's score in the same transaction;
6. releases every answer it could not mark, still *awaiting*, with the last failure's
   reason: never scored 0 for a failure of ours. A run that fails part-way releases all it
   claimed and has not marked.

Only a finished reply that is unusable (a refusal, or no valid verdict) scores 0, flagged
for review. Nothing is retried automatically: every call for an answer is a different
entry of the list, and an answer left awaiting is picked up by the next submit of its
attempt or the next admin re-run. Each call is counted on its answer (``tries``).

Every exception is contained: evaluation can never fail a submit.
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
    REFUSED_BUSY,
    REFUSED_CAP,
    REFUSED_QUOTA_GLOBAL,
    REFUSED_QUOTA_USER,
    ClaimedAnswer,
    D1EvaluationRepository,
    EvaluatorEntry,
    EvaluatorKey,
    KeyMark,
    MarkToSave,
    Reservation,
    Settlement,
)
from ..errors import Forbidden
from ..evaluators import (
    KEY_REFUSED,
    OUT_OF_CREDIT,
    REFUSAL,
    TRUNCATED,
    Evaluator,
    EvaluatorReply,
    model_endpoint,
)
from ..models import FLAGGED, MARKED, Attempt, User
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
from .keyring import KeyRing

SUBMIT, RERUN, CHECK = "submit", "rerun", "check"

STALE_MS = 10 * 60 * 1000
"""A claim older than this whose request never finished (the Worker was cut off) may be
taken over by an admin re-run. A submit never takes over a claim."""

RETRY_UNUSABLE_MS = 60 * 60 * 1000
"""A key marked out of credit or refused is skipped for this long, then tried again by
the next marking call; a "check now" tries it at once."""

SLOT_LIMIT = 5
"""Calls in flight at one model endpoint, at most, across every request, attempt and
taker; a retry or a call passed down the list is a call like any other, and so is a "check
now" probe (ADR 0029). Enforced in the ledger (``D1EvaluationRepository.reserve``)."""

SLOT_LEASE_MS = 60 * 1000
"""How long an unsettled ledger row holds its slot. A call that ends, well or badly, is
settled at once and frees its slot then. A row still unsettled after this long belongs to
a request that was cut off before it could settle, and stops counting. It must outlast the
longest call (``rubric.TIMEOUT_S``) with room to spare, or a slow call would lose its slot
while still in flight."""

SLOT_WAIT_S = 5.0
SLOT_TRIES = 5
"""When the endpoint is full, an answer waits ``SLOT_WAIT_S`` and asks again, up to
``SLOT_TRIES`` times in all, about 20 seconds: longer than one call may run
(``rubric.TIMEOUT_S``), so the calls it found in flight have ended by its last ask. Then it
is left awaiting. Each ask is one query."""

LOCAL_CALLS = 5
"""Answers one request marks at the same time. Not the cap (that is ``SLOT_LIMIT``, in the
database, and holds whatever this is): this keeps one request from asking for slots it
could never hold at once, and keeps its open connections under the six a Worker invocation
may have."""

CALL_SUBREQUESTS = 3
"""What one model call costs a request: the reserve, the call, and the save or settle
(each a single query or batch)."""

SUBMIT_SUBREQUESTS = 30
RERUN_SUBREQUESTS = 36
"""How many subrequests one submit, and one admin re-run, may spend on model calls: 10 and
12 calls. On the Workers Free plan an invocation may make 50 subrequests, and every D1
query or batch is one (https://developers.cloudflare.com/workers/platform/limits/). The
rest of a submit makes 15 at most and the rest of a re-run 6
(``test_marking_parallel.SubrequestBudgetTest`` counts them), which leaves 5 spare. A
request claims no more answers than this pays for; when calls are passed down the list it
runs out before every claimed answer is reached, and those are released awaiting."""

#: Why answers still await evaluation, as recorded for admins (``attempt_text_marks.reason``).
NO_EVALUATOR = "no evaluator configured"
CAP_REACHED = "monthly cap reached"
OUT_OF_CREDIT_REASON = "out of credit at provider"
KEY_REFUSED_REASON = "key refused by provider"
QUOTA_USER = "daily limit per person reached"
QUOTA_GLOBAL = "daily limit for the site reached"
PROVIDER_ERROR = "provider error"
CUT_OFF = "reply cut off"
BUSY = "all 5 marking slots busy"
NOT_REACHED = "not reached in this request"
#: Why an answer was flagged (scored 0) for review.
INVALID_REPLY = "invalid reply"
REFUSED = "model declined"
TOO_LONG = "too long to evaluate"

UNUSABLE_REASONS = {OUT_OF_CREDIT: OUT_OF_CREDIT_REASON, KEY_REFUSED: KEY_REFUSED_REASON}
_REFUSALS = {REFUSED_QUOTA_GLOBAL: QUOTA_GLOBAL, REFUSED_QUOTA_USER: QUOTA_USER, REFUSED_CAP: CAP_REACHED,
             REFUSED_BUSY: BUSY}


@dataclass(frozen=True)
class EvaluationSettings:
    """The numbers the owner has not settled yet, kept as configuration (``settings_from``)
    with these defaults: daily evaluations (attempts evaluated, each one unit however many
    answers it has or entries it tries) a submit may trigger, per person and site-wide
    (admins are exempt from the per-person limit, admin re-runs from both); and the cap
    prefilled for a new entry."""

    user_daily: int = 20
    global_daily: int = 300
    default_cap_usd: float = 5.0


def utc_day(now_ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now_ms // 1000))


def utc_month(now_ms: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(now_ms // 1000))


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
    """Is the key marked out of credit or refused, and not yet due a retry?"""
    return bool(key.unusable) and key.unusable_at is not None and now < key.unusable_at + RETRY_UNUSABLE_MS


def require_admin(user: User) -> None:
    if not user.can_edit_sets:
        raise Forbidden("admin only")


@dataclass
class _Walk:
    """One answer's walk down the entries: the room the run keeps back for it."""

    hold: int


@dataclass
class _Run:
    """One marking run's shared state: the claim it holds its answers under, the routing it
    read once (the keys are updated as calls mark or clear them, so the answers marked side
    by side see each other's findings), the answers it will hand back, with why, and the
    room it has left.

    Room is counted in subrequests (``left``). An answer starts its walk only when the run
    can keep back (``held``) a call for every entry the walk may have to try: all of them,
    or as far as the first entry this run has already seen answer (``proven``, a position
    in ``entries``). Without that, answers marked side by side could each spend the room on
    failed calls to the first entries and none would reach one that works. What a walk does
    not use goes back when it ends, so the answers behind it can start."""

    trigger: str
    token: str
    left: int
    entries: list[EvaluatorEntry]
    keys: dict[int, EvaluatorKey]
    spend: dict[int, int]
    global_limit: int | None
    user_limit: int | None
    handed_back: dict[tuple[str, int], str | None]
    held: int = 0
    proven: int | None = None
    opened: dict[int, Evaluator | str] = field(default_factory=dict)

    def start(self, alone: bool) -> _Walk | None:
        """Keep back the room for one more answer's walk, or ``None`` when there is not
        enough (yet: the walks under way may give some back). While no entry has answered,
        an answer that would be the only one walking (``alone``) starts with whatever is
        left, as long as it is one call: a list longer than a request has room for is still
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
    ):
        """``sleep`` is how an answer waits for a slot; tests replace it."""
        self._repo = repo
        self._ring = ring
        self._clock = clock
        self._settings = settings or EvaluationSettings()
        self._log = log
        self._nonce = nonce
        self._sleep = sleep

    # -- marking -------------------------------------------------------------

    async def evaluate(self, attempt: Attempt, trigger: str, quota_exempt: bool = False) -> None:
        """Mark what the attempt still has awaiting, as far as this request has room.
        Never raises."""
        if attempt.subjective_marks is None or attempt.is_open:
            return
        await self._contained(trigger, attempt, quota_exempt)

    async def rerun(self, user: User) -> tuple[int, int]:
        """Mark awaiting answers of any attempt, the attempt that closed first coming
        first, as far as one request has room (``RERUN_SUBREQUESTS``), exempt from the
        daily quotas (never from caps or the cap of calls in flight). Returns (attempts
        tried, still awaiting answers)."""
        require_admin(user)
        tried = await self._contained(RERUN, None, True)
        awaiting, _, _ = await self._repo.queue()
        return tried, awaiting

    async def _contained(self, trigger: str, attempt: Attempt | None, quota_exempt: bool) -> int:
        try:
            return await self._run(trigger, attempt, quota_exempt)
        except Exception as e:  # contained: a submit must succeed whatever happens here
            self._log(json.dumps({"event": "evaluation_error", "error_class": type(e).__name__}))
            return 0

    async def _run(self, trigger: str, attempt: Attempt | None, quota_exempt: bool) -> int:
        """One marking run. Returns how many attempts it claimed answers of."""
        now = self._clock.now_ms()
        token = uuid4().hex
        budget = RERUN_SUBREQUESTS if trigger == RERUN else SUBMIT_SUBREQUESTS
        claimed = await self._repo.claim(
            token, now, budget // CALL_SUBREQUESTS, attempt.id if attempt else None,
            now - STALE_MS if trigger == RERUN else None,
        )
        if not claimed:
            return 0
        global_limit = None if trigger == RERUN else self._settings.global_daily
        user_limit = None if trigger == RERUN or quota_exempt else self._settings.user_daily
        handed_back: dict[tuple[str, int], str | None] = {}
        try:
            routing = await self._repo.routing(
                utc_month(now), utc_day(now), attempt.user_email if attempt else "", attempt.id if attempt else None)
            run = _Run(
                trigger=trigger, token=token, left=budget, entries=routing.entries,
                keys={k.id: k for k in routing.keys}, spend=routing.spend, global_limit=global_limit,
                user_limit=user_limit, handed_back=handed_back,
            )
            sendable = [answer for answer in claimed if await self._flag_if_too_long(run, answer)]
            quota = None
            if global_limit is not None and routing.evaluated_today >= global_limit:
                quota = QUOTA_GLOBAL
            elif user_limit is not None and routing.evaluated_today_by_user >= user_limit:
                quota = QUOTA_USER
            if quota or not run.entries:
                for answer in sendable:
                    handed_back[(answer.attempt_id, answer.question_id)] = quota or NO_EVALUATOR
            else:
                await self._mark_side_by_side(run, sendable)
        except BaseException:
            for answer in claimed:
                handed_back.setdefault((answer.attempt_id, answer.question_id), NOT_REACHED)
            raise
        finally:
            await self._repo.release(token, [(a, q, why) for (a, q), why in handed_back.items()])
        return len({answer.attempt_id for answer in claimed})

    async def _flag_if_too_long(self, run: _Run, answer: ClaimedAnswer) -> bool:
        """True when the answer can be sent. One too large to ever send is flagged here,
        with no call."""
        if fits(_item(answer)):
            return True
        if run.left > run.held:
            run.left -= 1
            await self._repo.save_mark(MarkToSave(
                answer.attempt_id, answer.question_id, run.token, FLAGGED, 0, self._clock.now_ms(), reason=TOO_LONG))
        else:
            run.handed_back[(answer.attempt_id, answer.question_id)] = NOT_REACHED
        return False

    async def _mark_side_by_side(self, run: _Run, answers: list[ClaimedAnswer]) -> None:
        """Mark the answers, at most ``LOCAL_CALLS`` at a time, in order. As one finishes,
        the next starts, if the run has room for it (``_Run.start``); those it never has
        room for are handed back."""
        waiting = answers[::-1]
        marking: set[asyncio.Task] = set()
        try:
            while waiting or marking:
                while waiting and len(marking) < LOCAL_CALLS:
                    walk = run.start(alone=not marking)
                    if walk is None:
                        break
                    marking.add(asyncio.ensure_future(self._mark(run, waiting.pop(), walk)))
                if not marking:
                    break
                _, marking = await asyncio.wait(marking, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:  # the request itself was cancelled: its calls go with it
            for task in marking:
                task.cancel()
            raise
        for answer in waiting:
            run.handed_back[(answer.attempt_id, answer.question_id)] = NOT_REACHED

    async def _mark(self, run: _Run, answer: ClaimedAnswer, walk: _Walk) -> None:
        """Mark one answer, or note why it is handed back. Never raises: one answer's
        failure never stops the others of the run."""
        try:
            why = await self._route_and_call(run, answer, walk)
        except Exception as e:
            self._log(json.dumps({"event": "evaluation_error", "error_class": type(e).__name__}))
            why = PROVIDER_ERROR
        finally:
            run.end(walk)
        if why is not None:
            run.handed_back[(answer.attempt_id, answer.question_id)] = why

    async def _route_and_call(self, run: _Run, answer: ClaimedAnswer, walk: _Walk) -> str | None:
        """Walk the entries for one answer. ``None`` when its mark was saved (marked or
        flagged); else why no entry could mark it (the last failure's reason)."""
        item = _item(answer)
        request = build_request(item, answer.reveal_answers, self._nonce())
        reason = None
        for entry in run.entries:
            key = run.keys.get(entry.key_id)
            if key is None:
                continue
            if unusable_now(key, self._clock.now_ms()):
                reason = UNUSABLE_REASONS[key.unusable]
                continue
            if key.id not in run.opened:
                run.opened[key.id] = await self._ring.evaluator(key)
            evaluator = run.opened[key.id]
            if isinstance(evaluator, str):
                reason = evaluator
                continue
            reserved = estimate_micros(entry, request)
            cap = entry.monthly_cap_micros
            if cap is not None and run.spend.get(entry.id, 0) + reserved > cap:
                reason = CAP_REACHED
                continue
            call, refused = await self._reserve(run, walk, answer, entry, key, reserved)
            if call is None:
                if refused == CAP_REACHED:  # a concurrent call took the last of this entry's cap
                    reason = CAP_REACHED
                    continue
                # A quota or a full endpoint ends the walk; out of room keeps the last failure.
                return refused or reason or NOT_REACHED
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
                key_mark = None
                if not (key.unusable == reply.outcome and unusable_now(key, now)):
                    key_mark = KeyMark(key.id, reply.outcome, now)
                    run.keys[key.id] = replace(key, unusable=reply.outcome, unusable_at=now)
                await self._repo.settle(call, settlement, key_mark)
                reason = UNUSABLE_REASONS[reply.outcome]
                continue
            key_mark = None
            if key.unusable and reply.answered:  # the retry worked: the key has credit again
                key_mark = KeyMark(key.id, None, None)
                run.keys[key.id] = replace(key, unusable=None, unusable_at=None)
            if not reply.answered or reply.outcome == TRUNCATED:
                await self._repo.settle(call, settlement, key_mark)
                if reply.usage_unknown:
                    return PROVIDER_ERROR
                reason = PROVIDER_ERROR if not reply.answered else CUT_OFF
                continue
            run.answered(entry)
            mark = MarkToSave(answer.attempt_id, answer.question_id, run.token, FLAGGED, 0, now,
                              provider=entry.provider, model=entry.model)
            verdict = None if reply.outcome == REFUSAL else parse_reply(reply.text)
            if reply.outcome == REFUSAL:
                mark = replace(mark, reason=REFUSED)
            elif verdict is None:
                mark = replace(mark, reason=INVALID_REPLY)
            else:
                feedback = verdict.feedback
                if not answer.reveal_answers:
                    feedback = hide_answer_terms(feedback, item, verdict.level)
                mark = replace(mark, status=MARKED, level=verdict.level,
                               awarded=award(verdict.level, answer.max_marks), feedback=feedback)
            await self._repo.save_mark(mark, (call, settlement), key_mark)
            return None
        return reason or NO_EVALUATOR

    async def _reserve(self, run: _Run, walk: _Walk, answer: ClaimedAnswer, entry: EvaluatorEntry,
                       key: EvaluatorKey, reserved: int) -> tuple[str | None, str | None]:
        """Reserve one call to ``entry`` for ``answer``: (its ledger token, ``None``), or
        (``None``, why not). ``None`` twice when this request has no room left for a call.
        When the endpoint is full it waits and asks again as slots free, ``SLOT_TRIES``
        times in all or until the request has no room left to ask."""
        for attempt_no in range(SLOT_TRIES):
            if attempt_no:
                await self._sleep(SLOT_WAIT_S)
            if not run.take_call(walk):
                return None, BUSY if attempt_no else None
            now = self._clock.now_ms()
            token = uuid4().hex
            refused = await self._repo.reserve(
                Reservation(
                    token=token, entry_id=entry.id, key_id=key.id, provider=entry.provider, model=entry.model,
                    endpoint=model_endpoint(entry.provider, key.settings, entry.model),
                    attempt_id=answer.attempt_id, question_id=answer.question_id, user_email=answer.user_email,
                    trigger=run.trigger, day=utc_day(now), month=utc_month(now), reserved_micros=reserved,
                    rubric=RUBRIC_VERSION, created_at=now,
                ),
                entry.monthly_cap_micros, run.global_limit, run.user_limit, SLOT_LIMIT, now - SLOT_LEASE_MS,
            )
            if refused is None:
                return token, None
            run.give_back(walk, CALL_SUBREQUESTS - 1)  # only the refused reserve was spent
            if refused != REFUSED_BUSY:
                return None, _REFUSALS[refused]
        return None, BUSY

    async def _call(self, evaluator: Evaluator, request: EvaluationRequest, entry: EvaluatorEntry) -> EvaluatorReply:
        try:
            return await evaluator.evaluate(request, entry.model)
        except Exception:  # an adapter must not raise; if one does, treat it as no answer
            return EvaluatorReply("error", usage_unknown=True)


def _item(answer: ClaimedAnswer) -> EvaluationItem:
    return EvaluationItem(answer.prompt, answer.model_answer, answer.key_points, answer.text)
