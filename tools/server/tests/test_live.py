"""The real thing, end to end: a real MCP client session, the server over stdio as a
harness runs it, the saved cloudflared sign-in, and the live app.

Opt-in, never in CI, and run by the owner:  QUIZ_MCP_LIVE=1 uv run pytest tests/test_live.py -s

It only reads. The server has no tool that changes the app and cannot send anything but
a ``GET``, and ``live_guard`` refuses, before a call is made, any set that is not a
private draft under the topic "MCP live test" and any file outside the run's temporary
folder. It prints counts, never a quiz's name or a question. It needs a saved sign-in
and will not start one: run ``cloudflared access login <app>/signin`` first.

The second test needs one such set to exist. To make it, import
``tests/fixtures/live-test-set.json`` on the app's admin page (it lands as a private
draft) and leave it unpublished. The app has no way to remove a topic, so the topic
"MCP live test" stays (unseen: the quiz list is built from published sets) after the
set is deleted.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from quiz_tools_mcp.server import APP_URL, sign_in_url
from live_guard import TOPIC, guarded, own_sets
from test_tools import TOOLS

pytestmark = pytest.mark.skipif(os.environ.get("QUIZ_MCP_LIVE") != "1", reason="live run: set QUIZ_MCP_LIVE=1")

PROJECT = Path(__file__).resolve().parents[1]
FIXTURE = PROJECT / "tests" / "fixtures" / "live-test-set.json"


def report(line: str) -> None:
    # Printed, not captured through a fixture: the stdio client hands the real stderr to the server (run with -s).
    print(f"PASS | {line}", flush=True)


def unchanged(listed: dict) -> list:
    """What a read must leave as it was, for every set of the app."""
    return sorted((q["id"], q["name"], q["status"], q["visibility"], q["question_count"]) for q in listed["quizzes"])


def needs_a_saved_sign_in() -> None:
    saved = subprocess.run(["cloudflared", "access", "token", f"-app={sign_in_url(APP_URL)}"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    if saved.returncode != 0:
        pytest.fail(f"no saved sign-in: run `cloudflared access login {sign_in_url(APP_URL)}` once, then run this again",
                    pytrace=False)


async def live_run(folder: Path, with_a_set: bool, env: dict[str, str] | None = None) -> str | None:
    """Runs the read tools against the live app; returns why the set tools were not run, if they were not.
    ``env`` is the server's environment: the offline rehearsal (test_stdio.py) points it at a stand-in app."""
    transport = StdioTransport(command=sys.executable, args=["-m", "quiz_tools_mcp"], cwd=str(PROJECT),
                               env=env or {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]})
    allowed: set[int] = set()

    async with Client(transport) as mcp:
        async def ok(tool: str, **arguments):
            result = await mcp.call_tool(tool, guarded(tool, arguments, allowed, folder), raise_on_error=False)
            assert not result.is_error, f"{tool}: {result.content[0].text}"
            return result.data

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

        if not with_a_set:
            return None
        allowed |= own_sets(before)
        if not allowed:
            return (f"no private draft under the topic '{TOPIC}' on the live app: import {FIXTURE} on the admin page "
                    "(it lands as a private draft), leave it unpublished, and run this again")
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
        copy = folder / "fixture.json"
        copy.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
        assert (await ok("validate_quiz", path=str(copy)))["valid"] is True
        verdict = "is a file the app would accept" if sends_slugs else "needs only its slugs, which this older app does not send"
        report(f"validate_quiz: the export {verdict}; the fixture file is valid")

        after = await ok("list_quizzes")
        assert unchanged(after) == unchanged(before), "a set changed while the live test ran"
        report(f"nothing changed: the {after['total']} sets are as they were")
    return None


def test_signing_in_and_listing_against_the_live_app():
    needs_a_saved_sign_in()
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(live_run(Path(folder), with_a_set=False))


def test_every_tool_against_a_test_set_on_the_live_app():
    needs_a_saved_sign_in()
    with tempfile.TemporaryDirectory() as folder:
        skipped = asyncio.run(live_run(Path(folder), with_a_set=True))
    if skipped:
        pytest.skip(skipped)
