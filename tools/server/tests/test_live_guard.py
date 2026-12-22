"""The live test's guard, tested offline: it refuses every set that is not a test set's,
every file outside the test's folder, every write that would leave something other than
a private draft under the test topic, every delete of a set the run did not upload in
order to delete it, and every tool it does not know."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from live_guard import HOME, TOPIC, NotATestSet, guarded, own_sets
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
            "export_quiz": {"set_id": set_id, "path": str(folder / "out.json")},
            "set_visibility": {"set_id": set_id, "visibility": "private", "revision": 1},
            "move_quiz": {"set_id": set_id, "topic": dict(HOME), "subtopic": None, "revision": 1},
            "set_time_limit": {"set_id": set_id, "minutes": 5, "revision": 1},
            "set_correct_options": {"set_id": set_id, "position": 1, "version": 1, "correct": [1]}}[tool]


NAMES_A_SET = ["get_quiz", "get_question", "export_quiz", "set_visibility", "move_quiz", "set_time_limit",
               "set_correct_options"]


def test_only_private_drafts_under_the_test_topic_are_own_sets():
    assert own_sets(LISTED) == ALLOWED
    assert own_sets({"quizzes": []}) == set()


def test_the_guard_knows_every_tool_the_server_has():
    """A tool added to the server and not to the guard is refused by it, not let through."""
    from live_guard import (DELETES_OWN, EDITS_OWN, FILE_ONLY, KEEPS_PRIVATE, NEVER, NO_SET_NAMED, OFFLINE_ONLY, SET_NAMED,
                            STAYS_PUT, UPLOADS)
    groups = [set(NO_SET_NAMED), set(SET_NAMED), set(FILE_ONLY), set(UPLOADS), set(KEEPS_PRIVATE), set(STAYS_PUT), NEVER,
              set(EDITS_OWN), OFFLINE_ONLY, set(DELETES_OWN)]
    assert set().union(*groups) == TOOLS and sum(len(group) for group in groups) == len(TOOLS)  # each in one group


@pytest.mark.parametrize("set_id", [1, 2, 8, 10, 11, 12, 0, -7, None, "7", 7.0, True, [7]])
@pytest.mark.parametrize("tool", NAMES_A_SET)
def test_a_set_that_is_not_a_test_set_is_refused_for_every_tool_that_names_one(tool, set_id, folder):
    with pytest.raises(NotATestSet, match="may only touch private drafts under the topic 'MCP live test'"):
        guarded(tool, arguments_for(tool, set_id, folder), ALLOWED, folder)


@pytest.mark.parametrize("tool", NAMES_A_SET)
def test_a_test_set_passes(tool, folder):
    arguments = arguments_for(tool, 7, folder)
    assert guarded(tool, arguments, ALLOWED, folder) is arguments


def test_a_tool_that_names_a_set_must_name_one(folder):
    for tool, arguments in (("get_quiz", {}), ("get_question", {"position": 1}), ("export_quiz", {"path": str(folder / "o.json")}),
                            ("set_visibility", {"visibility": "private", "revision": 1}),
                            ("move_quiz", {"topic": dict(HOME), "subtopic": None, "revision": 1}),
                            ("set_time_limit", {"minutes": 5, "revision": 1}),
                            ("set_correct_options", {"position": 1, "version": 1, "correct": [1]})):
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
    assert guarded("list_topics", {}, set(), folder) == {}
    for tool, arguments in (("whoami", {"set_id": 1}), ("list_topics", {"set_id": 7}), ("list_topics", {"topic": TOPIC}), ("quiz_authoring_guide", {"set_id": 1}), ("list_quizzes", {"set_id": 1}), ("get_quiz", {"set_id": 7, "path": "/tmp/x"}),
                            ("validate_quiz", {"path": str(folder / "a.json"), "set_id": 1})):
        with pytest.raises(NotATestSet, match="refused"):
            guarded(tool, arguments, ALLOWED, folder)


@pytest.mark.parametrize("tool", ["delete_topic", "delete_quizzes", "move_topic", "rename_topic", "some_future_tool", ""])
def test_a_tool_the_guard_does_not_know_is_refused_whatever_it_is_given(tool, folder):
    for arguments in ({}, {"set_id": 7}, {"set_id": 7, "path": str(folder / "a.json")}):
        with pytest.raises(NotATestSet, match="does not know the tool"):
            guarded(tool, arguments, ALLOWED, folder)


@pytest.mark.parametrize("tool", ["rename_quiz", "add_question", "delete_question", "replace_question", "add_options",
                                  "delete_options", "set_written_answer"])
def test_an_edit_the_live_run_has_no_call_for_is_refused_even_on_its_own_set(tool, folder):
    for arguments in ({}, {"set_id": 7}, {"set_id": 7, "revision": 1}, {"set_id": 7, "position": 1, "version": 1}):
        with pytest.raises(NotATestSet, match=f"does not call {tool}, which is tested offline only"):
            guarded(tool, arguments, ALLOWED, folder)


def test_the_two_edits_the_live_run_makes_take_their_own_arguments_only(folder):
    assert guarded("set_time_limit", {"set_id": 7, "minutes": None, "revision": 2}, ALLOWED, folder)
    assert guarded("set_correct_options", {"set_id": 9, "position": 2, "version": 4, "correct": [1, 3]}, ALLOWED, folder)
    for tool, arguments in (("set_time_limit", {"set_id": 7, "minutes": 5, "revision": 1, "title": "x"}),
                            ("set_correct_options", {"set_id": 7, "position": 1, "version": 1, "correct": [1], "question": {}})):
        with pytest.raises(NotATestSet, match="refused"):
            guarded(tool, arguments, ALLOWED, folder)


# ── the delete ─────────────────────────────────────────────────────────────

def a_delete(folder: Path, **changed) -> dict:
    return {"set_id": 9, "confirm_name": "MCP live test (safe to delete)", "export_path": str(folder / "deleted.json"),
            "revision": 1, **changed}


def test_a_delete_passes_only_for_a_set_this_run_uploaded_in_order_to_delete_it(folder):
    arguments = a_delete(folder)
    assert guarded("delete_quiz", arguments, ALLOWED, folder, disposable={9}) is arguments
    for disposable in (set(), frozenset(), {7}, {1}):  # 9 is a test set, but not one this run made to delete
        with pytest.raises(NotATestSet, match="deletes only a set this run uploaded in order to delete it"):
            guarded("delete_quiz", a_delete(folder), ALLOWED, folder, disposable=disposable)
    with pytest.raises(NotATestSet, match="deletes only a set this run uploaded in order to delete it"):
        guarded("delete_quiz", a_delete(folder), ALLOWED, folder)  # and with nothing said, no set is one


@pytest.mark.parametrize("set_id", [1, 2, 8, 10, 11, 12, 0, -9, None, "9", 9.5, True, [9]])
def test_a_delete_of_a_set_that_is_not_a_private_draft_under_the_test_topic_is_refused_whatever_the_run_says_it_made(set_id, folder):
    """Both hold at once: the set is one of the test's own, as the app's list shows it, and this run made it."""
    disposable = {set_id} if isinstance(set_id, (int, str)) else {9}
    with pytest.raises(NotATestSet, match="may only touch private drafts under the topic 'MCP live test'"):
        guarded("delete_quiz", a_delete(folder, set_id=set_id), ALLOWED, folder, disposable=disposable)


def test_a_deletes_export_is_written_only_in_the_tests_own_folder_and_it_takes_its_own_arguments_only(folder, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    for path in (str(elsewhere / "deleted.json"), str(folder / ".." / "deleted.json"), "deleted.json", "~/deleted.json", "", None):
        with pytest.raises(NotATestSet, match="only in its own temporary folder"):
            guarded("delete_quiz", a_delete(folder, export_path=path), ALLOWED, folder, disposable={9})
    for arguments in (a_delete(folder, force=True), a_delete(folder, path=str(folder / "x.json")), a_delete(folder, set_ids=[7, 9])):
        with pytest.raises(NotATestSet, match="refused"):
            guarded("delete_quiz", arguments, ALLOWED, folder, disposable={9})
    for missing in ("set_id", "export_path"):
        arguments = a_delete(folder)
        del arguments[missing]
        with pytest.raises(NotATestSet):
            guarded("delete_quiz", arguments, ALLOWED, folder, disposable={9})


def test_no_other_tool_is_let_through_by_what_the_run_made_to_delete(folder):
    """``disposable`` widens nothing: a set in it that is not a test set stays out of reach of every tool."""
    for tool in NAMES_A_SET:
        with pytest.raises(NotATestSet, match="may only touch private drafts under the topic 'MCP live test'"):
            guarded(tool, arguments_for(tool, 1, folder), ALLOWED, folder, disposable={1})
    with pytest.raises(NotATestSet, match="never publishes or archives"):
        guarded("set_status", {"set_id": 9, "status": "archived", "revision": 1}, ALLOWED, folder, disposable={9})


# ── the tools that write ───────────────────────────────────────────────────

@pytest.mark.parametrize("arguments", [{"set_id": 7, "status": "published", "revision": 1}, {"set_id": 7, "status": "archived", "revision": 1},
                                       {"set_id": 7}, {}])
def test_the_live_test_never_publishes_or_archives_not_even_its_own_set(arguments, folder):
    """Either would end the set's time as a draft for good: the app has no way back to one."""
    with pytest.raises(NotATestSet, match="never publishes or archives a set: set_status refused"):
        guarded("set_status", arguments, ALLOWED, folder)


@pytest.mark.parametrize("visibility", ["public", "Public", "", None, True, ["private"]])
def test_the_live_test_never_makes_a_set_anything_but_private(visibility, folder):
    arguments = {"set_id": 7, "revision": 1, **({} if visibility is None else {"visibility": visibility})}
    with pytest.raises(NotATestSet, match="keeps its sets private"):
        guarded("set_visibility", arguments, ALLOWED, folder)
    assert guarded("set_visibility", {"set_id": 9, "visibility": "private", "revision": 3}, ALLOWED, folder)


@pytest.mark.parametrize("topic,subtopic", [
    ({"slug": "rag", "name": "RAG"}, None),                                    # someone's real topic
    ({"slug": "mcp-live-test-2", "name": TOPIC}, None),                        # a slug that would make a new topic
    ({"slug": "mcp-live-test", "name": "Another name"}, None),
    ({"slug": "mcp-live-test", "name": TOPIC, "position": 1}, None),
    (dict(HOME), {"slug": "a-subtopic", "name": "A subtopic"}),                # would make a subtopic, for good
    (dict(HOME), {}), (dict(HOME), False), (dict(HOME), ""), (None, None), ("mcp-live-test", None), ([dict(HOME)], None),
])
def test_the_live_test_moves_a_set_nowhere_but_to_the_test_topic_itself_with_no_subtopic(topic, subtopic, folder):
    """Where the test's set already is: a move there makes no topic or subtopic, which nothing could remove."""
    with pytest.raises(NotATestSet, match="moves a set only to the topic 'MCP live test' itself, with no subtopic"):
        guarded("move_quiz", {"set_id": 7, "topic": topic, "subtopic": subtopic, "revision": 1}, ALLOWED, folder)


def test_a_move_has_to_say_no_subtopic_and_name_a_test_set(folder):
    with pytest.raises(NotATestSet, match="with no subtopic"):
        guarded("move_quiz", {"set_id": 7, "topic": dict(HOME), "revision": 1}, ALLOWED, folder)  # subtopic left out
    with pytest.raises(NotATestSet, match="may only touch private drafts under the topic 'MCP live test'"):
        guarded("move_quiz", {"set_id": 1, "topic": dict(HOME), "subtopic": None, "revision": 1}, ALLOWED, folder)
    with pytest.raises(NotATestSet, match="refused"):
        guarded("move_quiz", {"set_id": 7, "topic": dict(HOME), "subtopic": None, "revision": 1, "create": True}, ALLOWED, folder)
    arguments = {"set_id": 9, "topic": dict(HOME), "subtopic": None, "revision": 3}
    assert guarded("move_quiz", arguments, ALLOWED, folder) is arguments


def test_the_place_the_guard_lets_a_move_go_to_is_where_the_fixture_puts_its_set():
    from test_live import FIXTURE
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["topic"] == HOME and fixture["subtopic"] is None


def quiz_file(folder: Path, name: str, **fields) -> str:
    payload = {"topic": {"slug": "mcp-live-test", "name": TOPIC}, "visibility": "private", "questions": [], **fields}
    (folder / name).write_text(json.dumps(payload))
    return str(folder / name)


def test_an_upload_passes_only_for_a_private_set_under_the_test_topic_in_the_tests_own_folder(folder, tmp_path_factory):
    good = quiz_file(folder, "good.json")
    assert guarded("upload_quiz", {"path": good}, set(), folder) == {"path": good}  # needs no set to exist yet
    public = quiz_file(folder, "public.json", visibility="public")
    unsaid = quiz_file(folder, "unsaid.json")
    payload = json.loads(Path(unsaid).read_text())
    del payload["visibility"]  # a file that leaves it out uploads as public
    Path(unsaid).write_text(json.dumps(payload))
    elsewhere = quiz_file(folder, "elsewhere.json", topic={"slug": "rag", "name": "RAG"})
    lower = quiz_file(folder, "lower.json", topic={"slug": "mcp-live-test", "name": TOPIC.lower()})
    (folder / "broken.json").write_text("{not json")
    (folder / "list.json").write_text("[1, 2]")
    for path in (public, unsaid, elsewhere, lower, str(folder / "broken.json"), str(folder / "list.json"),
                 str(folder / "missing.json")):
        with pytest.raises(NotATestSet, match="uploads only a private set under the topic 'MCP live test'"):
            guarded("upload_quiz", {"path": path}, ALLOWED, folder)
    outside = quiz_file(tmp_path_factory.mktemp("elsewhere"), "good.json")
    for path in (outside, "good.json", "", None):
        with pytest.raises(NotATestSet, match="only in its own temporary folder"):
            guarded("upload_quiz", {"path": path}, ALLOWED, folder)
    with pytest.raises(NotATestSet, match="refused"):
        guarded("upload_quiz", {"path": good, "publish": True}, ALLOWED, folder)


def test_the_fixture_the_live_test_uploads_is_one_the_guard_lets_through(folder):
    from test_live import FIXTURE
    copy = folder / "fixture.json"
    copy.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    assert guarded("upload_quiz", {"path": str(copy)}, set(), folder)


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
