"""What the live test may read: sets made for it, private drafts under one test topic.

Every tool call of the live run goes through ``guarded`` first, so no id of a real quiz
can reach the live app from the test, whatever the test's own code says, and no file is
read or written outside the test's own temporary folder. ``quiz_authoring_guide`` sends
nothing to the app; ``whoami`` and ``list_quizzes`` name no set. The list is how the test
finds its own sets (``own_sets``), and the test prints counts from it, never a name.

A tool the guard does not know is refused. The tools that write, when they come, reach
the live app from a test only once this guard has been taught which sets they may touch.
"""

from __future__ import annotations

from pathlib import Path

TOPIC = "MCP live test"
NO_SET_NAMED = {"quiz_authoring_guide": set(), "whoami": set(), "list_quizzes": {"topic", "status"}}  # tool: the arguments it may be given
SET_NAMED = {"get_quiz": {"set_id"}, "get_question": {"set_id", "position"}, "export_quiz": {"set_id", "path"}}
FILE_ONLY = {"validate_quiz": {"path"}}


class NotATestSet(AssertionError):
    pass


def own_sets(listed: dict) -> set[int]:
    """The ids the live test may read, from ``list_quizzes``: private drafts under ``TOPIC``."""
    return {row["id"] for row in listed["quizzes"]
            if row.get("topic") == TOPIC and row.get("status") == "draft" and row.get("visibility") == "private"
            and isinstance(row.get("id"), int) and not isinstance(row.get("id"), bool)}


def guarded(tool: str, arguments: dict, allowed: set[int], folder: Path) -> dict:
    """``arguments``, or ``NotATestSet`` unless the call names only a test set and only a
    file inside ``folder``."""
    known = {**NO_SET_NAMED, **SET_NAMED, **FILE_ONLY}
    if tool not in known:
        raise NotATestSet(f"the live test does not know the tool {tool!r}: refused")
    if not set(arguments) <= known[tool]:
        raise NotATestSet(f"the live test gives {tool} only {sorted(known[tool])}: {sorted(arguments)} refused")
    if tool in SET_NAMED:
        set_id = arguments.get("set_id")
        if not isinstance(set_id, int) or isinstance(set_id, bool) or set_id not in allowed:
            raise NotATestSet(f"the live test may only read private drafts under the topic '{TOPIC}': "
                              f"{tool}(set_id={set_id!r}) refused")
    if "path" in known[tool]:
        path = arguments.get("path")
        inside = isinstance(path, str) and Path(path).is_absolute() and Path(path).resolve().is_relative_to(folder.resolve())
        if not inside:
            raise NotATestSet(f"the live test reads and writes files only in its own temporary folder: "
                              f"{tool}(path={path!r}) refused")
    return arguments
