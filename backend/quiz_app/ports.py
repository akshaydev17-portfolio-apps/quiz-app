"""Ports: what the services need from storage. D1 implements them (``quiz_app.d1``)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from .models import (
    Attempt,
    GradeResult,
    Moved,
    QuestionForSolver,
    QuestionKey,
    QuestionResult,
    QuizSetInfo,
    ReviewQuestion,
    TextMark,
    TopicInfo,
    User,
    WrittenStanding,
)
from .set_changes import SetChange
from .validation import QuestionImport, SetImport


class UserRepository(ABC):
    @abstractmethod
    async def get_or_create(self, email: str) -> User:
        """The stored user, created as a ``solver`` on first sight."""

    @abstractmethod
    async def set_display_name(self, email: str, name: str) -> User:
        """Store an already-validated display name; creates the user if absent."""


class QuizCatalog(ABC):
    @abstractmethod
    async def list_published(self, include_private: bool = False) -> list[QuizSetInfo]:
        """Published sets: public ones, plus private ones when ``include_private``."""

    @abstractmethod
    async def get_set(self, set_id: int, include_private: bool = False) -> QuizSetInfo | None:
        """A published set, or ``None``; a private one counts as missing unless ``include_private``."""

class PaperSource(ABC):
    @abstractmethod
    async def paper_source(self, set_id: int) -> list[ReviewQuestion]:
        """The set's questions with their answer key, in authored order, to copy into a
        new attempt. Read exactly once per attempt, at start."""


class QuizAuthoring(ABC):
    @abstractmethod
    async def create_set(self, imp: SetImport, created_by: str, now_ms: int) -> int:
        """Store an import as a draft, numbered max(seq)+1 in its bucket; returns the new id."""

    # Every write to an existing set takes the ``revision`` the caller read, or ``None``
    # for no check. The check and the write are one step: when the set is no longer at
    # that revision the write raises ``StaleRevision`` and stores nothing. Each accepted
    # write raises the set's revision by one and (except delete) returns the new one.
    # When the set does not exist nothing is written, and all but delete raise ``NotFound``.

    @abstractmethod
    async def set_status(self, set_id: int, status: str, revision: int | None = None) -> int: ...

    @abstractmethod
    async def set_visibility(self, set_id: int, visibility: str, revision: int | None = None) -> int: ...

    @abstractmethod
    async def move(
        self,
        set_id: int,
        topic: tuple[str, str],
        subtopic: tuple[str, str] | None,
        now_ms: int,
        revision: int,
    ) -> Moved:
        """Move the set under ``topic`` and ``subtopic`` (each a (slug, name); ``None`` for
        no subtopic), in one transaction. A slug that exists is reused and keeps its name;
        one that does not is created. The set takes the next ``seq`` in the group it joins
        and the sets it leaves keep theirs; a set that is already there keeps its ``seq``.
        Raises Conflict, having written nothing, if that number is taken all the same."""

    @abstractmethod
    async def topics(self) -> list[TopicInfo]:
        """Every topic with its subtopics, in display order, each with how many sets it
        holds in any status. One with no set under it is listed too."""

    @abstractmethod
    async def clone(self, set_id: int, created_by: str, now_ms: int) -> int:
        """Copy a set (rules, questions, options) into a new draft with the next seq."""

    @abstractmethod
    async def list_all(self) -> list[tuple[QuizSetInfo, int]]:
        """Every set in any status, with its attempt count."""

    @abstractmethod
    async def attempt_counts(self, set_id: int, now_ms: int) -> tuple[int, int]:
        """How many attempts have been started on the set, open or finished, and how many
        of those are open at ``now_ms``.

        Open is in progress and not past its deadline. An untimed attempt has no deadline,
        so it is open until it is submitted. A paused one is open however long ago its
        deadline was, because its clock is frozen. One that is past its deadline is not
        open, even while its row still says in progress: the next read of it expires it."""

    @abstractmethod
    async def get(self, set_id: int) -> QuizSetInfo | None:
        """A set in any status (drafts included), or ``None``."""

    @abstractmethod
    async def delete(self, set_id: int, revision: int | None = None) -> None:
        """Hard-delete a set (questions/options cascade). Its attempts stay, unlinked.
        Does nothing when the set does not exist."""

    @abstractmethod
    async def update(self, set_id: int, imp: SetImport, now_ms: int, revision: int | None = None) -> int:
        """Replace the set's mutable props and its questions/options, in place and in one
        transaction: all of it is stored, or the set is left exactly as it was. Allowed
        on a set with attempts (they read their own paper). A change of difficulty or
        style gives the set the next ``seq`` in its new group; raises Conflict, having
        written nothing, if that number is taken all the same. Every question it stores
        takes the set's new revision as its version."""

    @abstractmethod
    async def save(self, set_id: int, change: SetChange, settings: SetImport | None, now_ms: int) -> int:
        """Store only what ``change`` names, in one transaction: the questions it
        replaces, deletes and adds (each add with the place at the end it lands), and
        ``settings`` (the set's own fields in full, as for ``update``) when it changes any.

        Each replaced question must still be at the version the change read for it:
        otherwise this raises ``StaleQuestions`` naming the ones that are not, having
        stored nothing. The set's revision is checked only if the change names one, and
        is raised by one either way. Every question written, and every one whose position
        moved, takes that new revision as its version; the others keep theirs."""

    @abstractmethod
    async def questions(self, set_id: int) -> list[tuple[QuestionImport, int]]:
        """The set's questions with correctness, each with its version, for the editor."""


class AttemptRepository(ABC):
    @abstractmethod
    async def create(self, attempt: Attempt, paper: list[ReviewQuestion]) -> Attempt:
        """Insert an open attempt and its paper, in one transaction. If the person
        already has one open for the set (``uq_attempts_one_open``), return that one
        instead and write no paper."""

    @abstractmethod
    async def get(self, attempt_id: str) -> Attempt | None: ...

    @abstractmethod
    async def open_for(self, set_id: int, email: str) -> Attempt | None: ...

    @abstractmethod
    async def count_finished(self, set_id: int, email: str) -> int: ...

    @abstractmethod
    async def paper(self, attempt_id: str) -> list[QuestionForSolver]:
        """The questions this attempt was served, in the order it was served, without
        the answer key or any model answer. Every question, with or without options."""

    @abstractmethod
    async def answer_key(self, attempt_id: str) -> list[QuestionKey]:
        """The key of each marked (choice) question; a subjective question has none."""

    @abstractmethod
    async def review(self, attempt_id: str) -> list[ReviewQuestion]:
        """The paper with explanations, correctness and model answers, for the results page."""

    @abstractmethod
    async def selections(self, attempt_id: str) -> dict[int, frozenset[int]]: ...

    @abstractmethod
    async def replace_selection(self, attempt_id: str, question_id: int, option_ids: frozenset[int]) -> None:
        """One batch: delete the question's rows, then insert the new ones."""

    @abstractmethod
    async def texts(self, attempt_id: str) -> dict[int, str]:
        """What the solver typed, by paper question id; a blank answer has no entry."""

    @abstractmethod
    async def replace_text(
        self, attempt_id: str, question_id: int, body: str | None, saved_at: int
    ) -> None:
        """Store the question's typed answer, replacing any earlier one; ``None`` clears it."""

    @abstractmethod
    async def finish(
        self,
        attempt_id: str,
        status: str,
        finished_at: int,
        grade: GradeResult,
        text_marks: tuple[tuple[int, str, float], ...] = (),
    ) -> bool:
        """Close an open attempt and write its results once, with a row per subjective
        question (id, 'blank' or 'awaiting', max marks). False if it was already closed."""

    @abstractmethod
    async def pause(
        self,
        attempt_id: str,
        paused_at: int,
        answers: dict[int, frozenset[int]],
        texts: dict[int, str | None],
    ) -> None:
        """Freeze the clock and store the given ticked and typed answers in one transaction."""

    @abstractmethod
    async def resume(self, attempt_id: str, now_ms: int) -> None:
        """Extend deadline_at by the paused duration and clear paused_at."""

    @abstractmethod
    async def results(self, attempt_id: str) -> dict[int, QuestionResult]: ...

    @abstractmethod
    async def with_marks(self, attempt_id: str) -> tuple[Attempt, dict[int, TextMark]]:
        """An existing attempt and how each subjective question of it stands (none unless it
        is a marked attempt), as one snapshot: a mark saved meanwhile is in both the score
        and the marks, or in neither."""

    @abstractmethod
    async def for_user(
        self, email: str,
    ) -> tuple[list[Attempt], dict[str, WrittenStanding], dict[str, dict[int, TextMark]]]:
        """The person's attempts, newest first, and, as one snapshot with them, the written
        answers of each that have no mark, per attempt id: how many are still awaiting
        evaluation and how many "couldn't be marked" (absent when an attempt has none), and
        how each of those that couldn't stands, by question id."""

    @abstractmethod
    async def open_for_user(self, email: str) -> list[Attempt]: ...

    @abstractmethod
    async def last_finished_by_set(self, email: str) -> tuple[dict[int, Attempt], dict[str, WrittenStanding]]:
        """The person's last finished attempt per set id, with the written answers that have
        no mark as ``for_user`` gives them, as one snapshot."""
