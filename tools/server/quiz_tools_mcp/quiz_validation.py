# Self-contained copy of backend/quiz_app/validation.py, kept in the plugin's MCP server
# package: an installed plugin holds tools/ only, so it cannot reach into backend/.
# The server is the only thing that uses this copy (docs/adr/0023), and it needs the
# standard library alone, as the backend's does. When the import schema changes, update
# backend/quiz_app/validation.py first, then re-copy this file;
# tests/test_validator_parity.py runs the same payloads through both.
"""``QuizValidator``: a JSON import payload (spec §4) becomes a ``SetImport``.

``parse`` collects every problem and raises one ``Invalid`` joining them with
``"; "``, so an author fixes the whole file in one pass. ``parse_update`` validates
an in-place edit: the set already owns its topic, so only the body is checked.

``visibility`` is optional: an import without it is ``public``; an edit without it
keeps the set's current visibility (``None``), so an editor that does not know the
field can never flip a private set to public.

A subjective question is marked by the evaluator out of ``models.SUBJECTIVE_MARKS``
(ADR 0010), so it takes no ``points``; its optional ``key_points`` are the authored
rubric the evaluator checks the answer against.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

class Invalid(Exception):
    """A validation problem; ``message`` is the human-readable reason."""
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)

# A set's own ``scoring_policy`` no longer decides how an attempt is marked (every new
# attempt uses ``scoring.MARKING``). It is still accepted, with the values its D1 column
# allows, so existing quiz files keep uploading unchanged.
SET_SCORING_POLICIES = ("all_or_nothing", "partial")
DIFFICULTIES = ("easy", "medium", "hard")
STYLES = ("standard", "scenario")
VISIBILITIES = ("public", "private")
#: A question's ``type``: ``choice`` (the default) is ticked and marked +2/−1/−2; ``subjective``
#: is typed into a text box, marked 0–4 by the evaluator, and carries a required ``model_answer``.
QUESTION_TYPES = ("choice", "subjective")
#: ``key_points``: at most this many, each one essential point of a full answer.
MAX_KEY_POINTS = 6
MAX_KEY_POINT_CHARS = 300
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class QuestionImport:
    prompt: str
    explanation: str | None = None
    points: float = 1
    options: tuple[tuple[str, bool], ...] = ()  # (body, correct); empty for subjective
    kind: str = "choice"                        # "choice" | "subjective"
    model_answer: str | None = None             # subjective only
    key_points: tuple[str, ...] = ()            # subjective only; may be empty


@dataclass(frozen=True)
class SetImport:
    topic: tuple[str, str]                          # (slug, name)
    subtopic: tuple[str, str] | None = None         # (slug, name)
    difficulty: str | None = None
    style: str = "standard"
    title: str | None = None
    description: str | None = None
    time_limit_minutes: int | None = None
    scoring_policy: str = "all_or_nothing"
    shuffle_questions: bool = True
    shuffle_options: bool = True
    reveal_answers: bool = True
    max_attempts: int | None = None
    visibility: str | None = "public"               # None on an edit = keep the current one
    questions: tuple[QuestionImport, ...] = ()


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def parse_visibility(value, errors: list[str]) -> str | None:
    """A visibility, or ``None`` when absent (the caller picks the default)."""
    if value is not None and value not in VISIBILITIES:
        errors.append(f"visibility must be one of {', '.join(VISIBILITIES)}")
        return None
    return value


def _parse_fields(payload: dict, errors: list[str]) -> dict:
    """Everything except topic/subtopic and visibility — shared by import and edit."""
    difficulty = payload.get("difficulty")
    if difficulty is not None and difficulty not in DIFFICULTIES:
        errors.append(f"difficulty must be one of {', '.join(DIFFICULTIES)}")
    style = payload.get("style", "standard")
    if style not in STYLES:
        errors.append(f"style must be one of {', '.join(STYLES)}")
    policy = payload.get("scoring_policy", "all_or_nothing")
    if not (isinstance(policy, str) and policy in SET_SCORING_POLICIES):
        errors.append(f"scoring_policy must be one of {', '.join(SET_SCORING_POLICIES)}")

    time_limit = payload.get("time_limit_minutes")
    if time_limit is not None and not (_is_int(time_limit) and time_limit > 0):
        errors.append("time_limit_minutes must be a positive whole number or null")
    max_attempts = payload.get("max_attempts")
    if max_attempts is not None and not (_is_int(max_attempts) and max_attempts > 0):
        errors.append("max_attempts must be a positive whole number or null")

    flags = {}
    for key, default in (("shuffle_questions", True), ("shuffle_options", True), ("reveal_answers", True)):
        value = payload.get(key, default)
        if not isinstance(value, bool):
            errors.append(f"{key} must be true or false")
        flags[key] = value

    title = _optional_text(payload.get("title"), "title", errors)
    description = _optional_text(payload.get("description"), "description", errors)

    raw_questions = payload.get("questions")
    questions: list[QuestionImport] = []
    if not isinstance(raw_questions, list) or not raw_questions:
        errors.append("a set needs at least 1 question")
    else:
        for number, raw in enumerate(raw_questions, start=1):
            question = _parse_question(raw, number, errors)
            if question is not None:
                questions.append(question)

    return {
        "difficulty": difficulty,
        "style": style,
        "title": title,
        "description": description,
        "time_limit_minutes": time_limit,
        "scoring_policy": policy,
        "max_attempts": max_attempts,
        "questions": tuple(questions),
        **flags,
    }


class QuizValidator:
    @staticmethod
    def parse(payload: dict) -> SetImport:
        if not isinstance(payload, dict):
            raise Invalid("payload must be a JSON object")
        errors: list[str] = []
        topic = _parse_named(payload.get("topic"), "topic", errors, required=True)
        subtopic = _parse_named(payload.get("subtopic"), "subtopic", errors, required=False)
        fields = _parse_fields(payload, errors)
        visibility = parse_visibility(payload.get("visibility"), errors) or "public"
        if errors:
            raise Invalid("; ".join(errors))
        return SetImport(topic=topic, subtopic=subtopic, visibility=visibility, **fields)

    @staticmethod
    def parse_update(payload: dict) -> SetImport:
        """Validate an in-place edit. The set keeps its topic, so the payload has no
        topic/subtopic; the returned ``SetImport`` carries an empty topic."""
        if not isinstance(payload, dict):
            raise Invalid("payload must be a JSON object")
        errors: list[str] = []
        fields = _parse_fields(payload, errors)
        visibility = parse_visibility(payload.get("visibility"), errors)
        if errors:
            raise Invalid("; ".join(errors))
        return SetImport(topic=("", ""), subtopic=None, visibility=visibility, **fields)


def parse_placement(payload) -> tuple[tuple[str, str], tuple[str, str] | None]:
    """The topic and subtopic a set is moved to (ADR 0018), each as (slug, name), under
    the rules an import holds them to.

    ``subtopic`` has to be there, as an object or as ``null`` for a set that spans the
    whole topic: a caller that leaves it out has not said where the set goes, and is not
    taken to mean "no subtopic"."""
    if not isinstance(payload, dict):
        raise Invalid("request body must be a JSON object")
    errors: list[str] = []
    topic = _parse_named(payload.get("topic"), "topic", errors, required=True)
    if "subtopic" not in payload:
        errors.append("subtopic is required: an object with slug and name, or null for a set that spans the whole topic")
    subtopic = _parse_named(payload.get("subtopic"), "subtopic", errors, required=False)
    if errors:
        raise Invalid("; ".join(errors))
    return topic, subtopic


def _optional_text(value, label: str, errors: list[str]) -> str | None:
    """Blank text is no text: whitespace-only becomes ``None``."""
    if value is None:
        return None
    if not isinstance(value, str):
        errors.append(f"{label} must be text")
        return None
    value = value.strip()
    return value or None


def _parse_named(raw, label: str, errors: list[str], required: bool) -> tuple[str, str] | None:
    if raw is None:
        if required:
            errors.append(f"{label} is required")
        return None
    if not isinstance(raw, dict):
        errors.append(f"{label} must be an object with slug and name")
        return None
    slug, name = raw.get("slug"), raw.get("name")
    ok = True
    if not isinstance(slug, str) or not _SLUG.match(slug):
        errors.append(f"{label} slug must be lowercase letters, digits and hyphens")
        ok = False
    if not isinstance(name, str) or not name.strip():
        errors.append(f"{label} name must not be empty")
        ok = False
    return (slug, name.strip()) if ok else None


def _parse_question(raw, number: int, errors: list[str]) -> QuestionImport | None:
    where = f"question {number}"
    if not isinstance(raw, dict):
        errors.append(f"{where} must be an object")
        return None
    before = len(errors)

    kind = raw.get("type", "choice")
    if kind not in QUESTION_TYPES:
        errors.append(f"{where}: type must be one of {', '.join(QUESTION_TYPES)}")
        return None

    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        errors.append(f"{where}: empty prompt")
    explanation = _optional_text(raw.get("explanation"), f"{where}: explanation", errors)

    if kind == "subjective":
        # Marked by the evaluator out of a fixed 4 (ADR 0010): no options, and no points,
        # which would suggest an author-chosen weight. The model answer is what review and
        # View show and what the evaluator marks against, with the key points if given.
        raw_model = raw.get("model_answer")
        model_answer = _optional_text(raw_model, f"{where}: model_answer", errors)
        if model_answer is None and (raw_model is None or isinstance(raw_model, str)):
            # Absent or blank; a non-text value was reported by _optional_text already.
            errors.append(f"{where}: a subjective question needs a model_answer")
        if "options" in raw:
            errors.append(f"{where}: a subjective question has no options")
        if "points" in raw:
            errors.append(f"{where}: a subjective question is marked out of 4 by the evaluator, so it takes no points")
        key_points = _parse_key_points(raw.get("key_points"), where, errors)
        if len(errors) > before:
            return None
        return QuestionImport(
            prompt=prompt, explanation=explanation, kind="subjective",
            model_answer=model_answer, key_points=key_points,
        )

    if "model_answer" in raw:
        errors.append(f"{where}: model_answer is only for subjective questions")
    if "key_points" in raw:
        errors.append(f"{where}: key_points are only for subjective questions")
    points = raw.get("points", 1)
    if not (_is_number(points) and points > 0):
        errors.append(f"{where}: points must be a positive number")

    raw_options = raw.get("options")
    options: list[tuple[str, bool]] = []
    if not isinstance(raw_options, list) or len(raw_options) < 2:
        errors.append(f"{where}: needs at least 2 options")
    else:
        for index, option in enumerate(raw_options, start=1):
            body = option.get("body") if isinstance(option, dict) else None
            correct = option.get("correct") if isinstance(option, dict) else None
            if not isinstance(body, str) or not body.strip():
                errors.append(f"{where}: option {index} has an empty body")
            if not isinstance(correct, bool):
                errors.append(f"{where}: option {index} needs correct true or false")
            if isinstance(body, str) and isinstance(correct, bool):
                options.append((body, correct))
        if len(options) == len(raw_options) and not any(correct for _, correct in options):
            errors.append(f"{where}: needs at least 1 correct option")

    if len(errors) > before:
        return None
    return QuestionImport(prompt=prompt, explanation=explanation, points=points, options=tuple(options))


def _parse_key_points(raw, where: str, errors: list[str]) -> tuple[str, ...]:
    """Optional: a list of 1–6 non-empty strings, each at most 300 characters. Absent or
    ``null`` is no key points; the evaluator then takes the essentials from the model answer."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_KEY_POINTS:
        errors.append(f"{where}: key_points must be a list of 1 to {MAX_KEY_POINTS} short texts")
        return ()
    points: list[str] = []
    for index, point in enumerate(raw, start=1):
        if not isinstance(point, str) or not point.strip():
            errors.append(f"{where}: key point {index} must be non-empty text")
        elif len(point.strip()) > MAX_KEY_POINT_CHARS:
            errors.append(f"{where}: key point {index} is over {MAX_KEY_POINT_CHARS} characters")
        else:
            points.append(point.strip())
    return tuple(points)
