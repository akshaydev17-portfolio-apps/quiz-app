"""What the live test may touch: sets made for it, private drafts under one test topic.

Every tool call of the live run goes through ``guarded`` first, so no id of a real quiz
can reach the live app from the test, whatever the test's own code says, and no file is
read or written outside the test's own temporary folder. ``quiz_authoring_guide`` sends
nothing to the app; ``whoami``, ``list_quizzes`` and ``list_topics`` name no set. The list
of sets is how the test finds its own (``own_sets``), and the test prints counts from
both lists, never a name.

The tools that write get through only where what they leave is still a private draft
under the test topic:

- ``upload_quiz``, for a file in the test's folder that is itself a private set under
  the test topic, so what it makes is one more such draft;
- ``set_visibility``, on one of the test's own sets and only to ``private``, which is
  what the set already is;
- ``move_quiz``, on one of the test's own sets and only to the test topic itself with no
  subtopic (``HOME``), which is where the test's set already is: such a move makes no
  topic and no subtopic, and the set stays under the test topic;
- ``set_time_limit`` and ``set_correct_options``, on one of the test's own sets: an edit
  in place changes what a set holds and neither its topic, its status nor its
  visibility. The live run sends each the value the set already has;
- the other tools that edit a set in place (``OFFLINE_ONLY``) never: the live run has no
  call for them, and they are tested offline;
- ``set_status`` never: it publishes or archives, and either way the set stops being a
  draft, for good;
- ``delete_quiz``, only on a set this run itself uploaded in order to delete it
  (``disposable``), which is also still a private draft under the test topic, and only
  with its export written inside the test's folder. The set the test keeps from run to
  run is not one of those, so no set that was on the app before the run can be deleted.

A tool the guard does not know is refused.
"""

from __future__ import annotations

import json
from pathlib import Path

TOPIC = "MCP live test"
#: The test topic as a move names it, with the slug the fixture file gives it.
HOME = {"slug": "mcp-live-test", "name": TOPIC}
NO_SET_NAMED = {"quiz_authoring_guide": set(), "whoami": set(), "list_quizzes": {"topic", "status"},
                "list_topics": set()}  # tool: the arguments it may be given
SET_NAMED = {"get_quiz": {"set_id"}, "get_question": {"set_id", "position"}, "export_quiz": {"set_id", "path"}}
FILE_ONLY = {"validate_quiz": {"path"}}
UPLOADS = {"upload_quiz": {"path"}}
KEEPS_PRIVATE = {"set_visibility": {"set_id", "visibility", "revision"}}
STAYS_PUT = {"move_quiz": {"set_id", "topic", "subtopic", "revision"}}
#: Edits in place the live run makes to its own set: one checked by the set's revision, one by a question's version.
EDITS_OWN = {"set_time_limit": {"set_id", "minutes", "revision"},
             "set_correct_options": {"set_id", "position", "version", "correct"}}
#: The other edits in place: tested offline only.
OFFLINE_ONLY = {"rename_quiz", "add_question", "delete_question", "replace_question", "add_options", "delete_options",
                "set_written_answer"}
NEVER = {"set_status"}
#: The one delete: of a set this run uploaded to be deleted, with its export in the run's folder.
DELETES_OWN = {"delete_quiz": {"set_id", "confirm_name", "export_path", "revision"}}


class NotATestSet(AssertionError):
    pass


def own_sets(listed: dict) -> set[int]:
    """The ids the live test may read, from ``list_quizzes``: private drafts under ``TOPIC``."""
    return {row["id"] for row in listed["quizzes"]
            if row.get("topic") == TOPIC and row.get("status") == "draft" and row.get("visibility") == "private"
            and isinstance(row.get("id"), int) and not isinstance(row.get("id"), bool)}


def guarded(tool: str, arguments: dict, allowed: set[int], folder: Path,
            disposable: frozenset[int] | set[int] = frozenset()) -> dict:
    """``arguments``, or ``NotATestSet`` unless the call names only a test set and only a
    file inside ``folder``. A delete passes only for a set in ``disposable``: the ids this
    run itself uploaded in order to delete them."""
    if tool in NEVER:
        raise NotATestSet(f"the live test never publishes or archives a set: {tool} refused")
    if tool in OFFLINE_ONLY:
        raise NotATestSet(f"the live test does not call {tool}, which is tested offline only: refused")
    known = {**NO_SET_NAMED, **SET_NAMED, **FILE_ONLY, **UPLOADS, **KEEPS_PRIVATE, **STAYS_PUT,
             **EDITS_OWN, **DELETES_OWN}
    if tool not in known:
        raise NotATestSet(f"the live test does not know the tool {tool!r}: refused")
    if not set(arguments) <= known[tool]:
        raise NotATestSet(f"the live test gives {tool} only {sorted(known[tool])}: {sorted(arguments)} refused")
    if "set_id" in known[tool]:
        set_id = arguments.get("set_id")
        if not isinstance(set_id, int) or isinstance(set_id, bool) or set_id not in allowed:
            raise NotATestSet(f"the live test may only touch private drafts under the topic '{TOPIC}': "
                              f"{tool}(set_id={set_id!r}) refused")
    if tool in DELETES_OWN and arguments.get("set_id") not in disposable:
        raise NotATestSet(f"the live test deletes only a set this run uploaded in order to delete it: "
                          f"{tool}(set_id={arguments.get('set_id')!r}) refused")
    if tool in KEEPS_PRIVATE and arguments.get("visibility") != "private":
        raise NotATestSet(f"the live test keeps its sets private: {tool}(visibility={arguments.get('visibility')!r}) refused")
    if tool in STAYS_PUT and (arguments.get("topic") != HOME or "subtopic" not in arguments or arguments["subtopic"] is not None):
        raise NotATestSet(f"the live test moves a set only to the topic '{TOPIC}' itself, with no subtopic: "
                          f"{tool}(topic={arguments.get('topic')!r}, subtopic={arguments.get('subtopic')!r}) refused")
    for named in ("path", "export_path"):
        if named not in known[tool]:
            continue
        path = arguments.get(named)
        inside = isinstance(path, str) and Path(path).is_absolute() and Path(path).resolve().is_relative_to(folder.resolve())
        if not inside:
            raise NotATestSet(f"the live test reads and writes files only in its own temporary folder: "
                              f"{tool}({named}={path!r}) refused")
    if tool in UPLOADS and not a_private_test_set(Path(arguments["path"])):
        raise NotATestSet(f"the live test uploads only a private set under the topic '{TOPIC}': {tool} refused")
    return arguments


def a_private_test_set(file: Path) -> bool:
    """Whether ``file`` is a quiz file that names the test topic and says, itself, that it is private:
    a file that leaves visibility out would upload as public."""
    try:
        payload = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    topic = payload.get("topic") if isinstance(payload, dict) else None
    return isinstance(topic, dict) and topic.get("name") == TOPIC and payload.get("visibility") == "private"
