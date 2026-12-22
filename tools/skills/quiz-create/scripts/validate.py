#!/usr/bin/env python3
"""Validate a quiz-set JSON against the app's schema — no network.

Uses quiz_validation.py, the plugin's self-contained copy of the backend validator
(in server/quiz_tools_mcp/), so a file that passes here cannot fail validation on upload.
"""
import importlib.util
import json
import sys
from pathlib import Path

VALIDATOR = Path("server") / "quiz_tools_mcp" / "quiz_validation.py"


def _validator():
    """The plugin's copy of the app's validator, which lives in the MCP server package
    (docs/adr/0023). Found by walking up to the plugin root and loaded from its file, so
    nothing else of that package, and none of its dependencies, is needed here."""
    for parent in Path(__file__).resolve().parents:
        source = parent / VALIDATOR
        if source.exists():
            spec = importlib.util.spec_from_file_location("quiz_validation", source)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module  # dataclasses look their module up by name
            spec.loader.exec_module(module)
            return module
    raise SystemExit(f"could not locate the quiz-tools plugin root ({VALIDATOR})")


quiz_validation = _validator()
Invalid, QuizValidator = quiz_validation.Invalid, quiz_validation.QuizValidator


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 {sys.argv[0]} <quiz.json>")
    path = sys.argv[1]
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except json.JSONDecodeError as e:
        sys.exit(f"not valid JSON: {e}")
    except OSError as e:
        sys.exit(f"cannot read {path}: {e}")

    try:
        parsed = QuizValidator.parse(payload)
    except Invalid as e:
        sys.exit(f"invalid: {e.message}")

    nq = len(parsed.questions)
    no = sum(len(q.options) for q in parsed.questions)
    written = [i for i, q in enumerate(parsed.questions, start=1) if q.kind == "subjective"]
    print(f"OK — {nq} question(s), {len(written)} written, {no} option(s) total")
    # House style, not schema: the upload accepts these, the skill's rules do not.
    for number in written:
        if not parsed.questions[number - 1].key_points:
            print(f"warning: question {number} is written but has no key_points for the AI evaluator")
    if written and not parsed.shuffle_questions:
        last = written[-1]
        if written == list(range(nq - len(written) + 1, nq + 1)) and len(written) < nq:
            print(f"warning: with shuffle_questions false, the written questions are bunched at the end "
                  f"(questions {written[0]}–{last}); spread them through the set")


if __name__ == "__main__":
    main()
