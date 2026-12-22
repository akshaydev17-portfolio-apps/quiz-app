"""Domain errors. The API layer maps each subclass to an HTTP status."""

from __future__ import annotations


class QuizError(Exception):
    """Base class; ``message`` is what goes in the ``{"error": ...}`` body.

    ``code``, where a subclass sets one, goes beside it as ``"code"``: a fixed word a
    client can act on without reading the message."""

    code: str | None = None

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


class Invalid(QuizError):
    """422"""


class Forbidden(QuizError):
    """403"""
