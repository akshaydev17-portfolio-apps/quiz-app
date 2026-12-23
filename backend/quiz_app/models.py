"""Frozen domain dataclasses and the derived set name."""

from __future__ import annotations

from dataclasses import dataclass


def set_name(
    subtopic_name: str | None,
    difficulty: str | None,
    style: str,
    seq: int,
    title: str | None,
    include_subtopic: bool = True,
) -> str:
    """``[subtopic] · [Easy|Medium|Hard] · [Scenario] · Set {seq}``.

    A non-null ``title`` replaces the whole derived name.
    """
    if title is not None:
        return title
    parts: list[str] = []
    if include_subtopic and subtopic_name:
        parts.append(subtopic_name)
    if difficulty:
        parts.append(difficulty.capitalize())
    if style == "scenario":
        parts.append("Scenario")
    parts.append(f"Set {seq}")
    return " · ".join(parts)


@dataclass(frozen=True)
class User:
    email: str
    display_name: str | None
    role: str

    @property
    def can_edit_sets(self) -> bool:
        """Whether this person authors sets: edits them, sets their visibility, and sees and
        takes private ones. Admins only today; no other role or permission exists."""
        return self.role == "admin"


@dataclass(frozen=True)
class QuizSetInfo:
    id: int
    topic_id: int
    topic_name: str
    topic_position: int
    subtopic_id: int | None
    subtopic_name: str | None
    subtopic_position: int | None
    difficulty: str | None
    style: str
    seq: int
    title: str | None
    description: str | None
    status: str
    time_limit_minutes: int | None
    scoring_policy: str
    shuffle_questions: bool
    shuffle_options: bool
    reveal_answers: bool
    max_attempts: int | None
    question_count: int
    subjective_count: int  # of question_count, how many are subjective (marked by the evaluator)
    visibility: str  # 'public' | 'private'; see migrations/0004_visibility.sql
    topic_slug: str
    subtopic_slug: str | None
    revision: int  # raised by one on every admin write to the set; see migrations/0010_set_revision.sql

    @property
    def name(self) -> str:
        return set_name(self.subtopic_name, self.difficulty, self.style, self.seq, self.title)

    @property
    def short_name(self) -> str:
        return set_name(
            self.subtopic_name, self.difficulty, self.style, self.seq, self.title,
            include_subtopic=False,
        )


@dataclass(frozen=True)
class Moved:
    """What a move of a set to a topic and subtopic did (ADR 0018).

    ``moved`` is False when the set was already there: it kept its number and only its
    revision went up. ``topic_created`` and ``subtopic_created`` say whether the move made
    a new row for a slug the app did not have; nothing ever removes such a row."""

    revision: int
    moved: bool
    topic_created: bool
    subtopic_created: bool


@dataclass(frozen=True)
class SubtopicInfo:
    slug: str
    name: str
    set_count: int  # sets under it, in any status


@dataclass(frozen=True)
class TopicInfo:
    """A topic as an admin sees it: listed even when no set is left under it, because its
    slug stays taken and keeps its name."""

    slug: str
    name: str
    set_count: int  # every set under the topic, in any status
    subtopics: tuple[SubtopicInfo, ...]


@dataclass(frozen=True)
class OptionForSolver:
    id: int
    body: str


CHOICE = "choice"
SUBJECTIVE = "subjective"
"""The two question kinds. A choice question has options and an answer key and is
marked +2/−1/−2; a subjective one is answered in a text box, has no options, carries an
authored model answer (and optional key points), and is marked 0 to ``SUBJECTIVE_MARKS``
by the evaluator, never below 0 (ADR 0010)."""

SUBJECTIVE_MARKS = 4.0
"""What one subjective question is worth on every attempt started now. Frozen onto the
attempt at start (``Attempt.subjective_marks``), so changing it never re-marks history."""

MAX_TEXT_ANSWER = 10_000
"""The most characters a typed answer may ever hold (the D1 column checks it too)."""

ANSWER_LIMIT_FACTOR = 10
ANSWER_LIMIT_FLOOR = 300


def text_answer_limit(model_answer_length: int) -> int:
    """The most characters a solver may type for one written question (ADR 0010): ten times
    the length of its model answer, at least ``ANSWER_LIMIT_FLOOR`` so a terse model answer
    still leaves room to explain, and at most ``MAX_TEXT_ANSWER``. Checked when an answer is
    saved; an answer saved before this limit existed is kept and marked as it is."""
    return min(MAX_TEXT_ANSWER, max(ANSWER_LIMIT_FLOOR, ANSWER_LIMIT_FACTOR * model_answer_length))


@dataclass(frozen=True)
class QuestionForSolver:
    id: int
    prompt: str
    options: tuple[OptionForSolver, ...]  # empty for a subjective question
    kind: str = CHOICE
    max_text_length: int | None = None    # a subjective question's text_answer_limit; None for choice


@dataclass(frozen=True)
class QuestionKey:
    question_id: int
    points: float
    correct: frozenset[int]


@dataclass(frozen=True)
class ReviewOption:
    id: int
    body: str
    is_correct: bool


@dataclass(frozen=True)
class ReviewQuestion:
    id: int
    prompt: str
    explanation: str | None
    points: float
    options: tuple[ReviewOption, ...]  # empty for a subjective question
    kind: str = CHOICE
    model_answer: str | None = None    # subjective only
    key_points: tuple[str, ...] = ()   # subjective only; authored rubric, may be empty


@dataclass(frozen=True)
class Attempt:
    """An attempt and the quiz as it was when the attempt started.

    The name ingredients and the grading policy are copied at start, not read live:
    renaming, editing, archiving or deleting the set must never rewrite an attempt.
    ``set_id`` is ``None`` once the set has been deleted; everything needed to show
    and regrade the attempt is already here and in its paper.
    """

    id: str
    set_id: int | None
    user_email: str
    topic_name: str
    subtopic_name: str | None
    difficulty: str | None
    style: str
    seq: int
    title: str | None
    scoring_policy: str
    reveal_answers: bool
    started_at: int
    deadline_at: int | None
    finished_at: int | None
    status: str
    score: float | None
    max_score: float | None
    paused_at: int | None = None
    #: Marks per subjective question, frozen at start. ``None``: started before written
    #: answers were marked, so they count toward neither score nor maximum (ADR 0010).
    subjective_marks: float | None = None

    @property
    def name(self) -> str:
        """The set's name as it was when this attempt started."""
        return set_name(self.subtopic_name, self.difficulty, self.style, self.seq, self.title)

    @property
    def is_open(self) -> bool:
        return self.status == "in_progress"

    @property
    def is_paused(self) -> bool:
        return self.paused_at is not None

    def remaining_ms(self, now_ms: int) -> int | None:
        """Milliseconds left, or ``None`` when untimed.

        While paused the clock is frozen, so the answer is the time that was left at
        the instant of the pause — the same number resume() will restore. Anything
        deriving this from ``deadline_at`` alone reads zero for a paused attempt,
        because a paused deadline is deliberately allowed to fall into the past.
        """
        if self.deadline_at is None:
            return None
        return max(0, self.deadline_at - (self.paused_at if self.paused_at is not None else now_ms))

    def is_due(self, now_ms: int) -> bool:
        # A paused attempt's clock is frozen, so it is never due.
        return self.deadline_at is not None and self.paused_at is None and now_ms >= self.deadline_at

    def accepts_writes(self, now_ms: int, grace_ms: int) -> bool:
        # No writes while paused: the solver resumes before answering again.
        return self.is_open and self.paused_at is None and (
            self.deadline_at is None or now_ms <= self.deadline_at + grace_ms
        )


@dataclass(frozen=True)
class QuestionResult:
    question_id: int
    awarded_points: float
    is_correct: bool


@dataclass(frozen=True)
class GradeResult:
    score: float
    max_score: float
    results: tuple[QuestionResult, ...]


BLANK, AWAITING, MARKED, FLAGGED = "blank", "awaiting", "marked", "flagged"
"""A marked attempt's subjective question is one of these (``attempt_text_marks.status``):
left blank (0), awaiting evaluation (nothing counted yet), marked by the evaluator, or
flagged for review because the evaluator's reply was unusable (0; only on answers flagged
before ADR 0030, nothing writes it now)."""


@dataclass(frozen=True)
class TextMark:
    """How one subjective question of a marked attempt stands.

    ``reason``, ``provider`` and ``model`` are for admins only: no solver response may
    carry them."""

    question_id: int
    status: str
    awarded: float
    max_marks: float
    level: int | None = None
    feedback: str | None = None
    reason: str | None = None
    provider: str | None = None
    model: str | None = None
    #: "Couldn't be marked" (ADR 0030): the row stays ``awaiting`` with ``failed_at`` set.
    failed: bool = False
    #: When background marking may next try an awaiting answer (``None``: now). It is in the
    #: future only while the answer waits for a later time, for the stored ``reason``.
    next_try_at: int | None = None
    #: When the run that holds the answer claimed it (``None``: no run holds it). A run that
    #: was cut off leaves it behind.
    claimed_at: int | None = None
    #: The UTC day of its taker's last accepted retry, and how many were accepted on that
    #: day (ADR 0032). On any other day the count stands for nothing.
    retry_day: str | None = None
    retry_count: int = 0

    @property
    def standing(self) -> str:
        """How the answer reads to its taker: its status, or ``UNMARKED``."""
        return UNMARKED if self.status == AWAITING and self.failed else self.status


UNMARKED = "unmarked"
"""How a written answer that "couldn't be marked" reads to its taker. Not a stored status."""

BEING_MARKED, NOT_SET_UP, MARKING_PAUSED, LIMIT_REACHED, COULD_NOT_BE_MARKED = (
    "being_marked", "not_set_up", "paused", "limit_reached", "could_not_be_marked")
"""What a written answer without a mark tells its taker (ADR 0031), one of five: it is being
marked or in line to be; AI marking is not set up; marking is paused; a limit on marking is
reached; or it could not be marked. Never stored: ``EvaluationService.taker_statuses`` reads
it from what marking stores. The first four belong to an answer that is still ``AWAITING``,
the last to one that is ``UNMARKED``. Why exactly (which key, which provider, which limit)
is for admins only."""

MARKING_UNAVAILABLE = (NOT_SET_UP, MARKING_PAUSED, LIMIT_REACHED)
"""The three of those that say no marking call could be made right now."""


NONE_LEFT, NOT_NEEDED, TOO_LONG_TO_SEND = "none_left", "not_needed", "too_long"
"""Why a retry of an answer that "couldn't be marked" was refused, as its taker is told
(ADR 0032), beside the three of ``MARKING_UNAVAILABLE`` (marking could not take the call
now): the taker has had every retry of the day for it; it is not such an answer (any more:
it is marked, waiting again, or a run holds it); it is too long to send, which no retry can
change. A refused retry changes nothing and counts nothing."""


@dataclass(frozen=True)
class AskAgain:
    """What the taker of an answer that "couldn't be marked" may still do about it today
    (ADR 0032): ask ``left`` more times for it to be marked again, of the ``per_day`` a
    taker has for each answer. With none left, ``back_at`` is when they return (epoch
    milliseconds), else ``None``. ``too_long`` says the answer is too long to send at all:
    it has none left and none will return."""

    left: int
    per_day: int
    back_at: int | None = None
    too_long: bool = False

    @property
    def possible(self) -> bool:
        """Can a retry be asked for right now, by its count and the answer's length?"""
        return self.left > 0 and not self.too_long


@dataclass(frozen=True)
class WrittenStanding:
    """An attempt's written answers that have no mark: how many are still ``awaiting`` the
    evaluator, and how many are ``unmarked`` ("couldn't be marked")."""

    awaiting: int = 0
    unmarked: int = 0


def score_is_provisional(written: WrittenStanding) -> bool:
    """May an attempt's score still change, given its written answers without a mark? The one
    place that decides what a "couldn't be marked" answer does to a score (ADR 0030), for
    the results page and the history alike: it counts like a waiting answer. Nothing is
    written for it (never a 0 as a mark), its marks stay in what the score is out of, and
    the score stays provisional ("so far") while any answer is awaiting or could not be
    marked."""
    return written.awaiting > 0 or written.unmarked > 0
