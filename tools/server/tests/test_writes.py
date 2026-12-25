"""The tools that change the app (``upload_quiz``, ``set_status``, ``set_visibility``),
called through a real MCP client session, against the real API behind a stand-in for
Cloudflare (support.py): what each sends, what it says afterwards, and what it refuses
before anything is sent.

Every set here is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError

from support import APP_URL, SOLVER, App, sample_import, synthetic, written  # puts the backend on sys.path

from quiz_tools_mcp import client, guide  # noqa: E402
from quiz_tools_mcp.client import UNSURE, Api, NoAnswer, Response  # noqa: E402
from quiz_tools_mcp.guide import GUIDE_FIRST, GuideGate, GuideNotRead  # noqa: E402
from quiz_tools_mcp.server import build_server  # noqa: E402
from test_tools import FULL_TEXT, listed  # noqa: E402
from test_validator_parity import CASES  # noqa: E402

KEY_SHOWN = "every question with its answer key: the correct options, the explanations and the model answers"
NO_KEY = "every question and its options, without the answer key"
AFTER = {"id", "name", "topic", "subtopic", "status", "visibility", "reveal_answers", "question_count",
         "signed_out_visitors_see", "revision"}


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def ready(app) -> App:
    """An app whose guide has been called, as a session that is about to upload has."""
    app.call("quiz_authoring_guide")
    return app


def held(app: App, set_id: int) -> dict:
    return app.edge.as_user("GET", f"/admin/sets/{set_id}")


def signed_out_view(app: App, set_id: int) -> tuple[int, dict]:
    """What the app itself answers someone who is not signed in, asked for this set."""
    return asyncio.run(app.edge.api.handle("GET", f"/quiz/api/public/sets/{set_id}", None, None))


def writes(app: App) -> list[tuple[str, str]]:
    return [(method, path) for method, path, _ in app.edge.bodies]


def over(app: App, send) -> App:
    """``app`` with its server rebuilt over ``send``, a stand-in for an app that answers oddly, and
    the guide called on it: a new server has handed out no guide."""
    app.api = Api(APP_URL, app.api.session, send=send)
    app.server = build_server(app.api)
    app.call("quiz_authoring_guide")
    return app


# ── the guide comes first ──────────────────────────────────────────────────

def test_upload_is_refused_until_the_guide_has_been_called_and_accepted_after(app):
    path = app.file("quiz.json", synthetic())
    with pytest.raises(ToolError) as refused:
        app.call("upload_quiz", path=path)
    said = str(refused.value)
    assert "quiz_authoring_guide has not been called in this session" in said
    assert "Call quiz_authoring_guide first" in said and "then call upload_quiz again" in said
    assert "Nothing was sent to the app" in said
    assert app.edge.requests == [] and app.cloudflared.calls == []  # not even a sign-in
    assert app.call("quiz_authoring_guide").startswith("# Writing a quiz set for the quiz app")
    made = app.call("upload_quiz", path=path)
    assert (made["id"], made["status"]) == (1, "draft") and writes(app) == [("POST", "/admin/sets")]


def test_the_refusal_comes_before_the_file_is_even_looked_at(app):
    for path in (app.path("missing.json"), app.file("bad.json", {**synthetic(), "questions": []}), "relative.json"):
        with pytest.raises(ToolError, match="quiz_authoring_guide has not been called in this session"):
            app.call("upload_quiz", path=path)
    assert app.edge.requests == []


def test_a_new_server_has_handed_out_no_guide_whatever_another_one_did(ready):
    ready.call("upload_quiz", path=ready.file("quiz.json", synthetic()))
    fresh = App()  # a new session starts a new server
    with pytest.raises(ToolError, match="quiz_authoring_guide has not been called in this session"):
        fresh.call("upload_quiz", path=fresh.file("quiz.json", synthetic()))


def test_the_gate_holds_the_tools_that_put_quiz_content_into_the_app_and_no_other(app):
    """``upload_quiz``, ``replace_question`` and ``add_question``: each is a tool the server has."""
    assert GUIDE_FIRST == {"upload_quiz", "replace_question", "add_question"}
    assert GUIDE_FIRST <= {tool.name for tool in listed(app)}
    gate = GuideGate()
    for tool in sorted(GUIDE_FIRST):
        with pytest.raises(GuideNotRead, match=f"{tool} puts quiz content into the app"):
            gate.require(tool)
    for tool in sorted({tool.name for tool in listed(app)} - GUIDE_FIRST):
        gate.require(tool)
    gate.handed_out()
    for tool in sorted(GUIDE_FIRST):
        gate.require(tool)


def test_a_tool_registered_under_a_gated_name_is_refused_until_the_guide_has_been_called(app, monkeypatch):
    """What a later step relies on: naming a tool in ``GUIDE_FIRST`` is all it takes."""
    set_id = app.edge.seed()
    monkeypatch.setattr(guide, "GUIDE_FIRST", GUIDE_FIRST | {"set_status"})
    with pytest.raises(ToolError, match="set_status puts quiz content into the app, and quiz_authoring_guide has not been called"):
        app.call("set_status", set_id=set_id, status="published", revision=1)
    assert app.edge.requests == []
    app.call("quiz_authoring_guide")
    assert app.call("set_status", set_id=set_id, status="published", revision=1)["status"] == "published"


def test_the_tools_that_put_no_content_in_work_before_the_guide_has_been_called(app):
    set_id = app.edge.seed()
    assert app.call("set_status", set_id=set_id, status="published", revision=1)["revision"] == 2
    assert app.call("set_visibility", set_id=set_id, visibility="public", revision=2)["revision"] == 3
    assert app.call("validate_quiz", path=app.file("quiz.json", synthetic()))["valid"] is True


# ── upload_quiz ────────────────────────────────────────────────────────────

def test_upload_quiz_adds_the_file_as_a_new_draft_and_says_what_the_app_made_of_it(ready):
    path = ready.file("quiz.json", synthetic())
    result = ready.result("upload_quiz", path=path)
    assert result.data == {
        "id": 1, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
        "status": "draft", "visibility": "private", "reveal_answers": True, "question_count": 5,
        "signed_out_visitors_see": "nothing", "revision": 1, "time_limit_minutes": 15, "written": 1, "options": 13,
        "warnings": [], "edit_url": f"{APP_URL}/admin/edit?id=1"}
    assert not any(text in repr(result) for text in FULL_TEXT)  # nothing of the file's text comes back
    now = held(ready, 1)
    assert (now["status"], now["visibility"], now["revision"], now["attempt_count"]) == ("draft", "private", 1, 0)
    assert [q["prompt"] for q in now["questions"]] == [q["prompt"] for q in synthetic()["questions"]]
    assert now["questions"][4] == written()
    assert [(method, url.rsplit("/quiz/api", 1)[1]) for method, url, _ in ready.edge.requests] == [
        ("POST", "/admin/sets"), ("GET", "/admin/sets/1")]


def test_an_upload_is_the_set_the_app_would_have_made_of_the_file_itself(ready):
    by_tool = ready.call("upload_quiz", path=ready.file("quiz.json", synthetic()))["id"]
    by_hand = ready.edge.as_user("POST", "/admin/sets", synthetic(), status=201)["id"]
    first, second = held(ready, by_tool), held(ready, by_hand)
    same = [name for name in first if name not in ("id", "seq")]
    assert by_tool != by_hand and {name: first[name] for name in same} == {name: second[name] for name in same}


@pytest.mark.parametrize("in_file, held_by_the_set", [({"time_limit_minutes": 7}, 7), ({"time_limit_minutes": None}, None),
                                                      ({}, None)])
def test_the_files_time_limit_is_the_limit_of_the_set_the_upload_makes(ready, in_file, held_by_the_set):
    """The guide has the model write its suggested limit to the file (its "The time limit"): what
    the file carries is what the set gets, and a file that names none makes an untimed set."""
    payload = {name: value for name, value in synthetic().items() if name != "time_limit_minutes"} | in_file
    made = ready.call("upload_quiz", path=ready.file("quiz.json", payload))
    assert ready.edge.bodies == [("POST", "/admin/sets", payload)]  # sent as the file has it
    assert held(ready, made["id"])["time_limit_minutes"] == held_by_the_set  # and so stored by the app
    assert made["time_limit_minutes"] == held_by_the_set  # which is what the tool says the set now has
    # A solver's attempt on it gets that limit: the deadline is the start plus those minutes, or there is none.
    ready.call("set_status", set_id=made["id"], status="published", revision=made["revision"])
    ready.call("set_visibility", set_id=made["id"], visibility="public", revision=made["revision"] + 1)
    intro = ready.edge.as_user("GET", f"/sets/{made['id']}", who=SOLVER)
    assert intro["time_limit_minutes"] == held_by_the_set


def test_a_file_that_names_no_visibility_uploads_as_a_public_draft_that_nobody_sees_yet(ready):
    payload = sample_import()
    assert "visibility" not in payload and "reveal_answers" not in payload
    made = ready.call("upload_quiz", path=ready.file("quiz.json", payload))
    assert (made["status"], made["visibility"], made["reveal_answers"]) == ("draft", "public", True)
    assert made["signed_out_visitors_see"] == "nothing" and signed_out_view(ready, made["id"])[0] == 404
    # Published, that same set is shown to anyone with its key: what the tool's description warns of.
    live = ready.call("set_status", set_id=made["id"], status="published", revision=made["revision"])
    assert live["signed_out_visitors_see"] == KEY_SHOWN and signed_out_view(ready, made["id"])[0] == 200


def test_upload_quiz_says_what_it_does_to_status_visibility_and_the_answer_key(app):
    said = " ".join(next(tool.description for tool in listed(app) if tool.name == "upload_quiz").split())
    for claim in ("The new set is always a draft, which only admins see", "set_status publishes it",
                  "'public' when the file names none", "with its answer key when reveal_answers is on",
                  "time_limit_minutes (the limit the set now has, the file's own; null is untimed)",
                  "Tell the person the file's time limit, and how it was reached, before calling this",
                  "an invalid one is refused, with every error, before anything is sent",
                  "the same file uploaded twice is two sets", "the app has no way to remove one",
                  "Refused until quiz_authoring_guide has been called in this session", "never the file's text"):
        assert claim in said, claim


def test_a_field_the_plugin_does_not_know_reaches_the_app(ready):
    """The plugin can be behind the app (docs/adr/0023): a field only the app knows must not be dropped on the way."""
    payload = synthetic(new_set_field="a")
    payload["topic"]["new_topic_field"] = "b"
    payload["questions"][0]["new_question_field"] = ["c"]
    payload["questions"][0]["options"][0]["new_option_field"] = {"d": None}
    ready.call("upload_quiz", path=ready.file("quiz.json", payload))
    assert ready.edge.bodies == [("POST", "/admin/sets", payload)]


@pytest.mark.parametrize("name", sorted(name for name, (_, expected) in CASES.items() if expected == "ok") + ["synthetic", "bare"])
def test_what_is_sent_is_the_files_own_payload(name, ready):
    payload = {"synthetic": synthetic(), "bare": {"topic": {"slug": "t", "name": " T "}, "questions": [
        {"prompt": " p ", "options": [{"body": " a ", "correct": True}, {"body": "b", "correct": False}]},
        {"type": "subjective", "prompt": "q", "model_answer": " m "}]}}.get(name) or CASES[name][0]
    ready.call("upload_quiz", path=ready.file("quiz.json", payload))
    assert ready.edge.bodies == [("POST", "/admin/sets", payload)]


def test_a_text_with_half_a_character_pair_is_refused_before_any_request_and_says_where(ready):
    whole = synthetic(title="A whole pair \U0001f600, and a backslash \\ud83d")
    assert ready.call("validate_quiz", path=ready.file("whole.json", whole))["valid"] is True
    broken = synthetic()
    broken["questions"][1]["prompt"] = "PRIVATE-TEXT \ud83d"
    text = json.dumps(broken, indent=2)
    line = next(n for n, row in enumerate(text.splitlines(), start=1) if "PRIVATE-TEXT" in row)
    column = text.splitlines()[line - 1].index('"PRIVATE-TEXT') + 1
    path = ready.file("broken.json", text)
    for tool in ("validate_quiz", "upload_quiz"):
        with pytest.raises(ToolError) as refused:
            ready.call(tool, path=path)
        said = str(refused.value)
        assert f"line {line}, column {column}" in said and "cannot be sent to the app" in said and "PRIVATE" not in said
    with pytest.raises(ToolError, match="cannot be sent to the app"):
        ready.call("upload_quiz", path=ready.file("key.json", synthetic(**{"\ud83d": "a field's name"})))
    assert ready.edge.requests == [] and ready.cloudflared.calls == []
    ready.call("upload_quiz", path=ready.path("whole.json"))
    assert ready.edge.bodies == [("POST", "/admin/sets", whole)]


def test_an_invalid_file_is_refused_with_every_error_before_any_request(ready):
    bad = synthetic(difficulty="brutal", time_limit_minutes=0)
    bad["questions"][0]["options"] = bad["questions"][0]["options"][:1]
    bad["questions"][4]["model_answer"] = " "
    path = ready.file("bad.json", bad)
    with pytest.raises(ToolError) as refused:
        ready.call("upload_quiz", path=path)
    said = str(refused.value)
    assert f"'{path}' is not a valid quiz file, so nothing was uploaded" in said
    for error in ("difficulty must be one of easy, medium, hard", "time_limit_minutes must be a positive whole number or null",
                  "question 1: needs at least 2 options", "question 5: a subjective question needs a model_answer"):
        assert error in said, error
    assert said.endswith("Fix the file and run validate_quiz on it until it is valid.")
    assert ready.edge.requests == [] and ready.cloudflared.calls == []  # no request, no sign-in
    assert ready.call("validate_quiz", path=path)["errors"] == said.split("uploaded: ")[1].split(". Fix")[0].split("; ")


def test_what_is_not_a_quiz_file_is_refused_before_any_request_and_never_quoted(ready):
    secret = Path(ready.path("notes.txt"))
    secret.write_text("PRIVATE-LINE-ONE\nPRIVATE-LINE-TWO {\n")
    for path, reason in ((str(secret), r"is not valid JSON \(line 1, column 1\)"),
                         (ready.path("missing.json"), "is not a file on this computer"),
                         (ready.files.name, "is not a file on this computer"), ("quiz.json", "is not a full path"),
                         (ready.file("list.json", [1, 2]), "payload must be a JSON object"),
                         (ready.file("export-of-an-older-app.json", sample_import(topic={"slug": None, "name": "RAG"})),
                          "topic slug must be lowercase letters, digits and hyphens")):
        result = ready.result("upload_quiz", path=path)
        assert result.is_error and "PRIVATE" not in repr(result)
        with pytest.raises(ToolError, match=reason):
            ready.call("upload_quiz", path=path)
    assert ready.edge.requests == [] and ready.cloudflared.calls == []


def test_uploading_the_same_file_twice_makes_two_sets(ready):
    path = ready.file("quiz.json", synthetic())
    first, second = ready.call("upload_quiz", path=path), ready.call("upload_quiz", path=path)
    assert (first["id"], second["id"]) == (1, 2) and first["revision"] == second["revision"] == 1
    assert len(ready.edge.as_user("GET", "/admin/sets")["sets"]) == 2


def test_a_slug_the_app_already_has_keeps_the_apps_name_and_the_result_says_so(ready):
    ready.edge.seed()  # the app now has topic rag = "RAG" and its subtopic embeddings
    renamed = synthetic(topic={"slug": "rag", "name": "Retrieval, respelled"},
                        subtopic={"slug": "embeddings", "name": "Embeddings, respelled"})
    made = ready.call("upload_quiz", path=ready.file("quiz.json", renamed))
    assert (made["topic"], made["subtopic"]) == ("RAG", "Embeddings and vector space")
    new = ready.call("upload_quiz", path=ready.file("new.json", synthetic(topic={"slug": "raft", "name": "Raft"}, subtopic=None)))
    assert (new["topic"], new["subtopic"]) == ("Raft", None)


def test_the_house_style_warnings_come_back_with_an_upload_which_still_goes_through(ready):
    no_points = synthetic(shuffle_questions=False)
    del no_points["questions"][4]["key_points"]
    made = ready.call("upload_quiz", path=ready.file("quiz.json", no_points))
    assert made["status"] == "draft" and made["warnings"] == [
        "question 5 is written but has no key_points for the AI evaluator",
        "with shuffle_questions false, the written questions are bunched at the end (questions 5–5); spread them through the set"]
    assert made["warnings"] == ready.call("validate_quiz", path=ready.path("quiz.json"))["warnings"]


def test_a_file_the_app_itself_refuses_is_reported_as_the_apps_refusal(ready):
    """The plugin's validator can be behind the app's (docs/adr/0023); the app's is the one that decides."""
    over(ready, lambda *request: Response(422, b'{"error": "question 2: a rule this plugin does not know yet"}'))
    with pytest.raises(ToolError) as refused:
        ready.call("upload_quiz", path=ready.file("quiz.json", synthetic()))
    assert str(refused.value) == ("the quiz app refused this as invalid, so nothing was written: "
                                  "question 2: a rule this plugin does not know yet")


def test_an_upload_that_gets_no_answer_says_it_may_have_landed_and_what_to_check(ready):
    def no_answer(method, url, headers, body=None):
        raise NoAnswer(0, "could not reach quiz.test: timed out")

    over(ready, no_answer)
    with pytest.raises(ToolError) as failure:
        ready.call("upload_quiz", path=ready.file("quiz.json", synthetic()))
    assert str(failure.value) == f"could not reach quiz.test: timed out. {UNSURE}"
    over(ready, lambda *request: Response(201, b'{"name": "a set with no id"}'))
    with pytest.raises(ToolError, match="accepted the upload without saying which set it made") as failure:
        ready.call("upload_quiz", path=ready.path("quiz.json"))
    assert UNSURE in str(failure.value)


def test_an_upload_that_landed_is_reported_even_when_reading_it_back_fails(ready):
    real = ready.edge.send

    def reads_fail(method, url, headers, body=None):
        if method == "GET":
            raise NoAnswer(0, "could not reach quiz.test: timed out")
        return real(method, url, headers, body)

    over(ready, reads_fail)
    made = ready.call("upload_quiz", path=ready.file("quiz.json", synthetic()))
    assert made == {"id": 1, "name": "Embeddings, synthetic", "question_count": 5, "revision": 1,
                    "read_back": "the set was uploaded, but reading it back failed (could not reach quiz.test: "
                                 "timed out); get_quiz shows it",
                    "written": 1, "options": 13, "warnings": [], "edit_url": f"{APP_URL}/admin/edit?id=1"}
    assert held(ready, 1)["status"] == "draft"


# ── set_status ─────────────────────────────────────────────────────────────

def test_set_status_publishes_and_archives_a_set_with_the_revision_it_was_read_at(app):
    set_id = app.edge.seed()
    revision = app.call("get_quiz", set_id=set_id)["revision"]
    live = app.call("set_status", set_id=set_id, status="published", revision=revision)
    assert live == {"id": set_id, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
                    "status": "published", "status_was": "draft", "visibility": "private", "reveal_answers": True,
                    "question_count": 5, "signed_out_visitors_see": "nothing", "revision": revision + 1}
    assert (held(app, set_id)["status"], held(app, set_id)["revision"]) == ("published", revision + 1)
    gone = app.call("set_status", set_id=set_id, status="archived", revision=live["revision"])
    assert (gone["status"], gone["status_was"], gone["revision"]) == ("archived", "published", revision + 2)
    back = app.call("set_status", set_id=set_id, status="published", revision=gone["revision"])  # archive is undone by publishing
    assert (back["status"], back["status_was"], held(app, set_id)["status"]) == ("published", "archived", "published")
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/publish", {"revision": revision}),
                               ("POST", f"/admin/sets/{set_id}/archive", {"revision": revision + 1}),
                               ("POST", f"/admin/sets/{set_id}/publish", {"revision": revision + 2})]
    assert app.call("get_quiz", set_id=set_id)["revision"] == back["revision"]  # the revision returned is the set's own


def test_a_change_returns_no_text_of_a_question(app):
    set_id = app.edge.seed()
    for result in (app.result("set_status", set_id=set_id, status="published", revision=1),
                   app.result("set_visibility", set_id=set_id, visibility="public", revision=2)):
        assert set(result.data) - {"status_was", "visibility_was"} == AFTER
        assert not any(text in repr(result) for text in FULL_TEXT)


@pytest.mark.parametrize("visibility,reveal,sees", [("public", True, KEY_SHOWN), ("public", False, NO_KEY),
                                                    ("private", True, "nothing"), ("private", False, "nothing")])
def test_publishing_says_what_someone_who_is_not_signed_in_now_sees_and_the_app_agrees(app, visibility, reveal, sees):
    set_id = app.edge.seed(synthetic(visibility=visibility, reveal_answers=reveal))
    assert signed_out_view(app, set_id)[0] == 404  # a draft
    live = app.call("set_status", set_id=set_id, status="published", revision=1)
    assert live["signed_out_visitors_see"] == sees
    status, view = signed_out_view(app, set_id)
    if sees == "nothing":
        assert status == 404
    else:
        first, last = view["questions"][0], view["questions"][4]
        assert status == 200 and len(view["questions"]) == 5 and len(first["options"]) == 4
        key = ([o["correct"] for o in first["options"]], first["explanation"], last["model_answer"])
        assert key == (([True, True, False, True], "Vectors from different models are not comparable.", written()["model_answer"])
                       if reveal else ([None] * 4, None, None))
    gone = app.call("set_status", set_id=set_id, status="archived", revision=live["revision"])
    assert gone["signed_out_visitors_see"] == "nothing" and signed_out_view(app, set_id)[0] == 404


def test_set_status_says_what_publishing_shows_and_that_there_is_no_way_back_to_draft(app):
    said = " ".join(next(tool.description for tool in listed(app) if tool.name == "set_status").split())
    for claim in ("visitors who are not signed in can view it too, with its answer key",
                  "(the correct options, the explanations and the model answers) when reveal_answers is on",
                  "There is no way back to 'draft'", "attempts already started on it carry on",
                  "if the set has changed since, nothing is changed and the answer says to read it again"):
        assert claim in said, claim


# ── set_visibility ─────────────────────────────────────────────────────────

def test_set_visibility_makes_a_set_public_or_private_with_the_revision_it_was_read_at(app):
    set_id = app.edge.seed()
    shown = app.call("set_visibility", set_id=set_id, visibility="public", revision=1)
    assert shown == {"id": set_id, "name": "Embeddings, synthetic", "topic": "RAG", "subtopic": "Embeddings and vector space",
                     "status": "draft", "visibility": "public", "visibility_was": "private", "reveal_answers": True,
                     "question_count": 5, "signed_out_visitors_see": "nothing", "revision": 2}  # a draft: still unseen
    assert (held(app, set_id)["visibility"], held(app, set_id)["revision"]) == ("public", 2)
    hidden = app.call("set_visibility", set_id=set_id, visibility="private", revision=2)
    assert (hidden["visibility"], hidden["visibility_was"], hidden["revision"]) == ("private", "public", 3)
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/visibility", {"visibility": "public", "revision": 1}),
                               ("POST", f"/admin/sets/{set_id}/visibility", {"visibility": "private", "revision": 2})]


@pytest.mark.parametrize("reveal,sees", [(True, KEY_SHOWN), (False, NO_KEY)])
def test_making_a_published_set_public_publishes_its_answer_key_when_reveal_answers_is_on(app, reveal, sees):
    set_id = app.edge.seed(synthetic(visibility="private", reveal_answers=reveal), publish=True)
    assert signed_out_view(app, set_id)[0] == 404
    shown = app.call("set_visibility", set_id=set_id, visibility="public", revision=held(app, set_id)["revision"])
    assert (shown["status"], shown["visibility"], shown["reveal_answers"]) == ("published", "public", reveal)
    assert shown["signed_out_visitors_see"] == sees
    status, view = signed_out_view(app, set_id)
    corrects = [o["correct"] for o in view["questions"][0]["options"]]
    assert status == 200 and corrects == ([True, True, False, True] if reveal else [None] * 4)
    assert view["questions"][4]["model_answer"] == (written()["model_answer"] if reveal else None)
    hidden = app.call("set_visibility", set_id=set_id, visibility="private", revision=shown["revision"])
    assert hidden["signed_out_visitors_see"] == "nothing" and signed_out_view(app, set_id)[0] == 404


def test_set_visibility_says_that_public_publishes_the_answer_key_when_reveal_answers_is_on(app):
    said = " ".join(next(tool.description for tool in listed(app) if tool.name == "set_visibility").split())
    for claim in ("Making a published set public publishes its answer key",
                  "every question with the correct options, the explanations and the model answers",
                  "whenever the set's reveal_answers is on", "with it off they see the questions and options only",
                  "an attempt a solver already has open on it carries on",
                  "if the set has changed since, nothing is changed and the answer says to read it again"):
        assert claim in said, claim


# ── what the descriptions say of solvers is what the app does ──────────────

def test_a_private_or_archived_set_takes_no_new_attempt_and_an_open_one_carries_on(app):
    set_id = app.edge.seed(sample_import(), publish=True)  # public
    start = f"/sets/{set_id}/attempts"
    mine = app.edge.as_user("POST", start, who=SOLVER, status=201)["attempt"]["id"]
    hidden = app.call("set_visibility", set_id=set_id, visibility="private", revision=held(app, set_id)["revision"])
    app.edge.as_user("POST", start, who="another@example.com", status=404)       # no new attempt for a solver
    assert app.edge.as_user("GET", f"/attempts/{mine}", who=SOLVER)["attempt"]["id"] == mine  # the open one carries on
    gone = app.call("set_status", set_id=set_id, status="archived", revision=hidden["revision"])
    app.edge.as_user("POST", start, who="another@example.com", status=404)
    assert app.edge.as_user("GET", f"/attempts/{mine}", who=SOLVER)["attempt"]["id"] == mine
    back = app.call("set_status", set_id=set_id, status="published", revision=gone["revision"])
    shown = app.call("set_visibility", set_id=set_id, visibility="public", revision=back["revision"])
    assert shown["signed_out_visitors_see"] == KEY_SHOWN
    app.edge.as_user("POST", start, who="another@example.com", status=201)       # and it can be taken again


# ── the revision: both tools, the same rules ───────────────────────────────

CHANGES = [("set_status", {"status": "published"}), ("set_status", {"status": "archived"}),
           ("set_visibility", {"visibility": "public"}), ("set_visibility", {"visibility": "private"})]


def unchanged(app: App, set_id: int, since: dict) -> bool:
    now = held(app, set_id)
    return all(now[name] == since[name] for name in ("status", "visibility", "revision", "questions"))


@pytest.mark.parametrize("tool,change", CHANGES)
def test_a_revision_that_is_behind_changes_nothing_and_says_to_read_the_set_again(app, tool, change):
    set_id = app.edge.seed()
    read = app.call("get_quiz", set_id=set_id)["revision"]
    app.edge.as_user("PUT", f"/admin/sets/{set_id}", {**synthetic(title="Edited on the web page meanwhile"), "revision": read})
    before = held(app, set_id)
    with pytest.raises(ToolError) as refused:
        app.call(tool, set_id=set_id, revision=read, **change)
    assert str(refused.value) == (
        f"this set has changed since revision {read} of it was read (it is now at revision {read + 1}), so nothing was "
        "changed. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert app.edge.bodies == [] and unchanged(app, set_id, before)  # no write was even sent
    again = app.call("get_quiz", set_id=set_id)
    assert again["name"] == "Edited on the web page meanwhile"
    assert app.call(tool, set_id=set_id, revision=again["revision"], **change)["revision"] == again["revision"] + 1


@pytest.mark.parametrize("tool,change", CHANGES)
def test_a_write_that_lands_between_the_tools_read_and_its_own_write_is_caught_by_the_app(app, tool, change):
    """The tool reads the set and finds it at the revision sent; someone saves before the tool's write
    arrives. The app's own check, made in the write, refuses it: 409, and nothing of the tool's is written."""
    set_id = app.edge.seed()
    app.edge.meanwhile.append(lambda: app.edge.as_user("POST", f"/admin/sets/{set_id}/archive", {"revision": 1}))
    with pytest.raises(ToolError) as refused:
        app.call(tool, set_id=set_id, revision=1, **change)
    assert str(refused.value) == (
        "this set has changed since revision 1 of it was read, so nothing was saved; read the set again and redo the "
        "change. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert len(app.edge.bodies) == 1 and app.edge.bodies[0][2]["revision"] == 1  # it was sent, with the revision
    now = held(app, set_id)
    assert (now["status"], now["visibility"], now["revision"]) == ("archived", "private", 2)  # the other write only


@pytest.mark.parametrize("tool,change", CHANGES)
def test_a_revision_the_set_has_not_reached_changes_nothing(app, tool, change):
    set_id = app.edge.seed()
    before = held(app, set_id)
    with pytest.raises(ToolError, match=f"set {set_id} is at revision 1, not 7: nothing was changed. Send the revision get_quiz shows."):
        app.call(tool, set_id=set_id, revision=7, **change)
    assert app.edge.bodies == [] and unchanged(app, set_id, before)


@pytest.mark.parametrize("tool,change", CHANGES)
def test_a_change_needs_a_revision_and_a_set_that_is_there(app, tool, change):
    set_id = app.edge.seed()
    before = held(app, set_id)
    with pytest.raises(ToolError):
        app.call(tool, set_id=set_id, **change)  # no revision: the tool takes no unchecked write
    for revision in (0, -1, None, 1.5, 1.0, "1", "one", True):  # true and "1" are not read as 1
        with pytest.raises(ToolError):
            app.call(tool, set_id=set_id, revision=revision, **change)
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        app.call(tool, set_id=99, revision=1, **change)
    assert app.edge.bodies == [] and unchanged(app, set_id, before)


def test_a_status_or_a_visibility_there_is_not_is_refused_before_anything_is_sent(app):
    set_id = app.edge.seed()
    for tool, change in (("set_status", {"status": "draft"}), ("set_status", {"status": "deleted"}),
                         ("set_status", {"status": "publish"}), ("set_status", {}),
                         ("set_visibility", {"visibility": "hidden"}), ("set_visibility", {"visibility": "unlisted"}),
                         ("set_visibility", {})):
        with pytest.raises(ToolError):
            app.call(tool, set_id=set_id, revision=1, **change)
    assert app.edge.requests == []


@pytest.mark.parametrize("tool,change", CHANGES)
def test_an_app_that_sends_no_revision_is_not_written_to_unchecked(app, tool, change):
    set_id = app.edge.seed()
    app.edge.withheld = {"revision"}
    with pytest.raises(ToolError, match=f"did not say which revision set {set_id} is at.*nothing was changed"):
        app.call(tool, set_id=set_id, revision=1, **change)
    app.edge.withheld = set()
    assert app.edge.bodies == [] and held(app, set_id)["revision"] == 1


@pytest.mark.parametrize("tool,change", CHANGES)
def test_a_change_that_gets_no_answer_says_it_may_have_landed_and_what_to_check(app, tool, change):
    set_id = app.edge.seed()
    real = app.edge.send

    def writes_get_no_answer(method, url, headers, body=None):
        if method != "GET":
            raise NoAnswer(0, "could not reach quiz.test: timed out")
        return real(method, url, headers, body)

    over(app, writes_get_no_answer)
    with pytest.raises(ToolError) as failure:
        app.call(tool, set_id=set_id, revision=1, **change)
    assert str(failure.value) == f"could not reach quiz.test: timed out. {UNSURE}"


def test_someone_who_is_not_an_admin_changes_nothing(ready):
    set_id = ready.edge.seed()
    before = held(ready, set_id)
    ready.edge.who = SOLVER
    for tool, arguments in (("upload_quiz", {"path": ready.file("quiz.json", synthetic())}),
                            ("set_status", {"set_id": set_id, "status": "published", "revision": 1}),
                            ("set_visibility", {"set_id": set_id, "visibility": "public", "revision": 1})):
        with pytest.raises(ToolError, match="not one of its admins"):
            ready.call(tool, **arguments)
    assert unchanged(ready, set_id, before) and len(ready.edge.as_user("GET", "/admin/sets")["sets"]) == 1


def test_the_client_refuses_what_the_tools_never_send(app):
    """Under the tools: a status, a visibility or a revision that is not one never becomes a request."""
    for refused in (lambda: client.set_status(app.api, 1, "draft", 1), lambda: client.set_visibility(app.api, 1, "hidden", 1),
                    lambda: client.set_status(app.api, 1, "published", 0)):
        with pytest.raises(client.ApiError):
            refused()
    assert app.edge.requests == []
