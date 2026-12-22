"""The MCP server: the quiz app's sets, read and changed as their admin, as tools.

The reads (docs/adr/0012): who is signed in, the list of sets, one set as an outline, one
question, a set exported to a file, a quiz file checked by the app's own validator, the
topics and subtopics there are, and the guide to writing a quiz (``guide``). The writes:
``upload_quiz`` adds a quiz file as a new draft, ``set_status`` publishes or archives a
set, ``set_visibility`` makes one public or private, and ``move_quiz`` moves one to
another topic and subtopic (docs/adr/0018). ``client`` can send the app those five
``POST``s and nothing else that changes it.

A whole set is never a tool argument or a tool result: a median set is about 15,000
tokens. ``get_quiz`` returns its settings and an outline, ``get_question`` one question,
and ``export_quiz`` writes the set to a file and returns its path and counts.
``validate_quiz`` and ``upload_quiz`` likewise take a file's path, and return a verdict
or what the app made of it, never the file's content.

Two rules hold the writes. A tool that puts quiz content into the app is refused until
the guide has been called in this session (``guide.GuideGate``). A tool that changes a
set takes the revision the caller read and changes nothing when the set has moved on
(docs/adr/0015).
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
from pydantic import BaseModel, ConfigDict, Field

from . import client, quiz
from .client import Api, ApiError
from .guide import DIRECTIVE, ESSENTIALS, GUIDE, GuideGate, GuideNotRead
from .session import Session, SignInError, first_login

APP_URL = "https://akshayprabhakant.com/quiz"


def sign_in_url(app_url: str) -> str:
    """Where ``cloudflared`` finds the quiz app's Access application: its sign-in page, which the
    Access login always guards. ``/quiz`` itself answers signed-out visitors with the public list
    (docs/adr/0009), so it gives ``cloudflared`` no login to read the application from."""
    return f"{app_url}/signin"


READS = ToolAnnotations(readOnlyHint=True)
ADDS = ToolAnnotations(readOnlyHint=False, destructiveHint=False)     # makes something new, alters nothing there is
CHANGES = ToolAnnotations(readOnlyHint=False, destructiveHint=True)   # alters a set that exists

SetId = Annotated[int, Field(ge=1, description="The quiz set's id, a whole number, as list_quizzes shows it.")]
# strict: a revision is what a write is checked against, so "1" or true is refused, not read as 1
Revision = Annotated[int, Field(ge=1, strict=True, description=(
    "The set's revision as get_quiz last showed it, or as the last change to the set returned it: a whole number "
    "that goes up each time the set changes. If the set is no longer at it, nothing is changed."))]



class Place(BaseModel):
    """A topic or a subtopic, as a quiz file names one: found by its slug, or created with this name."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(description=(
        "Its slug, which is what finds it: lowercase letters and digits, in words joined by single hyphens, e.g. "
        "'vector-search'. Use one list_topics shows unless the person asked for a new one."))
    name: str = Field(description=(
        "Its name as people read it, e.g. 'Vector search'. Used only when the slug is new: a slug the app already "
        "has keeps the name the app has for it."))


#: What to do when a set is no longer at the revision a change was sent with.
READ_AGAIN = ("Someone, or another tool, changed it in between. Call get_quiz to see the set as it is now, check "
              "that the change is still wanted, and send the revision get_quiz shows.")


#: Claude Code shows the model this many characters of a server's instructions and cuts the rest.
INSTRUCTIONS_LIMIT = 4096
#: Its limit before v2.1.296: what must reach the model whatever the version comes before this.
EARLIER_INSTRUCTIONS_LIMIT = 2048


def instructions(app_url: str) -> str:
    """What a harness shows the model before any call. What it must act on comes first (read
    the guide before writing, validate before upload, how the first sign-in goes), then the
    rules that matter most, so a harness that cuts the text short cuts the list and not those."""
    return (
        "Reads and changes the quiz sets of the quiz app (The Quiz Room) as the signed-in admin, and holds the "
        "house rules for writing a quiz. list_quizzes shows what exists; get_quiz gives one set's settings, its "
        "revision and an outline of its questions; get_question gives one question in full; export_quiz writes a "
        "whole set to a file rather than returning it; validate_quiz checks a quiz JSON file with the app's own "
        "rules; list_topics shows the topics and subtopics with their slugs. Questions are numbered from 1 in "
        "authored order.\n\n"
        f"{DIRECTIVE}\n\n{first_login(sign_in_url(app_url))}\n\n"
        "Four tools change the app; use one only when the person asked for that change. upload_quiz adds a quiz "
        "file as a new draft and is refused until quiz_authoring_guide has been called in this session. set_status "
        "publishes or archives a set, set_visibility makes it public or private and move_quiz moves it to another "
        "topic and subtopic: each takes the revision get_quiz showed and changes nothing if the set has changed "
        "since. Before move_quiz, call list_topics and reuse a slug it shows: a slug it does not show makes a new "
        "topic or subtopic, which nothing can delete. A set that is published and public is "
        "shown to visitors who are not signed in, with its answer key when reveal_answers is on: tell the person "
        "before publishing a public set or making a published one public.\n\n"
        f"{ESSENTIALS}"
    )


def explained(failure: ApiError) -> str:
    """``failure`` with what the person can do about it, for the refusals the app gives an admin tool."""
    if failure.status == 403 and failure.message == "admin only":
        return ("the quiz app answered 'admin only': the signed-in account is not one of its admins, and these "
                "tools read and change what only an admin may. whoami shows which account is signed in.")
    if failure.status == 404 and failure.message == "not found":  # no such route, where a missing set is "quiz set not found"
        return ("the quiz app does not know this request, so nothing was changed: the app is older than these tools "
                "and cannot do this yet.")
    if failure.status == 404:
        return f"{failure.message} (list_quizzes shows the sets there are)"
    if failure.status == 409 and failure.code == client.STALE:
        return f"{failure.message}. {READ_AGAIN}"
    if failure.status == 422:
        return f"the quiz app refused this as invalid, so nothing was written: {failure.message}"
    return str(failure)


def build_server(api: Api) -> FastMCP:
    """The server over ``api``; tests pass an ``Api`` whose ``send`` is a stand-in for the app."""
    mcp = FastMCP("quiz", instructions=instructions(api.app_url), version=importlib.metadata.version("quiz-tools-mcp"))
    gate = GuideGate()  # one per server: a stdio server is one process for one harness session

    def tool(annotations: ToolAnnotations) -> Callable:
        """Registers a tool whose expected failures reach the model as a message it can act on. A tool
        named in ``guide.GUIDE_FIRST`` is refused, before it does anything, until the guide has been called."""
        def register(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def reporting(*args, **kwargs):
                try:
                    gate.require(fn.__name__)
                    return fn(*args, **kwargs)
                except ApiError as failure:
                    raise ToolError(api.session.redacted(explained(failure)), log_level=logging.WARNING) from None
                except (SignInError, quiz.Problem, GuideNotRead) as failure:
                    raise ToolError(api.session.redacted(str(failure)), log_level=logging.WARNING) from None
            mcp.tool(annotations=annotations)(reporting)
            return fn
        return register

    def at_revision(set_id: int, revision: int) -> dict:
        """The set as the app holds it, when it is still at ``revision``; otherwise a ``Problem`` and
        nothing sent. The app makes the same check again in the write itself, which is what decides."""
        detail = client.read_set(api, set_id)
        held = detail.get("revision")
        if not isinstance(held, int) or isinstance(held, bool):
            raise quiz.Problem(f"the quiz app did not say which revision set {set_id} is at, so it cannot be told "
                               "whether the set has changed since it was read: nothing was changed. The app is "
                               "older than these tools.")
        if revision > held:
            raise quiz.Problem(f"set {set_id} is at revision {held}, not {revision}: nothing was changed. "
                               "Send the revision get_quiz shows.")
        if revision < held:
            raise quiz.Problem(f"this set has changed since revision {revision} of it was read (it is now at "
                               f"revision {held}), so nothing was changed. {READ_AGAIN}")
        return detail

    @tool(READS)
    def quiz_authoring_guide() -> str:
        """The house rules for writing a quiz set for this app: the steps, the audience, all thirteen craft
        rules each with its check, the critic pass by a fresh reviewer, the rules for quizzing code, the
        justification sidecar and the shape of a quiz file. Call it before writing or rewriting any quiz or
        any question, and follow it; upload_quiz is refused until it has been called in this session. Sends
        nothing to the app and needs no sign-in."""
        gate.handed_out()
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

    @tool(ADDS)
    def upload_quiz(
        path: Annotated[str, Field(description="The quiz JSON file to upload: its full path on this computer.")],
    ) -> dict:
        """Uploads a quiz JSON file on this computer to the app as a new quiz set, and returns what the app
        made of it, never the file's text: its id, name, topic and subtopic (a slug the app already has keeps
        the name the app has for it), status, visibility, reveal_answers, revision, question_count, how many
        questions are written and how many options there are, the house-style warnings validate_quiz gives,
        and edit_url, the set's page in the admin editor. The file is checked with the app's own validator
        first: an invalid one is refused, with every error, before anything is sent. The new set is always a
        draft, which only admins see; set_status publishes it. Its visibility is the file's `visibility`, and
        'public' when the file names none: a public set, once published, is shown to visitors who are not
        signed in, with its answer key when reveal_answers is on, which it is unless the file says false. A
        topic or subtopic slug the app does not have yet is created, and the app has no way to remove one.
        Every call makes a new set: the same file uploaded twice is two sets. Refused until
        quiz_authoring_guide has been called in this session. Admins only."""
        payload, checked = quiz.for_upload(path)  # a file the validator refuses ends here, with nothing sent
        made = client.import_set(api, payload)
        set_id = made.get("id")
        if not isinstance(set_id, int) or isinstance(set_id, bool):
            raise ApiError(0, f"the quiz app accepted the upload without saying which set it made. {client.UNSURE}")
        try:
            detail = client.read_set(api, set_id)
        except (ApiError, SignInError) as failure:
            said = api.session.redacted(explained(failure) if isinstance(failure, ApiError) else str(failure))
            result = {"id": set_id, "name": made.get("name"), "question_count": checked["questions"],
                      **quiz.optional(made, ("revision",)),
                      "read_back": f"the set was uploaded, but reading it back failed ({said}); get_quiz shows it"}
        else:
            result = {**quiz.after_a_write(detail), **quiz.optional(detail, ("revision",))}
        return {**result, "written": checked["written"], "options": checked["options"],
                "warnings": checked["warnings"], "edit_url": f"{api.app_url}/admin/edit?id={set_id}"}

    @tool(CHANGES)
    def set_status(
        set_id: SetId,
        status: Annotated[Literal["published", "archived"], Field(description=(
            "'published' or 'archived'. A set cannot be made a draft again."))],
        revision: Revision,
    ) -> dict:
        """Publishes or archives a quiz set. 'published': signed-in solvers can take it (when its visibility is
        private, admins only), and when its visibility is public, visitors who are not signed in can view it
        too, with its answer key (the correct options, the explanations and the model answers) when
        reveal_answers is on. 'archived': hidden from everyone but admins; attempts already started on it
        carry on and results stay, and publishing it again brings it back. There is no way back to 'draft'.
        Needs the revision get_quiz showed: if the set has changed since, nothing is changed and the answer
        says to read it again. Returns the set's id, name, topic, subtopic, status, status_was, visibility,
        reveal_answers, question_count, its new revision, and signed_out_visitors_see: what someone who is not
        signed in can now see of it. Admins only."""
        detail = at_revision(set_id, revision)
        answered = client.set_status(api, set_id, status, revision)
        return {**quiz.after_a_write(detail, status=answered.get("status", status)),
                "status_was": detail.get("status"), **quiz.optional(answered, ("revision",))}

    @tool(CHANGES)
    def set_visibility(
        set_id: SetId,
        visibility: Annotated[Literal["public", "private"], Field(description="'public' or 'private'.")],
        revision: Revision,
    ) -> dict:
        """Makes a quiz set public or private. Making a published set public publishes its answer key: visitors
        who are not signed in can then view every question with the correct options, the explanations and the
        model answers, whenever the set's reveal_answers is on (get_quiz shows it); with it off they see the
        questions and options only. 'private': only admins can see or start the set; an attempt a solver
        already has open on it carries on, and finished results stay. Works at any status: a draft or an
        archived set keeps its visibility for when it is published. Needs the revision get_quiz showed: if the
        set has changed since, nothing is changed and the answer says to read it again. Returns the set's id,
        name, topic, subtopic, status, visibility, visibility_was, reveal_answers, question_count, its new
        revision, and signed_out_visitors_see: what someone who is not signed in can now see of it. Admins
        only."""
        detail = at_revision(set_id, revision)
        answered = client.set_visibility(api, set_id, visibility, revision)
        return {**quiz.after_a_write(detail, visibility=answered.get("visibility", visibility)),
                "visibility_was": detail.get("visibility"), **quiz.optional(answered, ("revision",))}

    @tool(READS)
    def list_topics() -> dict:
        """Every topic of the app and, under each, its subtopics: per topic its slug, name, set_count (the sets
        under it in any status, those under its subtopics included), whole_topic_set_count (how many of them have
        no subtopic) and subtopics, each with its slug, name and set_count. A topic or subtopic that no set is
        under is listed too, with a count of 0: nothing deletes one, and its slug keeps its name. The slug is
        what move_quiz and a quiz file name a topic or subtopic by, so call this before move_quiz and before
        choosing a quiz file's topic, and reuse a slug from it rather than make a near-duplicate. A subtopic
        belongs to one topic: the same subtopic slug under two topics is two subtopics. Admins only."""
        topics = [quiz.topic_listed(topic) for topic in client.list_topics(api) if isinstance(topic, dict)]
        return {"topics": topics, "total": len(topics)}

    @tool(CHANGES)
    def move_quiz(
        set_id: SetId,
        topic: Annotated[Place, Field(description=(
            "The topic to move the set under, as {slug, name}. A slug list_topics shows is that topic, whatever "
            "name is given; a slug it does not show creates a new topic with this name."))],
        subtopic: Annotated[Place | None, Field(description=(
            "The subtopic, under that topic, to move the set under, as {slug, name}; or null for no subtopic (a set "
            "that spans the whole topic). It has to be given, as one or the other. A slug list_topics shows under "
            "that topic is that subtopic; any other creates a new subtopic under the topic."))],
        revision: Revision,
    ) -> dict:
        """Moves a quiz set to another topic and subtopic. Its questions, title, status and visibility stay as
        they are. Call list_topics first and reuse a slug it shows: the topic and the subtopic are each found by
        slug, and a slug the app does not have creates a new topic or subtopic, which nothing can delete or
        rename afterwards. So never make a near-duplicate of one that exists ('vector-db' beside
        'vector-search'), and create one only when the person asked for a new one. A slug the app has keeps the
        app's name for it, whatever name is given. A subtopic belongs to one topic, so the same subtopic slug
        under another topic is another subtopic. The set takes the next free number ('Set N') among the sets of
        its own difficulty and style where it lands; the sets it leaves are not renumbered, and a topic or
        subtopic left with no set stays. A set with no title is named from its subtopic and number, so its name
        changes; one with a title keeps it. Attempts already started or finished keep the topic, subtopic and
        name they were started under. A published set is listed under its new topic to signed-in solvers at
        once and, when it is public, to visitors who are not signed in within a minute. Moving a set to where it
        already is changes nothing but its revision (moved is then false). Needs the revision get_quiz showed:
        if the set has changed since, nothing is changed and the answer says to read it again. Returns the
        set's id, name, topic, topic_slug, subtopic, subtopic_slug and seq (its number) as they are now, name_was,
        topic_was, subtopic_was and seq_was, moved, topic_created and subtopic_created (whether this call made a
        new topic or subtopic), names_kept (only when a name given was not used, because the slug existed),
        status, visibility, reveal_answers, question_count, signed_out_visitors_see and its new revision. Admins
        only."""
        to_topic, to_subtopic = quiz.placement(topic.model_dump(), None if subtopic is None else subtopic.model_dump())
        detail = at_revision(set_id, revision)  # a place that is not one is refused above, before the app is asked
        answered = client.move_set(api, set_id, to_topic, to_subtopic, revision)
        now = quiz.optional(answered, quiz.AFTER_A_MOVE)
        kept = quiz.names_kept(to_topic, to_subtopic, now)
        return {**quiz.after_a_write(detail, **{name: now[name] for name in ("name", "topic", "subtopic") if name in now}),
                **now, "name_was": detail.get("name"), "topic_was": detail.get("topic"),
                "subtopic_was": detail.get("subtopic"), "seq_was": detail.get("seq"),
                **({"names_kept": kept} if kept else {})}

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
