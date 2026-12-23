"""Wire shapes: one function per type in the wire contract (snake_case keys, epoch-ms times).

Solver-facing serializers read only from solver-facing models, so no attempt payload
carries an answer while that attempt is open. Answers are exposed in two places only:
``results``, reachable only for a finished attempt, and ``public_set``, the View of a
published set. Both follow the set's ``reveal_answers``. ``public_set`` takes no caller,
so by owner decision a published set with ``reveal_answers`` true exposes its key to
anyone, including a solver whose attempt on that set is still open.

Which provider or model marked a written answer, and anything about budgets, prices or
spend, appear only in ``admin_evaluators``. A solver's results say an answer was marked by
the AI evaluator and show its marks and feedback, nothing more. An answer without a mark
carries one of five plain statuses (``marking_status``, ADR 0031) and never the reason
stored for admins, a key, a provider, an error or a limit's amount. One that "couldn't be
marked" also carries how many retries its taker has left today (``ask_again``, ADR 0032),
and a refused retry one plain word for why.
"""

from __future__ import annotations

from collections.abc import Callable

from .models import (
    AWAITING,
    MARKED,
    SUBJECTIVE,
    UNMARKED,
    AskAgain,
    Attempt,
    QuestionResult,
    QuizSetInfo,
    ReviewQuestion,
    TextMark,
    User,
    WrittenStanding,
    score_is_provisional,
)
from .models import Moved, TopicInfo
from .scoring import ScoringPolicyFactory
from .services.attempts import AttemptSession, MarkingView, ResultsView, RetryView
from .services.evaluation import TOO_LONG
from .keycipher import MASTER_KEY_SECRET
from .services.evaluator_admin import EvaluatorsOverview
from .validation import QuestionImport


def me(user: User) -> dict:
    return {"email": user.email, "display_name": user.display_name, "role": user.role}


def _public_card(info: QuizSetInfo) -> dict:
    """A set's card as anyone may see it: what the set is, nothing about who took it."""
    return {
        "id": info.id,
        "name": info.name,
        "short_name": info.short_name,
        "difficulty": info.difficulty,
        "style": info.style,
        "time_limit_minutes": info.time_limit_minutes,
        "question_count": info.question_count,
    }


def _card(
    info: QuizSetInfo, last: Attempt | None, open_attempt: Attempt | None, now_ms: int,
    written: dict[str, WrittenStanding],
) -> dict:
    return {
        **_public_card(info),
        "last": None if last is None else {
            "attempt_id": last.id,
            "status": last.status,
            "score": last.score,
            "max_score": last.max_score,
            # True while a written answer of it has no mark: the score reads "so far".
            "provisional": score_is_provisional(written.get(last.id, WrittenStanding())),
        },
        "open_attempt": None if open_attempt is None else {
            "attempt_id": open_attempt.id,
            # Server-computed, pause already folded in: the browser cannot reproduce
            # this from a deadline alone, and got it wrong for paused attempts.
            "remaining_ms": open_attempt.remaining_ms(now_ms),
        },
    }


def topics(
    sets: list[QuizSetInfo], last: dict[int, Attempt], open_: dict[int, Attempt], now_ms: int,
    written: dict[str, WrittenStanding] | None = None,
) -> dict:
    """``written`` is how each attempt's written answers without a mark stand, by attempt id
    (absent: none)."""
    return _grouped(
        sets, lambda info: _card(info, last.get(info.id), open_.get(info.id), now_ms, written or {}))


def public_topics(sets: list[QuizSetInfo]) -> dict:
    """``topics`` for a signed-out visitor: the same grouping, cards without ``last`` or ``open_attempt``."""
    return _grouped(sets, _public_card)


def _grouped(sets: list[QuizSetInfo], card: Callable[[QuizSetInfo], dict]) -> dict:
    """Topics by position then id; in each, the whole-topic group first, then subtopics by position."""
    by_topic: dict[int, tuple[QuizSetInfo, list[QuizSetInfo]]] = {}
    for info in sets:
        by_topic.setdefault(info.topic_id, (info, []))[1].append(info)

    out = []
    for first, members in sorted(by_topic.values(), key=lambda t: (t[0].topic_position, t[0].topic_id)):
        by_group: dict[int | None, list[QuizSetInfo]] = {}
        for info in members:
            by_group.setdefault(info.subtopic_id, []).append(info)
        ordered = sorted(
            by_group.values(),
            key=lambda g: (g[0].subtopic_id is not None, g[0].subtopic_position or 0, g[0].subtopic_id or 0),
        )
        out.append({
            "id": first.topic_id,
            "name": first.topic_name,
            "groups": [
                {
                    "subtopic": None if g[0].subtopic_id is None
                    else {"id": g[0].subtopic_id, "name": g[0].subtopic_name},
                    "sets": [card(i) for i in g],
                }
                for g in ordered
            ],
        })
    return {"topics": out}


def set_intro(
    info: QuizSetInfo, attempts_used: int, open_attempt_id: str | None, marking_unavailable: str | None = None,
) -> dict:
    """``marking_unavailable`` is why written answers could not be marked right now, as a
    taker is told (``not_set_up``, ``paused`` or ``limit_reached``): what the start page
    warns about. ``None`` when they could be, and when the paper it leads to (the open
    attempt's, else the set's) has no written question."""
    return {
        "id": info.id,
        "topic": info.topic_name,
        "subtopic": info.subtopic_name,
        "name": info.name,
        "description": info.description,
        "time_limit_minutes": info.time_limit_minutes,
        "question_count": info.question_count,
        "subjective_count": info.subjective_count,
        "max_attempts": info.max_attempts,
        "attempts_used": attempts_used,
        "open_attempt_id": open_attempt_id,
        "marking_unavailable": marking_unavailable,
    }


def attempt_session(session: AttemptSession) -> dict:
    attempt = session.attempt
    return {
        "attempt": {
            "id": attempt.id,
            "set_id": attempt.set_id,
            "status": attempt.status,
            "started_at": attempt.started_at,
            "deadline_at": attempt.deadline_at,
            "paused_at": attempt.paused_at,
        },
        "server_now": session.server_now,
        # The name the attempt started under, not the set's current one.
        "set": {"name": attempt.name, "topic": attempt.topic_name, "subtopic": attempt.subtopic_name},
        "questions": [
            {
                "id": q.id,
                "kind": q.kind,
                "prompt": q.prompt,
                "options": [{"id": o.id, "body": o.body} for o in q.options],  # [] for subjective
                # The most characters a written answer may hold (null for choice): the server's
                # limit, which the page's text box mirrors.
                "max_text_length": q.max_text_length,
            }
            for q in session.questions
        ],
        "selections": {str(qid): sorted(ids) for qid, ids in session.selections.items()},
        # What the solver typed, per subjective question; a blank one has no entry.
        "texts": {str(qid): body for qid, body in session.texts.items()},
    }


def results(view: ResultsView) -> dict:
    attempt = view.attempt
    # Pinned at start: flipping reveal_answers later cannot expose an old attempt's key.
    reveal = attempt.reveal_answers
    policy = ScoringPolicyFactory.for_name(attempt.scoring_policy)
    questions = []
    for q in view.questions:
        if q.kind == SUBJECTIVE:
            mark = view.marks.get(q.id) if attempt.subjective_marks is not None else None
            questions.append(_subjective_result(
                q, view.texts.get(q.id), reveal, mark, view.statuses.get(q.id), view.ask_again.get(q.id)))
            continue
        # Defensive: a missing result row reads as unanswered rather than failing the page.
        graded = view.results.get(q.id) or QuestionResult(q.id, 0, False)
        picked = view.selections.get(q.id, frozenset())
        correct = frozenset(o.id for o in q.options if o.is_correct)
        questions.append({
            "id": q.id,
            "kind": q.kind,
            "prompt": q.prompt,
            "points": policy.max_award(q.points, correct),
            "awarded_points": graded.awarded_points,
            "is_correct": graded.is_correct,
            "explanation": q.explanation if reveal else None,
            "options": [
                {"id": o.id, "body": o.body, "selected": o.id in picked, "correct": o.is_correct if reveal else None}
                for o in q.options
            ],
        })
    return {
        "attempt": {
            "id": attempt.id,
            "status": attempt.status,
            "started_at": attempt.started_at,
            "finished_at": attempt.finished_at,
            **_score(attempt.score, attempt.max_score, _standing(view.marks)),
        },
        "set": {
            "id": attempt.set_id,          # None once the set has been deleted
            "name": attempt.name,
            "topic": attempt.topic_name,
            "scoring_policy": attempt.scoring_policy,
            "reveal_answers": reveal,
        },
        "questions": questions,
    }


def marking(view: MarkingView) -> dict:
    """What an open results page asks for while marks are still to come: the score as it
    stands and each written answer's mark or status, by question id, in the shape
    ``results`` gives them. No question, answer text or model answer: the page has those."""
    attempt = view.attempt
    return {
        "attempt": {"id": attempt.id, **_score(attempt.score, attempt.max_score, _standing(view.marks))},
        "answers": [
            {"id": question_id,
             **_written_mark(mark, view.statuses.get(question_id), view.ask_again.get(question_id))}
            for question_id, mark in sorted(view.marks.items())
        ] if attempt.subjective_marks is not None else [],
    }


def alerts(banners) -> dict:
    """The banners a page shows its reader (ADR 0033), the newest alert first: which of
    their quizzes, what it is about (``paused`` or ``could_not_be_marked``) and how many of
    its answers that is right now. No address, no time and nothing of why."""
    return {"alerts": [
        {"attempt_id": b.attempt_id, "kind": b.kind, "topic": b.topic, "quiz": b.quiz, "answers": b.answers}
        for b in banners
    ]}


def _standing(marks: dict[int, TextMark]) -> WrittenStanding:
    return WrittenStanding(
        awaiting=sum(1 for m in marks.values() if m.standing == AWAITING),
        unmarked=sum(1 for m in marks.values() if m.standing == UNMARKED),
    )


def _score(score: float, max_score: float, written: WrittenStanding) -> dict:
    """An attempt's score as a response carries it. ``awaiting_count`` written answers are
    still to be marked, each adding to the score when it is; ``unmarked_count`` "couldn't
    be marked". ``provisional`` says whether the score may still change, which
    ``models.score_is_provisional`` decides."""
    return {
        "score": score,
        "max_score": max_score,
        "awaiting_count": written.awaiting,
        "unmarked_count": written.unmarked,
        "provisional": score_is_provisional(written),
    }


def retried(view: RetryView) -> dict:
    """What a taker's retry came to (ADR 0032): the marking as it stands now, in the shape
    of ``marking``, which the page lays over what it shows; ``waiting_again``, the ids of
    the answers that now wait to be marked again; and ``refused``, by question id, why each
    other answer was left as it was. A refusal is one plain word (``models``): ``not_set_up``,
    ``paused`` or ``limit_reached`` (marking could not take it now), ``none_left`` (the
    day's count is used), ``not_needed`` (it is marked, or already waiting) or ``too_long``.
    Never a stored reason, a key, a provider or a model."""
    return {
        "waiting_again": sorted(qid for qid, why in view.refused.items() if why is None),
        "refused": {str(qid): why for qid, why in sorted(view.refused.items()) if why is not None},
        "marking": marking(view.marking),
    }


def _written_mark(mark: TextMark | None, status: str | None, again: AskAgain | None = None) -> dict:
    """How a written answer stands, for its taker.

    ``evaluation`` is ``blank`` (0), ``awaiting`` (nothing counted yet, so no
    ``awarded_points``), ``marked`` (the evaluator's marks and feedback), ``unmarked``
    (it "couldn't be marked": no ``awarded_points``, never a 0) or ``flagged`` (0, from
    before ADR 0030), out of ``points``; ``None`` with no points at all for an attempt
    started before written answers were marked.

    ``marking_status`` says where an answer without a mark is, one of the five statuses of
    ``models`` (ADR 0031): ``being_marked``, ``not_set_up``, ``paused`` or ``limit_reached``
    while it is ``awaiting``, ``could_not_be_marked`` when it is ``unmarked``; ``None`` for
    every other answer. Never who or what marked it, or the reason stored for admins.

    ``ask_again`` is for an ``unmarked`` answer only, else ``None`` (ADR 0032): how many
    more times today its taker may ask for it to be marked again (``left``) of how many a
    day (``per_day``), when that count returns once it is 0 (``back_at``, epoch
    milliseconds, else ``None``), and ``too_long`` when the answer is too long to send,
    which no asking changes."""
    waiting = mark is not None and mark.status == AWAITING  # unmarked too
    unmarked = mark is not None and mark.standing == UNMARKED
    return {
        "points": mark.max_marks if mark else None,
        "awarded_points": None if mark is None or waiting else mark.awarded,
        "evaluation": mark.standing if mark else None,
        "marking_status": status if waiting else None,
        "feedback": mark.feedback if mark and mark.status == MARKED else None,
        "ask_again": ({"left": again.left, "per_day": again.per_day, "back_at": again.back_at,
                       "too_long": again.too_long}
                      if unmarked and again is not None else None),
    }


def _subjective_result(
    q: ReviewQuestion, text: str | None, reveal: bool, mark: TextMark | None, status: str | None = None,
    again: AskAgain | None = None,
) -> dict:
    """A subjective question on the results page: its mark or status (``_written_mark``)
    with the question itself.

    The solver always sees what they typed (``None`` when they left it blank); the model
    answer follows ``reveal_answers``, like the explanation."""
    return {
        "id": q.id,
        "kind": q.kind,
        "prompt": q.prompt,
        "is_correct": None,
        "explanation": q.explanation if reveal else None,
        "options": [],
        "text_answer": text,
        "model_answer": q.model_answer if reveal else None,
        **_written_mark(mark, status, again),
    }


def history(
    attempts: list[Attempt], written: dict[str, WrittenStanding] | None = None,
    can_ask_again: dict[str, int] | None = None,
) -> dict:
    """``ask_again_count`` is how many of an attempt's answers that "couldn't be marked" a
    retry can be asked for right now (one is left for it today and it is not too long):
    the page offers the attempt's retry only when it is above 0 (ADR 0032)."""
    written = written or {}
    can_ask_again = can_ask_again or {}
    return {
        "attempts": [
            {
                "id": a.id,
                "set_id": a.set_id,            # None once the set has been deleted
                "name": a.name,               # as it was when this attempt started
                "topic": a.topic_name,
                "status": a.status,
                "started_at": a.started_at,
                "finished_at": a.finished_at,
                **(_score(a.score, a.max_score, written.get(a.id, WrittenStanding())) if not a.is_open else
                   {"score": None, "max_score": None, "awaiting_count": 0, "unmarked_count": 0,
                    "provisional": False}),
                "ask_again_count": 0 if a.is_open else can_ask_again.get(a.id, 0),
            }
            for a in attempts
        ]
    }


def admin_sets(rows: list[tuple[QuizSetInfo, int]]) -> dict:
    return {
        "sets": [
            {
                "id": info.id,
                "topic": info.topic_name,
                "subtopic": info.subtopic_name,   # None for a whole-topic set
                "name": info.name,
                "status": info.status,
                "visibility": info.visibility,
                "question_count": info.question_count,
                "attempt_count": attempt_count,
                "revision": info.revision,
            }
            for info, attempt_count in rows
        ]
    }


def admin_topics(topics: list[TopicInfo]) -> dict:
    """Every topic and its subtopics by slug and name, for choosing where a set goes.

    ``set_count`` counts sets in any status; a topic's includes the sets under its
    subtopics. A topic or subtopic with no set is listed too: its slug is taken and keeps
    its name."""
    return {
        "topics": [
            {
                "slug": topic.slug,
                "name": topic.name,
                "set_count": topic.set_count,
                "subtopics": [
                    {"slug": sub.slug, "name": sub.name, "set_count": sub.set_count}
                    for sub in topic.subtopics
                ],
            }
            for topic in topics
        ]
    }


def admin_moved(info: QuizSetInfo, moved: Moved) -> dict:
    """A set after a move to a topic and subtopic (ADR 0018): where it is now, by name and
    by slug, its number there, and its new revision.

    The names are the app's own, which for a slug it already had are not the ones the
    request gave. ``moved`` is false when the set was already there."""
    return {
        "id": info.id,
        "name": info.name,
        "revision": info.revision,
        "topic": info.topic_name,
        "topic_slug": info.topic_slug,
        "subtopic": info.subtopic_name,   # None for a whole-topic set
        "subtopic_slug": info.subtopic_slug,
        "seq": info.seq,
        "moved": moved.moved,
        "topic_created": moved.topic_created,
        "subtopic_created": moved.subtopic_created,
    }


def admin_set_detail(
    info: QuizSetInfo, questions: list[QuestionImport], versions: list[int], attempt_count: int,
    open_attempt_count: int,
) -> dict:
    """Everything the editor needs: set props plus questions with their answer key.

    ``revision`` is what a write sends back to say which version it read. The slugs are
    here because an import names its topic and subtopic by slug: with them, what this
    returns can be written out as a file that imports again.

    ``question_versions`` holds each question's version, in the questions' order: what a
    save sends back with a question to say which version of it was read (ADR 0024). They
    are beside the questions, not inside them, so a question stays in its import shape.

    ``attempt_count`` is every attempt started on the set. ``open_attempt_count`` is those
    in progress and not past their deadline: an untimed attempt in progress counts, a paused
    one counts whatever its deadline, and one past its deadline does not."""
    return {
        "id": info.id,
        "name": info.name,
        "revision": info.revision,
        "attempt_count": attempt_count,
        "open_attempt_count": open_attempt_count,
        "topic": info.topic_name,
        "topic_slug": info.topic_slug,
        "subtopic": info.subtopic_name,
        "subtopic_slug": info.subtopic_slug,
        "status": info.status,
        "seq": info.seq,
        "question_count": info.question_count,
        "difficulty": info.difficulty,
        "style": info.style,
        "title": info.title,
        "description": info.description,
        "time_limit_minutes": info.time_limit_minutes,
        "scoring_policy": info.scoring_policy,
        "max_attempts": info.max_attempts,
        "shuffle_questions": info.shuffle_questions,
        "shuffle_options": info.shuffle_options,
        "reveal_answers": info.reveal_answers,
        "visibility": info.visibility,
        "questions": [_admin_question(q) for q in questions],
        "question_versions": list(versions),
    }


def _admin_question(q: QuestionImport) -> dict:
    """A question in its import shape, so the editor can send it straight back."""
    if q.kind == SUBJECTIVE:
        return {
            "type": q.kind,
            "prompt": q.prompt,
            "explanation": q.explanation,
            "model_answer": q.model_answer,
            # Only when authored, so a question without them round-trips unchanged.
            **({"key_points": list(q.key_points)} if q.key_points else {}),
        }
    return {
        "type": q.kind,
        "prompt": q.prompt,
        "explanation": q.explanation,
        "points": q.points,
        "options": [{"body": body, "correct": correct} for body, correct in q.options],
    }


def public_set(info: QuizSetInfo, questions: list[ReviewQuestion]) -> dict:
    """A published set for the signed-out View: questions with the answer key, never a score.

    The key, explanations and model answers follow the set's ``reveal_answers``: View shows what a solver
    sees after finishing, to anyone at any time, open attempt or not. No points: View has
    nothing to mark."""
    reveal = info.reveal_answers
    return {
        "set": {
            "id": info.id,
            "name": info.name,
            "topic": info.topic_name,
            "subtopic": info.subtopic_name,
            "description": info.description,
            "time_limit_minutes": info.time_limit_minutes,
            "question_count": info.question_count,
            "reveal_answers": reveal,
        },
        "questions": [
            {
                "id": q.id,
                "kind": q.kind,
                "prompt": q.prompt,
                "explanation": q.explanation if reveal else None,
                "model_answer": q.model_answer if reveal else None,
                "options": [
                    {"id": o.id, "body": o.body, "correct": o.is_correct if reveal else None}
                    for o in q.options
                ],
            }
            for q in questions
        ],
    }


PROMPT_EXCERPT = 160


def _excerpt(text: str) -> str:
    """The start of a question's prompt, on one line, for a list."""
    line = " ".join(text.split())
    return line if len(line) <= PROMPT_EXCERPT else line[:PROMPT_EXCERPT - 1].rstrip() + "…"


def _usd(micros: int) -> float:
    return round(micros / 1_000_000, 6)


def _balance(balance, at) -> dict | None:
    if balance is None:
        return None
    return {
        "limit": _usd(balance.limit_micros), "spent": _usd(balance.spent_micros),
        "remaining": _usd(balance.remaining_micros), "currency": balance.currency,
        "source": balance.source, "as_of": at,
    }


def admin_evaluators(o: EvaluatorsOverview) -> dict:
    """The admin's evaluator page. A key appears as its provider, label, last four
    characters, non-secret settings and status: never a key value, a sealed value, or a
    billing secret. ``spent_usd`` is the app's own tracking for ``month`` (UTC), not the
    provider's bill; ``provider_budget`` is the provider's own reading, where it has one."""
    return {
        "month": o.month,
        "key_storage": {"ready": o.key_storage_ready, "secret": MASTER_KEY_SECRET},
        "providers": [
            {
                "id": p.id,
                "label": p.label,
                "key_fields": [f.describe() for f in p.key_fields],
                "billing": (
                    {"label": p.billing_label, "fields": [f.describe() for f in p.billing_fields]}
                    if p.billing_fields else None
                ),
                "balance_note": p.balance_note,
            }
            for p in o.providers
        ],
        "keys": [
            {
                "id": k.key.id,
                "provider": k.key.provider,
                "provider_label": k.provider_label,
                "label": k.key.label,
                "hint": k.key.hint,
                "settings": dict(k.key.settings),
                "billing": {"settings": dict(k.key.billing_settings or {})} if k.key.sealed_billing else None,
                "state": k.state,
                "problem": k.problem,
                "unusable_since": k.key.unusable_at if k.key.unusable else None,
                "retry_at": k.retry_at,
                "checked_at": k.key.checked_at,
                "check_result": k.key.check_result,
                "reads_balance": k.reads_balance,
                "provider_budget": _balance(k.key.balance, k.key.balance_at),
                "provider_budget_error": k.key.balance_error,
                "spent_usd": _usd(k.spent_micros),
                "entries": k.entries,
                "created_at": k.key.created_at,
            }
            for k in o.keys
        ],
        "entries": [
            {
                "id": s.entry.id,
                "key_id": s.entry.key_id,
                "key_label": s.entry.key_label,
                "provider": s.entry.provider,
                "provider_label": s.provider_label,
                "model": s.entry.model,
                "position": s.entry.position,
                "usable": s.usable,
                "problem": s.problem,
                "monthly_cap_usd": None if s.entry.monthly_cap_micros is None else _usd(s.entry.monthly_cap_micros),
                "spent_usd": _usd(s.spent_micros),
                "left_of_cap_usd": None if s.left_of_cap_micros is None else _usd(s.left_of_cap_micros),
                "provider_budget": _balance(s.balance, s.balance_at),
                "input_price_per_mtok": s.entry.input_price_per_mtok,
                "output_price_per_mtok": s.entry.output_price_per_mtok,
                # Its model endpoint takes no marking call until then, and why (ADR 0030).
                "paused_until": s.paused_until,
                "pause_reason": s.pause_reason,
            }
            for s in o.entries
        ],
        "defaults": {"monthly_cap_usd": o.settings.default_cap_usd},
        "price_presets": [
            {"provider": p.provider, "model": p.model, "input_price_per_mtok": p.input_per_mtok,
             "output_price_per_mtok": p.output_per_mtok, "source": p.source}
            for p in o.presets
        ],
        "queue": {
            "awaiting": o.awaiting, "awaiting_reasons": o.awaiting_reasons,
            # "Couldn't be marked": left alone by background marking until its taker or an
            # admin retries it (ADR 0032), or an admin re-run takes it.
            "unmarked": o.failed, "unmarked_reasons": o.failed_reasons or {},
            # Each of them, the one given up on last first, at most ``UNMARKED_LISTED``:
            # whose, which quiz and question, since when, why, after how many calls.
            "unmarked_answers": [
                {
                    "attempt_id": a.attempt_id, "question_id": a.question_id,
                    "taker": a.user_email, "taker_name": a.display_name,
                    "quiz": a.quiz, "question_number": a.position + 1, "prompt": _excerpt(a.prompt),
                    "since": a.failed_at, "reason": a.reason, "calls": a.tries,
                    # No retry can change this one, so the page offers none (the reason stays).
                    "too_long": a.reason == TOO_LONG,
                }
                for a in o.failed_answers
            ],
            "flagged": o.flagged,
        },
        "quotas": {
            "per_user_daily": o.settings.user_daily,
            "global_daily": o.settings.global_daily,
            "calls_today": o.calls_today,
        },
    }
