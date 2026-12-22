"""The MCP server: the quiz app's sets, read as their admin, as tools.

This is the read-only first step (docs/adr/0012): who is signed in, the list of sets,
one set as an outline, one question, a set exported to a file, a quiz file checked by
the app's own validator, and the guide to writing a quiz (``guide``). No tool changes
the app, and ``client`` cannot send it anything but a ``GET``.

A whole set is never a tool result: a median set is about 15,000 tokens. ``get_quiz``
returns its settings and an outline, ``get_question`` one question, and ``export_quiz``
writes the set to a file and returns its path and counts. ``validate_quiz`` likewise
takes a file's path, and returns the validator's verdict, never the file's content.
"""

from __future__ import annotations

import functools
import importlib.metadata
import logging
import os
import sys
from typing import Annotated, Callable, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import client, quiz
from .client import Api, ApiError
from .guide import DIRECTIVE, ESSENTIALS, GUIDE
from .session import Session, SignInError, first_login

APP_URL = "https://akshayprabhakant.com/quiz"


def sign_in_url(app_url: str) -> str:
    """Where ``cloudflared`` finds the quiz app's Access application: its sign-in page, which the
    Access login always guards. ``/quiz`` itself answers signed-out visitors with the public list
    (docs/adr/0009), so it gives ``cloudflared`` no login to read the application from."""
    return f"{app_url}/signin"


READS = ToolAnnotations(readOnlyHint=True)
ADDS = ToolAnnotations(readOnlyHint=False, destructiveHint=False)

SetId = Annotated[int, Field(ge=1, description="The quiz set's id, a whole number, as list_quizzes shows it.")]


#: Claude Code shows the model this many characters of a server's instructions and cuts the rest.
INSTRUCTIONS_LIMIT = 4096
#: Its limit before v2.1.296: what must reach the model whatever the version comes before this.
EARLIER_INSTRUCTIONS_LIMIT = 2048


def instructions(app_url: str) -> str:
    """What a harness shows the model before any call. What it must act on comes first (read
    the guide before writing, validate before upload, how the first sign-in goes), then the
    rules that matter most, so a harness that cuts the text short cuts the list and not those."""
    return (
        "Reads the quiz sets of the quiz app (The Quiz Room) as the signed-in admin, and holds the house rules "
        "for writing a quiz. Read-only so far: nothing here can change the app. list_quizzes shows what exists; "
        "get_quiz gives one set's settings and an outline of its questions; get_question gives one question in "
        "full; export_quiz writes a whole set to a file rather than returning it; validate_quiz checks a quiz "
        "JSON file with the app's own rules. Questions are numbered from 1 in authored order.\n\n"
        f"{DIRECTIVE}\n\n{first_login(sign_in_url(app_url))}\n\n{ESSENTIALS}"
    )


def explained(failure: ApiError) -> str:
    """``failure`` with what the person can do about it, for the refusals the app gives an admin tool."""
    if failure.status == 403 and failure.message == "admin only":
        return ("the quiz app answered 'admin only': the signed-in account is not one of its admins, and these "
                "tools read what only an admin may. whoami shows which account is signed in.")
    if failure.status == 404:
        return f"{failure.message} (list_quizzes shows the sets there are)"
    return str(failure)


def build_server(api: Api) -> FastMCP:
    """The server over ``api``; tests pass an ``Api`` whose ``send`` is a stand-in for the app."""
    mcp = FastMCP("quiz", instructions=instructions(api.app_url), version=importlib.metadata.version("quiz-tools-mcp"))

    def tool(annotations: ToolAnnotations) -> Callable:
        """Registers a tool whose expected failures reach the model as a message it can act on."""
        def register(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def reporting(*args, **kwargs):
                try:
                    return fn(*args, **kwargs)
                except ApiError as failure:
                    raise ToolError(api.session.redacted(explained(failure)), log_level=logging.WARNING) from None
                except (SignInError, quiz.Problem) as failure:
                    raise ToolError(api.session.redacted(str(failure)), log_level=logging.WARNING) from None
            mcp.tool(annotations=annotations)(reporting)
            return fn
        return register

    @tool(READS)
    def quiz_authoring_guide() -> str:
        """The house rules for writing a quiz set for this app: the steps, the audience, all thirteen craft
        rules each with its check, the critic pass by a fresh reviewer, the rules for quizzing code, the
        justification sidecar and the shape of a quiz file. Call it before writing or rewriting any quiz or
        any question, and follow it. Sends nothing to the app and needs no sign-in."""
        return GUIDE

    @tool(READS)
    def whoami() -> dict:
        """Who is signed in to the quiz app, and whether they are an admin: {email, is_admin}. Every tool
        here that reads the app needs an admin. The first call signs in if needed: a browser opens for the
        app's emailed one-time code, once per sign-in session."""
        me = client.me(api)
        return {"email": me.get("email"), "is_admin": me.get("role") == "admin"}

    @tool(READS)
    def list_quizzes(
        topic: Annotated[str | None, Field(description=(
            "Only the sets under this topic, by its name as this list shows it (e.g. 'RAG'); letter case is ignored."))] = None,
        status: Annotated[Literal["draft", "published", "archived"] | None, Field(description=(
            "Only the sets with this status."))] = None,
    ) -> dict:
        """Every quiz set of the app, whatever its status or visibility: per set its id, name, topic,
        subtopic (null for a whole-topic set), status ('draft', 'published' or 'archived'), visibility
        ('public' or 'private'), question_count and attempt_count (how many attempts have been started on
        it). subtopic is left out only when an older app does not send it. Admins only."""
        rows = client.list_sets(api)
        wanted = topic.strip().casefold() if topic and topic.strip() else None
        shown = [quiz.listed(row) for row in rows
                 if (wanted is None or str(row.get("topic") or "").casefold() == wanted)
                 and (status is None or row.get("status") == status)]
        return {"quizzes": shown, "shown": len(shown), "total": len(rows)}

    @tool(READS)
    def get_quiz(set_id: SetId) -> dict:
        """One quiz set without its text: its settings (name, topic, subtopic, status, visibility, difficulty,
        style, title, description, time_limit_minutes, max_attempts, the shuffle and reveal switches), its
        revision (a number that goes up each time the set changes), its attempt_count (how many attempts have
        been started on it) and an outline with one row per question: its position (from 1, in authored
        order), kind ('choice' or 'subjective'), the first 80 characters of its prompt and, for a choice
        question, how many options it has and how many are correct. revision and attempt_count are left out
        only when an older app does not send them. Use get_question for one question in full, export_quiz for
        the whole set as a file. Admins only."""
        detail = client.read_set(api, set_id)
        return {**quiz.settings(detail), "outline": quiz.outline(detail.get("questions") or [])}

    @tool(READS)
    def get_question(
        set_id: SetId,
        position: Annotated[int, Field(ge=1, description=(
            "Which question: its position in the set, counted from 1 in authored order, as get_quiz's outline shows it."))],
    ) -> dict:
        """One question of a quiz set in full, with its answer key, in the shape a quiz file holds it: for a
        choice question its prompt, explanation, points and options (each with body and correct); for a
        written ('subjective') one its prompt, explanation, model_answer and key_points. With it comes the
        set's revision, left out only when an older app does not send it. Admins only."""
        detail = client.read_set(api, set_id)
        return {"set_id": detail.get("id"), "position": position, "of": len(detail.get("questions") or []),
                **quiz.optional(detail, ("revision",)), "question": quiz.question_at(detail, position)}

    @tool(ADDS)
    def export_quiz(
        set_id: SetId,
        path: Annotated[str, Field(description=(
            "Where to write the file: a full path on this computer for a file that does not exist yet, in a folder "
            "that does, e.g. '/Users/me/quizzes/rag-embeddings.json'. An existing file is never overwritten."))],
    ) -> dict:
        """Writes a whole quiz set, every question with its answer key, to a new JSON file on this computer in
        the shape a quiz file has, and returns the file's path, the set's revision and its counts, not its
        content. The file is readable by this user only. Changes nothing in the app. upload_ready says whether
        the app would accept the file as a new set as it stands; when it is false, before_upload lists what the
        file still needs. An older app does not send the revision, which is then left out, or the topic and
        subtopic slugs, which are then null in the file and have to be filled in. Admins only."""
        quiz.new_place(path)  # a path that cannot be written is refused before the app is asked for anything
        detail = client.read_set(api, set_id)
        shape = quiz.import_shape(detail)
        questions = shape["questions"]
        missing = quiz.problems(shape)
        place, size = quiz.write_new(path, shape)
        return {"path": str(place), "bytes": size, "id": detail.get("id"), "name": detail.get("name"),
                **quiz.optional(detail, ("revision",)),
                "questions": len(questions),
                "written": sum(1 for q in questions if quiz.kind_of(q) == "subjective"),
                "options": sum(len(q.get("options") or []) for q in questions),
                "upload_ready": not missing,
                **({"before_upload": missing} if missing else {})}

    @tool(READS)
    def validate_quiz(
        path: Annotated[str, Field(description="The quiz JSON file to check: its full path on this computer.")],
    ) -> dict:
        """Checks a quiz JSON file on this computer with the app's own validator, so a file that passes
        cannot be refused for its shape on upload. Sends nothing to the app and returns nothing of the
        file's text. A valid file gives {valid: true, questions, written, options, warnings,
        correct_count_spread}: warnings are house style, not errors (a written question with no key_points;
        written questions bunched at the end of an unshuffled set), and correct_count_spread says how many
        choice questions have 1 correct option, how many 2, and so on. An invalid file gives
        {valid: false, errors}, every problem at once."""
        return {"path": str(quiz.local_path(path)), **quiz.report(quiz.read_json(path))}

    return mcp


def search_path(path: str) -> str:
    """``PATH`` with the places Homebrew and the usual installers put ``cloudflared`` added
    after what it already names: a harness started from the desktop, not from a shell,
    runs its servers with a bare PATH. (No empty entry: that would mean the current directory.)
    The graph-notes MCP server does the same, so it is part of signing in the same way."""
    return os.pathsep.join(dict.fromkeys([*filter(None, path.split(os.pathsep)), "/opt/homebrew/bin", "/usr/local/bin"]))


def main() -> None:
    """Runs the server on stdio against the one live app, ``APP_URL``. ``QUIZ_APP_URL`` is a seam
    for the tests and the offline rehearsal of the live run."""
    app_url = os.environ.get("QUIZ_APP_URL", APP_URL).rstrip("/")
    os.environ["PATH"] = search_path(os.environ.get("PATH", ""))
    notices = logging.StreamHandler(sys.stderr)  # stdout is the protocol's
    notices.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger("quiz_tools_mcp").addHandler(notices)
    logging.getLogger("quiz_tools_mcp").setLevel(logging.INFO)
    build_server(Api(app_url, Session(sign_in_url(app_url)))).run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
