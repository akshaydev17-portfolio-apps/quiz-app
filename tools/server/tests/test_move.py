"""``list_topics`` and ``move_quiz`` (docs/adr/0018), called through a real MCP client
session, against the real API behind a stand-in for Cloudflare (support.py): what a move
sends and says afterwards, where the set lands and under which number, what it refuses
before anything is sent, and that an attempt keeps the names it was started under.

Every set here is synthetic.
"""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ToolError

from support import APP_URL, SOLVER, App, sample_import, synthetic  # puts the backend on sys.path

from quiz_tools_mcp import client  # noqa: E402
from quiz_tools_mcp.client import UNSURE, Api, ApiError, NoAnswer, Response  # noqa: E402
from quiz_tools_mcp.guide import GUIDE_FIRST  # noqa: E402
from quiz_tools_mcp.server import build_server  # noqa: E402
from test_tools import FULL_TEXT, listed  # noqa: E402

RAG = {"slug": "rag", "name": "RAG"}
EMBEDDINGS = {"slug": "embeddings", "name": "Embeddings and vector space"}
RAFT = {"slug": "raft", "name": "Raft"}
LOGS = {"slug": "logs", "name": "Log replication"}
MOVED = {"id", "name", "topic", "topic_slug", "subtopic", "subtopic_slug", "seq", "moved", "topic_created",
         "subtopic_created", "revision", "name_was", "topic_was", "subtopic_was", "seq_was", "status", "visibility",
         "reveal_answers", "question_count", "signed_out_visitors_see"}


@pytest.fixture
def app() -> App:
    return App()


def held(app: App, set_id: int) -> dict:
    return app.edge.as_user("GET", f"/admin/sets/{set_id}")


def topics(app: App) -> list:
    return app.edge.as_user("GET", "/admin/topics")["topics"]


def slugs(app: App) -> dict:
    return {topic["slug"]: [sub["slug"] for sub in topic["subtopics"]] for topic in topics(app)}


def plain(**overrides) -> dict:
    """A synthetic set with no title, so its name is the derived one: subtopic and number."""
    return sample_import(visibility="private", **overrides)


def over(app: App, send) -> App:
    app.api = Api(APP_URL, app.api.session, send=send)
    app.server = build_server(app.api)
    return app


def described(app: App, tool: str) -> str:
    return " ".join(next(t.description for t in listed(app) if t.name == tool).split())


# ── list_topics ────────────────────────────────────────────────────────────

def test_list_topics_shows_every_topic_and_subtopic_with_its_slug_and_set_counts(app):
    app.edge.seed()                                                        # rag › embeddings, a draft
    app.edge.seed(publish=True)
    app.edge.seed(plain(subtopic=None))                                    # rag, whole-topic
    app.edge.seed(plain(subtopic={"slug": "chunking", "name": "Chunking"}))
    app.edge.seed(plain(topic=RAFT, subtopic=None), publish=True)
    assert app.call("list_topics") == {"total": 2, "topics": [
        {"slug": "rag", "name": "RAG", "set_count": 4, "whole_topic_set_count": 1, "subtopics": [
            {"slug": "embeddings", "name": "Embeddings and vector space", "set_count": 2},
            {"slug": "chunking", "name": "Chunking", "set_count": 1}]},
        {"slug": "raft", "name": "Raft", "set_count": 1, "whole_topic_set_count": 1, "subtopics": []}]}
    assert [(method, url.rsplit("/quiz/api", 1)[1]) for method, url, _ in app.edge.requests] == [("GET", "/admin/topics")]
    assert app.edge.bodies == []


def test_list_topics_is_empty_for_an_app_with_no_set(app):
    assert app.call("list_topics") == {"topics": [], "total": 0}


def test_a_topic_and_a_subtopic_left_with_no_set_are_still_listed(app):
    set_id = app.edge.seed()
    app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=None, revision=1)
    assert app.call("list_topics")["topics"] == [
        {"slug": "rag", "name": "RAG", "set_count": 0, "whole_topic_set_count": 0, "subtopics": [
            {"slug": "embeddings", "name": "Embeddings and vector space", "set_count": 0}]},
        {"slug": "raft", "name": "Raft", "set_count": 1, "whole_topic_set_count": 1, "subtopics": []}]


def test_list_topics_passes_on_no_field_it_does_not_know_and_no_text_of_a_question(app):
    app.edge.seed()
    real = app.edge.send

    def with_more(method, url, headers, body=None):
        reply = real(method, url, headers, body)
        if not url.endswith("/admin/topics"):
            return reply
        return Response(200, reply.body.replace(b'"slug"', b'"notes": "SOME-NEW-FIELD-WITH-TEXT", "slug"'))

    result = over(app, with_more).result("list_topics")
    assert "SOME-NEW-FIELD-WITH-TEXT" not in repr(result) and result.data["topics"][0]["slug"] == "rag"
    assert not any(text in repr(result) for text in FULL_TEXT)


def test_list_topics_says_what_the_slugs_are_for_and_that_nothing_deletes_a_topic(app):
    said = described(app, "list_topics")
    for claim in ("A topic or subtopic that no set is under is listed too", "nothing deletes one, and its slug keeps its name",
                  "call this before move_quiz", "reuse a slug from it rather than make a near-duplicate",
                  "the same subtopic slug under two topics is two subtopics", "Admins only"):
        assert claim in said, claim


# ── move_quiz: where the set goes ──────────────────────────────────────────

def test_move_quiz_moves_a_set_under_a_new_topic_and_a_new_subtopic_and_says_where_it_is_now(app):
    set_id = app.edge.seed(plain())
    revision = app.call("get_quiz", set_id=set_id)["revision"]
    result = app.result("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=revision)
    assert result.data == {
        "id": set_id, "name": "Log replication · Set 1", "name_was": "Embeddings and vector space · Set 1",
        "topic": "Raft", "topic_slug": "raft", "topic_was": "RAG",
        "subtopic": "Log replication", "subtopic_slug": "logs", "subtopic_was": "Embeddings and vector space",
        "seq": 1, "seq_was": 1, "moved": True, "topic_created": True, "subtopic_created": True,
        "status": "draft", "visibility": "private", "reveal_answers": True, "question_count": 3,
        "signed_out_visitors_see": "nothing", "revision": revision + 1}
    assert set(result.data) == MOVED and not any(text in repr(result) for text in FULL_TEXT)
    now = held(app, set_id)
    assert (now["topic"], now["topic_slug"], now["subtopic"], now["subtopic_slug"]) == ("Raft", "raft", "Log replication", "logs")
    assert (now["revision"], now["seq"], now["name"]) == (revision + 1, 1, "Log replication · Set 1")
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/topic", {"topic": RAFT, "subtopic": LOGS, "revision": revision})]
    assert app.call("get_quiz", set_id=set_id)["revision"] == result.data["revision"]  # the revision returned is the set's own


def test_an_existing_topic_and_subtopic_are_reused_and_keep_the_apps_names_and_the_result_says_so(app):
    app.edge.seed(plain(topic=RAFT, subtopic=LOGS))
    set_id = app.edge.seed()
    before = slugs(app)
    moved = app.call("move_quiz", set_id=set_id, topic={"slug": "raft", "name": "Raft, respelled"},
                     subtopic={"slug": "logs", "name": "Logs, respelled"}, revision=1)
    assert (moved["topic"], moved["subtopic"], moved["topic_created"], moved["subtopic_created"]) == ("Raft", "Log replication", False, False)
    assert moved["names_kept"] == [
        "the topic 'raft' already existed and keeps its name 'Raft'; the name given ('Raft, respelled') was not used",
        "the subtopic 'logs' already existed and keeps its name 'Log replication'; the name given ('Logs, respelled') was not used"]
    assert slugs(app) == before and [t["name"] for t in topics(app)] == ["Raft", "RAG"]  # in the order they were made
    assert (held(app, set_id)["topic"], held(app, set_id)["subtopic"]) == ("Raft", "Log replication")


def test_names_kept_is_left_out_when_the_names_given_are_the_apps_or_were_used(app):
    app.edge.seed(plain(topic=RAFT, subtopic=LOGS))
    set_id = app.edge.seed()
    same = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=1)
    new = app.call("move_quiz", set_id=set_id, topic={"slug": "paxos", "name": " Paxos "}, subtopic=None, revision=2)
    assert "names_kept" not in same and "names_kept" not in new
    assert (new["topic"], new["topic_created"], new["subtopic"], new["subtopic_slug"]) == ("Paxos", True, None, None)


def test_a_new_subtopic_under_an_existing_topic_and_an_existing_one_under_its_own_topic(app):
    there = app.edge.seed(plain(subtopic={"slug": "chunking", "name": "Chunking"}))
    set_id = app.edge.seed()
    new = app.call("move_quiz", set_id=set_id, topic=RAG, subtopic={"slug": "reranking", "name": "Re-ranking"}, revision=1)
    assert (new["topic"], new["subtopic"], new["topic_created"], new["subtopic_created"], new["seq"]) == ("RAG", "Re-ranking", False, True, 1)
    old = app.call("move_quiz", set_id=set_id, topic=RAG, subtopic={"slug": "chunking", "name": "Chunking"}, revision=2)
    assert (old["subtopic"], old["subtopic_was"], old["subtopic_created"], old["seq"]) == ("Chunking", "Re-ranking", False, 2)
    assert slugs(app) == {"rag": ["chunking", "embeddings", "reranking"]} and held(app, there)["seq"] == 1


def test_subtopic_null_makes_it_a_whole_topic_set_and_a_whole_topic_set_can_be_given_a_subtopic(app):
    set_id = app.edge.seed(plain())
    whole = app.call("move_quiz", set_id=set_id, topic=RAG, subtopic=None, revision=1)
    assert (whole["topic"], whole["subtopic"], whole["subtopic_slug"], whole["name"], whole["name_was"]) == (
        "RAG", None, None, "Set 1", "Embeddings and vector space · Set 1")
    assert (whole["moved"], whole["topic_created"], whole["subtopic_created"]) == (True, False, False)
    assert held(app, set_id)["subtopic"] is None
    back = app.call("move_quiz", set_id=set_id, topic=RAG, subtopic=EMBEDDINGS, revision=2)
    assert (back["subtopic"], back["subtopic_was"], back["subtopic_created"]) == ("Embeddings and vector space", None, False)


def test_the_same_subtopic_slug_under_another_topic_is_another_subtopic(app):
    set_id = app.edge.seed()
    moved = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic={"slug": "embeddings", "name": "Embeddings, in Raft"}, revision=1)
    assert (moved["subtopic"], moved["subtopic_created"]) == ("Embeddings, in Raft", True) and "names_kept" not in moved
    assert slugs(app) == {"rag": ["embeddings"], "raft": ["embeddings"]}


def test_a_set_with_a_title_keeps_its_name_and_a_move_changes_nothing_else_of_it(app):
    set_id = app.edge.seed(publish=True)  # titled "Embeddings, synthetic"
    before = held(app, set_id)
    moved = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=before["revision"])
    assert (moved["name"], moved["name_was"], moved["status"], moved["visibility"]) == (
        "Embeddings, synthetic", "Embeddings, synthetic", "published", "private")
    now = held(app, set_id)
    changed = {name for name in before if before[name] != now[name]}
    assert changed == {"topic", "topic_slug", "subtopic", "subtopic_slug", "revision"}
    assert now["questions"] == before["questions"]


# ── move_quiz: the number ──────────────────────────────────────────────────

def test_the_set_takes_the_next_free_number_where_it_lands_and_a_gap_there_is_not_filled(app):
    there = [app.edge.seed(plain(topic=RAFT, subtopic=LOGS)) for _ in range(3)]
    app.edge.as_user("DELETE", f"/admin/sets/{there[1]}", status=204)  # raft › logs now holds Set 1 and Set 3
    set_id = app.edge.seed(plain())
    moved = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=1)
    assert (moved["seq"], moved["seq_was"], moved["name"]) == (4, 1, "Log replication · Set 4")
    assert [held(app, n)["seq"] for n in (there[0], there[2])] == [1, 3]


def test_the_number_is_counted_among_sets_of_the_same_difficulty_and_style(app):
    for _ in range(2):
        app.edge.seed(plain(topic=RAFT, subtopic=LOGS, difficulty="hard"))
    app.edge.seed(plain(topic=RAFT, subtopic=None))
    easy = app.edge.seed(plain())
    hard = app.edge.seed(plain(difficulty="hard"))
    assert app.call("move_quiz", set_id=easy, topic=RAFT, subtopic=LOGS, revision=1)["seq"] == 1
    moved = app.call("move_quiz", set_id=hard, topic=RAFT, subtopic=LOGS, revision=1)
    assert (moved["seq"], moved["name"]) == (3, "Log replication · Hard · Set 3")


def test_the_sets_left_behind_are_not_renumbered_and_the_topic_left_empty_stays(app):
    first, second, third = (app.edge.seed(plain()) for _ in range(3))
    app.call("move_quiz", set_id=second, topic=RAFT, subtopic=None, revision=1)
    assert [(held(app, n)["seq"], held(app, n)["name"]) for n in (first, third)] == [
        (1, "Embeddings and vector space · Set 1"), (3, "Embeddings and vector space · Set 3")]
    for n in (first, third):
        app.call("move_quiz", set_id=n, topic=RAFT, subtopic=None, revision=1)
    assert slugs(app) == {"rag": ["embeddings"], "raft": []}
    assert [(t["slug"], t["name"], t["set_count"]) for t in topics(app)] == [("rag", "RAG", 0), ("raft", "Raft", 3)]


# ── move_quiz: to where the set already is ─────────────────────────────────

def test_a_move_to_where_the_set_already_is_changes_nothing_but_its_revision_and_says_so(app):
    first, second = app.edge.seed(plain()), app.edge.seed(plain())
    before = held(app, second)
    stayed = app.call("move_quiz", set_id=second, topic={"slug": "rag", "name": "another spelling"}, subtopic=EMBEDDINGS, revision=1)
    assert (stayed["moved"], stayed["topic_created"], stayed["subtopic_created"]) == (False, False, False)
    assert (stayed["seq"], stayed["seq_was"], stayed["name"], stayed["name_was"]) == (
        2, 2, "Embeddings and vector space · Set 2", "Embeddings and vector space · Set 2")
    assert (stayed["topic"], stayed["topic_was"], stayed["revision"]) == ("RAG", "RAG", 2)
    assert stayed["names_kept"] == ["the topic 'rag' already existed and keeps its name 'RAG'; the name given "
                                    "('another spelling') was not used"]
    assert held(app, second) == {**before, "revision": 2} and held(app, first)["revision"] == 1
    assert len(app.edge.bodies) == 1  # it is sent, and the app decides


# ── move_quiz: the revision ────────────────────────────────────────────────

def unchanged(app: App, set_id: int, since: dict, places: dict) -> bool:
    return held(app, set_id) == since and slugs(app) == places


def test_a_revision_that_is_behind_moves_nothing_and_says_to_read_the_set_again(app):
    set_id = app.edge.seed()
    read = app.call("get_quiz", set_id=set_id)["revision"]
    app.edge.as_user("PUT", f"/admin/sets/{set_id}", {**synthetic(title="Edited on the web page meanwhile"), "revision": read})
    before, places = held(app, set_id), slugs(app)
    with pytest.raises(ToolError) as refused:
        app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=read)
    assert str(refused.value) == (
        f"this set has changed since revision {read} of it was read (it is now at revision {read + 1}), so nothing was "
        "changed. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert app.edge.bodies == [] and unchanged(app, set_id, before, places)  # no write was even sent
    again = app.call("get_quiz", set_id=set_id)
    assert app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=again["revision"])["revision"] == again["revision"] + 1


def test_a_write_that_lands_between_the_tools_read_and_its_move_is_caught_by_the_app_and_no_topic_is_made(app):
    """The tool reads the set and finds it at the revision sent; someone saves before the move arrives.
    The app's own check, made in the move, refuses it: 409, and neither the move nor the new topic is written."""
    set_id = app.edge.seed()
    app.edge.meanwhile.append(lambda: app.edge.as_user("POST", f"/admin/sets/{set_id}/archive", {"revision": 1}))
    with pytest.raises(ToolError) as refused:
        app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=1)
    assert str(refused.value) == (
        "this set has changed since revision 1 of it was read, so nothing was saved; read the set again and redo the "
        "change. Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check that "
        "the change is still wanted, and send the revision get_quiz shows.")
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/topic", {"topic": RAFT, "subtopic": LOGS, "revision": 1})]
    now = held(app, set_id)
    assert (now["status"], now["topic"], now["subtopic"], now["revision"]) == ("archived", "RAG", "Embeddings and vector space", 2)
    assert slugs(app) == {"rag": ["embeddings"]}


def test_a_revision_the_set_has_not_reached_moves_nothing(app):
    set_id = app.edge.seed()
    before, places = held(app, set_id), slugs(app)
    with pytest.raises(ToolError, match=f"set {set_id} is at revision 1, not 7: nothing was changed. Send the revision get_quiz shows."):
        app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=7)
    assert app.edge.bodies == [] and unchanged(app, set_id, before, places)


def test_a_move_needs_a_revision_a_set_that_is_there_and_both_places_said(app):
    set_id = app.edge.seed()
    before, places = held(app, set_id), slugs(app)
    with pytest.raises(ToolError):
        app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS)  # no revision: the tool takes no unchecked write
    for revision in (0, -1, None, 1.5, 1.0, "1", "one", True):  # true and "1" are not read as 1
        with pytest.raises(ToolError):
            app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=revision)
    with pytest.raises(ToolError, match="subtopic"):
        app.call("move_quiz", set_id=set_id, topic=RAFT, revision=1)  # left out is not "none": it has to be said
    with pytest.raises(ToolError, match="topic"):
        app.call("move_quiz", set_id=set_id, subtopic=None, revision=1)
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        app.call("move_quiz", set_id=99, topic=RAFT, subtopic=LOGS, revision=1)
    assert app.edge.bodies == [] and unchanged(app, set_id, before, places)


def test_an_app_that_sends_no_revision_is_not_moved_in_unchecked(app):
    set_id = app.edge.seed()
    app.edge.withheld = {"revision"}
    with pytest.raises(ToolError, match=f"did not say which revision set {set_id} is at.*nothing was changed"):
        app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=1)
    app.edge.withheld = set()
    assert app.edge.bodies == [] and held(app, set_id)["topic"] == "RAG"


# ── move_quiz: what is refused before anything is sent ─────────────────────

@pytest.mark.parametrize("topic,subtopic,reason", [
    ({"slug": "Raft", "name": "Raft"}, None, "topic slug must be lowercase letters, digits and hyphens"),
    ({"slug": "raft consensus", "name": "Raft"}, None, "topic slug must be lowercase letters, digits and hyphens"),
    ({"slug": "raft_consensus", "name": "Raft"}, None, "topic slug must be lowercase letters, digits and hyphens"),
    ({"slug": "", "name": "Raft"}, None, "topic slug must be lowercase letters, digits and hyphens"),
    ({"slug": "../evaluators", "name": "Raft"}, None, "topic slug must be lowercase letters, digits and hyphens"),
    ({"slug": "raft", "name": "   "}, None, "topic name must not be empty"),
    (RAFT, {"slug": "logs-", "name": "Logs"}, "subtopic slug must be lowercase letters, digits and hyphens"),
    (RAFT, {"slug": "logs", "name": ""}, "subtopic name must not be empty"),
    ({"slug": "A", "name": ""}, {"slug": "B", "name": ""},
     "topic slug must be lowercase letters, digits and hyphens; topic name must not be empty; subtopic slug must be "
     "lowercase letters, digits and hyphens; subtopic name must not be empty"),
])
def test_a_place_that_is_not_one_is_refused_with_the_apps_own_words_before_any_request(app, topic, subtopic, reason):
    set_id = app.edge.seed()
    with pytest.raises(ToolError) as refused:
        app.call("move_quiz", set_id=set_id, topic=topic, subtopic=subtopic, revision=1)
    assert str(refused.value) == (
        f"that is not somewhere a set can be moved to, so nothing was sent: {reason}. A slug is lowercase letters and "
        "digits, in words joined by single hyphens (e.g. 'vector-search'); list_topics shows the slugs there are.")
    assert app.edge.requests == [] and app.cloudflared.calls == []  # no request, no sign-in
    # What the app itself answers to the same place: the tool's reason is the app's.
    answered = app.edge.as_user("POST", f"/admin/sets/{set_id}/topic", {"topic": topic, "subtopic": subtopic, "revision": 1}, status=422)
    assert answered == {"error": reason}


@pytest.mark.parametrize("topic,subtopic", [
    ("raft", None), (["raft", "Raft"], None), (None, None), ({"slug": "raft"}, None), ({"name": "Raft"}, None),
    ({"slug": 7, "name": "Raft"}, None), ({"slug": "raft", "name": None}, None),
    ({"slug": "raft", "name": "Raft", "position": 1}, None), (RAFT, "logs"), (RAFT, {"slug": "logs"}),
    (RAFT, {"slug": "logs", "name": "Logs", "description": "a field a place does not have"}), (RAFT, False),
])
def test_a_topic_or_subtopic_that_is_not_a_slug_and_a_name_is_refused_before_any_request(app, topic, subtopic):
    set_id = app.edge.seed()
    with pytest.raises(ToolError):
        app.call("move_quiz", set_id=set_id, topic=topic, subtopic=subtopic, revision=1)
    assert app.edge.requests == [] and app.cloudflared.calls == []


def test_a_name_is_sent_trimmed_as_the_app_would_store_it(app):
    set_id = app.edge.seed()
    moved = app.call("move_quiz", set_id=set_id, topic={"slug": "raft", "name": "  Raft "}, subtopic={"slug": "logs", "name": "\tLogs\n"}, revision=1)
    assert app.edge.bodies[0][2] == {"topic": RAFT, "subtopic": {"slug": "logs", "name": "Logs"}, "revision": 1}
    assert (moved["topic"], moved["subtopic"]) == ("Raft", "Logs") and "names_kept" not in moved


# ── move_quiz: attempts, solvers and visitors ──────────────────────────────

def test_attempts_keep_the_topic_subtopic_and_name_they_were_started_under(app):
    set_id = app.edge.seed(sample_import(), publish=True)
    start = f"/sets/{set_id}/attempts"
    done = app.edge.as_user("POST", start, who=SOLVER, status=201)["attempt"]["id"]
    app.edge.as_user("POST", f"/attempts/{done}/submit", who=SOLVER)
    open_ = app.edge.as_user("POST", start, who="another@example.com", status=201)["attempt"]["id"]
    rows = lambda: app.edge.db._conn.execute("SELECT * FROM attempts ORDER BY id").fetchall()  # noqa: E731
    papers = lambda: app.edge.db._conn.execute("SELECT * FROM attempt_questions ORDER BY id").fetchall()  # noqa: E731
    rows_before, papers_before = [tuple(r) for r in rows()], [tuple(r) for r in papers()]
    results_before = app.edge.as_user("GET", f"/attempts/{done}/results", who=SOLVER)

    moved = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=held(app, set_id)["revision"])
    assert (moved["topic"], moved["subtopic"], moved["name"]) == ("Raft", "Log replication", "Log replication · Set 1")

    assert [tuple(r) for r in rows()] == rows_before and [tuple(r) for r in papers()] == papers_before
    assert app.edge.as_user("GET", f"/attempts/{done}/results", who=SOLVER) == results_before
    assert results_before["set"]["topic"] == "RAG"
    session = app.edge.as_user("GET", f"/attempts/{open_}", who="another@example.com")
    assert session["set"] == {"name": "Embeddings and vector space · Set 1", "topic": "RAG", "subtopic": "Embeddings and vector space"}
    [past] = app.edge.as_user("GET", "/attempts", who=SOLVER)["attempts"]
    assert (past["topic"], past["name"]) == ("RAG", "Embeddings and vector space · Set 1")
    # An attempt started after the move is under the new names; the old one is as it was.
    later = app.edge.as_user("POST", start, who=SOLVER, status=201)
    assert later["set"] == {"name": "Log replication · Set 1", "topic": "Raft", "subtopic": "Log replication"}
    assert held(app, set_id)["attempt_count"] == 3


def test_a_published_public_set_is_listed_under_its_new_topic_for_solvers_and_visitors(app):
    import asyncio
    set_id = app.edge.seed(sample_import(), publish=True)  # public
    moved = app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=None, revision=held(app, set_id)["revision"])
    assert moved["signed_out_visitors_see"].startswith("every question with its answer key")
    for catalogue in (app.edge.as_user("GET", "/topics", who=SOLVER),
                      asyncio.run(app.edge.api.handle("GET", "/quiz/api/public/topics", None, None))[1]):
        assert [(t["name"], [c["id"] for g in t["groups"] for c in g["sets"]]) for t in catalogue["topics"]] == [("Raft", [set_id])]


def test_move_quiz_works_before_the_guide_has_been_called_because_it_puts_no_quiz_content_in(app):
    assert "move_quiz" not in GUIDE_FIRST and "list_topics" not in GUIDE_FIRST
    set_id = app.edge.seed()
    assert app.call("move_quiz", set_id=set_id, topic=RAFT, subtopic=None, revision=1)["moved"] is True


# ── move_quiz: who, and what the answer settles ────────────────────────────

def test_someone_who_is_not_an_admin_moves_nothing_and_lists_no_topic(app):
    set_id = app.edge.seed()
    before, places = held(app, set_id), slugs(app)
    app.edge.who = SOLVER
    for tool, arguments in (("move_quiz", {"set_id": set_id, "topic": RAFT, "subtopic": LOGS, "revision": 1}),
                            ("list_topics", {})):
        with pytest.raises(ToolError, match="not one of its admins"):
            app.call(tool, **arguments)
    assert app.edge.bodies == [] and unchanged(app, set_id, before, places)
    # Past the tool's own read, the app refuses the move itself too.
    with pytest.raises(ApiError) as refused:
        client.move_set(app.api, set_id, RAFT, LOGS, 1)
    assert (refused.value.status, refused.value.message) == (403, "admin only")
    assert unchanged(app, set_id, before, places)


def test_a_move_that_gets_no_answer_says_it_may_have_landed_and_what_to_check(app):
    set_id = app.edge.seed()
    real = app.edge.send

    def writes_get_no_answer(method, url, headers, body=None):
        if method != "GET":
            raise NoAnswer(0, "could not reach quiz.test: timed out")
        return real(method, url, headers, body)

    with pytest.raises(ToolError) as failure:
        over(app, writes_get_no_answer).call("move_quiz", set_id=set_id, topic=RAFT, subtopic=LOGS, revision=1)
    assert str(failure.value) == f"could not reach quiz.test: timed out. {UNSURE}"


def test_an_app_older_than_these_tools_is_said_to_be_so_for_both_tools(app):
    """A backend from before this step answers the two addresses as it answers any it does not know."""
    set_id = app.edge.seed()
    real = app.edge.send

    def older(method, url, headers, body=None):
        if url.endswith("/topic") or url.endswith("/admin/topics"):
            return Response(404, b'{"error": "not found"}')
        return real(method, url, headers, body)

    over(app, older)
    for tool, arguments in (("list_topics", {}), ("move_quiz", {"set_id": set_id, "topic": RAFT, "subtopic": LOGS, "revision": 1})):
        with pytest.raises(ToolError) as refused:
            app.call(tool, **arguments)
        assert str(refused.value) == ("the quiz app does not know this request, so nothing was changed: the app is older "
                                      "than these tools and cannot do this yet.")
    assert held(app, set_id)["topic"] == "RAG"
    with pytest.raises(ToolError, match=r"quiz set not found \(list_quizzes shows the sets there are\)"):
        app.call("get_quiz", set_id=99)  # a set that is not there is still said to be that


def test_move_quiz_says_to_list_the_topics_first_and_what_a_new_slug_does(app):
    said = described(app, "move_quiz")
    for claim in ("Call list_topics first and reuse a slug it shows",
                  "a slug the app does not have creates a new topic or subtopic, which nothing can delete or rename afterwards",
                  "never make a near-duplicate of one that exists", "create one only when the person asked for a new one",
                  "A slug the app has keeps the app's name for it, whatever name is given",
                  "the same subtopic slug under another topic is another subtopic",
                  "The set takes the next free number", "the sets it leaves are not renumbered",
                  "a topic or subtopic left with no set stays",
                  "Attempts already started or finished keep the topic, subtopic and name they were started under",
                  "Moving a set to where it already is changes nothing but its revision",
                  "if the set has changed since, nothing is changed and the answer says to read it again", "Admins only"):
        assert claim in said, claim
    schema = next(t.input_schema for t in listed(app) if t.name == "move_quiz")
    assert schema["required"] == ["set_id", "topic", "subtopic", "revision"]
    assert "null for no subtopic" in schema["properties"]["subtopic"]["description"]


# ── under the tools: the client ────────────────────────────────────────────

def test_the_client_sends_a_move_as_the_app_takes_it_and_answers_with_what_the_app_said(app):
    set_id = app.edge.seed()
    assert client.move_set(app.api, set_id, RAFT, None, 1) == {
        "id": set_id, "name": "Embeddings, synthetic", "revision": 2, "topic": "Raft", "topic_slug": "raft",
        "subtopic": None, "subtopic_slug": None, "seq": 1, "moved": True, "topic_created": True, "subtopic_created": False}
    assert app.edge.bodies == [("POST", f"/admin/sets/{set_id}/topic", {"topic": RAFT, "subtopic": None, "revision": 1})]
    assert client.list_topics(app.api) == topics(app)
    with pytest.raises(ApiError) as refused:
        client.move_set(app.api, set_id, RAG, EMBEDDINGS, 1)
    assert (refused.value.status, refused.value.code) == (409, client.STALE) and UNSURE not in refused.value.message


@pytest.mark.parametrize("move", [
    lambda api: client.move_set(api, 1, "raft", None, 1), lambda api: client.move_set(api, 1, None, None, 1),
    lambda api: client.move_set(api, 1, {"slug": "raft"}, None, 1), lambda api: client.move_set(api, 1, {"slug": 1, "name": "Raft"}, None, 1),
    lambda api: client.move_set(api, 1, RAFT, "logs", 1), lambda api: client.move_set(api, 1, RAFT, {"name": "Logs"}, 1),
    lambda api: client.move_set(api, 1, RAFT, None, 0), lambda api: client.move_set(api, 1, RAFT, None, None),
    lambda api: client.move_set(api, 1, RAFT, None, True), lambda api: client.move_set(api, "1/../2", RAFT, None, 1),
    lambda api: client.move_set(api, 0, RAFT, None, 1),
])
def test_a_place_revision_or_id_that_is_not_one_never_becomes_a_request(app, move):
    app.edge.seed()
    with pytest.raises(ApiError) as refused:
        move(app.api)
    assert refused.value.status == 0 and app.edge.requests == [] and app.cloudflared.calls == []


def test_the_client_sends_only_a_slug_and_a_name_of_a_place(app):
    set_id = app.edge.seed()
    client.move_set(app.api, set_id, {**RAFT, "position": 3, "id": 1}, {**LOGS, "topic_id": 9}, 1)
    assert app.edge.bodies[0][2] == {"topic": RAFT, "subtopic": LOGS, "revision": 1}


def test_the_topic_of_a_set_cannot_be_read_from_the_address_a_move_is_sent_to(app):
    with pytest.raises(ApiError, match="is not something this server does"):
        client.call(app.api, "/admin/sets/1/topic")
    assert app.edge.requests == []
