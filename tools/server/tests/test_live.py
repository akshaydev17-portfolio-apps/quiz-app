"""The real thing, end to end: a real MCP client session, the server over stdio as a
harness runs it, the saved cloudflared sign-in, and the live app.

Opt-in, never in CI, and run by the owner:  QUIZ_MCP_LIVE=1 uv run pytest tests/test_live.py -s

The first test only reads. The second also writes, and only inside one envelope:
``live_guard`` refuses, before a call is made, any set that is not a private draft under
the topic "MCP live test", any file outside the run's temporary folder, any upload that
is not itself a private set under that topic, any change of visibility to anything but
private, any move to anywhere but the test topic itself with no subtopic, every edit in
place but the two below, every publish or archive, and every delete but that of a set
this run itself uploaded in order to delete it. So whatever the run touches is a private
draft under the test topic before and after, and the one set it deletes is one it made.
It prints counts, never a quiz's name or a question. It needs a saved sign-in and will
not start one: run ``cloudflared access login <app>/signin`` first.

What the second test writes to the live app:

- when the app has no test set, it uploads ``tests/fixtures/live-test-set.json`` with
  ``upload_quiz``: one private draft, titled "MCP live test (safe to delete)". A later
  run finds that set and uploads nothing, so runs do not pile up sets;
- it sets that draft's visibility to ``private``, which it already is: the set reads the
  same afterwards and its revision is one higher. It then sends the older revision once
  more and requires the refusal;
- it moves that draft, with ``move_quiz``, to the test topic with no subtopic, which is
  where it already is: no topic or subtopic is made, the set keeps its number, and its
  revision is one higher again. It then sends the older revision once more and requires
  the refusal. It does this only after ``list_topics`` and ``get_quiz`` have shown that
  the set is there; otherwise it says so and moves nothing. A move to anywhere else is
  tested offline only, because it would leave a topic or subtopic the app cannot remove;
- it sets that draft's time limit, with ``set_time_limit``, to the limit it already has,
  and the correct options of its first choice question, with ``set_correct_options``, to
  the ones that are already correct: the set reads the same afterwards, its revision is
  two higher and that question has a new version. It then sends that question's older
  version once more and requires the refusal. These are the two kinds of save an edit in
  place makes (one checked by the set's revision, one by a question's version); the other
  seven edit tools send the same request and are tested offline only;
- it uploads a second private draft under the test topic, a copy of the fixture under a
  title made for this run alone, and deletes it with ``delete_quiz``: first under a name
  that is not exactly its own, which has to be refused with the set still there and no
  file written, then under its own, after which the export is in the run's folder and
  the app has the sets it had before. This is the only delete the run sends, and the
  only thing the guard lets it delete is a set this run uploaded for that. If the run
  stops between that upload and the delete, that draft stays: delete it on the admin
  page, or with ``delete_quiz``.

It never publishes or archives: ``set_status`` is tested offline only. Nothing here
deletes the test set the run keeps from one run to the next; delete it whenever you
like. The app has no way to remove a topic, so the topic "MCP live test" stays (unseen:
the quiz list is built from published sets) after the set is deleted.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from quiz_tools_mcp.server import APP_URL, sign_in_url
from live_guard import HOME, TOPIC, guarded, own_sets
from test_tools import TOOLS

pytestmark = pytest.mark.skipif(os.environ.get("QUIZ_MCP_LIVE") != "1", reason="live run: set QUIZ_MCP_LIVE=1")

PROJECT = Path(__file__).resolve().parents[1]
FIXTURE = PROJECT / "tests" / "fixtures" / "live-test-set.json"


def report(line: str) -> None:
    # Printed, not captured through a fixture: the stdio client hands the real stderr to the server (run with -s).
    print(f"PASS | {line}", flush=True)


def unchanged(listed: dict) -> list:
    """What the run must leave as it was, for every set of the app."""
    return sorted((q["id"], q["name"], q["status"], q["visibility"], q["question_count"]) for q in listed["quizzes"])


def needs_a_saved_sign_in() -> None:
    saved = subprocess.run(["cloudflared", "access", "token", f"-app={sign_in_url(APP_URL)}"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    if saved.returncode != 0:
        pytest.fail(f"no saved sign-in: run `cloudflared access login {sign_in_url(APP_URL)}` once, then run this again",
                    pytrace=False)


async def live_run(folder: Path, with_a_set: bool, env: dict[str, str] | None = None) -> None:
    """Runs the tools against the live app: the reads, and with ``with_a_set`` the writes the guard
    lets through, on the test's own set. ``env`` is the server's environment: the offline rehearsal
    (test_stdio.py) points it at a stand-in app."""
    transport = StdioTransport(command=sys.executable, args=["-m", "quiz_tools_mcp"], cwd=str(PROJECT),
                               env=env or {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]})
    allowed: set[int] = set()
    disposable: set[int] = set()  # what this run uploaded in order to delete it: the only sets it may delete

    async with Client(transport) as mcp:
        async def ok(tool: str, **arguments):
            result = await mcp.call_tool(tool, guarded(tool, arguments, allowed, folder, disposable), raise_on_error=False)
            assert not result.is_error, f"{tool}: {result.content[0].text}"
            return result.data

        async def refused(tool: str, **arguments) -> str:
            result = await mcp.call_tool(tool, guarded(tool, arguments, allowed, folder, disposable), raise_on_error=False)
            assert result.is_error, f"{tool} was not refused"
            return result.content[0].text

        tools = {t.name for t in await mcp.list_tools()}
        assert tools == TOOLS
        report(f"connected over stdio: {len(tools)} tools, protocol {mcp.protocol_version}")

        guide = await ok("quiz_authoring_guide")
        assert "13. **Sprinkle the written questions in.**" in guide
        report(f"quiz_authoring_guide: the guide to writing a quiz, {len(guide)} characters")

        me = await ok("whoami")
        assert me["is_admin"] is True, "the signed-in account is not an admin of the quiz app"
        report("whoami: signed in through cloudflared, as an admin")

        before = await ok("list_quizzes")
        assert before["shown"] == before["total"] == len(before["quizzes"])
        drafts = await ok("list_quizzes", status="draft")
        assert all(q["status"] == "draft" for q in drafts["quizzes"]) and drafts["total"] == before["total"]
        report(f"list_quizzes: {before['total']} sets, {drafts['shown']} of them drafts")

        topics = await ok("list_topics")
        assert topics["total"] == len(topics["topics"]) and len({t["slug"] for t in topics["topics"]}) == topics["total"]
        assert {q["topic"] for q in before["quizzes"]} <= {t["name"] for t in topics["topics"]}  # every set's topic is listed
        assert sum(t["set_count"] for t in topics["topics"]) == before["total"]
        assert all(t["set_count"] >= sum(s["set_count"] for s in t["subtopics"]) for t in topics["topics"])
        report(f"list_topics: {topics['total']} topics and {sum(len(t['subtopics']) for t in topics['topics'])} subtopics, "
               f"holding the {before['total']} sets between them")

        if not with_a_set:
            return
        copy = folder / "fixture.json"
        copy.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
        allowed |= own_sets(before)
        made: list = []
        if not allowed:
            new = await ok("upload_quiz", path=str(copy))
            assert (new["topic"], new["status"], new["visibility"]) == (TOPIC, "draft", "private")
            assert new["signed_out_visitors_see"] == "nothing" and new["revision"] >= 1
            listed = await ok("list_quizzes")
            assert new["id"] in own_sets(listed) and listed["total"] == before["total"] + 1
            made = [q for q in listed["quizzes"] if q["id"] == new["id"]]
            allowed.add(new["id"])
            report(f"upload_quiz: no test set on the app, so the fixture was uploaded as a private draft of "
                   f"{new['question_count']} questions")
        else:
            report(f"upload_quiz: not called, the app already has {len(allowed)} test set(s)")
        set_id = min(allowed)
        quiz = await ok("get_quiz", set_id=set_id)
        assert (quiz["topic"], quiz["status"], quiz["visibility"]) == (TOPIC, "draft", "private")
        assert len(quiz["outline"]) == quiz["question_count"] >= 1
        assert all(len(row["prompt_start"]) <= 81 for row in quiz["outline"])
        report(f"get_quiz: a test set of {quiz['question_count']} questions, as settings and an outline")

        for position in sorted({1, quiz["question_count"]}):
            got = await ok("get_question", set_id=set_id, position=position)
            assert (got["position"], got["of"]) == (position, quiz["question_count"])
            assert got["question"]["type"] == quiz["outline"][position - 1]["kind"] and got["question"]["prompt"]
        report("get_question: the first and the last question, each in full")

        out = folder / "live-export.json"
        exported = await ok("export_quiz", set_id=set_id, path=str(out))
        file = json.loads(out.read_text(encoding="utf-8"))
        assert exported["questions"] == len(file["questions"]) == quiz["question_count"]
        assert file["topic"]["name"] == TOPIC and out.stat().st_mode & 0o077 == 0
        report(f"export_quiz: {exported['questions']} questions written to a file of {exported['bytes']} bytes")

        checked = await ok("validate_quiz", path=str(out))
        sends_slugs = file["topic"]["slug"] is not None  # an app older than this server's own backend does not
        assert checked["valid"] is exported["upload_ready"] is sends_slugs
        if not sends_slugs:
            assert checked["errors"] == exported["before_upload"] and all("slug" in e for e in checked["errors"])
        assert (await ok("validate_quiz", path=str(copy)))["valid"] is True
        verdict = "is a file the app would accept" if sends_slugs else "needs only its slugs, which this older app does not send"
        report(f"validate_quiz: the export {verdict}; the fixture file is valid")

        # The two edits in place the guard lets through, each to what the set already holds: a save checked
        # by the set's revision, and a save of one question checked by that question's version.
        held = await ok("get_quiz", set_id=set_id)
        timed = await ok("set_time_limit", set_id=set_id, minutes=held["time_limit_minutes"], revision=held["revision"])
        assert timed["time_limit_minutes"] == timed["time_limit_minutes_was"] == held["time_limit_minutes"]
        assert timed["revision"] == held["revision"] + 1 and (timed["status"], timed["visibility"]) == ("draft", "private")
        choice = next((row["position"] for row in held["outline"] if row["kind"] == "choice"), None)
        if choice is None:
            report("set_time_limit: the test set kept its time limit at a new revision; set_correct_options: not "
                   "called, the test set has no choice question")
        else:
            got = await ok("get_question", set_id=set_id, position=choice)
            correct = [n for n, option in enumerate(got["question"]["options"], start=1) if option["correct"]]
            keyed = await ok("set_correct_options", set_id=set_id, position=choice, version=got["version"], correct=correct)
            assert keyed["question"] == keyed["question_was"] and keyed["correct_count_spread"] == keyed["correct_count_spread_was"]
            assert keyed["version"] == keyed["revision"] == timed["revision"] + 1 and keyed["version_was"] == got["version"]
            again = await refused("set_correct_options", set_id=set_id, position=choice, version=got["version"], correct=correct)
            assert f"has changed since version {got['version']} of it was read" in again and "nothing was changed" in again
            same = await ok("get_question", set_id=set_id, position=choice)
            assert same["question"] == got["question"] and same["version"] == keyed["version"]
            report("set_time_limit and set_correct_options: the test set kept its time limit and its answer key, at a "
                   "new revision and a new version of that question, and the older version was refused")

        # The one change the guard lets through: private, which the set already is. Its revision goes up.
        read = (await ok("get_quiz", set_id=set_id))["revision"]
        kept = await ok("set_visibility", set_id=set_id, visibility="private", revision=read)
        assert (kept["visibility"], kept["visibility_was"], kept["status"]) == ("private", "private", "draft")
        assert kept["revision"] == read + 1 and kept["signed_out_visitors_see"] == "nothing"
        again = await refused("set_visibility", set_id=set_id, visibility="private", revision=read)
        assert f"this set has changed since revision {read} of it was read" in again and "nothing was changed" in again
        assert (await ok("get_quiz", set_id=set_id))["revision"] == read + 1
        report("set_visibility: the test set kept private at a new revision, and the older revision was refused")

        # The one move the guard lets through: to where the set already is. Nothing is made; its revision goes up.
        now = await ok("get_quiz", set_id=set_id)
        topics_then = await ok("list_topics")
        home = [t for t in topics_then["topics"] if t["slug"] == HOME["slug"]]
        if (now["topic"], now["subtopic"]) == (TOPIC, None) and [t["name"] for t in home] == [TOPIC]:
            stayed = await ok("move_quiz", set_id=set_id, topic=HOME, subtopic=None, revision=now["revision"])
            assert (stayed["moved"], stayed["topic_created"], stayed["subtopic_created"]) == (False, False, False)
            assert (stayed["topic"], stayed["topic_slug"], stayed["subtopic"]) == (TOPIC, HOME["slug"], None)
            assert (stayed["name"], stayed["seq"]) == (stayed["name_was"], stayed["seq_was"]) == (now["name"], now["seq"])
            assert stayed["revision"] == now["revision"] + 1 and (stayed["status"], stayed["visibility"]) == ("draft", "private")
            again = await refused("move_quiz", set_id=set_id, topic=HOME, subtopic=None, revision=now["revision"])
            assert f"this set has changed since revision {now['revision']} of it was read" in again and "nothing was changed" in again
            assert await ok("list_topics") == topics_then, "the move made or changed a topic or subtopic"
            report("move_quiz: the test set moved to where it already is, so nothing was made and it kept its number, "
                   "at a new revision; the older revision was refused")
        else:
            report("move_quiz: not called, the test set is not directly under the test topic's own slug")

        # The one delete: of a second private draft this run uploads for it, under a title no other set has,
        # so that the name this run confirms with fits nothing else the app holds.
        title = f"MCP live test: uploaded to be deleted ({secrets.token_hex(4)})"
        spare = folder / "to-delete.json"
        spare.write_text(json.dumps({**json.loads(FIXTURE.read_text(encoding="utf-8")), "title": title}), encoding="utf-8")
        then = await ok("list_quizzes")
        extra = await ok("upload_quiz", path=str(spare))
        assert (extra["topic"], extra["status"], extra["visibility"], extra["name"]) == (TOPIC, "draft", "private", title)
        with_extra = await ok("list_quizzes")
        assert with_extra["total"] == then["total"] + 1 and extra["id"] in own_sets(with_extra) - allowed
        assert extra["id"] not in {q["id"] for q in then["quizzes"]}  # it was not on the app before this run made it
        allowed.add(extra["id"])
        disposable.add(extra["id"])
        doomed = await ok("get_quiz", set_id=extra["id"])
        assert (doomed["name"], doomed["attempt_count"], doomed["status"]) == (title, 0, "draft")
        export = folder / "deleted.json"
        wrong = await refused("delete_quiz", set_id=extra["id"], confirm_name=title.upper(), export_path=str(export),
                              revision=doomed["revision"])
        assert "is not the exact current name" in wrong and "nothing was deleted" in wrong and title not in wrong
        assert not export.exists() and (await ok("get_quiz", set_id=extra["id"]))["revision"] == doomed["revision"]
        gone = await ok("delete_quiz", set_id=extra["id"], confirm_name=title, export_path=str(export),
                        revision=doomed["revision"])
        assert (gone["deleted"], gone["id"], gone["name"], gone["attempts_unlinked"]) == (True, extra["id"], title, 0)
        allowed.discard(extra["id"])     # the app may give this id to another set now: the run forgets it
        disposable.discard(extra["id"])
        file = json.loads(export.read_text(encoding="utf-8"))
        assert file["title"] == title and len(file["questions"]) == gone["questions"] == extra["question_count"]
        assert file["topic"]["name"] == TOPIC and export.stat().st_mode & 0o077 == 0
        assert unchanged(await ok("list_quizzes")) == unchanged(then), "the delete left the app with other sets than before it"
        report(f"delete_quiz: a second private draft this run uploaded was refused under a name not exactly its own, "
               f"then deleted under its own after its export of {gone['questions']} questions was written; the app has "
               f"the {then['total']} sets it had before")

        after = await ok("list_quizzes")
        assert unchanged(after) == sorted(unchanged(before) + unchanged({"quizzes": made})), "a set changed while the live test ran"
        added = " and the one this run uploaded is a private draft" if made else ""
        report(f"nothing else changed: the {before['total']} sets that were there are as they were{added}")


def test_signing_in_and_listing_against_the_live_app():
    needs_a_saved_sign_in()
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(live_run(Path(folder), with_a_set=False))


def test_the_reads_and_the_guarded_writes_against_a_test_set_on_the_live_app():
    needs_a_saved_sign_in()
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(live_run(Path(folder), with_a_set=True))
