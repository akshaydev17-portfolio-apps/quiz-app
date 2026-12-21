"""The live test's guard, tested offline: it refuses every set that is not a test set's,
every file outside the test's folder, and every tool it does not know."""

from __future__ import annotations

from pathlib import Path

import pytest

from live_guard import TOPIC, NotATestSet, guarded, own_sets
from test_tools import TOOLS

ALLOWED = {7, 9}
LISTED = {"quizzes": [
    {"id": 1, "topic": "RAG", "status": "draft", "visibility": "private"},
    {"id": 2, "topic": "RAG", "status": "published", "visibility": "public"},
    {"id": 7, "topic": TOPIC, "status": "draft", "visibility": "private"},
    {"id": 8, "topic": TOPIC, "status": "published", "visibility": "private"},   # published: someone may be taking it
    {"id": 9, "topic": TOPIC, "status": "draft", "visibility": "private"},
    {"id": 10, "topic": TOPIC, "status": "draft", "visibility": "public"},
    {"id": 11, "topic": TOPIC, "status": "archived", "visibility": "private"},
    {"id": 12, "topic": TOPIC.lower(), "status": "draft", "visibility": "private"},
    {"id": True, "topic": TOPIC, "status": "draft", "visibility": "private"},
    {"id": "13", "topic": TOPIC, "status": "draft", "visibility": "private"},
]}


@pytest.fixture
def folder(tmp_path) -> Path:
    return tmp_path


def arguments_for(tool: str, set_id: object, folder: Path) -> dict:
    return {"get_quiz": {"set_id": set_id}, "get_question": {"set_id": set_id, "position": 1},
            "export_quiz": {"set_id": set_id, "path": str(folder / "out.json")}}[tool]


def test_only_private_drafts_under_the_test_topic_are_own_sets():
    assert own_sets(LISTED) == ALLOWED
    assert own_sets({"quizzes": []}) == set()


def test_the_guard_knows_every_tool_the_server_has():
    """A tool added to the server and not to the guard is refused by it, not let through."""
    from live_guard import FILE_ONLY, NO_SET_NAMED, SET_NAMED
    assert set(NO_SET_NAMED) | set(SET_NAMED) | set(FILE_ONLY) == TOOLS


@pytest.mark.parametrize("set_id", [1, 2, 8, 10, 11, 12, 0, -7, None, "7", 7.0, True, [7]])
@pytest.mark.parametrize("tool", ["get_quiz", "get_question", "export_quiz"])
def test_a_set_that_is_not_a_test_set_is_refused_for_every_tool_that_names_one(tool, set_id, folder):
    with pytest.raises(NotATestSet, match="may only read private drafts under the topic 'MCP live test'"):
        guarded(tool, arguments_for(tool, set_id, folder), ALLOWED, folder)


@pytest.mark.parametrize("tool", ["get_quiz", "get_question", "export_quiz"])
def test_a_test_set_passes(tool, folder):
    arguments = arguments_for(tool, 7, folder)
    assert guarded(tool, arguments, ALLOWED, folder) is arguments


def test_a_tool_that_names_a_set_must_name_one(folder):
    for tool, arguments in (("get_quiz", {}), ("get_question", {"position": 1}), ("export_quiz", {"path": str(folder / "o.json")})):
        with pytest.raises(NotATestSet):
            guarded(tool, arguments, ALLOWED, folder)


def test_with_no_test_set_on_the_app_nothing_that_names_a_set_passes(folder):
    with pytest.raises(NotATestSet):
        guarded("get_quiz", {"set_id": 7}, set(), folder)


def test_the_reads_that_name_no_set_pass_with_their_own_arguments_only(folder):
    assert guarded("whoami", {}, ALLOWED, folder) == {}
    assert guarded("quiz_authoring_guide", {}, set(), folder) == {}
    assert guarded("list_quizzes", {}, set(), folder) == {}
    assert guarded("list_quizzes", {"topic": TOPIC, "status": "draft"}, ALLOWED, folder)
    for tool, arguments in (("whoami", {"set_id": 1}), ("quiz_authoring_guide", {"set_id": 1}), ("list_quizzes", {"set_id": 1}), ("get_quiz", {"set_id": 7, "path": "/tmp/x"}),
                            ("validate_quiz", {"path": str(folder / "a.json"), "set_id": 1})):
        with pytest.raises(NotATestSet, match="refused"):
            guarded(tool, arguments, ALLOWED, folder)


@pytest.mark.parametrize("tool", ["upload_quiz", "set_status", "set_visibility", "rename_quiz", "delete_quiz",
                                  "delete_question", "replace_question", "move_quiz", "some_future_tool", ""])
def test_a_tool_the_guard_does_not_know_is_refused_whatever_it_is_given(tool, folder):
    for arguments in ({}, {"set_id": 7}, {"set_id": 7, "path": str(folder / "a.json")}):
        with pytest.raises(NotATestSet, match="does not know the tool"):
            guarded(tool, arguments, ALLOWED, folder)


def test_a_file_outside_the_tests_own_folder_is_refused(folder, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    inside = folder / "in.json"
    link = folder / "link"
    link.symlink_to(elsewhere)
    for path in (str(elsewhere / "out.json"), str(folder / ".." / "out.json"), str(link / "out.json"), "out.json",
                 "~/out.json", "", None, 7, str(Path.home() / "quiz.json")):
        for tool, arguments in (("validate_quiz", {"path": path}), ("export_quiz", {"set_id": 7, "path": path})):
            with pytest.raises(NotATestSet, match="only in its own temporary folder"):
                guarded(tool, arguments, ALLOWED, folder)
    assert guarded("validate_quiz", {"path": str(inside)}, ALLOWED, folder) == {"path": str(inside)}
    assert guarded("export_quiz", {"set_id": 9, "path": str(folder / "sub" / "o.json")}, ALLOWED, folder)
