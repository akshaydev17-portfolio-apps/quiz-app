"""Editing a set in place: what each edit makes of one question, and what a tool says afterwards.

Nine tools edit a set that exists (docs/adr/0025). Two change one of its own fields and
two its list of questions; those four are checked against the set's revision. Five change
one question: each names the question by its position and by the **version** read for it,
and saves that question and no other, so two edits to different questions of one set
both land and two to the same question do not (docs/adr/0024).

Nothing here sends a request. ``at_version`` is the check a tool makes on what it read,
before it sends anything; the app makes the same check again inside the save, and that is
the one that decides. The ``with_…`` functions turn a question as it was read into the
question to save. ``checked`` holds a question to the app's own rules for one, with the
plugin's copy of the app's validator (docs/adr/0023), so a question the app would refuse
is refused before any request. ``question_saved``, ``question_added`` and
``question_deleted`` are what a tool returns: counts and the start of a prompt, never a
question's text.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from . import quiz
from .quiz import Problem
from .quiz_validation import _parse_question

Position = Annotated[int, Field(ge=1, strict=True, description=(
    "Which question: its position in the set, counted from 1 in authored order, as get_quiz's outline shows it."))]
# strict, as a revision is: a version is what a save is checked against, so "1" or true is refused, not read as 1
Version = Annotated[int, Field(ge=1, strict=True, description=(
    "The question's version as get_question last showed it, or as the last change to this question returned it: a "
    "whole number that changes each time the question is changed or moved. If the question is no longer at it, "
    "nothing is changed."))]
OptionPositions = Annotated[list[Annotated[int, Field(ge=1, strict=True)]], Field(min_length=1)]
Minutes = Annotated[int, Field(ge=1, strict=True)]


class NewOption(BaseModel):
    """An option to add to a choice question, as a quiz file holds one."""

    model_config = ConfigDict(extra="forbid")

    # strict: "yes" or 1 is refused, not read as true, since this is the answer key
    body: str = Field(strict=True, description="The option's text, as the solver reads it.")
    correct: bool = Field(strict=True, description="Whether ticking it is right: true or false.")


#: What to do when a question is no longer at the version a change was sent with.
READ_AGAIN = ("Someone, or another tool, changed or moved it in between. Call get_question to see the question as it "
              "is now (and get_quiz, if questions were added or deleted), check that the change is still wanted, and "
              "send the version get_question shows.")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def version_shown(detail: dict, position: int) -> dict:
    """``{"version": …}`` for the question at ``position`` (from 1); empty when the app
    did not send one for it, as an older app does not."""
    held = detail.get("question_versions")
    if isinstance(held, list) and len(held) == len(detail.get("questions") or []) and 1 <= position <= len(held) \
            and _whole(held[position - 1]):
        return {"version": held[position - 1]}
    return {}


def at_version(detail: dict, position: int, version: int) -> dict:
    """The question at ``position`` as the app holds it, when it is still at ``version``;
    otherwise a ``Problem`` and nothing sent."""
    question = quiz.question_at(detail, position)
    held = version_shown(detail, position).get("version")
    where = f"question {position} of set {detail.get('id')}"
    if held is None:
        raise Problem(f"the quiz app did not say which version {where} is at, so it cannot be told whether the "
                      "question has changed since it was read: nothing was changed. The app is older than these tools.")
    if version > held:
        raise Problem(f"{where} is at version {held}, not {version}: nothing was changed. "
                      "Send the version get_question shows.")
    if version < held:
        raise Problem(f"{where} has changed since version {version} of it was read (it is now at version {held}), "
                      f"so nothing was changed. {READ_AGAIN}")
    return question


def checked(question: object, label: str, refusal: str) -> dict:
    """``question`` when the app's own rules for a question accept it. Otherwise a
    ``Problem`` that starts with ``refusal`` and names every error, each as ``label: …``."""
    errors: list[str] = []
    _parse_question(question, 0, errors)
    if errors:
        # `_parse_question` words each problem "question 0…"; say which question this is.
        found = "; ".join(label + error[len("question 0"):] for error in errors)
        raise Problem(f"{refusal}: {found}. Nothing was sent to the app.")
    return question


def new_question(question: object, label: str) -> dict:
    """A question a model wrote, held to the app's rules before anything is sent."""
    return checked(question, label, "that is not a question the app would accept. get_question shows the shape of "
                                    "one, and quiz_authoring_guide describes it")


def title_of(title: str | None) -> str | None:
    """The title to save: trimmed as the app trims it, or None for no title. A blank one
    is refused: the app would read it as no title, which the caller did not say."""
    if title is None:
        return None
    if not title.strip():
        raise Problem("a title cannot be blank. Give the title, or null to go back to the name the app makes from "
                      "the set's subtopic, difficulty, style and number. Nothing was sent to the app.")
    return title.strip()


def _options(question: dict, position: int) -> list[dict]:
    if quiz.kind_of(question) != "choice":
        raise Problem(f"question {position} is a written question, which has no options: nothing was changed. "
                      "set_written_answer changes its model answer; replace_question replaces the whole question, "
                      "also with a choice question.")
    return list(question.get("options") or [])


def _named(positions: list[int], options: list[dict], position: int) -> set[int]:
    """``positions`` as a set, when each names an option the question has and none is named twice."""
    missing = sorted({n for n in positions if not _whole(n) or not 1 <= n <= len(options)})
    if missing:
        raise Problem(f"question {position} has {len(options)} options, numbered from 1 in the order get_question "
                      f"shows them: there is no option {', '.join(str(n) for n in missing)}. Nothing was changed.")
    twice = sorted({n for n in positions if positions.count(n) > 1})
    if twice:
        raise Problem(f"option {', '.join(str(n) for n in twice)} is named more than once: name each option once. "
                      "Nothing was changed.")
    return set(positions)


def _still_valid(question: dict, position: int) -> dict:
    return checked(question, f"question {position}", f"that would leave question {position} one the app refuses")


def with_correct(question: dict, position: int, correct: list[int]) -> dict:
    """``question`` with exactly the options at ``correct`` (from 1) marked correct."""
    options = _options(question, position)
    wanted = _named(correct, options, position)
    return _still_valid({**question, "options": [{**option, "correct": n in wanted}
                                                 for n, option in enumerate(options, start=1)]}, position)


def with_options_added(question: dict, position: int, options: list[NewOption], at: int | None = None) -> dict:
    """``question`` with ``options`` in the order given: after the ones it has, or, with ``at``, so that the
    first of them becomes option ``at`` (from 1) and the options from there on move down."""
    has = _options(question, position)
    added = [{"body": option.body, "correct": option.correct} for option in options]
    if at is None:
        at = len(has) + 1
    if not _whole(at) or not 1 <= at <= len(has) + 1:
        raise Problem(f"question {position} has {len(has)} options, so a new one can go at 1 to {len(has) + 1}: "
                      f"there is no place {at}. Nothing was changed.")
    return _still_valid({**question, "options": has[:at - 1] + added + has[at - 1:]}, position)


def without_options(question: dict, position: int, option_positions: list[int]) -> dict:
    """``question`` without the options at ``option_positions`` (from 1); the rest keep their order."""
    options = _options(question, position)
    gone = _named(option_positions, options, position)
    return _still_valid({**question, "options": [option for n, option in enumerate(options, start=1) if n not in gone]},
                        position)


def with_model_answer(question: dict, position: int, model_answer: str) -> dict:
    """``question`` with ``model_answer`` as its model answer and its key points as they were."""
    if quiz.kind_of(question) != "subjective":
        raise Problem(f"question {position} is a choice question, which has no model answer: nothing was changed. "
                      "set_correct_options, add_options and delete_options change its options; replace_question "
                      "replaces the whole question, also with a written one.")
    return _still_valid({**question, "model_answer": model_answer}, position)


def last_question(detail: dict, position: int) -> None:
    """Refuses to delete a set's only question: the app would, and this says what to do instead."""
    quiz.question_at(detail, position)
    if len(detail.get("questions") or []) == 1:
        raise Problem(f"question 1 is the only question of set {detail.get('id')}, and a set needs at least 1: nothing "
                      "was deleted. replace_question replaces it, and set_status archives the whole set.")


def attempts(detail: dict) -> str:
    """What a change to a set does to the attempts already started on it: nothing
    (docs/adr/0005). The app's admin read counts them and does not say how many are open."""
    count = detail.get("attempt_count")
    kept = ("keeps the paper it started with (its questions, answer key, name and deadline) and is not re-marked: "
            "only attempts started from now on see this change")
    if not _whole(count):
        return f"the app did not say how many attempts have been started on this set. Each that has {kept}."
    if count == 0:
        return "no attempt has been started on this set, so none is affected"
    return (f"{count} attempt{' has' if count == 1 else 's have'} been started on this set, and the app does not say "
            f"how many are still open. Each {kept}.")


def _spread(questions: list[dict]) -> list[dict]:
    return quiz.spread([row["correct_count"] for row in quiz.outline(questions) if row["kind"] == "choice"])


def _warnings(detail: dict, questions: list[dict]) -> list[str]:
    return quiz.house_warnings([(quiz.kind_of(q), bool(q.get("key_points"))) for q in questions],
                               detail.get("shuffle_questions") is not False)


def _version(answered: dict, position: int) -> dict:
    """The version the save gave the question now at ``position``: the app's answer lists
    every question it wrote or moved, each at the revision it made."""
    for row in answered.get("questions") or []:
        if isinstance(row, dict) and row.get("position") == position and _whole(row.get("version")):
            return {"version": row["version"]}
    return {}


def _saved(detail: dict, now: list[dict], answered: dict, **said) -> dict:
    """What every tool that changed a set's questions says: the set as it was read with
    this change made to it, the spread of correct counts before and after, the house-style
    warnings validate_quiz would give it now, and what becomes of attempts already started."""
    result = {**quiz.after_a_write(detail, question_count=len(now)), **quiz.optional(answered, ("revision",)), **said,
              "correct_count_spread_was": _spread(detail.get("questions") or []), "correct_count_spread": _spread(now),
              "warnings": _warnings(detail, now), "attempts": attempts(detail)}
    read, made = detail.get("revision"), answered.get("revision")
    if _whole(read) and _whole(made) and made != read + 1:
        # Every write raises the revision by one, so anything else means another write landed
        # between this tool's read and its save. Only a save of one question can meet that.
        result["changed_meanwhile"] = ("another change to this set landed while this one was being made. This one was "
                                       "saved; the counts here are of the set as this tool read it, with this change: "
                                       "get_quiz shows the set as it is now")
    return result


def question_saved(detail: dict, position: int, question: dict, answered: dict) -> dict:
    """What a tool says after saving ``question`` at ``position`` of the set read as ``detail``."""
    was = detail.get("questions") or []
    now = [*was[:position - 1], question, *was[position:]]
    return _saved(detail, now, answered, position=position, **_version(answered, position),
                  **{f"{name}_was": value for name, value in version_shown(detail, position).items()},
                  question=quiz.outline(now)[position - 1], question_was=quiz.outline(was)[position - 1])


def question_added(detail: dict, question: dict, answered: dict) -> dict:
    """What a tool says after adding ``question`` at the end of the set read as ``detail``."""
    now = [*(detail.get("questions") or []), question]
    return _saved(detail, now, answered, position=len(now), **_version(answered, len(now)),
                  question=quiz.outline(now)[-1])


def question_deleted(detail: dict, position: int, answered: dict) -> dict:
    """What a tool says after deleting the question at ``position`` of the set read as ``detail``."""
    was = detail.get("questions") or []
    now = [*was[:position - 1], *was[position:]]
    if position > len(now):
        moved = "it was the last question, so no other question moved"
    else:
        first, last = position + 1, len(was)
        which = f"question {first} is now question {position}" if first == last else \
            f"questions {first} to {last} are now questions {position} to {len(now)}"
        moved = (f"{which}, each at a new version: before changing one of them, call get_question for its new "
                 "position and version")
    return _saved(detail, now, answered, deleted=quiz.outline(was)[position - 1], renumbered=moved)
