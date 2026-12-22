"""What the tools show of a set, and quiz files on this computer.

A set as the app's admin read returns it (``serializers.admin_set_detail``) is settings
plus every question with its answer key: about 60 KB for a median set. The tools hand a
model the settings and an **outline** (``outline``), one question at a time
(``question_at``), or the whole set as a file (``import_shape``, ``write_new``), never
the whole set as a tool result.

A file that is uploaded goes the same way in reverse: the validator parses it, and what
is sent to the app is built from what the validator read (``sendable``), so nothing else
a file holds leaves this computer.

``SETTINGS`` and ``OPTIONAL`` name every field of a set a tool passes on. Anything else
the app sends is left out, so a field added to the app later cannot carry question text
into an outline. ``OPTIONAL`` and ``LISTED_OPTIONAL`` hold the fields an older app does not
send: they are left out only then.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections import Counter
from pathlib import Path

from .quiz_validation import Invalid, QuizValidator, SetImport

EXCERPT_CHARS = 80
MAX_FILE_BYTES = 5 * 1024 * 1024  # a set of 65 questions is about 60 KB
SETTINGS = ("id", "name", "topic", "subtopic", "status", "seq", "question_count", "difficulty", "style", "title",
            "description", "time_limit_minutes", "scoring_policy", "max_attempts", "shuffle_questions",
            "shuffle_options", "reveal_answers", "visibility")
LISTED = ("id", "name", "topic", "status", "visibility", "question_count", "attempt_count")
OPTIONAL = ("revision", "attempt_count")
LISTED_OPTIONAL = ("subtopic",)
#: What a tool that changed a set, or made one, says of it afterwards. No text of a question.
AFTER_A_WRITE = ("id", "name", "topic", "subtopic", "status", "visibility", "reveal_answers", "question_count")
#: A set's own fields in an import file (spec section 4), beside topic, subtopic and questions.
IMPORT_FIELDS = ("difficulty", "style", "title", "description", "time_limit_minutes", "scoring_policy",
                 "shuffle_questions", "shuffle_options", "reveal_answers", "max_attempts", "visibility")


class Problem(Exception):
    """What was asked cannot be done (no such question, a file that cannot be read or written); the message says why."""


def optional(source: dict, names: tuple[str, ...] = OPTIONAL) -> dict:
    """The fields of ``names`` the app sent."""
    return {name: source[name] for name in names if name in source}


def listed(row: dict) -> dict:
    """One row of the admin list, as list_quizzes shows it."""
    return {**{name: row.get(name) for name in LISTED}, **optional(row, LISTED_OPTIONAL)}


def settings(detail: dict) -> dict:
    return {**{name: detail.get(name) for name in SETTINGS}, **optional(detail)}


def kind_of(question: dict) -> str:
    return question.get("type") or "choice"


def excerpt(prompt: object) -> str:
    """The first ``EXCERPT_CHARS`` characters of a prompt, on one line."""
    text = " ".join(str(prompt or "").split())
    return text if len(text) <= EXCERPT_CHARS else text[:EXCERPT_CHARS] + "…"


def outline(questions: list[dict]) -> list[dict]:
    """Per question: its position (from 1, in authored order), its kind, the start of its
    prompt, and for a choice question how many options it has and how many are correct."""
    rows = []
    for position, question in enumerate(questions, start=1):
        row = {"position": position, "kind": kind_of(question), "prompt_start": excerpt(question.get("prompt"))}
        if row["kind"] == "choice":
            options = question.get("options") or []
            row |= {"option_count": len(options), "correct_count": sum(1 for o in options if o.get("correct") is True)}
        rows.append(row)
    return rows


def spread(correct_counts: list[int]) -> list[dict]:
    """How many choice questions have 1 correct option, how many 2, and so on: counts only."""
    return [{"correct_options": n, "questions": count} for n, count in sorted(Counter(correct_counts).items())]


def question_at(detail: dict, position: int) -> dict:
    """The question at ``position`` (from 1), in import shape."""
    questions = detail.get("questions") or []
    if not isinstance(position, int) or isinstance(position, bool) or not 1 <= position <= len(questions):
        raise Problem(f"set {detail.get('id')} has {len(questions)} question(s), numbered from 1: "
                          f"there is no question {position}")
    return questions[position - 1]


def _named(name: object, slug: object) -> dict | None:
    """A topic or subtopic for an import file; None when the set has none. The slug is null
    only when an older app did not send it."""
    if name is None:
        return None
    return {"slug": slug, "name": name}


def import_shape(detail: dict) -> dict:
    """``detail`` as an import file: what ``POST /admin/sets`` takes."""
    return {
        "topic": _named(detail.get("topic"), detail.get("topic_slug")),
        "subtopic": _named(detail.get("subtopic"), detail.get("subtopic_slug")),
        **{name: detail[name] for name in IMPORT_FIELDS if name in detail},
        "questions": detail.get("questions") or [],
    }


def problems(payload: object) -> list[str]:
    """What the app's validator says is wrong with an import file; empty when it would be accepted."""
    try:
        QuizValidator.parse(payload)
    except Invalid as invalid:
        return invalid.message.split("; ")
    return []


def report(payload: object) -> dict:
    """The validator's verdict on an import file, as validate.py gives it: its counts, the
    two house-style warnings, and the spread of correct counts; or the validator's errors."""
    try:
        parsed = QuizValidator.parse(payload)
    except Invalid as invalid:
        return {"valid": False, "errors": invalid.message.split("; ")}
    return verdict(parsed)


def verdict(parsed: SetImport) -> dict:
    """What ``report`` says of a file the validator accepted."""
    count = len(parsed.questions)
    written = [n for n, q in enumerate(parsed.questions, start=1) if q.kind == "subjective"]
    warnings = [f"question {n} is written but has no key_points for the AI evaluator"
                for n in written if not parsed.questions[n - 1].key_points]
    # House style, not schema: the upload accepts these, the authoring rules do not.
    if written and not parsed.shuffle_questions and len(written) < count \
            and written == list(range(count - len(written) + 1, count + 1)):
        warnings.append(f"with shuffle_questions false, the written questions are bunched at the end "
                        f"(questions {written[0]}–{written[-1]}); spread them through the set")
    return {
        "valid": True,
        "questions": count,
        "written": len(written),
        "options": sum(len(q.options) for q in parsed.questions),
        "warnings": warnings,
        "correct_count_spread": spread([sum(1 for _, correct in q.options if correct)
                                        for q in parsed.questions if q.kind == "choice"]),
    }


def _sendable_question(question) -> dict:
    """One parsed question in import shape, as the app's own admin read writes one."""
    if question.kind == "subjective":
        return {"type": question.kind, "prompt": question.prompt, "explanation": question.explanation,
                "model_answer": question.model_answer,
                **({"key_points": list(question.key_points)} if question.key_points else {})}
    return {"type": question.kind, "prompt": question.prompt, "explanation": question.explanation,
            "points": question.points,
            "options": [{"body": body, "correct": correct} for body, correct in question.options]}


def sendable(parsed: SetImport) -> dict:
    """``parsed`` as an import payload: every field the validator read from a file, and
    nothing else the file held. The validator reads it back as the same set."""
    return {
        "topic": {"slug": parsed.topic[0], "name": parsed.topic[1]},
        "subtopic": None if parsed.subtopic is None else {"slug": parsed.subtopic[0], "name": parsed.subtopic[1]},
        **{name: getattr(parsed, name) for name in IMPORT_FIELDS},
        "questions": [_sendable_question(question) for question in parsed.questions],
    }


def for_upload(path: object) -> tuple[dict, dict]:
    """The import payload to send for the quiz file at ``path``, and the validator's
    verdict on it (counts and house-style warnings). Raises ``Problem``, naming every
    error, for a file the app's validator would refuse: such a file is never sent."""
    place = local_path(path)
    try:
        parsed = QuizValidator.parse(read_json(path))
    except Invalid as invalid:
        raise Problem(f"'{place}' is not a valid quiz file, so nothing was uploaded: {invalid.message}. "
                      "Fix the file and run validate_quiz on it until it is valid.") from None
    return sendable(parsed), verdict(parsed)


def after_a_write(detail: dict, **changed) -> dict:
    """What a tool says of a set it has just written: ``detail`` as it was read, with what
    the write ``changed``, and what a signed-out visitor now sees of it."""
    now = {**{name: detail.get(name) for name in AFTER_A_WRITE}, **changed}
    return {**now, "signed_out_visitors_see": exposure(now)}


def exposure(settings: dict) -> str:
    """What someone who is not signed in can see of a set with these settings: the app
    shows them a set that is both published and public, with its answer key when the
    set's ``reveal_answers`` is on (``serializers.public_set``)."""
    if settings.get("status") != "published" or settings.get("visibility") != "public":
        return "nothing"
    if settings.get("reveal_answers"):
        return "every question with its answer key: the correct options, the explanations and the model answers"
    return "every question and its options, without the answer key"


def local_path(path: object) -> Path:
    """``path`` as a full path on this computer (``~`` allowed); a relative one is refused,
    because the folder this server runs in is not one the person chose."""
    if not isinstance(path, str) or not path.strip():
        raise Problem("give the file's full path on this computer")
    try:
        place = Path(path.strip()).expanduser()
    except RuntimeError:  # "~someone" with no such user
        raise Problem(f"'{path}' is not a full path: give one that starts at / or ~") from None
    if not place.is_absolute():
        raise Problem(f"'{path}' is not a full path: give one that starts at / or ~")
    return place


def read_json(path: object) -> object:
    """The JSON in the file at ``path``. Nothing of the file is quoted in an error."""
    place = local_path(path)
    try:
        if not place.is_file():
            raise Problem(f"'{place}' is not a file on this computer")
        if place.stat().st_size > MAX_FILE_BYTES:
            raise Problem(f"'{place}' is over {MAX_FILE_BYTES // (1024 * 1024)} MB: not a quiz file")
        text = place.read_text(encoding="utf-8")
    except OSError as failure:
        raise Problem(f"could not read '{place}': {failure.strerror or failure}") from None
    except UnicodeDecodeError:
        raise Problem(f"'{place}' is not a text file: a quiz file is JSON in UTF-8") from None
    try:
        return json.loads(text)
    except ValueError as failure:
        where = f" (line {failure.lineno}, column {failure.colno})" if isinstance(failure, json.JSONDecodeError) else ""
        raise Problem(f"'{place}' is not valid JSON{where}") from None


def new_place(path: object) -> Path:
    """Where a new file may be written: a full path, in a folder that exists, with nothing there yet."""
    place = local_path(path)
    try:
        if not place.parent.is_dir():
            raise Problem(f"'{place.parent}' is not a folder on this computer; name one that exists")
        if place.exists() or place.is_symlink():
            raise Problem(f"'{place}' already exists and is never overwritten; give another path")
    except OSError as failure:
        raise Problem(f"could not write '{place}': {failure.strerror or failure}") from None
    return place


def write_new(path: object, payload: dict) -> tuple[Path, int]:
    """Writes ``payload`` as JSON to a new file at ``path``, readable by this user only (it
    holds an answer key). Never overwrites: a file already there is refused, also one that
    appeared since ``new_place`` looked."""
    place = new_place(path)
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        handle = os.open(place, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Problem(f"'{place}' already exists and is never overwritten; give another path") from None
    except OSError as failure:
        raise Problem(f"could not write '{place}': {failure.strerror or failure}") from None
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
    except OSError as failure:
        with contextlib.suppress(OSError):
            place.unlink()
        raise Problem(f"could not write '{place}': {failure.strerror or failure}") from None
    return place, len(data)
