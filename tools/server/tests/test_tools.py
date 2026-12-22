"""The tools that read, called through a real MCP client session, against the real API
behind a stand-in for Cloudflare (support.py). The tools that write are in test_writes.py,
the edits in place in test_edits.py, the move in test_move.py and the delete in test_delete.py."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from support import ADMIN, LONG_PROMPT, MODEL_ANSWER, SOLVER, App, sample_import, synthetic, written

READ_TOOLS = {"quiz_authoring_guide", "whoami", "list_quizzes", "get_quiz", "get_question", "validate_quiz", "list_topics"}
WRITES_A_FILE = {"export_quiz"}   # adds a file on this computer, changes nothing in the app
ADDS_A_SET = {"upload_quiz"}      # adds a new draft to the app, alters no set there is
EDITS_A_SET = {"rename_quiz", "set_time_limit", "add_question", "delete_question", "replace_question",
               "set_correct_options", "add_options", "delete_options", "set_written_answer"}  # test_edits.py
CHANGES_A_SET = {"set_status", "set_visibility", "move_quiz"} | EDITS_A_SET
DELETES_A_SET = {"delete_quiz"}   # removes a set for good, after writing its export to a file: test_delete.py
TOOLS = READ_TOOLS | WRITES_A_FILE | ADDS_A_SET | CHANGES_A_SET | DELETES_A_SET
SETTINGS = {"id", "name", "topic", "subtopic", "status", "seq", "question_count", "difficulty", "style", "title",
            "description", "time_limit_minutes", "scoring_policy", "max_attempts", "shuffle_questions",
            "shuffle_options", "reveal_answers", "visibility"}
#: Text of the synthetic set that only the full question holds: an outline must show none of it.
FULL_TEXT = ("TAIL-OF-THE-LONG-PROMPT", "WRITTEN-PROMPT-TAIL", "OPTION-BODY", "EXPLANATION-OF", "MODEL-ANSWER-TEXT",
             "KEY-POINT", "Every stored vector must be re-embedded", "Cosine similarity",
             "Vectors from different models are not comparable")


@pytest.fixture
def app() -> App:
    return App()


def listed(app: App) -> list:
    async def tools():
        async with Client(app.server) as mcp_client:
            return await mcp_client.list_tools()
    return asyncio.run(tools())


def test_the_tools_are_the_guide_the_seven_reads_the_four_first_writes_the_nine_edits_and_the_delete_and_no_other(app):
    tools = listed(app)
    assert {t.name for t in tools} == TOOLS and len(TOOLS) == 22 and len(EDITS_A_SET) == 9
    assert all(t.description and len(t.description) > 40 for t in tools)
    names = " ".join(t.name for t in tools)
    for never in ("clone", "settings", "marking", "delete_topic", "delete_quizzes", "delete_all", "undelete", "restore"):
        assert never not in names  # one set per delete, no topic deleted, no undo: docs/adr/0021


def test_every_tool_is_marked_for_what_it_does_read_add_or_change(app):
    """What a harness goes by when it decides whether to ask first: a read is marked read-only; a tool
    that only makes something new (a file here, a draft in the app) is marked as adding; a tool that
    alters a set that exists, or deletes one, is marked destructive."""
    for tool in listed(app):
        marks = (tool.annotations.read_only_hint, tool.annotations.destructive_hint)
        if tool.name in READ_TOOLS:
            assert tool.annotations.read_only_hint is True, tool.name
        elif tool.name in WRITES_A_FILE | ADDS_A_SET:
            assert marks == (False, False), tool.name
        else:
            assert tool.name in CHANGES_A_SET | DELETES_A_SET and marks == (False, True), tool.name


# ── whoami ─────────────────────────────────────────────────────────────────

def test_whoami_says_who_is_signed_in_and_whether_they_are_an_admin(app):
    assert app.call("whoami") == {"email": ADMIN, "is_admin": True}
    app.edge.who = SOLVER
    assert app.call("whoami") == {"email": SOLVER, "is_admin": False}


def test_someone_who_is_not_an_admin_is_told_so_by_every_other_tool(app):
    set_id = app.edge.seed()
    app.edge.who = SOLVER
    app.call("quiz_authoring_guide")
    for tool, arguments in (("list_quizzes", {}), ("list_topics", {}), ("get_quiz", {"set_id": set_id}),
                            ("get_question", {"set_id": set_id, "position": 1}),
                            ("export_quiz", {"set_id": set_id, "path": app.path("out.json")}),
                            ("upload_quiz", {"path": app.file("up.json", synthetic())}),
                            ("set_status", {"set_id": set_id, "status": "published", "revision": 1}),
                            ("set_visibility", {"set_id": set_id, "visibility": "public", "revision": 1}),
                            ("move_quiz", {"set_id": set_id, "topic": {"slug": "raft", "name": "Raft"},
                                           "subtopic": None, "revision": 1}),
                            ("delete_quiz", {"set_id": set_id, "confirm_name": "Embeddings, synthetic",
                                             "export_path": app.path("gone.json"), "revision": 1})):
        with pytest.raises(ToolError, match="not one of its admins") as refused:
            app.call(tool, **arguments)
        assert "whoami shows which account is signed in" in str(refused.value)
    assert not Path(app.path("out.json")).exists() and not Path(app.path("gone.json")).exists()
    rows = app.edge.as_user("GET", "/admin/sets")["sets"]
    assert [(r["id"], r["status"], r["visibility"], r["revision"]) for r in rows] == [(set_id, "draft", "private", 1)]
    assert [(r["topic"], r["subtopic"]) for r in rows] == [("RAG", "Embeddings and vector space")]
    assert [t["slug"] for t in app.edge.as_user("GET", "/admin/topics")["topics"]] == ["rag"]


# ── list_quizzes ───────────────────────────────────────────────────────────

def test_list_quizzes_shows_every_set_whatever_its_status_or_visibility(app):
    draft = app.edge.seed()
    live = app.edge.seed(sample_import(topic={"slug": "raft", "name": "Raft"}, subtopic=None), publish=True)
    gone = app.edge.seed(sample_import(difficulty="hard"), publish=True)
    app.edge.as_user("POST", f"/admin/sets/{gone}/archive")
    app.edge.as_user("POST", f"/sets/{live}/attempts", who=SOLVER, status=201)
    result = app.call("list_quizzes")
    assert (result["shown"], result["total"]) == (3, 3)
    rows = {row["id"]: row for row in result["quizzes"]}
    assert rows[draft] == {"id": draft, "name": "Embeddings, synthetic", "topic": "RAG",
                           "subtopic": "Embeddings and vector space", "status": "draft",
                           "visibility": "private", "question_count": 5, "attempt_count": 0}
    assert rows[live] == {"id": live, "name": "Set 1", "topic": "Raft", "subtopic": None,
                          "status": "published", "visibility": "public", "question_count": 3, "attempt_count": 1}
    assert (rows[gone]["status"], rows[gone]["name"]) == ("archived", "Embeddings and vector space · Hard · Set 1")


def test_list_quizzes_filters_by_topic_name_and_by_status(app):
    app.edge.seed()
    app.edge.seed(sample_import(topic={"slug": "raft", "name": "Raft"}, subtopic=None), publish=True)
    app.edge.seed(sample_import(difficulty="hard"), publish=True)

    def ids(**filters):
        result = app.call("list_quizzes", **filters)
        assert result["total"] == 3 and result["shown"] == len(result["quizzes"])
        return sorted(row["id"] for row in result["quizzes"])

    assert ids(topic="rag") == [1, 3] and ids(topic=" RAG ") == [1, 3] and ids(topic="Raft") == [2]
    assert ids(status="draft") == [1] and ids(status="published") == [2, 3] and ids(status="archived") == []
    assert ids(topic="RAG", status="published") == [3] and ids(topic="no such topic") == []
    with pytest.raises(ToolError):
        app.call("list_quizzes", status="deleted")


# ── get_quiz ───────────────────────────────────────────────────────────────

def test_get_quiz_gives_the_settings_and_an_outline(app):
    quiz = app.call("get_quiz", set_id=app.edge.seed())
    assert set(quiz) == SETTINGS | {"revision", "attempt_count", "outline"}
    assert (quiz["id"], quiz["name"], quiz["topic"], quiz["subtopic"]) == (1, "Embeddings, synthetic", "RAG", "Embeddings and vector space")
    assert (quiz["status"], quiz["visibility"], quiz["time_limit_minutes"], quiz["question_count"]) == ("draft", "private", 15, 5)
    assert quiz["description"] == "A made-up set for the MCP server's tests."
    assert quiz["outline"] == [
        {"position": 1, "kind": "choice", "prompt_start": "Which of these change when you swap the embedding model?",
         "option_count": 4, "correct_count": 3},
        {"position": 2, "kind": "choice", "prompt_start": "Which similarity measures are common for text embeddings?",
         "option_count": 3, "correct_count": 2},
        {"position": 3, "kind": "choice", "prompt_start": "What does normalising embeddings to unit length change?",
         "option_count": 2, "correct_count": 1},
        {"position": 4, "kind": "choice", "prompt_start": LONG_PROMPT[:80] + "…", "option_count": 4, "correct_count": 2},
        {"position": 5, "kind": "subjective",
         "prompt_start": written()["prompt"][:80] + "…"},
    ]


def test_get_quiz_leaks_no_full_question_text(app):
    """No option, explanation, model answer or key point, and of a prompt its first 80 characters only."""
    result = app.result("get_quiz", set_id=app.edge.seed())
    said = repr(result) + json.dumps(result.data)
    for text in FULL_TEXT:
        assert text not in said, text
    assert LONG_PROMPT[:80] in said and LONG_PROMPT[:81] not in said
    for row in result.data["outline"]:
        assert set(row) <= {"position", "kind", "prompt_start", "option_count", "correct_count"}
        assert len(row["prompt_start"]) <= 81
    # The stand-in holds the full text, so its absence above is the tool's doing.
    assert all(text in json.dumps(app.edge.as_user("GET", "/admin/sets/1")) for text in FULL_TEXT)


def test_get_quiz_passes_on_no_field_it_does_not_know_so_a_new_one_cannot_carry_text(app):
    set_id = app.edge.seed()
    app.edge.extra = {"author_notes": "SOME-NEW-FIELD-WITH-TEXT", "questions_preview": [{"prompt": "SOME-NEW-FIELD-WITH-TEXT"}]}
    result = app.result("get_quiz", set_id=set_id)
    assert "SOME-NEW-FIELD-WITH-TEXT" not in repr(result)
    assert "SOME-NEW-FIELD-WITH-TEXT" not in repr(app.result("list_quizzes"))


def test_a_prompt_with_line_breaks_is_shown_on_one_line():
    from quiz_tools_mcp import quiz
    assert quiz.excerpt("  Given:\n\n  x = 1\n\twhat is x?  ") == "Given: x = 1 what is x?"
    assert quiz.excerpt("a" * 80) == "a" * 80 and quiz.excerpt("a" * 81) == "a" * 80 + "…"
    assert quiz.excerpt(None) == ""


# ── revision, attempt_count and the list's subtopic: an older app does not send them ──

def test_revision_and_attempt_count_are_left_out_when_the_app_does_not_send_them(app):
    set_id = app.edge.seed()
    app.edge.withheld = {"revision", "attempt_count"}
    quiz = app.call("get_quiz", set_id=set_id)
    assert "revision" not in quiz and "attempt_count" not in quiz
    assert "revision" not in app.call("get_question", set_id=set_id, position=1)
    assert "revision" not in app.call("export_quiz", set_id=set_id, path=app.path("out.json"))


def test_the_lists_subtopic_is_left_out_when_the_app_does_not_send_it(app):
    app.edge.seed()
    app.edge.withheld = {"subtopic"}
    assert "subtopic" not in app.call("list_quizzes")["quizzes"][0]


def test_revision_and_attempt_count_are_the_apps_own(app):
    set_id = app.edge.seed(sample_import(), publish=True)
    app.edge.as_user("POST", f"/sets/{set_id}/attempts", who=SOLVER, status=201)
    revision = app.edge.as_user("GET", f"/admin/sets/{set_id}")["revision"]
    assert revision > 1  # publishing raised it
    quiz = app.call("get_quiz", set_id=set_id)
    assert (quiz["revision"], quiz["attempt_count"]) == (revision, 1)
    assert app.call("get_question", set_id=set_id, position=1)["revision"] == revision
    assert app.call("export_quiz", set_id=set_id, path=app.path("out.json"))["revision"] == revision
    assert "revision" not in json.loads(Path(app.path("out.json")).read_text())  # not part of an import file


# ── get_question ───────────────────────────────────────────────────────────

def test_get_question_returns_one_question_in_import_shape_by_its_position(app):
    set_id = app.edge.seed()
    fourth = app.call("get_question", set_id=set_id, position=4)
    assert (fourth["set_id"], fourth["position"], fourth["of"]) == (set_id, 4, 5)
    assert fourth["question"] == {**synthetic()["questions"][3], "type": "choice"}
    fifth = app.call("get_question", set_id=set_id, position=5)
    assert fifth["question"] == written() and fifth["question"]["model_answer"] == MODEL_ANSWER
    first = app.call("get_question", set_id=set_id, position=1)["question"]
    assert first["prompt"] == "Which of these change when you swap the embedding model?"
    assert [o["correct"] for o in first["options"]] == [True, True, False, True]


def test_get_question_refuses_a_position_the_set_does_not_have(app):
    set_id = app.edge.seed()
    with pytest.raises(ToolError, match=r"set 1 has 5 question\(s\), numbered from 1: there is no question 6"):
        app.call("get_question", set_id=set_id, position=6)
    with pytest.raises(ToolError):
        app.call("get_question", set_id=set_id, position=0)
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        app.call("get_question", set_id=99, position=1)


# ── export_quiz ────────────────────────────────────────────────────────────

def test_export_quiz_writes_the_whole_set_to_a_file_and_returns_its_path_and_counts_not_its_content(app):
    set_id = app.edge.seed()
    result = app.result("export_quiz", set_id=set_id, path=app.path("export.json"))
    exported = result.data
    place = Path(exported["path"])
    assert place == Path(app.path("export.json")) and exported["bytes"] == place.stat().st_size
    assert (exported["id"], exported["name"]) == (set_id, "Embeddings, synthetic")
    assert (exported["questions"], exported["written"], exported["options"]) == (5, 1, 13)
    assert not any(text in repr(result) for text in FULL_TEXT)
    assert stat.S_IMODE(place.stat().st_mode) == 0o600  # it holds an answer key
    file = json.loads(place.read_text(encoding="utf-8"))
    sent = synthetic()
    assert file["questions"] == app.edge.as_user("GET", f"/admin/sets/{set_id}")["questions"]
    assert [q["prompt"] for q in file["questions"]] == [q["prompt"] for q in sent["questions"]]
    for field in ("difficulty", "style", "title", "description", "time_limit_minutes", "scoring_policy", "visibility"):
        assert file[field] == sent[field], field
    assert (file["shuffle_questions"], file["shuffle_options"], file["reveal_answers"], file["max_attempts"]) == (True, True, True, None)


def test_an_export_is_ready_to_upload_and_imports_as_the_same_set(app):
    set_id = app.edge.seed()
    exported = app.call("export_quiz", set_id=set_id, path=app.path("export.json"))
    assert exported["upload_ready"] is True and "before_upload" not in exported
    file = json.loads(Path(exported["path"]).read_text())
    assert file["topic"] == {"slug": "rag", "name": "RAG"}
    assert file["subtopic"] == {"slug": "embeddings", "name": "Embeddings and vector space"}
    assert app.call("validate_quiz", path=exported["path"])["valid"] is True
    again = app.edge.as_user("POST", "/admin/sets", file, status=201)["id"]
    first, second = (app.edge.as_user("GET", f"/admin/sets/{n}") for n in (set_id, again))
    same = [name for name in first if name not in ("id", "seq")]
    assert again != set_id and {name: first[name] for name in same} == {name: second[name] for name in same}


def test_an_export_from_an_older_app_that_sends_no_slugs_says_what_it_needs_before_upload(app):
    set_id = app.edge.seed()
    app.edge.withheld = {"topic_slug", "subtopic_slug"}
    exported = app.call("export_quiz", set_id=set_id, path=app.path("export.json"))
    file = json.loads(Path(exported["path"]).read_text())
    assert file["topic"] == {"slug": None, "name": "RAG"}
    assert file["subtopic"] == {"slug": None, "name": "Embeddings and vector space"}
    assert exported["upload_ready"] is False
    assert exported["before_upload"] == ["topic slug must be lowercase letters, digits and hyphens",
                                         "subtopic slug must be lowercase letters, digits and hyphens"]
    assert app.call("validate_quiz", path=exported["path"])["errors"] == exported["before_upload"]


def test_an_export_of_a_set_with_no_subtopic_has_none(app):
    set_id = app.edge.seed(sample_import(topic={"slug": "raft", "name": "Raft"}, subtopic=None))
    exported = app.call("export_quiz", set_id=set_id, path=app.path("raft.json"))
    file = json.loads(Path(exported["path"]).read_text())
    assert file["subtopic"] is None and file["topic"] == {"slug": "raft", "name": "Raft"}
    assert exported["upload_ready"] is True and "before_upload" not in exported


def test_export_quiz_never_overwrites_and_asks_the_app_for_nothing_when_the_path_is_no_good(app):
    set_id = app.edge.seed()
    kept = Path(app.file("kept.json", {"mine": True}))
    link = Path(app.path("link.json"))
    link.symlink_to(app.path("nowhere.json"))
    for path, reason in ((str(kept), "already exists and is never overwritten"),
                         (str(link), "already exists and is never overwritten"),
                         ("export.json", "is not a full path"), ("./export.json", "is not a full path"),
                         ("", "give the file's full path"),
                         (app.path("no-such-folder/export.json"), "is not a folder on this computer"),
                         ("~no-such-user-here/export.json", "is not a full path")):
        with pytest.raises(ToolError, match=reason):
            app.call("export_quiz", set_id=set_id, path=path)
    assert app.edge.requests == []
    assert json.loads(kept.read_text()) == {"mine": True} and not Path(app.path("nowhere.json")).exists()


@pytest.mark.parametrize("failing", ["write", "close"])
def test_a_write_that_fails_part_way_leaves_no_file_so_the_same_path_works_again(tmp_path, monkeypatch, failing):
    from quiz_tools_mcp import quiz
    real_fdopen = os.fdopen

    class FullDisk:
        def __init__(self, handle, mode):
            self.file = real_fdopen(handle, mode)

        def __enter__(self):
            return self

        def write(self, data):
            self.file.write(data[: len(data) // 2])
            if failing == "write":
                raise OSError(errno.ENOSPC, "No space left on device")

        def __exit__(self, *raised):
            self.file.close()
            if failing == "close":
                raise OSError(errno.ENOSPC, "No space left on device")

    place = tmp_path / "export.json"
    with monkeypatch.context() as patched:
        patched.setattr(quiz.os, "fdopen", FullDisk)
        with pytest.raises(quiz.Problem, match="could not write .*No space left on device"):
            quiz.write_new(str(place), {"questions": []})
    assert not place.exists()
    assert quiz.write_new(str(place), {"questions": []})[0] == place
    assert json.loads(place.read_text()) == {"questions": []}


def test_export_quiz_writes_no_file_for_a_set_with_half_a_character_pair_in_a_text(app):
    set_id = app.edge.seed()
    app.edge.extra = {"title": "half \ud83d"}
    with pytest.raises(ToolError, match="could not write .*half of an escaped character pair"):
        app.call("export_quiz", set_id=set_id, path=app.path("half.json"))
    assert not Path(app.path("half.json")).exists()


def test_export_quiz_writes_nothing_for_a_set_that_is_not_there(app):
    with pytest.raises(ToolError, match="quiz set not found"):
        app.call("export_quiz", set_id=41, path=app.path("export.json"))
    assert not Path(app.path("export.json")).exists()


def test_a_path_under_the_home_folder_may_be_written_with_a_tilde(app, monkeypatch):
    monkeypatch.setenv("HOME", app.files.name)
    exported = app.call("export_quiz", set_id=app.edge.seed(), path="~/home-export.json")
    assert Path(exported["path"]).resolve() == Path(app.path("home-export.json"))


# ── validate_quiz ──────────────────────────────────────────────────────────

def test_validate_quiz_passes_a_valid_file_with_its_counts_and_spread(app):
    path = app.file("good.json", synthetic())
    result = app.result("validate_quiz", path=path)
    assert result.data == {"path": path, "valid": True, "questions": 5, "written": 1, "options": 13, "warnings": [],
                           "correct_count_spread": [{"correct_options": 1, "questions": 1},
                                                    {"correct_options": 2, "questions": 2},
                                                    {"correct_options": 3, "questions": 1}]}
    assert not any(text in repr(result) for text in FULL_TEXT)
    assert app.edge.requests == [] and app.cloudflared.calls == []  # no network, no sign-in


def test_validate_quiz_lists_every_problem_of_an_invalid_file(app):
    bad = synthetic(difficulty="brutal", time_limit_minutes=0)
    bad["questions"][0]["options"] = bad["questions"][0]["options"][:1]
    bad["questions"][4]["model_answer"] = " "
    result = app.call("validate_quiz", path=app.file("bad.json", bad))
    assert result == {"path": app.path("bad.json"), "valid": False, "errors": [
        "difficulty must be one of easy, medium, hard",
        "time_limit_minutes must be a positive whole number or null",
        "question 1: needs at least 2 options",
        "question 5: a subjective question needs a model_answer"]}
    # What the app itself answers to the same file: the tool's errors are the app's.
    refused = app.edge.as_user("POST", "/admin/sets", bad, status=422)
    assert refused["error"] == "; ".join(result["errors"])


def test_validate_quiz_gives_the_two_house_style_warnings(app):
    no_points = synthetic()
    del no_points["questions"][4]["key_points"]
    bunched = synthetic(shuffle_questions=False)
    assert app.call("validate_quiz", path=app.file("no-points.json", no_points))["warnings"] == [
        "question 5 is written but has no key_points for the AI evaluator"]
    assert app.call("validate_quiz", path=app.file("bunched.json", bunched))["warnings"] == [
        "with shuffle_questions false, the written questions are bunched at the end (questions 5–5); spread them through the set"]
    spread_out = synthetic(shuffle_questions=False)
    spread_out["questions"].insert(1, spread_out["questions"].pop())
    assert app.call("validate_quiz", path=app.file("spread.json", spread_out))["warnings"] == []
    only_written = synthetic(shuffle_questions=False, questions=[written(), written()])
    assert app.call("validate_quiz", path=app.file("written.json", only_written))["warnings"] == []


#: The two house-style warnings, as validate_quiz words them for the synthetic set.
NO_KEY_POINTS = "question 5 is written but has no key_points for the AI evaluator"
BUNCHED = ("with shuffle_questions false, the written questions are bunched at the end (questions 5–5); "
           "spread them through the set")


@pytest.mark.parametrize("name, warnings", [("good", []), ("no-points", [NO_KEY_POINTS]), ("bunched", [BUNCHED]),
                                            ("both", [NO_KEY_POINTS, BUNCHED])])
def test_validate_quiz_counts_a_valid_file_the_same_whatever_it_warns_about(app, name, warnings):
    """These cases were once held to the words of the create skill's validate script, the second
    place the counts and warnings were worked out. The skill is gone (docs/adr/0014) and the tool is
    the only place, so each case is held to what it must say, written out: both warnings can come
    at once, the missing key points first, and a warning changes no count."""
    payload = synthetic(shuffle_questions=name not in ("bunched", "both"))
    if name in ("no-points", "both"):
        del payload["questions"][4]["key_points"]
    checked = app.call("validate_quiz", path=app.file(f"{name}.json", payload))
    assert (checked["valid"], checked["questions"], checked["written"], checked["options"]) == (True, 5, 1, 13)
    assert checked["warnings"] == warnings


def test_validate_quiz_names_the_question_that_has_no_options(app):
    payload = synthetic()
    payload["questions"][2]["options"] = []
    assert app.call("validate_quiz", path=app.file("bad.json", payload)) == {
        "path": app.path("bad.json"), "valid": False, "errors": ["question 3: needs at least 2 options"]}


def test_validate_quiz_refuses_what_is_not_a_quiz_file_without_quoting_it(app):
    secret = Path(app.path("notes.txt"))
    secret.write_text("PRIVATE-LINE-ONE\nPRIVATE-LINE-TWO {\n")
    binary = Path(app.path("picture.bin"))
    binary.write_bytes(b"\xff\xfe\x00PRIVATE")
    big = Path(app.path("big.json"))
    big.write_bytes(b" " * (5 * 1024 * 1024 + 1))
    for path, reason in ((str(secret), r"is not valid JSON \(line 1, column 1\)"), (str(binary), "is not a text file"),
                         (str(big), "is over 5 MB"), (app.path("missing.json"), "is not a file on this computer"),
                         (app.files.name, "is not a file on this computer"), ("quiz.json", "is not a full path")):
        result = app.result("validate_quiz", path=path)
        assert result.is_error and "PRIVATE" not in repr(result)
        with pytest.raises(ToolError, match=reason):
            app.call("validate_quiz", path=path)
    assert app.edge.requests == []


def test_validate_quiz_reports_json_that_is_not_a_set_as_invalid_not_as_a_crash(app):
    for name, payload in (("list.json", [1, 2]), ("string.json", "quiz"), ("null.json", None)):
        assert app.call("validate_quiz", path=app.file(name, json.dumps(payload))) == {
            "path": app.path(name), "valid": False, "errors": ["payload must be a JSON object"]}


def test_a_file_only_this_user_may_not_read_is_reported_plainly(app):
    locked = Path(app.file("locked.json", synthetic()))
    locked.chmod(0)
    if os.access(locked, os.R_OK):
        pytest.skip("running as a user no file mode keeps out")
    with pytest.raises(ToolError, match="could not read"):
        app.call("validate_quiz", path=str(locked))
