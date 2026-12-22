"""The nine tools that edit a set in place (docs/adr/0025), called through a real MCP client
session against the real API behind a stand-in for Cloudflare (support.py): what each
sends, what it says afterwards, what it refuses before anything is sent, and what the
app's own check refuses when a write lands in between.

``rename_quiz``, ``set_time_limit``, ``add_question`` and ``delete_question`` are checked
against the set's revision. ``replace_question``, ``set_correct_options``, ``add_options``,
``delete_options`` and ``set_written_answer`` change one question and are checked against
that question's version, so two of them on different questions both land.

Every set here is synthetic.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

from support import ORIGIN, SOLVER, App, sample_import, synthetic, written  # puts the backend on sys.path

from quiz_tools_mcp import client, edits  # noqa: E402
from quiz_tools_mcp.client import UNSURE, ApiError, NoAnswer  # noqa: E402
from quiz_tools_mcp.guide import GUIDE_FIRST  # noqa: E402
from quiz_tools_mcp.server import APP_URL, EARLIER_INSTRUCTIONS_LIMIT, INSTRUCTIONS_LIMIT, instructions  # noqa: E402
from test_secrecy import everything_said  # noqa: E402
from test_tools import EDITS_A_SET, FULL_TEXT, listed  # noqa: E402
from test_writes import KEY_SHOWN, over  # noqa: E402

#: A choice question and a written one that no synthetic set holds, each with text an outline must not show.
CHOICE = {"prompt": "Which of these lower the cost of a hash join on a skewed key, without changing its result? NEW-PROMPT-TAIL",
          "explanation": "NEW-EXPLANATION",
          "options": [{"body": "NEW-OPTION-A", "correct": True}, {"body": "NEW-OPTION-B", "correct": False},
                      {"body": "NEW-OPTION-C", "correct": True}]}
WRITTEN = {"type": "subjective", "prompt": "Why does a skewed key slow a hash join down, in two or three sentences? NEW-PROMPT-TAIL",
           "explanation": "NEW-EXPLANATION", "model_answer": "NEW-MODEL-ANSWER", "key_points": ["NEW-KEY-POINT-1", "NEW-KEY-POINT-2"]}
NEW_TEXT = ("NEW-PROMPT-TAIL", "NEW-EXPLANATION", "NEW-OPTION", "NEW-MODEL-ANSWER", "NEW-KEY-POINT", "ADDED-OPTION")
#: The synthetic set's spread of correct counts: questions 1 to 4 have 3, 2, 1 and 2 correct options.
SPREAD = [{"correct_options": 1, "questions": 1}, {"correct_options": 2, "questions": 2}, {"correct_options": 3, "questions": 1}]
SET = {"id", "name", "topic", "subtopic", "status", "visibility", "reveal_answers", "question_count",
       "signed_out_visitors_see", "revision", "attempts"}
QUESTION_SAVED = SET | {"position", "version", "version_was", "question", "question_was", "correct_count_spread_was",
                        "correct_count_spread"}
NONE_STARTED = "no attempt has been started on this set, so none is affected"
#: One call of each tool that takes the set's revision, and of each that takes a question's version.
BY_REVISION = [("rename_quiz", {"title": "Renamed"}), ("set_time_limit", {"minutes": 20}),
               ("add_question", {"question": CHOICE}), ("delete_question", {"position": 2})]
BY_VERSION = [("replace_question", {"position": 1, "question": CHOICE}), ("set_correct_options", {"position": 1, "correct": [3]}),
              ("add_options", {"position": 1, "options": [{"body": "ADDED-OPTION", "correct": False}]}),
              ("delete_options", {"position": 1, "option_positions": [1]}),
              ("set_written_answer", {"position": 5, "model_answer": "NEW-MODEL-ANSWER"})]
assert {tool for tool, _ in BY_REVISION + BY_VERSION} == EDITS_A_SET


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def ready(app) -> App:
    """An app whose guide has been called, as a session that is about to write a question has."""
    app.call("quiz_authoring_guide")
    return app


def held(app: App, set_id: int) -> dict:
    return app.edge.as_user("GET", f"/admin/sets/{set_id}")


def patches(app: App) -> list:
    """The body of every save the server sent, in order."""
    return [body for method, _, body in app.edge.bodies if method == "PATCH"]


def as_held(question: dict) -> dict:
    """A question as the app sends it back: a choice one with its type and its points."""
    return question if question.get("type") == "subjective" else {"type": "choice", "points": 1.0, **question}


def but_for(detail: dict, *names: str) -> dict:
    return {name: value for name, value in detail.items() if name not in names}


def call(app: App, tool: str, set_id: int, arguments: dict, **read) -> dict:
    """``tool`` on set ``set_id`` with the revision, or the question's version, it was read at."""
    now = held(app, set_id)
    if "position" in arguments and tool != "delete_question":
        check = {"version": read.get("version", now["question_versions"][arguments["position"] - 1])}
    else:
        check = {"revision": read.get("revision", now["revision"])}
    return app.call(tool, set_id=set_id, **arguments, **check)


# ── the nine tools, and what each takes ─────────────────────────────────────

def test_the_nine_edits_are_listed_and_each_takes_a_revision_or_a_version_that_cannot_be_left_out(app):
    tools = {tool.name: tool for tool in listed(app)}
    for name, takes in ([(tool, "revision") for tool, _ in BY_REVISION] + [(tool, "version") for tool, _ in BY_VERSION]):
        schema = tools[name].input_schema
        other = "version" if takes == "revision" else "revision"
        assert takes in schema["required"] and other not in schema["properties"], name
        optional = ["at"] if name == "add_options" else []  # the one argument that may be left out
        assert schema["required"] + optional == list(schema["properties"]), name
        assert (tools[name].annotations.read_only_hint, tools[name].annotations.destructive_hint) == (False, True), name


def test_get_question_shows_the_version_an_edit_takes_and_it_is_the_apps_own(app):
    set_id = app.edge.seed()
    assert [app.call("get_question", set_id=set_id, position=n)["version"] for n in range(1, 6)] == [1] * 5
    app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [{"position": 3, "version": 1, "question": CHOICE}]})
    assert held(app, set_id)["question_versions"] == [1, 1, 2, 1, 1]
    third = app.call("get_question", set_id=set_id, position=3)
    assert (third["version"], third["revision"], third["question"]) == (2, 2, as_held(CHOICE))
    assert app.call("get_question", set_id=set_id, position=4)["version"] == 1


def test_get_question_leaves_the_version_out_when_an_older_app_does_not_send_it(app):
    set_id = app.edge.seed()
    app.edge.withheld = {"question_versions"}
    assert "version" not in app.call("get_question", set_id=set_id, position=1)
    app.edge.withheld, app.edge.extra = set(), {"question_versions": [1, 1]}  # not one per question: not trusted
    assert "version" not in app.call("get_question", set_id=set_id, position=1)


# ── rename_quiz ─────────────────────────────────────────────────────────────

def test_rename_quiz_sets_the_title_and_changes_nothing_else(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    result = app.result("rename_quiz", set_id=set_id, title="  Embeddings: the basics ", revision=1)
    assert result.data == {
        "id": set_id, "name": "Embeddings: the basics", "name_was": "Embeddings, synthetic", "title": "Embeddings: the basics",
        "title_was": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space", "status": "draft",
        "visibility": "private", "reveal_answers": True, "question_count": 5, "signed_out_visitors_see": "nothing",
        "attempts": NONE_STARTED, "revision": 2}
    assert not any(text in repr(result) for text in FULL_TEXT)
    now = held(app, set_id)
    assert (now["title"], now["name"], now["revision"]) == ("Embeddings: the basics", "Embeddings: the basics", 2)
    assert but_for(now, "title", "name", "revision") == but_for(before, "title", "name", "revision")
    assert app.edge.bodies == [("PATCH", f"/admin/sets/{set_id}", {"revision": 1, "settings": {"title": "Embeddings: the basics"}})]


def test_rename_quiz_with_null_clears_the_title_and_brings_back_the_name_the_app_makes(app):
    set_id = app.edge.seed(synthetic(difficulty="hard"))
    cleared = app.call("rename_quiz", set_id=set_id, title=None, revision=1)
    assert (cleared["title"], cleared["title_was"], cleared["name_was"]) == (None, "Embeddings, synthetic", "Embeddings, synthetic")
    assert cleared["name"] == held(app, set_id)["name"] == "Embeddings and vector space · Hard · Set 1"
    assert patches(app) == [{"revision": 1, "settings": {"title": None}}] and held(app, set_id)["title"] is None
    again = app.call("rename_quiz", set_id=set_id, title="Back", revision=cleared["revision"])
    assert (again["name"], again["name_was"], again["title_was"]) == ("Back", cleared["name"], None)


def test_a_title_that_is_blank_left_out_or_not_text_is_refused_before_any_request(app):
    set_id = app.edge.seed()
    for blank in ("", "   ", "\n\t"):
        with pytest.raises(ToolError, match="a title cannot be blank. Give the title, or null to go back to the name"):
            app.call("rename_quiz", set_id=set_id, title=blank, revision=1)
    with pytest.raises(ToolError):
        app.call("rename_quiz", set_id=set_id, revision=1)  # left out is not read as "clear it"
    for title in (7, ["a"], {"title": "a"}, True):
        with pytest.raises(ToolError):
            app.call("rename_quiz", set_id=set_id, title=title, revision=1)
    assert app.edge.requests == [] and app.cloudflared.calls == []


def test_a_rename_is_shown_to_solvers_and_an_attempt_already_started_keeps_the_name_it_started_under(app):
    set_id = app.edge.seed(sample_import(title="Old name"), publish=True)
    mine = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)["attempt"]["id"]
    renamed = call(app, "rename_quiz", set_id, {"title": "New name"})
    assert renamed["signed_out_visitors_see"] == KEY_SHOWN  # published and public: the new name is public too
    assert renamed["attempts"].startswith("1 attempt has been started on this set, and 1 is still open and unaffected.")
    assert "name and deadline) and is not re-marked: only attempts started from now on see this change" in renamed["attempts"]
    assert app.edge.as_user("GET", f"/sets/{set_id}", who=SOLVER)["name"] == "New name"
    assert app.edge.as_user("GET", f"/attempts/{mine}", who=SOLVER)["set"]["name"] == "Old name"


# ── set_time_limit ──────────────────────────────────────────────────────────

def test_set_time_limit_changes_the_minutes_or_makes_the_set_untimed_and_changes_nothing_else(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    timed = app.call("set_time_limit", set_id=set_id, minutes=40, revision=1)
    assert timed == {"id": set_id, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
                     "status": "draft", "visibility": "private", "reveal_answers": True, "question_count": 5,
                     "signed_out_visitors_see": "nothing", "time_limit_minutes": 40, "time_limit_minutes_was": 15,
                     "attempts": NONE_STARTED, "revision": 2}
    untimed = app.call("set_time_limit", set_id=set_id, minutes=None, revision=2)
    assert (untimed["time_limit_minutes"], untimed["time_limit_minutes_was"], untimed["revision"]) == (None, 40, 3)
    now = held(app, set_id)
    assert now["time_limit_minutes"] is None
    assert but_for(now, "time_limit_minutes", "revision") == but_for(before, "time_limit_minutes", "revision")
    assert patches(app) == [{"revision": 1, "settings": {"time_limit_minutes": 40}},
                            {"revision": 2, "settings": {"time_limit_minutes": None}}]


def test_minutes_that_are_not_whole_and_from_1_or_are_left_out_are_refused_before_any_request(app):
    set_id = app.edge.seed()
    for minutes in (0, -5, 1.5, 20.0, "20", True, [20]):
        with pytest.raises(ToolError):
            app.call("set_time_limit", set_id=set_id, minutes=minutes, revision=1)
    with pytest.raises(ToolError):
        app.call("set_time_limit", set_id=set_id, revision=1)  # left out is not read as "untimed"
    assert app.edge.requests == [] and app.cloudflared.calls == []


def test_an_attempt_already_started_keeps_its_deadline_and_the_answer_says_how_many_there_are(app):
    set_id = app.edge.seed(sample_import(), publish=True)  # 15 minutes
    first = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)["attempt"]
    other = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who="another@example.com", status=201)["attempt"]
    assert first["deadline_at"] - first["started_at"] == 15 * 60 * 1000
    shorter = call(app, "set_time_limit", set_id, {"minutes": 1})
    assert shorter["attempts"] == (
        "2 attempts have been started on this set, and 2 are still open and unaffected. Each keeps the "
        "paper it started with (its questions, answer key, name and deadline) and is not re-marked: only attempts "
        "started from now on see this change.")
    for attempt, who in ((first, SOLVER), (other, "another@example.com")):
        assert app.edge.as_user("GET", f"/attempts/{attempt['id']}", who=who)["attempt"]["deadline_at"] == attempt["deadline_at"]
    later = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who="third@example.com", status=201)["attempt"]
    assert later["deadline_at"] - later["started_at"] == 60 * 1000  # the new limit, for an attempt started now


def test_only_the_attempts_still_open_are_counted_as_open(app):
    set_id = app.edge.seed(sample_import(), publish=True)
    mine = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)["attempt"]["id"]
    app.edge.as_user("POST", f"/sets/{set_id}/attempts", who="another@example.com", status=201)
    app.edge.as_user("POST", f"/attempts/{mine}/submit", who=SOLVER)
    said = call(app, "set_time_limit", set_id, {"minutes": 1})["attempts"]
    assert said.startswith("2 attempts have been started on this set, and 1 is still open and unaffected. Each keeps")


def test_an_older_app_that_does_not_say_how_many_attempts_are_open_is_said_to(app):
    set_id = app.edge.seed(sample_import(), publish=True)
    app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)
    app.edge.withheld = {"open_attempt_count"}
    said = call(app, "set_time_limit", set_id, {"minutes": 1})["attempts"]
    assert said.startswith("1 attempt has been started on this set, and the app does not say how many are still open. Each keeps")


def test_an_app_that_does_not_count_attempts_is_said_to(app):
    set_id = app.edge.seed()
    app.edge.withheld = {"attempt_count"}
    said = app.call("set_time_limit", set_id=set_id, minutes=5, revision=1)["attempts"]
    assert said.startswith("the app did not say how many attempts have been started on this set. Each that has keeps the paper")


# ── add_question ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("question,kind,spread", [
    (CHOICE, "choice", [{"correct_options": 1, "questions": 1}, {"correct_options": 2, "questions": 3},
                        {"correct_options": 3, "questions": 1}]),
    (WRITTEN, "subjective", SPREAD)])
def test_add_question_puts_one_question_at_the_end_and_touches_no_other(ready, question, kind, spread):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    result = ready.result("add_question", set_id=set_id, question=question, revision=1)
    row = {"position": 6, "kind": kind, "prompt_start": question["prompt"][:80] + "…"}
    if kind == "choice":
        row |= {"option_count": 3, "correct_count": 2}
    assert result.data == {
        "id": set_id, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
        "status": "draft", "visibility": "private", "reveal_answers": True, "question_count": 6,
        "signed_out_visitors_see": "nothing", "revision": 2, "position": 6, "version": 2, "question": row,
        "correct_count_spread_was": SPREAD, "correct_count_spread": spread, "attempts": NONE_STARTED}
    assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT)
    now = held(ready, set_id)
    assert now["questions"] == before["questions"] + [as_held(question)]
    assert (now["question_versions"], now["revision"], now["question_count"]) == ([1, 1, 1, 1, 1, 2], 2, 6)
    assert ready.edge.bodies == [("PATCH", f"/admin/sets/{set_id}", {"revision": 1, "add": [{"question": question}]})]
    assert ready.call("get_question", set_id=set_id, position=6)["version"] == result.data["version"]


def test_a_question_added_is_sent_as_it_was_given_so_a_field_only_the_app_knows_reaches_it(ready):
    """The plugin's validator can be behind the app's (docs/adr/0023); the app's is the one that decides."""
    set_id = ready.edge.seed()
    question = {**CHOICE, "a_field_of_a_later_app": ["x"]}
    ready.call("add_question", set_id=set_id, question=question, revision=1)
    assert patches(ready) == [{"revision": 1, "add": [{"question": question}]}]


# ── delete_question ─────────────────────────────────────────────────────────

def test_delete_question_removes_one_question_and_the_ones_after_it_move_up_at_a_new_version(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    result = app.result("delete_question", set_id=set_id, position=2, revision=1)
    assert result.data == {
        "id": set_id, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
        "status": "draft", "visibility": "private", "reveal_answers": True, "question_count": 4,
        "signed_out_visitors_see": "nothing", "revision": 2,
        "deleted": {"position": 2, "kind": "choice", "prompt_start": "Which similarity measures are common for text embeddings?",
                    "option_count": 3, "correct_count": 2},
        "renumbered": "questions 3 to 5 are now questions 2 to 4, each at a new version: before changing one of them, "
                      "call get_question for its new position and version",
        "correct_count_spread_was": SPREAD,
        "correct_count_spread": [{"correct_options": 1, "questions": 1}, {"correct_options": 2, "questions": 1},
                                 {"correct_options": 3, "questions": 1}],
        "attempts": NONE_STARTED}
    assert not any(text in repr(result) for text in FULL_TEXT)
    now = held(app, set_id)
    assert now["questions"] == before["questions"][:1] + before["questions"][2:]
    assert (now["question_versions"], now["revision"]) == ([1, 2, 2, 2], 2)
    assert app.edge.bodies == [("PATCH", f"/admin/sets/{set_id}", {"revision": 1, "delete": [2]})]


def test_deleting_the_last_question_or_the_one_before_it_says_what_moved(app):
    set_id = app.edge.seed()
    assert app.call("delete_question", set_id=set_id, position=5, revision=1)["renumbered"] == \
        "it was the last question, so no other question moved"
    assert held(app, set_id)["question_versions"] == [1, 1, 1, 1]
    assert app.call("delete_question", set_id=set_id, position=3, revision=2)["renumbered"].startswith(
        "question 4 is now question 3, each at a new version")
    assert held(app, set_id)["question_versions"] == [1, 1, 3]


def test_a_sets_only_question_and_a_question_it_does_not_have_are_not_deleted(app):
    one = app.edge.seed(sample_import(questions=sample_import()["questions"][:1]))
    with pytest.raises(ToolError, match=f"question 1 is the only question of set {one}, and a set needs at least 1: nothing was deleted"):
        app.call("delete_question", set_id=one, position=1, revision=1)
    five = app.edge.seed()
    with pytest.raises(ToolError, match=rf"set {five} has 5 question\(s\), numbered from 1: there is no question 6"):
        app.call("delete_question", set_id=five, position=6, revision=1)
    for position in (0, -1, "2", 2.0, True, None):
        with pytest.raises(ToolError):
            app.call("delete_question", set_id=five, position=position, revision=1)
    assert patches(app) == [] and held(app, one)["question_count"] == 1 and held(app, five)["question_count"] == 5


# ── replace_question ────────────────────────────────────────────────────────

@pytest.mark.parametrize("position,question,row,spread", [
    (1, WRITTEN, {"kind": "subjective"}, [{"correct_options": 1, "questions": 1}, {"correct_options": 2, "questions": 2}]),
    (5, CHOICE, {"kind": "choice", "option_count": 3, "correct_count": 2},
     [{"correct_options": 1, "questions": 1}, {"correct_options": 2, "questions": 3}, {"correct_options": 3, "questions": 1}]),
    (2, CHOICE, {"kind": "choice", "option_count": 3, "correct_count": 2}, SPREAD)])
def test_replace_question_swaps_one_question_for_another_of_either_kind_and_touches_no_other(ready, position, question, row, spread):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    was = ready.call("get_quiz", set_id=set_id)["outline"][position - 1]
    result = ready.result("replace_question", set_id=set_id, position=position, version=1, question=question)
    assert set(result.data) == QUESTION_SAVED
    assert (result.data["position"], result.data["version"], result.data["version_was"], result.data["revision"]) == (position, 2, 1, 2)
    assert result.data["question"] == {"position": position, "prompt_start": question["prompt"][:80] + "…", **row}
    assert result.data["question_was"] == was
    assert (result.data["correct_count_spread_was"], result.data["correct_count_spread"]) == (SPREAD, spread)
    assert (result.data["question_count"], result.data["attempts"]) == (5, NONE_STARTED)
    assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT)
    now = held(ready, set_id)
    assert now["questions"] == before["questions"][:position - 1] + [as_held(question)] + before["questions"][position:]
    assert now["question_versions"] == [2 if n == position else 1 for n in range(1, 6)] and now["revision"] == 2
    assert but_for(now, "questions", "question_versions", "revision") == but_for(before, "questions", "question_versions", "revision")
    assert ready.edge.bodies == [("PATCH", f"/admin/sets/{set_id}", {"questions": [
        {"position": position, "version": 1, "question": question}]})]  # one question, and no revision


def test_replace_question_is_how_a_written_questions_key_points_are_changed(ready):
    set_id = ready.edge.seed()
    fifth = ready.call("get_question", set_id=set_id, position=5)
    reworked = {**fifth["question"], "key_points": ["a new first point", "a new second point", "a third"]}
    ready.call("replace_question", set_id=set_id, position=5, version=fifth["version"], question=reworked)
    assert held(ready, set_id)["questions"][4] == reworked


# ── set_correct_options ─────────────────────────────────────────────────────

def test_set_correct_options_makes_the_options_named_the_correct_ones_and_every_other_wrong(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    result = app.result("set_correct_options", set_id=set_id, position=1, version=1, correct=[3])
    assert set(result.data) == QUESTION_SAVED
    assert (result.data["version"], result.data["version_was"], result.data["revision"]) == (2, 1, 2)
    start = "Which of these change when you swap the embedding model?"
    assert result.data["question"] == {"position": 1, "kind": "choice", "prompt_start": start, "option_count": 4, "correct_count": 1}
    assert result.data["question_was"] == {**result.data["question"], "correct_count": 3}
    assert result.data["correct_count_spread_was"] == SPREAD
    assert result.data["correct_count_spread"] == [{"correct_options": 1, "questions": 2}, {"correct_options": 2, "questions": 2}]
    assert not any(text in repr(result) for text in FULL_TEXT)
    now = held(app, set_id)
    first = before["questions"][0]
    assert now["questions"][0] == {**first, "options": [{**option, "correct": n == 3} for n, option in enumerate(first["options"], 1)]}
    assert now["questions"][1:] == before["questions"][1:] and now["question_versions"] == [2, 1, 1, 1, 1]
    assert patches(app) == [{"questions": [{"position": 1, "version": 1, "question": now["questions"][0]}]}]


def test_set_correct_options_takes_several_in_any_order(app):
    set_id = app.edge.seed()
    app.call("set_correct_options", set_id=set_id, position=4, version=1, correct=[4, 1, 3])
    assert [option["correct"] for option in held(app, set_id)["questions"][3]["options"]] == [True, False, True, True]


def test_a_corrected_key_does_not_re_mark_an_attempt_already_taken_or_one_in_progress(app):
    """The owner chose no re-mark (docs/adr/0005): a finished attempt keeps its score, one in progress is
    marked against the key it started with, and only an attempt started afterwards meets the new key."""
    set_id = app.edge.seed(sample_import(), publish=True)

    def take(who: str, submit: bool = True) -> str:
        """An attempt that ticks option 3 of the first authored question ('The chunking boundaries'), and nothing else."""
        session = app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=who, status=201)
        question = next(q for q in session["questions"] if q["prompt"].startswith("Which of these change"))
        ticked = next(o["id"] for o in question["options"] if o["body"] == "The chunking boundaries")
        app.edge.as_user("PUT", f"/attempts/{session['attempt']['id']}/answers/{question['id']}", {"option_ids": [ticked]}, who=who)
        if submit:
            app.edge.as_user("POST", f"/attempts/{session['attempt']['id']}/submit", who=who)
        return session["attempt"]["id"]

    def marked(attempt: str, who: str) -> tuple:
        results = app.edge.as_user("GET", f"/attempts/{attempt}/results", who=who)
        first = next(q for q in results["questions"] if q["prompt"].startswith("Which of these change"))
        return results["attempt"]["score"], first["awarded_points"], [o["correct"] for o in first["options"] if o["selected"]]

    finished = take(SOLVER)
    in_progress = take("another@example.com", submit=False)
    under_the_old_key = marked(finished, SOLVER)
    assert under_the_old_key[1:] == (-1, [False])  # a wrong tick under the old key
    said = call(app, "set_correct_options", set_id, {"position": 1, "correct": [3]})["attempts"]
    assert said.startswith("2 attempts have been started on this set") and "is not re-marked" in said
    assert marked(finished, SOLVER) == under_the_old_key
    app.edge.as_user("POST", f"/attempts/{in_progress}/submit", who="another@example.com")
    assert marked(in_progress, "another@example.com") == under_the_old_key  # started before: the old key
    assert marked(take("third@example.com"), "third@example.com")[1:] == (2, [True])  # started after: the new key


# ── add_options, delete_options ─────────────────────────────────────────────

def test_add_options_puts_new_options_after_the_ones_a_question_has(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    new = [{"body": "ADDED-OPTION one", "correct": True}, {"body": "ADDED-OPTION two", "correct": False}]
    result = app.result("add_options", set_id=set_id, position=3, version=1, options=new)
    assert set(result.data) == QUESTION_SAVED
    assert (result.data["question_was"]["option_count"], result.data["question_was"]["correct_count"]) == (2, 1)
    assert (result.data["question"]["option_count"], result.data["question"]["correct_count"]) == (4, 2)
    assert result.data["correct_count_spread"] == [{"correct_options": 2, "questions": 3}, {"correct_options": 3, "questions": 1}]
    assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT)
    now = held(app, set_id)
    assert now["questions"][2] == {**before["questions"][2], "options": before["questions"][2]["options"] + new}
    assert now["questions"][:2] + now["questions"][3:] == before["questions"][:2] + before["questions"][3:]
    assert now["question_versions"] == [1, 1, 2, 1, 1]


@pytest.mark.parametrize("at,order", [(1, "NEW NEW a b"), (2, "a NEW NEW b"), (3, "a b NEW NEW")])
def test_add_options_puts_new_options_at_the_place_named_and_moves_the_rest_down(app, at, order):
    set_id = app.edge.seed()
    was = held(app, set_id)["questions"][2]["options"]  # question 3 has two options
    new = [{"body": "ADDED-OPTION one", "correct": True}, {"body": "ADDED-OPTION two", "correct": False}]
    result = app.result("add_options", set_id=set_id, position=3, version=1, options=new, at=at)
    assert (result.data["question"]["option_count"], result.data["question"]["correct_count"]) == (4, 2)
    assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT)
    names = {"a": was[0], "b": was[1]}
    news = iter(new)
    assert held(app, set_id)["questions"][2]["options"] == [names[n] if n in names else next(news) for n in order.split()]


def test_a_place_for_new_options_that_the_question_does_not_have_is_refused_before_it_is_sent(app):
    set_id = app.edge.seed()
    new = [{"body": "ADDED-OPTION", "correct": False}]
    with pytest.raises(ToolError) as refused:
        app.call("add_options", set_id=set_id, position=3, version=1, options=new, at=4)
    assert str(refused.value) == ("question 3 has 2 options, so a new one can go at 1 to 3: there is no place 4. "
                                  "Nothing was changed.")
    for at in (0, -1, "1", 1.0, True):
        with pytest.raises(ToolError):
            app.call("add_options", set_id=set_id, position=3, version=1, options=new, at=at)
    assert patches(app) == [] and len(held(app, set_id)["questions"][2]["options"]) == 2


def test_delete_options_removes_the_options_named_and_the_rest_keep_their_order(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    result = app.result("delete_options", set_id=set_id, position=1, version=1, option_positions=[4, 2])
    assert (result.data["question_was"]["option_count"], result.data["question_was"]["correct_count"]) == (4, 3)
    assert (result.data["question"]["option_count"], result.data["question"]["correct_count"]) == (2, 1)
    assert not any(text in repr(result) for text in FULL_TEXT)
    options = before["questions"][0]["options"]
    now = held(app, set_id)
    assert now["questions"][0] == {**before["questions"][0], "options": [options[0], options[2]]}
    assert now["questions"][1:] == before["questions"][1:] and now["question_versions"] == [2, 1, 1, 1, 1]


@pytest.mark.parametrize("tool,arguments,reason", [
    ("delete_options", {"position": 3, "option_positions": [2]}, "question 3: needs at least 2 options"),
    ("delete_options", {"position": 2, "option_positions": [1, 2]}, "question 2: needs at least 2 options"),
    ("delete_options", {"position": 1, "option_positions": [1, 2, 4]}, "question 1: needs at least 2 options"),
    ("delete_options", {"position": 4, "option_positions": [1, 2]}, "question 4: needs at least 1 correct option"),
    ("add_options", {"position": 1, "options": [{"body": "  ", "correct": True}]}, "question 1: option 5 has an empty body"),
])
def test_an_edit_that_would_leave_a_question_the_app_refuses_is_refused_before_it_is_sent(app, tool, arguments, reason):
    set_id = app.edge.seed()
    before = held(app, set_id)
    with pytest.raises(ToolError) as refused:
        app.call(tool, set_id=set_id, version=1, **arguments)
    position = arguments["position"]
    assert str(refused.value) == (f"that would leave question {position} one the app refuses: {reason}. "
                                  "Nothing was sent to the app.")
    assert patches(app) == [] and held(app, set_id) == before
    # What the app itself answers to the same question: the tool's reason is the app's.
    gone = set(arguments.get("option_positions", ()))
    question = before["questions"][position - 1]
    question = {**question, "options": [o for n, o in enumerate(question["options"], 1) if n not in gone] + arguments.get("options", [])}
    answered = app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [
        {"position": position, "version": 1, "question": question}]}, status=422)
    assert answered["error"] == reason


@pytest.mark.parametrize("tool,arguments,reason", [
    ("set_correct_options", {"position": 3, "correct": [3]}, "question 3 has 2 options, numbered from 1 in the order "
                                                             "get_question shows them: there is no option 3"),
    ("delete_options", {"position": 2, "option_positions": [1, 4, 9]}, "there is no option 4, 9"),
    ("set_correct_options", {"position": 1, "correct": [2, 2]}, "option 2 is named more than once"),
    ("delete_options", {"position": 1, "option_positions": [1, 1]}, "option 1 is named more than once"),
])
def test_an_option_a_question_does_not_have_or_one_named_twice_is_refused_before_it_is_sent(app, tool, arguments, reason):
    set_id = app.edge.seed()
    with pytest.raises(ToolError) as refused:
        app.call(tool, set_id=set_id, version=1, **arguments)
    assert reason in str(refused.value) and str(refused.value).endswith("Nothing was changed.")
    assert patches(app) == []


def test_options_that_are_not_given_as_asked_are_refused_before_any_request(app):
    set_id = app.edge.seed()
    for tool, arguments in (("set_correct_options", {"correct": []}), ("set_correct_options", {"correct": [0]}),
                            ("set_correct_options", {"correct": ["1"]}), ("set_correct_options", {"correct": 1}),
                            ("set_correct_options", {}), ("delete_options", {"option_positions": []}),
                            ("delete_options", {"option_positions": [True]}), ("delete_options", {}),
                            ("add_options", {"options": []}), ("add_options", {"options": [{"body": "a"}]}),
                            ("add_options", {"options": [{"body": "a", "correct": "yes"}]}),
                            ("add_options", {"options": [{"body": "a", "correct": 1}]}),
                            ("add_options", {"options": [{"body": 7, "correct": True}]}),
                            ("add_options", {"options": [{"body": "a", "correct": True, "points": 2}]}),
                            ("add_options", {"options": ["a"]}), ("add_options", {})):
        with pytest.raises(ToolError):
            app.call(tool, set_id=set_id, position=1, version=1, **arguments)
    assert app.edge.requests == [] and app.cloudflared.calls == []


# ── set_written_answer ──────────────────────────────────────────────────────

def test_set_written_answer_changes_the_model_answer_and_leaves_the_key_points(app):
    set_id = app.edge.seed()
    before = held(app, set_id)
    result = app.result("set_written_answer", set_id=set_id, position=5, version=1, model_answer="NEW-MODEL-ANSWER, whole.")
    assert set(result.data) == QUESTION_SAVED
    assert result.data["question"] == result.data["question_was"] == {
        "position": 5, "kind": "subjective", "prompt_start": written()["prompt"][:80] + "…"}
    assert (result.data["correct_count_spread_was"], result.data["correct_count_spread"]) == (SPREAD, SPREAD)
    assert (result.data["version"], result.data["version_was"]) == (2, 1)
    assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT)
    now = held(app, set_id)
    assert now["questions"][4] == {**written(), "model_answer": "NEW-MODEL-ANSWER, whole."}
    assert now["questions"][4]["key_points"] == written()["key_points"]
    assert now["questions"][:4] == before["questions"][:4] and now["question_versions"] == [1, 1, 1, 1, 2]


def test_a_blank_model_answer_is_refused_before_it_is_sent(app):
    set_id = app.edge.seed()
    for blank in ("", "  \n"):
        with pytest.raises(ToolError, match="that would leave question 5 one the app refuses: question 5: a subjective "
                                            "question needs a model_answer. Nothing was sent to the app."):
            app.call("set_written_answer", set_id=set_id, position=5, version=1, model_answer=blank)
    for answer in (None, 7, ["a"]):
        with pytest.raises(ToolError):
            app.call("set_written_answer", set_id=set_id, position=5, version=1, model_answer=answer)
    assert patches(app) == []


def test_a_tool_for_one_kind_of_question_refuses_the_other_and_says_which_tool_to_use(app):
    set_id = app.edge.seed()
    for tool, arguments in (("set_correct_options", {"correct": [1]}), ("delete_options", {"option_positions": [1]}),
                            ("add_options", {"options": [{"body": "a", "correct": True}]})):
        with pytest.raises(ToolError) as refused:
            app.call(tool, set_id=set_id, position=5, version=1, **arguments)
        assert str(refused.value) == (
            "question 5 is a written question, which has no options: nothing was changed. set_written_answer changes its "
            "model answer; replace_question replaces the whole question, also with a choice question.")
    with pytest.raises(ToolError) as refused:
        app.call("set_written_answer", set_id=set_id, position=1, version=1, model_answer="An answer.")
    assert str(refused.value) == (
        "question 1 is a choice question, which has no model answer: nothing was changed. set_correct_options, "
        "add_options and delete_options change its options; replace_question replaces the whole question, also with a "
        "written one.")
    assert patches(app) == []


# ── the guide comes first, for the two tools that put a question in ─────────

GATED = [("replace_question", {"position": 1, "version": 1, "question": CHOICE}), ("add_question", {"question": CHOICE, "revision": 1})]


@pytest.mark.parametrize("tool,arguments", GATED)
def test_a_tool_that_puts_a_question_in_is_refused_until_the_guide_has_been_called_and_accepted_after(app, tool, arguments):
    set_id = app.edge.seed()
    before = held(app, set_id)
    with pytest.raises(ToolError) as refused:
        app.call(tool, set_id=set_id, **arguments)
    assert str(refused.value) == (
        f"{tool} puts quiz content into the app, and quiz_authoring_guide has not been called in this session. Call "
        f"quiz_authoring_guide first and hold the content to it (it is the house rules every question must meet), then "
        f"call {tool} again. Nothing was sent to the app.")
    assert app.edge.requests == [] and app.cloudflared.calls == [] and held(app, set_id) == before  # not even a sign-in
    app.call("quiz_authoring_guide")
    assert app.call(tool, set_id=set_id, **arguments)["revision"] == 2 and len(patches(app)) == 1


@pytest.mark.parametrize("tool,arguments", GATED)
def test_the_refusal_comes_before_the_question_is_even_looked_at(app, tool, arguments):
    for question in ({}, {"prompt": ""}, BAD):
        with pytest.raises(ToolError, match="quiz_authoring_guide has not been called in this session"):
            app.call(tool, set_id=1, **{**arguments, "question": question})
    assert app.edge.requests == [] and app.cloudflared.calls == []


def test_the_seven_edits_that_put_no_question_in_work_before_the_guide_has_been_called(app):
    set_id = app.edge.seed()
    for tool, arguments in BY_VERSION + BY_REVISION:
        if tool not in GUIDE_FIRST:
            call(app, tool, set_id, arguments)
    assert len(patches(app)) == 7 and held(app, set_id)["revision"] == 8


def test_a_new_server_has_handed_out_no_guide_whatever_another_one_did(ready):
    set_id = ready.edge.seed()
    ready.call("add_question", set_id=set_id, question=CHOICE, revision=1)
    fresh = App()  # a new session starts a new server
    fresh.edge.seed()
    with pytest.raises(ToolError, match="quiz_authoring_guide has not been called in this session"):
        fresh.call("replace_question", set_id=1, position=1, version=1, question=CHOICE)


# ── a question the app would refuse is refused before any request ───────────

BAD = {**CHOICE, "prompt": " ", "options": [{"body": "only one", "correct": False}], "model_answer": "x"}


@pytest.mark.parametrize("tool,arguments,label", [("replace_question", {"position": 3, "version": 1}, "question 3"),
                                                  ("add_question", {"revision": 1}, "the new question")])
def test_an_invalid_question_is_refused_with_every_error_before_any_request(ready, tool, arguments, label):
    set_id = ready.edge.seed()
    with pytest.raises(ToolError) as refused:
        ready.call(tool, set_id=set_id, question=BAD, **arguments)
    assert str(refused.value) == (
        "that is not a question the app would accept. get_question shows the shape of one, and quiz_authoring_guide "
        f"describes it: {label}: empty prompt; {label}: model_answer is only for subjective questions; "
        f"{label}: needs at least 2 options. Nothing was sent to the app.")
    assert ready.edge.requests == [] and ready.cloudflared.calls == []  # no request, no sign-in
    # What the app itself answers to the same question: the tool's errors are the app's.
    body = {"questions": [{"position": 3, "version": 1, "question": BAD}]} if tool == "replace_question" else \
        {"revision": 1, "add": [{"question": BAD}]}
    answered = ready.edge.as_user("PATCH", f"/admin/sets/{set_id}", body, status=422)["error"]
    assert answered.replace("added question 1", label) == str(refused.value).split("describes it: ")[1].split(". Nothing")[0]


@pytest.mark.parametrize("question,reason", [
    ({**WRITTEN, "options": []}, "a subjective question has no options"),
    ({**WRITTEN, "points": 4}, "a subjective question is marked out of 4 by the evaluator, so it takes no points"),
    ({**WRITTEN, "model_answer": ""}, "a subjective question needs a model_answer"),
    ({**WRITTEN, "key_points": ["a"] * 7}, "key_points must be a list of 1 to 6 short texts"),
    ({**CHOICE, "type": "essay"}, "type must be one of choice, subjective"),
    ({**CHOICE, "points": 0}, "points must be a positive number"),
    ({**CHOICE, "options": [{"body": "a", "correct": False}, {"body": "b", "correct": False}]}, "needs at least 1 correct option"),
    ({**CHOICE, "key_points": ["a"]}, "key_points are only for subjective questions"),
])
def test_every_rule_the_app_holds_a_question_to_is_held_before_any_request(ready, question, reason):
    set_id = ready.edge.seed()
    for tool, arguments in (("replace_question", {"position": 1, "version": 1}), ("add_question", {"revision": 1})):
        with pytest.raises(ToolError, match=reason):
            ready.call(tool, set_id=set_id, question=question, **arguments)
    assert ready.edge.requests == []


def test_a_question_that_is_not_an_object_is_refused_before_any_request(ready):
    for tool, arguments in (("replace_question", {"position": 1, "version": 1}), ("add_question", {"revision": 1})):
        for question in ("a prompt", [CHOICE], 7, None):
            with pytest.raises(ToolError):
                ready.call(tool, set_id=1, question=question, **arguments)
        with pytest.raises(ToolError):
            ready.call(tool, set_id=1, **arguments)
    assert ready.edge.requests == []


def test_a_question_the_app_itself_refuses_is_reported_as_the_apps_refusal(ready):
    """The plugin's validator can be behind the app's (docs/adr/0023); the app's is the one that decides."""
    set_id = ready.edge.seed()
    real = ready.edge.send

    def a_later_app(method, url, headers, body=None):
        if method == "PATCH":
            return client.Response(422, b'{"error": "question 1: a rule this plugin does not know yet"}')
        return real(method, url, headers, body)

    over(ready, a_later_app)
    for tool, arguments in (("replace_question", {"position": 1, "version": 1}), ("add_question", {"revision": 1})):
        with pytest.raises(ToolError) as refused:
            ready.call(tool, set_id=set_id, question=CHOICE, **arguments)
        assert str(refused.value) == ("the quiz app refused this as invalid, so nothing was written: "
                                      "question 1: a rule this plugin does not know yet")


# ── a revision vouches for an outline only when it came with one ────────────

def test_a_revision_from_a_one_question_edit_or_get_question_does_not_vouch_for_an_outline_read_earlier(app):
    """A question is deleted on the admin page after the outline was read. A one-question edit still lands and
    returns the set's current revision, which the app would accept beside a position from the old outline. So
    the model is told to read get_quiz again, and from there the question meant is the one deleted."""
    set_id = app.edge.seed()
    outline = app.call("get_quiz", set_id=set_id)
    meant = outline["outline"][3]
    app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"revision": outline["revision"], "delete": [2]})
    edited = app.call("set_correct_options", set_id=set_id, position=1, version=1, correct=[1])
    asked = app.call("get_question", set_id=set_id, position=1)
    assert edited["revision"] == asked["revision"] == held(app, set_id)["revision"] == 3
    assert "changed_meanwhile" not in edited  # nothing in the answer shows that the list moved
    with pytest.raises(ToolError, match="this set has changed since revision 1 of it was read"):
        app.call("delete_question", set_id=set_id, position=4, revision=outline["revision"])

    takes = {tool.name: tool.input_schema["properties"] for tool in listed(app)}
    for tool in [tool for tool, _ in BY_REVISION] + ["set_status", "set_visibility"]:
        said = takes[tool]["revision"]["description"]
        assert "the one get_quiz last showed, or one returned since by a change that itself took a revision" in said, tool
        assert "does not vouch for an outline read earlier, so call get_quiz again first" in said, tool
    for tool in [tool for tool, _ in BY_VERSION] + ["get_question", "delete_question"]:
        assert "does not vouch for an outline read earlier" in described(app, tool), tool

    again = app.call("get_quiz", set_id=set_id)
    now_at = next(row for row in again["outline"] if row["prompt_start"] == meant["prompt_start"])
    assert (now_at["position"], again["outline"][3]["prompt_start"] == meant["prompt_start"]) == (3, False)
    gone = app.call("delete_question", set_id=set_id, position=now_at["position"], revision=again["revision"])
    assert gone["deleted"] == now_at
    assert [row["kind"] for row in app.call("get_quiz", set_id=set_id)["outline"]] == ["choice", "choice", "subjective"]


def test_a_revision_returned_by_a_change_that_took_one_can_be_sent_with_the_next(app):
    set_id = app.edge.seed()
    outline = app.call("get_quiz", set_id=set_id)
    first = app.call("delete_question", set_id=set_id, position=1, revision=outline["revision"])
    second = app.call("delete_question", set_id=set_id, position=1, revision=first["revision"])
    assert second["deleted"]["prompt_start"] == outline["outline"][1]["prompt_start"]


# ── two edits to different questions both land; two to the same do not ──────

def test_two_tools_editing_different_questions_from_the_same_read_both_land(ready):
    set_id = ready.edge.seed()
    read = {n: ready.call("get_question", set_id=set_id, position=n)["version"] for n in (1, 3, 4, 5)}  # all before any edit
    first = ready.call("set_correct_options", set_id=set_id, position=1, version=read[1], correct=[1])
    second = ready.call("add_options", set_id=set_id, position=4, version=read[4],
                        options=[{"body": "ADDED-OPTION", "correct": False}])
    third = ready.call("set_written_answer", set_id=set_id, position=5, version=read[5], model_answer="NEW-MODEL-ANSWER")
    fourth = ready.call("replace_question", set_id=set_id, position=3, version=read[3], question=CHOICE)
    assert [r["revision"] for r in (first, second, third, fourth)] == [2, 3, 4, 5]
    assert [r["version"] for r in (first, second, third, fourth)] == [2, 3, 4, 5]
    assert all("changed_meanwhile" not in r for r in (first, second, third, fourth))
    now = held(ready, set_id)
    assert (now["question_versions"], now["revision"]) == ([2, 1, 5, 3, 4], 5)
    assert [o["correct"] for o in now["questions"][0]["options"]] == [True, False, False, False]
    assert len(now["questions"][3]["options"]) == 5 and now["questions"][4]["model_answer"] == "NEW-MODEL-ANSWER"
    assert now["questions"][2] == as_held(CHOICE) and now["questions"][1] == as_held(synthetic()["questions"][1])


def test_a_tool_and_the_admin_page_editing_different_questions_both_land_whichever_saves_first(app):
    set_id = app.edge.seed()
    page_read = held(app, set_id)
    tool_read = app.call("get_question", set_id=set_id, position=1)["version"]
    eighth = {**page_read["questions"][3], "explanation": "Reworded on the admin page."}
    app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [{"position": 4, "version": 1, "question": eighth}]})
    assert app.call("delete_options", set_id=set_id, position=1, version=tool_read, option_positions=[3])["revision"] == 3
    third = {**page_read["questions"][2], "explanation": "And the page again, from the read it made before either save."}
    app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [{"position": 3, "version": 1, "question": third}]})
    now = held(app, set_id)
    assert (now["question_versions"], now["revision"]) == ([3, 1, 4, 2, 1], 4)
    assert (now["questions"][3], now["questions"][2], len(now["questions"][0]["options"])) == (eighth, third, 3)


@pytest.mark.parametrize("tool,arguments", BY_VERSION)
def test_a_second_edit_to_the_same_question_from_the_same_read_is_refused_and_writes_nothing(ready, tool, arguments):
    set_id = ready.edge.seed()
    position = arguments["position"]
    read = ready.call("get_question", set_id=set_id, position=position)
    changed = {**read["question"], "explanation": "Someone else got there first."}
    ready.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [{"position": position, "version": read["version"], "question": changed}]})
    before = held(ready, set_id)
    with pytest.raises(ToolError) as refused:
        ready.call(tool, set_id=set_id, version=read["version"], **arguments)
    assert str(refused.value) == (
        f"question {position} of set {set_id} has changed since version 1 of it was read (it is now at version 2), so "
        "nothing was changed. Someone, or another tool, changed or moved it in between. Call get_question to see the "
        "question as it is now (and get_quiz, if questions were added or deleted), check that the change is still "
        "wanted, and send the version get_question shows.")
    assert patches(ready) == [] and held(ready, set_id) == before  # no save was even sent
    again = ready.call("get_question", set_id=set_id, position=position)
    assert (again["version"], again["question"]["explanation"]) == (2, "Someone else got there first.")
    assert ready.call(tool, set_id=set_id, version=again["version"], **arguments)["version"] == 3


@pytest.mark.parametrize("tool,arguments", BY_VERSION)
def test_a_save_to_the_same_question_that_lands_between_the_tools_read_and_its_own_save_is_caught_by_the_app(ready, tool, arguments):
    """The tool reads the question and finds it at the version sent; someone saves that question before the
    tool's save arrives. The app's own check, made in the save, refuses it: 409, and nothing of the tool's is written."""
    set_id = ready.edge.seed()
    position = arguments["position"]
    changed = {**held(ready, set_id)["questions"][position - 1], "explanation": "Saved in between."}
    ready.edge.meanwhile.append(lambda: ready.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [
        {"position": position, "version": 1, "question": changed}]}))
    with pytest.raises(ToolError) as refused:
        ready.call(tool, set_id=set_id, version=1, **arguments)
    assert str(refused.value) == (
        f"question {position} has changed since being read, so nothing was saved; read the set again and redo the change. "
        "Someone, or another tool, changed or moved it in between. Call get_question to see the question as it is now "
        "(and get_quiz, if questions were added or deleted), check that the change is still wanted, and send the version "
        "get_question shows.")
    assert len(patches(ready)) == 1 and patches(ready)[0]["questions"][0]["version"] == 1  # it was sent, with the version
    now = held(ready, set_id)
    assert (now["questions"][position - 1], now["revision"]) == (changed, 2)  # the other save only
    assert now["question_versions"] == [2 if n == position else 1 for n in range(1, 6)]


def test_a_save_to_another_question_that_lands_in_between_does_not_refuse_the_tools_and_the_answer_says_so(app):
    set_id = app.edge.seed()
    fourth = {**held(app, set_id)["questions"][3], "explanation": "Saved in between."}
    app.edge.meanwhile.append(lambda: app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"questions": [
        {"position": 4, "version": 1, "question": fourth}]}))
    saved = app.call("set_correct_options", set_id=set_id, position=1, version=1, correct=[2])
    assert (saved["version"], saved["revision"]) == (3, 3)
    assert saved["changed_meanwhile"] == (
        "another change to this set landed while this one was being made. This one was saved; the counts here are of the "
        "set as this tool read it, with this change: get_quiz shows the set as it is now")
    now = held(app, set_id)
    assert (now["question_versions"], now["questions"][3]) == ([3, 1, 1, 2, 1], fourth)
    assert [o["correct"] for o in now["questions"][0]["options"]] == [False, True, False, False]


@pytest.mark.parametrize("tool,arguments", BY_VERSION)
def test_a_version_the_question_has_not_reached_changes_nothing(ready, tool, arguments):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    with pytest.raises(ToolError, match=f"question {arguments['position']} of set {set_id} is at version 1, not 7: nothing was "
                                        "changed. Send the version get_question shows."):
        ready.call(tool, set_id=set_id, version=7, **arguments)
    assert patches(ready) == [] and held(ready, set_id) == before


@pytest.mark.parametrize("tool,arguments", BY_VERSION)
def test_an_edit_to_a_question_needs_a_version_a_position_the_set_has_and_a_set_that_is_there(ready, tool, arguments):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    with pytest.raises(ToolError):
        ready.call(tool, set_id=set_id, **arguments)  # no version: the tool takes no unchecked save
    for version in (0, -1, None, 1.5, 1.0, "1", "one", True):  # true and "1" are not read as 1
        with pytest.raises(ToolError):
            ready.call(tool, set_id=set_id, version=version, **arguments)
    for position in (0, -1, "1", 1.0, True, None):
        with pytest.raises(ToolError):
            ready.call(tool, set_id=set_id, version=1, **{**arguments, "position": position})
    assert ready.edge.requests == []
    with pytest.raises(ToolError, match=rf"set {set_id} has 5 question\(s\), numbered from 1: there is no question 9"):
        ready.call(tool, set_id=set_id, version=1, **{**arguments, "position": 9})
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        ready.call(tool, set_id=99, version=1, **arguments)
    assert patches(ready) == [] and held(ready, set_id) == before


@pytest.mark.parametrize("tool,arguments", BY_VERSION)
def test_an_app_that_sends_no_versions_is_not_written_to_unchecked(ready, tool, arguments):
    set_id = ready.edge.seed()
    ready.edge.withheld = {"question_versions"}
    with pytest.raises(ToolError, match=f"did not say which version question {arguments['position']} of set {set_id} is at"
                                        ".*nothing was changed. The app is older than these tools"):
        ready.call(tool, set_id=set_id, version=1, **arguments)
    ready.edge.withheld = set()
    assert patches(ready) == [] and held(ready, set_id)["revision"] == 1


# ── how the two numbers meet (docs/adr/0024) ────────────────────────────────

def test_a_question_that_moved_when_another_was_deleted_no_longer_answers_to_the_version_read_at_its_old_place(app):
    set_id = app.edge.seed()
    read = {n: app.call("get_question", set_id=set_id, position=n)["version"] for n in (1, 4)}
    app.call("delete_question", set_id=set_id, position=2, revision=1)
    with pytest.raises(ToolError, match=f"question 4 of set {set_id} has changed since version 1 of it was read"):
        # position 4 now holds what was the written question 5: saving here would have overwritten the wrong one
        app.call("add_options", set_id=set_id, position=4, version=read[4], options=[{"body": "ADDED-OPTION", "correct": False}])
    assert app.call("set_correct_options", set_id=set_id, position=1, version=read[1], correct=[1])["version"] == 3  # did not move
    assert held(app, set_id)["question_versions"] == [3, 2, 2, 2]


def test_a_question_added_meanwhile_does_not_refuse_an_edit_to_one_that_was_there(ready):
    set_id = ready.edge.seed()
    read = ready.call("get_question", set_id=set_id, position=5)["version"]
    ready.call("add_question", set_id=set_id, question=CHOICE, revision=1)
    saved = ready.call("set_written_answer", set_id=set_id, position=5, version=read, model_answer="NEW-MODEL-ANSWER")
    assert (saved["version"], saved["question_count"]) == (3, 6) and held(ready, set_id)["question_versions"] == [1, 1, 1, 1, 3, 2]


def test_a_rename_or_a_new_time_limit_does_not_refuse_an_edit_to_a_question_read_before_it(app):
    set_id = app.edge.seed()
    read = app.call("get_question", set_id=set_id, position=1)["version"]
    renamed = app.call("rename_quiz", set_id=set_id, title="Renamed meanwhile", revision=1)
    app.call("set_time_limit", set_id=set_id, minutes=30, revision=renamed["revision"])
    assert app.call("set_correct_options", set_id=set_id, position=1, version=read, correct=[1, 2])["version"] == 4


@pytest.mark.parametrize("tool,arguments", BY_REVISION)
def test_an_edit_to_one_question_refuses_a_whole_quiz_change_read_before_it(ready, tool, arguments):
    """The owner's rule for a change to the whole quiz: it is checked against the set's revision, which every
    save raises, also a save of one question."""
    set_id = ready.edge.seed()
    read = ready.call("get_quiz", set_id=set_id)["revision"]
    ready.call("set_correct_options", set_id=set_id, position=1, version=1, correct=[1])
    before = held(ready, set_id)
    with pytest.raises(ToolError, match=f"this set has changed since revision {read} of it was read .it is now at revision 2."):
        ready.call(tool, set_id=set_id, revision=read, **arguments)
    assert len(patches(ready)) == 1 and held(ready, set_id) == before


# ── the revision: the four tools that change the whole quiz ─────────────────

@pytest.mark.parametrize("tool,arguments", BY_REVISION)
def test_a_revision_that_is_behind_changes_nothing_and_says_to_read_the_set_again(ready, tool, arguments):
    set_id = ready.edge.seed()
    read = ready.call("get_quiz", set_id=set_id)["revision"]
    ready.edge.as_user("POST", f"/admin/sets/{set_id}/visibility", {"visibility": "public", "revision": read})  # the web page
    before = held(ready, set_id)
    with pytest.raises(ToolError) as refused:
        ready.call(tool, set_id=set_id, revision=read, **arguments)
    assert str(refused.value) == (
        f"this set has changed since revision {read} of it was read (it is now at revision {read + 1}), so nothing was "
        "changed. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert patches(ready) == [] and held(ready, set_id) == before  # no save was even sent
    assert ready.call(tool, set_id=set_id, revision=read + 1, **arguments)["revision"] == read + 2


@pytest.mark.parametrize("tool,arguments", BY_REVISION)
def test_a_write_that_lands_between_the_tools_read_and_its_own_save_is_caught_by_the_app(ready, tool, arguments):
    set_id = ready.edge.seed()
    ready.edge.meanwhile.append(lambda: ready.edge.as_user("POST", f"/admin/sets/{set_id}/archive", {"revision": 1}))
    with pytest.raises(ToolError) as refused:
        ready.call(tool, set_id=set_id, revision=1, **arguments)
    assert str(refused.value) == (
        "this set has changed since revision 1 of it was read, so nothing was saved; read the set again and redo the "
        "change. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert len(patches(ready)) == 1 and patches(ready)[0]["revision"] == 1  # it was sent, with the revision
    now = held(ready, set_id)
    assert (now["status"], now["revision"], now["title"], now["time_limit_minutes"], now["question_versions"]) == \
        ("archived", 2, "Embeddings, synthetic", 15, [1] * 5)  # the other write only


@pytest.mark.parametrize("tool,arguments", BY_REVISION)
def test_a_whole_quiz_change_needs_a_revision_the_set_is_at_and_a_set_that_is_there(ready, tool, arguments):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    with pytest.raises(ToolError):
        ready.call(tool, set_id=set_id, **arguments)  # no revision: the tool takes no unchecked write
    for revision in (0, -1, None, 1.5, 1.0, "1", "one", True):
        with pytest.raises(ToolError):
            ready.call(tool, set_id=set_id, revision=revision, **arguments)
    assert ready.edge.requests == []
    with pytest.raises(ToolError, match=f"set {set_id} is at revision 1, not 7: nothing was changed"):
        ready.call(tool, set_id=set_id, revision=7, **arguments)
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        ready.call(tool, set_id=99, revision=1, **arguments)
    ready.edge.withheld = {"revision"}
    with pytest.raises(ToolError, match=f"did not say which revision set {set_id} is at.*nothing was changed"):
        ready.call(tool, set_id=set_id, revision=1, **arguments)
    ready.edge.withheld = set()
    assert patches(ready) == [] and held(ready, set_id) == before


# ── a published set: the edit is live, and the answer says who sees it ──────

def test_an_edit_to_a_published_public_set_is_what_solvers_and_signed_out_visitors_get_from_then_on(ready):
    set_id = ready.edge.seed(synthetic(visibility="public", shuffle_questions=False, shuffle_options=False), publish=True)
    replaced = call(ready, "replace_question", set_id, {"position": 1, "question": CHOICE})
    assert (replaced["status"], replaced["visibility"], replaced["signed_out_visitors_see"]) == ("published", "public", KEY_SHOWN)
    rekeyed = call(ready, "set_correct_options", set_id, {"position": 2, "correct": [3]})
    assert rekeyed["signed_out_visitors_see"] == KEY_SHOWN
    import asyncio
    status, view = asyncio.run(ready.edge.api.handle("GET", f"/quiz/api/public/sets/{set_id}", None, None))
    assert status == 200 and view["questions"][0]["prompt"] == CHOICE["prompt"]
    assert [o["correct"] for o in view["questions"][0]["options"]] == [True, False, True]  # with its answer key
    assert [o["correct"] for o in view["questions"][1]["options"]] == [False, False, True]
    session = ready.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)
    assert session["questions"][0]["prompt"] == CHOICE["prompt"]  # and an attempt started now is on the new question


def test_an_attempt_already_started_keeps_the_paper_it_started_with_whatever_is_edited(ready):
    set_id = ready.edge.seed(synthetic(visibility="public", shuffle_questions=False, shuffle_options=False), publish=True)
    session = ready.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)
    paper = (session["questions"], session["attempt"]["deadline_at"], session["set"])
    for tool, arguments in BY_VERSION + BY_REVISION:
        assert "1 attempt has been started on this set" in call(ready, tool, set_id, arguments)["attempts"]
    assert held(ready, set_id)["revision"] == 11
    now = ready.edge.as_user("GET", f"/attempts/{session['attempt']['id']}", who=SOLVER)
    assert (now["questions"], now["attempt"]["deadline_at"], now["set"]) == paper


# ── what the tools say of themselves ────────────────────────────────────────

def described(app: App, tool: str) -> str:
    return " ".join(next(t.description for t in listed(app) if t.name == tool).split())


def test_set_correct_options_says_plainly_that_it_does_not_re_mark(app):
    said = described(app, "set_correct_options")
    for claim in ("It does NOT re-mark attempts already taken", "a finished attempt keeps the score it got under the old key",
                  "an attempt in progress is still marked against the key it started with",
                  "Only attempts started from now on use the corrected key", "the app has no way to re-mark the others",
                  "every other option of the question becomes wrong"):
        assert claim in said, claim


def test_every_edit_says_that_it_is_live_at_once_in_a_published_set_and_what_it_needs(app):
    for tool, _ in BY_REVISION + BY_VERSION:
        said = described(app, tool)
        assert "published set" in said and "at once" in said, tool
        assert "Admins only." in said and "signed_out_visitors_see" in said and "attempts" in said, tool
    for tool, _ in BY_VERSION + [("add_question", {}), ("delete_question", {}), ("rename_quiz", {})]:
        assert "visitors who are not signed in" in described(app, tool) and "within a minute" in described(app, tool), tool
    for tool, _ in BY_REVISION:
        assert "Needs the revision get_quiz showed: if the set has changed since, nothing is" in described(app, tool), tool
    for tool, _ in BY_VERSION:
        assert ("Needs the question's version as get_question showed it: if the question has been changed or moved since, "
                "nothing is changed and the answer says to read it again") in described(app, tool), tool
    for tool in ("replace_question", "add_question"):
        assert "this is refused until quiz_authoring_guide has been called in this session" in described(app, tool)
        assert "before anything is sent" in described(app, tool)
    for tool, claim in (("delete_question", "for good: the app keeps no copy and there is no undo"),
                        ("delete_options", "for good"), ("add_question", "at the end; there is no adding in the middle"),
                        ("set_written_answer", "the key_points stay as they are"),
                        ("set_written_answer", "There is no marking scheme to change: every written question is marked out of 4"),
                        ("rename_quiz", "a topic or subtopic is not renamed by this"),
                        ("set_time_limit", "An attempt already started keeps the deadline it was given when it started"),
                        ("set_time_limit", "the answer says how many attempts are open: in progress and not past their deadline")):
        assert claim in described(app, tool), (tool, claim)


def test_the_instructions_say_what_each_edit_takes_and_still_fit_what_a_harness_shows(app):
    for shown in (instructions(APP_URL), instructions("https://quiz.test/quiz")):
        for said in ("rename_quiz, set_time_limit, add_question and delete_question take the set's revision",
                     "replace_question, set_correct_options, add_options, delete_options and set_written_answer change one "
                     "question and take its version, which get_question shows",
                     "replace_question and add_question need the guide first",
                     "A revision from get_question or a one-question edit does not vouch for an outline read earlier: call "
                     "get_quiz again before delete_question",
                     "An edit to a published set is live at once, and no past attempt is re-marked"):
            assert said in shown, said
        assert len(shown) < INSTRUCTIONS_LIMIT
        # What every harness must show (the guide, the sign-in, the answer key) still comes before the earlier limit.
        assert shown.index("Edits in place:") > shown.index("making a published one public")
        assert shown.index("making a published one public") < EARLIER_INSTRUCTIONS_LIMIT


# ── the allowlist: one more method, one more address, four shapes of body ───

def edit_tour(app: App) -> list:
    """Every edit tool once, and the ways one fails, as ``CallToolResult``s: what a harness would see."""
    results = []

    def do(tool: str, **arguments):
        results.append(app.result(tool, **arguments))
        return results[-1].data if not results[-1].is_error else None

    set_id = app.edge.seed()
    app.edge.seed(sample_import(topic={"slug": "raft", "name": "Raft"}, subtopic=None), publish=True)
    do("replace_question", set_id=set_id, position=1, version=1, question=CHOICE)  # refused: the guide has not been called
    do("quiz_authoring_guide")
    revision = do("rename_quiz", set_id=set_id, title="Edited by the tour", revision=1)["revision"]
    revision = do("set_time_limit", set_id=set_id, minutes=25, revision=revision)["revision"]
    revision = do("add_question", set_id=set_id, question=WRITTEN, revision=revision)["revision"]
    do("delete_question", set_id=set_id, position=2, revision=revision)
    version = do("get_question", set_id=set_id, position=1)["version"]
    version = do("set_correct_options", set_id=set_id, position=1, version=version, correct=[2])["version"]
    version = do("add_options", set_id=set_id, position=1, version=version, options=[{"body": "ADDED-OPTION", "correct": True}])["version"]
    do("delete_options", set_id=set_id, position=1, version=version, option_positions=[1])
    do("replace_question", set_id=set_id, position=2, version=do("get_question", set_id=set_id, position=2)["version"], question=CHOICE)
    do("set_written_answer", set_id=set_id, position=4, version=do("get_question", set_id=set_id, position=4)["version"],
       model_answer="NEW-MODEL-ANSWER")
    # and the failures: behind, missing, invalid, the wrong kind, refused before anything is sent
    do("rename_quiz", set_id=set_id, title="Behind", revision=1)
    do("set_time_limit", set_id=set_id, minutes=0, revision=1)
    do("add_question", set_id=set_id, question=BAD, revision=1)
    do("delete_question", set_id=999, position=1, revision=1)
    do("replace_question", set_id=set_id, position=1, version=1, question=CHOICE)
    do("set_correct_options", set_id=set_id, position=4, version=1, correct=[1])
    do("add_options", set_id=set_id, position=9, version=1, options=[{"body": "a", "correct": True}])
    do("delete_options", set_id=set_id, position=1, version=99, option_positions=[1])
    do("set_written_answer", set_id=set_id, position=1, version=1, model_answer="x")
    do("rename_quiz", set_id="../evaluators", title="x", revision=1)
    return results


@pytest.fixture(scope="module")
def toured() -> App:
    app = App()
    results = edit_tour(app)
    assert sum(1 for r in results if not r.is_error) >= 13 and sum(1 for r in results if r.is_error) >= 11
    return app


def test_a_tour_of_the_nine_edits_reads_one_set_and_sends_the_one_patch_to_it_and_nothing_else(toured):
    sent = {(method, url[len(f"{ORIGIN}/quiz/api"):]) for method, url, _ in toured.edge.requests}
    assert sent == {("GET", "/admin/sets/1"), ("GET", "/admin/sets/999"), ("PATCH", "/admin/sets/1")}
    for method, _, headers in toured.edge.requests:
        named = {"user-agent", "accept", "cf-access-token"}
        assert set(headers) == (named if method == "GET" else named | {"content-type"})
        assert headers["user-agent"] == client.USER_AGENT and headers["cf-access-token"] == toured.session_value


def test_every_save_of_the_tour_names_only_what_its_tool_changes(toured):
    """Four shapes and no other: a title or a time limit with the revision, one question added with the
    revision, one deleted with the revision, and one question replaced with its version and no revision."""
    bodies = patches(toured)
    assert len(bodies) == 9
    assert bodies[:4] == [{"revision": 1, "settings": {"title": "Edited by the tour"}},
                          {"revision": 2, "settings": {"time_limit_minutes": 25}},
                          {"revision": 3, "add": [{"question": WRITTEN}]}, {"revision": 4, "delete": [2]}]
    for body in bodies[4:]:
        (edit,), = body.values()
        assert set(body) == {"questions"} and set(edit) == {"position", "version", "question"}
    assert [(b["questions"][0]["position"], b["questions"][0]["version"]) for b in bodies[4:]] == [(1, 1), (1, 6), (1, 7), (2, 5), (4, 5)]


def test_the_tour_changed_the_set_it_edited_and_no_other(toured):
    rows = toured.edge.as_user("GET", "/admin/sets")["sets"]
    assert sorted((r["id"], r["status"], r["visibility"], r["question_count"], r["revision"]) for r in rows) == \
        [(1, "draft", "private", 5, 10), (2, "published", "public", 3, 2)]
    now = held(toured, 1)
    assert (now["title"], now["time_limit_minutes"], now["question_versions"]) == ("Edited by the tour", 25, [8, 9, 5, 10, 5])


def test_a_tour_of_every_edit_and_every_failure_never_shows_the_session(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    app = App()
    said = everything_said(edit_tour(app), caplog, capsys)
    assert len(said) > 3000 and "Edited by the tour" in said and "nothing was changed" in said  # it did capture them
    assert app.session_value not in said
    assert app.session_value.split(".")[1] not in said and app.session_value.split(".")[2] not in said
    assert "cf-access-token" not in said
    assert [path for path in Path(app.files.name).rglob("*") if path.is_file()] == []  # and no edit writes a file


def test_no_result_of_the_tour_holds_the_text_of_a_question_but_get_question(caplog, capsys):
    app = App()
    results = edit_tour(app)
    for result in results:
        if not result.is_error and isinstance(result.data, dict) and "of" not in result.data:  # "of": get_question's
            assert not any(text in repr(result) for text in FULL_TEXT + NEW_TEXT), result.data


def test_the_client_saves_a_title_or_a_time_limit_and_no_other_field_of_a_set(app):
    set_id = app.edge.seed()
    for settings in ({"visibility": "public"}, {"reveal_answers": False}, {"difficulty": "hard"}, {"style": "scenario"},
                     {"description": "x"}, {"max_attempts": 1}, {"shuffle_options": False}, {"scoring_policy": "partial"},
                     {"title": "ok", "visibility": "public"}, {"status": "published"}, {"topic": {"slug": "raft", "name": "Raft"}},
                     {"questions": []}, {}):
        with pytest.raises(ApiError, match="only title and time_limit_minutes are changed from here") as refused:
            client.save_settings(app.api, set_id, settings, 1)
        assert refused.value.status == 0
    for settings in ({"title": ""}, {"title": "  "}, {"title": 7}, {"time_limit_minutes": 0}, {"time_limit_minutes": "5"},
                     {"time_limit_minutes": True}, {"time_limit_minutes": 2.5}):
        with pytest.raises(ApiError) as refused:
            client.save_settings(app.api, set_id, settings, 1)
        assert refused.value.status == 0
    assert app.edge.requests == [] and app.cloudflared.calls == []


@pytest.mark.parametrize("save", [
    lambda api: client.save_question(api, 1, 0, 1, CHOICE), lambda api: client.save_question(api, 1, "1", 1, CHOICE),
    lambda api: client.save_question(api, 1, 1, 0, CHOICE), lambda api: client.save_question(api, 1, 1, None, CHOICE),
    lambda api: client.save_question(api, 1, 1, True, CHOICE), lambda api: client.save_question(api, 1, 1, 1, [CHOICE]),
    lambda api: client.save_question(api, "1/../2", 1, 1, CHOICE), lambda api: client.save_question(api, 1, 1, 1, "x"),
    lambda api: client.add_question(api, 1, CHOICE, 0), lambda api: client.add_question(api, 1, CHOICE, None),
    lambda api: client.add_question(api, 1, None, 1), lambda api: client.add_question(api, 0, CHOICE, 1),
    lambda api: client.delete_question(api, 1, 0, 1), lambda api: client.delete_question(api, 1, [1, 2], 1),
    lambda api: client.delete_question(api, 1, 1, "1"), lambda api: client.delete_question(api, True, 1, 1),
    lambda api: client.save_settings(api, 1, {"title": "x"}, 0), lambda api: client.save_settings(api, None, {"title": "x"}, 1),
    lambda api: client.write(api, "/admin/sets/1", {"revision": 1}, method="GET"),
    lambda api: client.write(api, "/admin/sets/1", {"revision": 1}, method="PUT"),
    lambda api: client.write(api, "/admin/sets/1", {"revision": 1}, method="DELETE"),
    lambda api: client.write(api, "/admin/sets/1/publish", {"revision": 1}, method="PATCH"),
    lambda api: client.write(api, "/admin/sets", {"revision": 1}, method="PATCH"),
    lambda api: client.write(api, "/admin/evaluators/1", {"revision": 1}, method="PATCH"),
    lambda api: client.write(api, "/me", {"display_name": "x"}, method="PATCH"),
])
def test_a_save_that_is_not_one_of_the_four_shapes_or_goes_anywhere_else_is_refused_before_anything_is_sent(save):
    app = App()
    app.edge.seed()
    with pytest.raises(ApiError) as refused:
        save(app.api)
    assert refused.value.status == 0 and app.edge.requests == [] and app.cloudflared.calls == []


def test_the_app_would_have_taken_what_the_client_refuses_to_send_so_the_refusal_means_something(app):
    """The save route takes any setting, and `PATCH /me` renames the person: the client sends neither."""
    set_id = app.edge.seed()
    app.edge.as_user("PATCH", f"/admin/sets/{set_id}", {"revision": 1, "settings": {"visibility": "public", "difficulty": "hard"}})
    assert (held(app, set_id)["visibility"], held(app, set_id)["difficulty"]) == ("public", "hard")
    assert app.edge.as_user("PATCH", "/me", {"display_name": "Renamed"})["display_name"] == "Renamed"


def test_a_text_with_half_a_character_pair_is_refused_before_any_request(app):
    set_id = app.edge.seed()
    for save in (lambda: client.save_question(app.api, set_id, 1, 1, {**CHOICE, "prompt": "half \ud83d"}),
                 lambda: client.add_question(app.api, set_id, {**WRITTEN, "model_answer": "\ude00 half"}, 1),
                 lambda: client.save_settings(app.api, set_id, {"title": "half \ud83d"}, 1)):
        with pytest.raises(ApiError, match="half of an escaped character pair.*nothing was sent") as refused:
            save()
        assert refused.value.status == 0 and "half \\ud83d" not in refused.value.message.replace("such as \\ud83d", "")
    assert app.edge.requests == [] and app.cloudflared.calls == []
    whole = client.save_settings(app.api, set_id, {"title": "A whole pair \U0001f600"}, 1)
    assert whole["name"] == held(app, set_id)["title"] == "A whole pair \U0001f600"


# ── who may, and what is said when the outcome is not known ─────────────────

def test_someone_who_is_not_an_admin_edits_nothing(ready):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    ready.edge.who = SOLVER
    for tool, arguments in BY_REVISION:
        with pytest.raises(ToolError, match="not one of its admins") as refused:
            ready.call(tool, set_id=set_id, revision=1, **arguments)
        assert "whoami shows which account is signed in" in str(refused.value)
    for tool, arguments in BY_VERSION:
        with pytest.raises(ToolError, match="not one of its admins"):
            ready.call(tool, set_id=set_id, version=1, **arguments)
    for save in (lambda: client.save_settings(ready.api, set_id, {"title": "x"}, 1),
                 lambda: client.save_question(ready.api, set_id, 1, 1, CHOICE),
                 lambda: client.add_question(ready.api, set_id, CHOICE, 1), lambda: client.delete_question(ready.api, set_id, 1, 1)):
        with pytest.raises(ApiError) as refused:
            save()  # the save itself, were it sent without the tool's read: the app refuses it the same
        assert (refused.value.status, refused.value.message) == (403, "admin only")
    assert held(ready, set_id) == before


@pytest.mark.parametrize("tool,arguments", BY_REVISION + BY_VERSION)
def test_an_edit_that_gets_no_answer_says_it_may_have_landed_and_what_to_check(ready, tool, arguments):
    set_id = ready.edge.seed()
    real = ready.edge.send

    def saves_get_no_answer(method, url, headers, body=None):
        if method != "GET":
            raise NoAnswer(0, "could not reach quiz.test: timed out")
        return real(method, url, headers, body)

    over(ready, saves_get_no_answer)
    with pytest.raises(ToolError) as failure:
        ready.call(tool, set_id=set_id, **arguments, **({"version": 1} if (tool, arguments) in BY_VERSION else {"revision": 1}))
    assert str(failure.value) == f"could not reach quiz.test: timed out. {UNSURE}"


def test_a_save_met_by_the_sign_in_page_signs_in_and_is_sent_once_more_and_lands_once(app):
    set_id = app.edge.seed()
    app.edge.sessions.clear()  # Access ended the session: the first PATCH gets its redirect and never reaches the app
    assert client.save_settings(app.api, set_id, {"title": "Once"}, 1)["revision"] == 2
    assert [method for method, _, _ in app.edge.requests] == ["PATCH", "PATCH"] and app.cloudflared.logins == 1
    assert patches(app) == [{"revision": 1, "settings": {"title": "Once"}}] and held(app, set_id)["revision"] == 2


def test_the_checks_a_tool_makes_on_what_it_read_are_the_ones_edits_names():
    """``at_version`` on its own: the version sent, against the one the app sent for that position."""
    detail = {"id": 4, "questions": [CHOICE, WRITTEN], "question_versions": [3, 7]}
    assert edits.at_version(detail, 2, 7) is WRITTEN and edits.version_shown(detail, 1) == {"version": 3}
    for version, said in ((6, "has changed since version 6 of it was read .it is now at version 7."), (8, "is at version 7, not 8")):
        with pytest.raises(edits.Problem, match=f"question 2 of set 4 {said}"):
            edits.at_version(detail, 2, version)
    for versions in (None, [3], [3, "7"], [3, True], [3, 7, 9]):
        with pytest.raises(edits.Problem, match="did not say which version question 2 of set 4 is at"):
            edits.at_version({**detail, "question_versions": versions}, 2, 7)
