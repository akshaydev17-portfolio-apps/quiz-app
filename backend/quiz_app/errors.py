"""Domain errors. The API layer maps each subclass to an HTTP status."""

from __future__ import annotations


class QuizError(Exception):
    """Base class; ``message`` is what goes in the ``{"error": ...}`` body.

    ``code``, where a subclass sets one, goes beside it as ``"code"``: a fixed word a
    client can act on without reading the message. ``details``, where one sets them, are
    further fields of that body."""

    code: str | None = None
    details: dict | None = None

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFound(QuizError):
    """404"""


class Conflict(QuizError):
    """409"""


class StaleRevision(Conflict):
    """409: the write named a revision the set is no longer at, and wrote nothing."""

    code = "stale_revision"

    def __init__(self, sent: int):
        super().__init__(
            f"this set has changed since revision {sent} of it was read, so nothing was saved; "
            "read the set again and redo the change"
        )


class StaleQuestions(Conflict):
    """409: a save named questions at versions they are no longer at, and wrote nothing.

    ``positions`` are those questions as the caller numbered them (from 1); the body
    carries them as ``"questions"``. A question is stale when it has been written since
    it was read, when it has moved, and when it is no longer there."""

    code = "stale_questions"

    def __init__(self, positions):
        self.positions = tuple(positions)
        if len(self.positions) == 1:
            which = f"question {self.positions[0]} has"
        elif self.positions:
            which = f"questions {', '.join(str(p) for p in self.positions)} have"
        else:
            which = "this set has"
        super().__init__(
            f"{which} changed since being read, so nothing was saved; "
            "read the set again and redo the change"
        )
        self.details = {"questions": list(self.positions)}


class Invalid(QuizError):
    """422"""


class Forbidden(QuizError):
    """403"""
