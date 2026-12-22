"""Deleting a set: the name that confirms it, the export that is written first, and what the tool says.

``delete_quiz`` removes a set for good, and the app keeps no copy and has no undo
(docs/adr/0021). Two things stand between a call and that:

- the caller names the set, exactly as the app shows it (``confirmed``). A set is found
  by its id, and an id is one digit away from another set's; the app also gives the id of
  a deleted set to the next set it makes, at revision 1 again, so an id and a revision
  read earlier can both fit a set that is not the one read. The name is what the person
  asked to delete. A name that is not the set's is refused without saying what the name
  is, so that a wrong id sends the caller back to read which set it is holding instead of
  handing it the text that would let the delete through;
- the whole set is written to a file on this computer first, in the shape a quiz file
  has (``exported``), and read back, so that what is deleted can be uploaded again as a
  new draft. A set whose export the app would not take back as it stands is not deleted.

Nothing here sends a request. The server reads the set, calls these, and only then sends
the delete, with the revision that same read was at: the app refuses it when the set has
been written since, so the file holds exactly the set the app deleted.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

from . import quiz
from .quiz import Problem


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def confirmed(detail: dict, confirm_name: str) -> None:
    """Refuses unless ``confirm_name`` is the set's name as the app shows it now, character
    for character: nothing is trimmed and letter case is not ignored. The refusal does not
    say what the name is."""
    name = detail.get("name")
    if not isinstance(name, str) or not name:
        raise Problem(f"the quiz app did not say what set {detail.get('id')} is called, so its name cannot be "
                      "confirmed: nothing was deleted and no export was written.")
    if confirm_name != name:
        raise Problem(
            f"{confirm_name!r} is not the exact current name of set {detail.get('id')}, so nothing was deleted and no "
            "export was written. The name has to match character for character, capitals and spaces included. "
            "This check is what keeps an id that is one digit off from deleting another set: call get_quiz or "
            "list_quizzes to see which set this id is. If it is not the set the person asked to delete, stop; if "
            "it is, send its name as shown there.")


def exported(path: object, detail: dict) -> tuple[Path, int, dict]:
    """Writes the set read as ``detail`` to a new file at ``path`` in the shape a quiz file
    has, and reads it back: the file's place, its size, and what it holds. Raises
    ``Problem``, with no file left, when the app would not take the set back from that file
    as it stands, when the file cannot be written, or when it does not read back as written."""
    shape = quiz.import_shape(detail)
    missing = quiz.problems(shape)
    if missing:
        raise Problem(f"set {detail.get('id')} was not deleted, and no export was written: the app would not accept "
                      f"its export as a new set as it stands ({'; '.join(missing)}), so deleting it could not be "
                      "undone by uploading the file again. export_quiz writes the file all the same and says what it "
                      "needs; the admin page deletes a set without an export.")
    place, size = quiz.write_new(path, shape)
    try:
        intact = place.stat().st_size == size and quiz.read_json(str(place)) == shape
    except (OSError, Problem):
        intact = False
    if not intact:
        withdrawn(place)
        raise Problem(f"set {detail.get('id')} was not deleted: its export was written to '{place}' but did not read "
                      "back as it was written, so the file was removed again. Give a path on a disk that can be "
                      "trusted with the only copy.")
    return place, size, shape


def withdrawn(place: Path) -> None:
    """Removes the export this call wrote, after a refusal that left the set where it is: a file
    kept then would read as the record of a deletion that did not happen, and would be in the way
    of the next try at the same path."""
    with contextlib.suppress(OSError):
        place.unlink()


def _sentence(said: str) -> str:
    said = said.rstrip()
    return said if said.endswith((".", "!", "?")) else f"{said}."


def refused(place: Path, said: str) -> Problem:
    """What the tool says when the delete was refused, so the set is still there."""
    withdrawn(place)
    return Problem(f"{_sentence(said)} Nothing was deleted, and the export written for this delete was removed again.")


def gone_already(place: Path, set_id: int) -> Problem:
    """What the tool says when the set was read, and was not there any more when the delete arrived."""
    return Problem(f"set {set_id} was not there any more when the delete reached the app: it was read a moment "
                   f"earlier, so someone, or another tool, deleted it in between. This call deleted nothing. The "
                   f"export written first is kept at '{place}': it holds the set as it was read, and upload_quiz "
                   "makes a new draft of it.")


def not_known(place: Path, said: str) -> Problem:
    """What the tool says when nothing settles whether the app deleted the set."""
    return Problem(f"{_sentence(said)} The export written first is kept at '{place}' and holds the set as it was read. If the "
                   "set is still there and is still to be deleted, call get_quiz and delete_quiz again with "
                   "another export_path: a file that is there is never overwritten.")


def attempts(detail: dict) -> dict:
    """How many attempts the delete unlinked, and what that means for them (docs/adr/0007).
    The app answers a delete with no count, so this is the count from the read made just
    before it; an older app sends none."""
    count, still_open = detail.get("attempt_count"), detail.get("open_attempt_count")
    kept = ("keeps its own copy of the questions, its answers, its score and the name it was started under, and "
            "still shows in its solver's history")
    if not _whole(count):
        return {"attempts_unlinked": None,
                "attempts": "the app did not say how many attempts had been started on this set. Each that had is "
                            f"now unlinked from it: it {kept}, and one that was open can still be finished and marked."}
    if count == 0:
        return {"attempts_unlinked": 0,
                "attempts": "no attempt had been started on this set when it was read, just before the delete, so "
                            "none was unlinked. The app does not report the number itself."}
    if not _whole(still_open):
        were_open = "The app does not say how many were still open; one that was can still be finished and marked"
    elif still_open == 0:
        were_open = "None was still open"
    else:
        were_open = (f"{still_open} of them {'was' if still_open == 1 else 'were'} still open, and can still be "
                     "finished and marked")
    return {"attempts_unlinked": count,
            "attempts": f"{count} attempt{' was' if count == 1 else 's were'} unlinked from this set. Each unlinked "
                        f"attempt {kept}. {were_open}. The number is from the read made just before the delete, since "
                        "the app does not report it: an attempt started in that moment is unlinked too and not counted."}


def deleted(detail: dict, place: Path, size: int, shape: dict) -> dict:
    """What ``delete_quiz`` returns: which set is gone, where its export is and what it holds
    as counts, and what became of its attempts. No text of a question."""
    questions = shape["questions"]
    return {"deleted": True,
            **{name: detail.get(name) for name in ("id", "name", "topic", "subtopic")},
            "status_was": detail.get("status"), "visibility_was": detail.get("visibility"),
            "export_path": str(place), "export_bytes": size,
            "questions": len(questions),
            "written": sum(1 for q in questions if quiz.kind_of(q) == "subjective"),
            "options": sum(len(q.get("options") or []) for q in questions),
            **attempts(detail),
            "restore": "the app keeps no copy and has no undo. upload_quiz with export_path makes a new draft of this "
                       "set, at the visibility the file names; its attempts stay unlinked from it. The app can give "
                       "this id to the next set it makes, so the id no longer says which set is meant."}
