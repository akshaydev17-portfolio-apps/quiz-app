"""A save that carries only what changed: the body of ``PATCH /admin/sets/{id}`` (ADR 0024).

::

    {
      "revision": 7,
      "settings": {"title": "New title"},
      "questions": [{"position": 3, "version": 5, "question": {...}}],
      "delete": [2],
      "add": [{"question": {...}, "position": 4}]
    }

Every part is optional, and a body that names nothing to change is refused.

* ``questions`` replaces the question at each ``position`` with ``question``, in import
  shape. ``version`` is the one the caller read for it; the save is refused, whole, if
  that question is no longer at it.
* ``settings`` changes the set's own fields that it names and leaves the rest alone.
* ``delete`` removes the questions at those positions; the ones after them move up.
* ``add`` puts each new question in, in the order listed: at ``position`` in the list as
  it stands by then (after the deletes and the adds before it), or at the end.
* ``revision`` is the set's revision the caller read. ``settings``, ``delete`` and
  ``add`` change the whole quiz, so they need it; with ``questions`` alone it is left out.

Positions count from 1 and, for ``questions`` and ``delete``, name questions as the
caller read them, before anything in this body is applied.

The rules for a question and for each setting are the import's own
(``validation._parse_question``, ``validation._parse_fields``), not a second set of them.
They are reached from here rather than added to ``validation.py`` because that file is
copied whole into the plugin (ADR 0023) and nothing there edits a set in place.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import Invalid
from .validation import QuestionImport, _is_int, _parse_fields, _parse_question, parse_visibility

#: The set's own fields a save may change: the ones the whole-set edit writes.
SETTINGS = ("title", "description", "difficulty", "style", "time_limit_minutes", "scoring_policy",
            "max_attempts", "shuffle_questions", "shuffle_options", "reveal_answers", "visibility")
_PARTS = ("revision", "settings", "questions", "delete", "add")

# `_parse_fields` checks a whole set, questions included. To check settings alone it is
# handed this one valid question, which is then thrown away.
_ANY_QUESTION = {"prompt": "-", "options": [{"body": "-", "correct": True}, {"body": "-", "correct": False}]}


@dataclass(frozen=True)
class QuestionEdit:
    """Replace the question at ``index`` (from 0, as the caller read the set)."""

    index: int
    version: int
    question: QuestionImport

    @property
    def position(self) -> int:
        return self.index + 1


@dataclass(frozen=True)
class QuestionAdd:
    """A new question, to end up at ``index`` (from 0) in the list as it stands when this
    add is applied; ``None`` is the end."""

    index: int | None
    question: QuestionImport


@dataclass(frozen=True)
class SetChange:
    revision: int | None                    # the set revision the caller read, if it named one
    settings: dict                          # the fields named, checked and tidied; empty for none
    edits: tuple[QuestionEdit, ...] = ()
    deletes: tuple[int, ...] = ()           # indexes from 0, as the caller read the set, ascending
    adds: tuple[QuestionAdd, ...] = ()

    @property
    def whole_quiz(self) -> bool:
        """Whether this changes the quiz as a whole, not only the content of some questions."""
        return bool(self.settings or self.deletes or self.adds)


def revision_read(payload: object) -> int | None:
    """The revision a write's body says its caller read, or ``None`` when it names none.

    No body names none: publish, archive and delete have always been sent with no body
    or an empty object. A body that is there but is not a JSON object is refused rather
    than read as "no revision", so a caller that meant to be checked never goes unchecked."""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise Invalid("request body must be a JSON object")
    value = payload.get("revision")
    if value is None:
        return None
    if not _is_int(value) or value < 1:
        raise Invalid("revision must be a positive whole number")
    return value


def parse_change(payload: object) -> SetChange:
    """The body of a save, checked as far as it can be without the set: its shape, each
    question and each setting. Raises one ``Invalid`` naming every problem."""
    revision = revision_read(payload)
    if payload is None:
        raise Invalid("request body must be a JSON object")
    errors: list[str] = [f"unknown field {name!r}" for name in payload if name not in _PARTS]

    settings = _parse_settings(payload.get("settings"), errors)
    edits = _parse_edits(payload.get("questions"), errors)
    deletes = _parse_deletes(payload.get("delete"), errors)
    adds = _parse_adds(payload.get("add"), errors)

    both = sorted({e.position for e in edits} & {index + 1 for index in deletes})
    if both:
        errors.append(f"question {both[0]} is both changed and deleted")
    change = SetChange(revision, settings, edits, deletes, adds)
    if not errors:
        if not (change.whole_quiz or edits):
            errors.append("nothing to save: name settings, questions, delete or add")
        elif change.whole_quiz and revision is None:
            errors.append("revision is required to change settings or to add or delete questions")
    if errors:
        raise Invalid("; ".join(errors))
    return change


def _parse_settings(raw, errors: list[str]) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append("settings must be an object")
        return {}
    unknown = [name for name in raw if name not in SETTINGS]
    errors.extend(f"settings: unknown field {name!r}" for name in unknown)
    if "visibility" in raw and raw["visibility"] is None:
        errors.append("visibility must be one of public, private")
    # The fields left out take the validator's defaults here, which are all valid, so
    # whatever it reports is about a field that was named.
    fields = _parse_fields({**{k: v for k, v in raw.items() if k != "visibility"}, "questions": [_ANY_QUESTION]}, errors)
    fields["visibility"] = parse_visibility(raw.get("visibility"), errors)
    return {name: fields[name] for name in SETTINGS if name in raw}


def _position(value, label: str, errors: list[str]) -> int | None:
    if not _is_int(value) or value < 1:
        errors.append(f"{label} must be a whole number from 1")
        return None
    return value


def _question(raw, label: str, errors: list[str]) -> QuestionImport | None:
    """A question under the import's rules, with its problems reported as ``label: ...``."""
    found: list[str] = []
    question = _parse_question(raw, 0, found)
    # `_parse_question` words each problem "question 0…"; say which question of this body it is.
    errors.extend(label + problem[len("question 0"):] for problem in found)
    return question


def _parse_edits(raw, errors: list[str]) -> tuple[QuestionEdit, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append("questions must be a list")
        return ()
    edits: list[QuestionEdit] = []
    seen: set[int] = set()
    for number, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            errors.append(f"questions item {number} must be an object with position, version and question")
            continue
        position = _position(item.get("position"), f"questions item {number}: position", errors)
        label = f"question {position}" if position else f"questions item {number}"
        version = item.get("version")
        if not _is_int(version) or version < 1:
            errors.append(f"{label}: version must be a positive whole number")
            version = None
        question = _question(item.get("question"), label, errors)
        if position in seen:
            errors.append(f"question {position} is named twice")
        if position is None or version is None or question is None or position in seen:
            continue
        seen.add(position)
        edits.append(QuestionEdit(position - 1, version, question))
    return tuple(edits)


def _parse_deletes(raw, errors: list[str]) -> tuple[int, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append("delete must be a list of question positions")
        return ()
    indexes: set[int] = set()
    for value in raw:
        position = _position(value, "delete: a position", errors)
        if position is None:
            continue
        if position - 1 in indexes:
            errors.append(f"delete names question {position} twice")
        indexes.add(position - 1)
    return tuple(sorted(indexes))


def _parse_adds(raw, errors: list[str]) -> tuple[QuestionAdd, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append("add must be a list")
        return ()
    adds: list[QuestionAdd] = []
    for number, item in enumerate(raw, start=1):
        label = f"added question {number}"
        if not isinstance(item, dict):
            errors.append(f"{label} must be an object with question and an optional position")
            continue
        index = None
        if item.get("position") is not None:
            position = _position(item["position"], f"{label}: position", errors)
            index = position - 1 if position else None
        question = _question(item.get("question"), label, errors)
        if question is not None:
            adds.append(QuestionAdd(index, question))
    return tuple(adds)


def placed(change: SetChange, question_count: int) -> tuple[SetChange, tuple[int, ...]]:
    """``change`` fitted to a set of ``question_count`` questions: every add given the
    place it lands, and beside it the positions (from 1, as the set stands afterwards) of
    the questions this save writes or moves, which are the ones whose version it raises.

    Raises ``Invalid`` for a delete or an add that names a place the set does not have, or
    that would leave the set with no question. Only for a change that carries the set's
    revision: that check is what makes ``question_count`` the count the change will meet.
    """
    errors = [f"there is no question {index + 1} to delete: the set has {question_count}"
              for index in change.deletes if index >= question_count]
    # The set's questions as the caller read them, by index; an added one is None.
    layout: list[int | None] = list(range(question_count))
    touched = {edit.index for edit in change.edits}
    moved_from: int | None = None  # every question from this place on has moved
    for index in sorted(change.deletes, reverse=True):
        if index < question_count:
            del layout[index]
            moved_from = index if moved_from is None else min(moved_from, index)
    adds: list[QuestionAdd] = []
    for number, add in enumerate(change.adds, start=1):
        index = len(layout) if add.index is None else add.index
        if index > len(layout):
            errors.append(f"added question {number}: position {index + 1} is past the end; "
                          f"the set has {len(layout)} by then")
            continue
        layout.insert(index, None)
        adds.append(QuestionAdd(index, add.question))
        moved_from = index if moved_from is None else min(moved_from, index)
    if not layout:
        errors.append("a set needs at least 1 question")
    if errors:
        raise Invalid("; ".join(errors))
    written = tuple(
        place + 1 for place, origin in enumerate(layout)
        if origin is None or origin in touched or (moved_from is not None and place >= moved_from)
    )
    return SetChange(change.revision, change.settings, change.edits, change.deletes, tuple(adds)), written
