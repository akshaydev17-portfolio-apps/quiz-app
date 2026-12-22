"""The plugin's validator is a copy of the backend's, so a file the plugin passes cannot
fail on upload (docs/adr/0023). The copy lives in this package
(``quiz_tools_mcp/quiz_validation.py``), where the ``validate_quiz`` tool and the two
skills' scripts load it from. This is the one parity test: it runs the same payloads
through both and requires the same result from each, the same parsed set or the same
error message.
That the copy runs with nothing installed is held by test_plugin.py, which runs the
skills' scripts on a Python that has none of this package's dependencies.

Run:  uv run pytest tests/test_validator_parity.py   (in tools/server)
"""

from __future__ import annotations

import dataclasses
import unittest

from support import sample_import  # puts the backend on sys.path

from quiz_app import validation as backend_validation  # noqa: E402

from quiz_tools_mcp import quiz_validation as plugin_validation  # noqa: E402

def outcome(module, payload, update: bool = False):
    parse = module.QuizValidator.parse_update if update else module.QuizValidator.parse
    try:
        return "ok", dataclasses.asdict(parse(payload))
    except module.Invalid as e:
        return "invalid", str(e)


def subjective(**extra) -> dict:
    question = {
        "type": "subjective",
        "prompt": "Why re-embed every stored vector after swapping the embedding model?",
        "model_answer": "Vectors from different models live in different spaces, so they are not comparable.",
    }
    question.update(extra)
    return question


def with_questions(*questions) -> dict:
    return sample_import(questions=sample_import()["questions"] + list(questions))


def body_of(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in ("topic", "subtopic")}


CHOICE = sample_import()["questions"][0]
CASES = {
    "a valid set with a subjective question and key points": (
        with_questions(subjective(key_points=["different vector spaces", " not comparable "])), "ok"),
    "a subjective question without key points": (with_questions(subjective()), "ok"),
    "key points on a choice question": (with_questions({**CHOICE, "key_points": ["a point"]}), "invalid"),
    "no key points in the list": (with_questions(subjective(key_points=[])), "invalid"),
    "seven key points": (with_questions(subjective(key_points=[f"point {i}" for i in range(7)])), "invalid"),
    "an over-long key point": (with_questions(subjective(key_points=["x" * 301])), "invalid"),
    "a blank key point": (with_questions(subjective(key_points=["fine", "  "])), "invalid"),
    "points on a subjective question": (with_questions(subjective(points=2)), "invalid"),
    "options on a subjective question": (with_questions(subjective(options=CHOICE["options"])), "invalid"),
    "a subjective question with no model answer": (with_questions(subjective(model_answer="  ")), "invalid"),
    "a model answer on a choice question": (with_questions({**CHOICE, "model_answer": "x"}), "invalid"),
    "an unknown question type": (with_questions(subjective(type="essay")), "invalid"),
    "a private set": (sample_import(visibility="private"), "ok"),
    "an unknown visibility": (sample_import(visibility="hidden"), "invalid"),
    "several problems at once": (
        sample_import(difficulty="brutal", style="essay", time_limit_minutes=0, max_attempts=-1, questions=[]), "invalid"),
    "a question with one option and none correct": (
        sample_import(questions=[{"prompt": "p", "options": [{"body": "a", "correct": False}]}]), "invalid"),
}
#: Import only: an edit takes no topic, so these have no in-place counterpart.
IMPORT_ONLY = {
    "no topic": ({k: v for k, v in sample_import().items() if k != "topic"}, "invalid"),
    "a topic slug with a capital letter": (sample_import(topic={"slug": "RAG", "name": "RAG"}), "invalid"),
    "a topic with no slug, as an export from an older app has it": (sample_import(topic={"slug": None, "name": "RAG"}), "invalid"),
    "a payload that is not an object": ([sample_import()], "invalid"),
}
RAFT, LOGS = {"slug": "raft", "name": " Raft "}, {"slug": "logs", "name": "Log replication"}
#: Where a move sends a set (docs/adr/0018): the topic and subtopic of an import, on their own.
PLACEMENTS = {
    "a topic and a subtopic": ({"topic": RAFT, "subtopic": LOGS}, "ok"),
    "a topic and no subtopic": ({"topic": RAFT, "subtopic": None, "revision": 3, "anything": "else"}, "ok"),
    "the subtopic left out": ({"topic": RAFT}, "invalid"),
    "no topic": ({"subtopic": LOGS}, "invalid"),
    "neither": ({}, "invalid"),
    "a topic that is its slug alone": ({"topic": "raft", "subtopic": None}, "invalid"),
    "a slug with a capital, a space, an underscore": (
        {"topic": {"slug": "Raft", "name": "Raft"}, "subtopic": {"slug": "log replication_1", "name": "Logs"}}, "invalid"),
    "a slug that starts or ends with a hyphen": (
        {"topic": {"slug": "-raft", "name": "Raft"}, "subtopic": {"slug": "logs-", "name": "Logs"}}, "invalid"),
    "blank names": ({"topic": {"slug": "raft", "name": " "}, "subtopic": {"slug": "logs", "name": ""}}, "invalid"),
    "names and slugs that are not text": ({"topic": {"slug": 1, "name": 2}, "subtopic": {"slug": None, "name": []}}, "invalid"),
    "a subtopic that is a list": ({"topic": RAFT, "subtopic": [LOGS]}, "invalid"),
    "a body that is not an object": ([RAFT, LOGS], "invalid"),
    "no body": (None, "invalid"),
}


def placed(module, payload):
    try:
        return "ok", module.parse_placement(payload)
    except module.Invalid as e:
        return "invalid", str(e)


class ValidatorParityTest(unittest.TestCase):
    def test_the_plugin_and_the_backend_agree_on_every_payload(self):
        for name, (payload, expected) in {**CASES, **IMPORT_ONLY}.items():
            with self.subTest(case=name):
                backend = outcome(backend_validation, payload)
                self.assertEqual(backend[0], expected, backend[1])
                self.assertEqual(outcome(plugin_validation, payload), backend)

    def test_they_agree_on_an_in_place_edit_too(self):
        for name, (payload, expected) in CASES.items():
            with self.subTest(case=name):
                backend = outcome(backend_validation, body_of(payload), update=True)
                self.assertEqual(backend[0], expected, backend[1])
                self.assertEqual(outcome(plugin_validation, body_of(payload), update=True), backend)

    def test_they_agree_on_where_a_move_sends_a_set(self):
        for name, (payload, expected) in PLACEMENTS.items():
            with self.subTest(case=name):
                backend = placed(backend_validation, payload)
                self.assertEqual(backend[0], expected, backend[1])
                self.assertEqual(placed(plugin_validation, payload), backend)
        self.assertEqual(placed(plugin_validation, PLACEMENTS["a topic and a subtopic"][0]),
                         ("ok", (("raft", "Raft"), ("logs", "Log replication"))))


if __name__ == "__main__":
    unittest.main()
