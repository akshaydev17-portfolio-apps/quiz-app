"""Per-question versions and saves (ADR 0024): ``PATCH /admin/sets/{id}`` over a fresh
SQLite-backed D1, at the API, the service and the repository.

Every set here is synthetic: ten questions named "Q1" to "Q10", so a test can speak of
question 3 and question 8.

Run:  python3 test/test_question_saves.py
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "test"))

from helpers import FlakyConnection, fresh_db, sample_import, stored  # noqa: E402

from quiz_app.auth import Identity  # noqa: E402
from quiz_app.clock import FakeClock  # noqa: E402
from quiz_app.composition import build_api  # noqa: E402
from quiz_app.d1.authoring import D1QuizAuthoring  # noqa: E402
from quiz_app.d1.users import D1UserRepository  # noqa: E402
from quiz_app.errors import NotFound, StaleQuestions, StaleRevision  # noqa: E402
from quiz_app.models import User  # noqa: E402
from quiz_app.services.authoring import AuthoringService, _settings_of  # noqa: E402
from quiz_app.set_changes import QuestionEdit, SetChange, parse_change, placed  # noqa: E402
from quiz_app.validation import QuizValidator  # noqa: E402

ADMIN = Identity("admin@example.com")
SOLVER = Identity("solver@example.com")
ALICE = Identity("alice@example.com")
ADMIN_USER = User(ADMIN.email, "Admin", "admin")
START = 1_700_000_000_000
P = "/quiz/api"
SETTINGS = ("title", "description", "difficulty", "style", "scoring_policy", "time_limit_minutes",
            "max_attempts", "shuffle_questions", "shuffle_options", "reveal_answers", "visibility")


def choice(prompt: str, *options: tuple[str, bool]) -> dict:
    """A choice question in import shape; two options, the first correct, unless given."""
    options = options or (("yes", True), ("no", False))
    return {"type": "choice", "prompt": prompt, "explanation": None, "points": 1,
            "options": [{"body": body, "correct": correct} for body, correct in options]}


def written(prompt: str, model_answer: str = "Because.", **extra) -> dict:
    return {"type": "subjective", "prompt": prompt, "explanation": None, "model_answer": model_answer, **extra}


def ten() -> list[dict]:
    return [choice(f"Q{n}") for n in range(1, 11)]


class SaveCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = self.new_db()
        self.clock = FakeClock(START)
        self.api = build_api(self.db, [ADMIN.email], self.clock)

    def new_db(self):
        return fresh_db()

    async def call(self, method, path, body=None, ident=ADMIN):
        return await self.api.handle(method, P + path, body, ident)

    async def ok(self, method, path, body=None, ident=ADMIN, status=200):
        got, payload = await self.call(method, path, body, ident)
        self.assertEqual(got, status, payload)
        return payload

    async def made(self, **overrides) -> int:
        overrides.setdefault("questions", ten())
        return (await self.ok("POST", "/admin/sets", sample_import(**overrides), status=201))["id"]

    async def detail(self, sid: int) -> dict:
        return await self.ok("GET", f"/admin/sets/{sid}")

    async def save(self, sid: int, body: dict, status: int = 200) -> dict:
        return await self.ok("PATCH", f"/admin/sets/{sid}", body, status=status)

    def edit(self, read: dict, position: int, **changes) -> dict:
        """What an editor that read ``read`` sends to save its question ``position`` with ``changes``."""
        return {"position": position, "version": read["question_versions"][position - 1],
                "question": {**read["questions"][position - 1], **changes}}

    async def save_question(self, sid: int, read: dict, position: int, prompt: str, status: int = 200) -> dict:
        return await self.save(sid, {"questions": [self.edit(read, position, prompt=prompt)]}, status)

    async def prompts(self, sid: int) -> list[str]:
        return [q["prompt"] for q in (await self.detail(sid))["questions"]]

    async def refused(self, sid: int, body: dict, code: str, positions: list[int] | None = None) -> dict:
        """``body`` is answered 409 with ``code`` (naming ``positions``), and the set, down to
        its row ids, is exactly as it was."""
        before = await stored(self.db, sid)
        answer = await self.save(sid, body, status=409)
        self.assertEqual(answer.get("code"), code, answer)
        if positions is not None:
            self.assertEqual(answer.get("questions"), positions, answer)
        self.assertIn("nothing was saved", answer["error"])
        self.assertEqual(await stored(self.db, sid), before)
        return answer


class TwoEditorsTest(SaveCase):
    """The collision this change removes: two people editing different questions of one quiz."""

    async def test_two_editors_of_different_questions_both_save(self):
        sid = await self.made()
        # Both open the quiz and read the same thing.
        first, second = await self.detail(sid), await self.detail(sid)

        await self.save(sid, {"questions": [self.edit(first, 3, prompt="Q3, by the first editor")]})
        await self.save(sid, {"questions": [self.edit(second, 8, prompt="Q8, by the second editor")]})

        prompts = await self.prompts(sid)
        self.assertEqual((prompts[2], prompts[7]), ("Q3, by the first editor", "Q8, by the second editor"))
        self.assertEqual(prompts[:2] + prompts[3:7] + prompts[8:],
                         ["Q1", "Q2", "Q4", "Q5", "Q6", "Q7", "Q9", "Q10"])

    async def test_the_second_of_two_saves_to_the_same_question_is_refused_and_named(self):
        sid = await self.made()
        first, second = await self.detail(sid), await self.detail(sid)
        await self.save_question(sid, first, 3, "Q3, by the first editor")

        answer = await self.refused(
            sid, {"questions": [self.edit(second, 3, prompt="Q3, by the second editor")]}, "stale_questions", [3])

        self.assertEqual(sorted(answer), ["code", "error", "questions"])
        self.assertIn("question 3 has changed", answer["error"])
        self.assertEqual((await self.prompts(sid))[2], "Q3, by the first editor")

    async def test_the_refused_editor_gets_through_once_it_has_read_the_question_again(self):
        sid = await self.made()
        first, second = await self.detail(sid), await self.detail(sid)
        await self.save_question(sid, first, 3, "Theirs")
        await self.save_question(sid, second, 3, "Mine", status=409)

        await self.save_question(sid, await self.detail(sid), 3, "Mine")

        self.assertEqual((await self.prompts(sid))[2], "Mine")

    async def test_a_save_of_several_questions_is_refused_whole_and_names_only_the_stale_ones(self):
        sid = await self.made()
        first, second = await self.detail(sid), await self.detail(sid)
        await self.save(sid, {"questions": [self.edit(first, 3, prompt="Theirs 3"), self.edit(first, 9, prompt="Theirs 9")]})

        body = {"questions": [self.edit(second, n, prompt=f"Mine {n}") for n in (2, 3, 8, 9)]}
        answer = await self.refused(sid, body, "stale_questions", [3, 9])

        self.assertIn("questions 3, 9 have changed", answer["error"])
        self.assertEqual(await self.prompts(sid),
                         ["Q1", "Q2", "Theirs 3", "Q4", "Q5", "Q6", "Q7", "Q8", "Theirs 9", "Q10"])

    async def test_saves_made_at_once_to_different_questions_all_land(self):
        sid = await self.made()
        read = await self.detail(sid)

        answers = await asyncio.gather(*(
            self.call("PATCH", f"/admin/sets/{sid}", {"questions": [self.edit(read, n, prompt=f"Edited {n}")]})
            for n in range(1, 11)
        ))

        self.assertEqual([status for status, _ in answers], [200] * 10)
        self.assertEqual(await self.prompts(sid), [f"Edited {n}" for n in range(1, 11)])
        self.assertEqual(sorted(body["revision"] for _, body in answers), list(range(2, 12)))

    async def test_of_saves_made_at_once_to_one_question_exactly_one_lands(self):
        sid = await self.made()
        read = await self.detail(sid)

        answers = await asyncio.gather(*(
            self.call("PATCH", f"/admin/sets/{sid}", {"questions": [self.edit(read, 3, prompt=f"Writer {n}")]})
            for n in range(8)
        ))

        self.assertEqual(sorted(status for status, _ in answers), [200] + [409] * 7)
        self.assertEqual({body.get("code") for status, body in answers if status == 409}, {"stale_questions"})
        [winner] = [n for n, (status, _) in enumerate(answers) if status == 200]
        self.assertEqual((await self.prompts(sid))[2], f"Writer {winner}")
        self.assertEqual((await self.detail(sid))["revision"], 2)


class VersionTest(SaveCase):
    """What a question's version is, and which writes move it."""

    async def test_a_new_sets_questions_are_all_at_version_1(self):
        sid = await self.made()
        read = await self.detail(sid)
        self.assertEqual((read["revision"], read["question_versions"]), (1, [1] * 10))
        self.assertNotIn("version", read["questions"][0])  # a question stays in its import shape

    async def test_a_save_raises_only_the_questions_it_names_to_the_revision_it_made(self):
        sid = await self.made()
        await self.ok("POST", f"/admin/sets/{sid}/publish")  # the set is at revision 2
        read = await self.detail(sid)

        answer = await self.save(sid, {"questions": [self.edit(read, 3, prompt="A"), self.edit(read, 8, prompt="B")]})

        self.assertEqual(answer, {"id": sid, "name": "Embeddings and vector space · Set 1", "revision": 3,
                                  "questions": [{"position": 3, "version": 3}, {"position": 8, "version": 3}]})
        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["question_versions"]), (3, [1, 1, 3, 1, 1, 1, 1, 3, 1, 1]))

    async def test_a_save_leaves_every_other_question_row_exactly_as_it_was(self):
        sid = await self.made()
        before = await stored(self.db, sid)
        read = await self.detail(sid)

        await self.save(sid, {"questions": [self.edit(read, 3, prompt="Edited")]})

        after = await stored(self.db, sid)
        others = lambda rows: [q for q in rows if q["position"] != 2]  # noqa: E731
        self.assertEqual(others(after["questions"]), others(before["questions"]))
        kept = lambda state: [o for o in state["options"] if o["question_id"] != state["questions"][2]["id"]]  # noqa: E731
        self.assertEqual(kept(after), kept(before))
        # The question it did write keeps its row, and so its id.
        self.assertEqual(after["questions"][2]["id"], before["questions"][2]["id"])
        self.assertEqual(after["set"][0]["updated_at"], START)

    async def test_a_whole_set_edit_raises_every_question_even_with_the_same_content(self):
        sid = await self.made()
        read = await self.detail(sid)

        await self.ok("PUT", f"/admin/sets/{sid}", {**{k: read[k] for k in SETTINGS}, "questions": read["questions"]})

        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["question_versions"]), (2, [2] * 10))
        self.assertEqual(after["questions"], read["questions"])

    async def test_a_clone_starts_every_question_at_version_1(self):
        sid = await self.made()
        await self.save_question(sid, await self.detail(sid), 3, "Edited")

        copy = await self.ok("POST", f"/admin/sets/{sid}/clone")

        cloned = await self.detail(copy["id"])
        self.assertEqual((cloned["revision"], cloned["question_versions"]), (1, [1] * 10))
        self.assertEqual(cloned["questions"][2]["prompt"], "Edited")

    async def test_status_and_visibility_changes_leave_question_versions_alone(self):
        sid = await self.made()
        await self.ok("POST", f"/admin/sets/{sid}/publish")
        await self.ok("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private"})
        await self.ok("POST", f"/admin/sets/{sid}/archive")

        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["question_versions"]), (4, [1] * 10))

    async def test_taking_the_quiz_moves_neither_number(self):
        sid = await self.made()
        await self.ok("POST", f"/admin/sets/{sid}/publish")
        await self.ok("POST", f"/sets/{sid}/attempts", ident=ALICE, status=201)

        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["question_versions"]), (2, [1] * 10))

    async def test_an_attempt_keeps_the_paper_it_was_served(self):
        sid = await self.made()
        await self.ok("POST", f"/admin/sets/{sid}/publish")
        attempt = await self.ok("POST", f"/sets/{sid}/attempts", ident=ALICE, status=201)

        await self.save_question(sid, await self.detail(sid), 3, "Edited after the attempt started")

        again = await self.ok("GET", f"/attempts/{attempt['attempt']['id']}", ident=ALICE)
        self.assertEqual(sorted(q["prompt"] for q in again["questions"]), sorted(f"Q{n}" for n in range(1, 11)))


class RevisionInterplayTest(SaveCase):
    """What a per-question save does to the set's revision, and what the set-level writes
    do to a per-question save made from an older read (ADR 0024)."""

    def whole(self, read: dict, **changes) -> dict:
        """The whole-set edit an editor that read ``read`` sends: every setting and question."""
        return {**{k: read[k] for k in SETTINGS}, "questions": read["questions"], "revision": read["revision"], **changes}

    async def test_a_question_save_is_not_checked_against_the_revision_and_raises_it_by_one(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.ok("POST", f"/admin/sets/{sid}/publish")
        await self.ok("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private"})

        answer = await self.save_question(sid, read, 3, "Edited")  # read at revision 1; the set is at 3

        self.assertEqual(answer["revision"], 4)

    async def test_a_whole_set_edit_from_before_a_question_save_is_refused(self):
        # The old editor page, or anything else that writes the whole set back: it holds
        # question 3 as it was, and must not put that back over the save it never saw.
        sid = await self.made()
        old_tab, other = await self.detail(sid), await self.detail(sid)
        await self.save_question(sid, other, 3, "Saved through the per-question route")
        before = await stored(self.db, sid)

        status, body = await self.call("PUT", f"/admin/sets/{sid}", self.whole(old_tab, title="From the old tab"))

        self.assertEqual((status, body.get("code")), (409, "stale_revision"), body)
        self.assertEqual(await stored(self.db, sid), before)

    async def test_a_question_save_from_before_a_whole_set_edit_is_refused(self):
        sid = await self.made()
        read = await self.detail(sid)
        reordered = read["questions"][1:] + read["questions"][:1]  # question 3 is now the old question 4
        await self.ok("PUT", f"/admin/sets/{sid}", self.whole(read, questions=reordered))

        await self.refused(sid, {"questions": [self.edit(read, 3, prompt="Meant for the old Q3")]},
                           "stale_questions", [3])

        self.assertEqual((await self.prompts(sid))[2], "Q4")

    async def test_a_whole_set_edit_that_sends_no_revision_still_refuses_older_question_saves(self):
        # The upload script, or an editor page from before the revision existed.
        sid = await self.made()
        read = await self.detail(sid)
        unchecked = {k: v for k, v in self.whole(read, title="Unchecked").items() if k != "revision"}
        await self.ok("PUT", f"/admin/sets/{sid}", unchecked)

        await self.refused(sid, {"questions": [self.edit(read, 8, prompt="From before")]}, "stale_questions", [8])

    async def test_a_settings_change_in_between_does_not_refuse_a_question_save(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "settings": {"title": "Renamed", "time_limit_minutes": 30}})

        await self.save_question(sid, read, 3, "Edited")

        after = await self.detail(sid)
        self.assertEqual((after["title"], after["time_limit_minutes"], after["questions"][2]["prompt"]),
                         ("Renamed", 30, "Edited"))

    async def test_a_status_or_visibility_change_in_between_does_not_refuse_a_question_save(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.ok("POST", f"/admin/sets/{sid}/publish")
        await self.ok("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private"})

        await self.save_question(sid, read, 3, "Edited")

        after = await self.detail(sid)
        self.assertEqual((after["status"], after["visibility"], after["questions"][2]["prompt"]),
                         ("published", "private", "Edited"))

    async def test_a_settings_save_from_before_any_write_is_refused(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save_question(sid, await self.detail(sid), 8, "Someone else's question 8")

        await self.refused(sid, {"revision": read["revision"], "settings": {"title": "Mine"}}, "stale_revision")

    async def test_a_save_of_settings_and_questions_is_one_save(self):
        sid = await self.made()
        read = await self.detail(sid)

        answer = await self.save(sid, {"revision": read["revision"], "settings": {"title": "Both"},
                                       "questions": [self.edit(read, 3, prompt="Edited")]})

        after = await self.detail(sid)
        self.assertEqual((answer["name"], answer["revision"], after["revision"]), ("Both", 2, 2))
        self.assertEqual((after["title"], after["questions"][2]["prompt"], after["question_versions"][2]),
                         ("Both", "Edited", 2))

    async def test_a_save_of_settings_and_questions_from_a_stale_read_writes_neither(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.ok("POST", f"/admin/sets/{sid}/publish")

        await self.refused(sid, {"revision": read["revision"], "settings": {"title": "Both"},
                                 "questions": [self.edit(read, 3, prompt="Edited")]}, "stale_revision")

    async def test_a_question_save_that_names_a_revision_is_checked_against_it(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.ok("POST", f"/admin/sets/{sid}/publish")

        await self.refused(sid, {"revision": read["revision"], "questions": [self.edit(read, 3, prompt="Edited")]},
                           "stale_revision")

    async def test_a_read_that_a_question_save_lands_in_the_middle_of_is_still_safe(self):
        # The detail reads the set row, then the questions with their versions. A question
        # save between the two leaves this caller with the older revision beside the newer
        # question at its newer version: what it holds for each question is what is stored.
        class SavedBetweenTheTwoReads(D1QuizAuthoring):
            rival = None

            async def questions(self, set_id):
                if self.rival is not None:
                    rival, self.rival = self.rival, None
                    await self.save(set_id, rival, None, START)
                return await super().questions(set_id)

        repo = SavedBetweenTheTwoReads(self.db, self.clock)
        service = AuthoringService(repo, self.clock)
        sid = await self.made()
        repo.rival = parse_change({"questions": [{"position": 3, "version": 1, "question": choice("Landed mid-read")}]})

        info, questions, versions, _ = await service.detail(ADMIN_USER, sid)

        self.assertEqual((info.revision, questions[2].prompt, versions), (1, "Landed mid-read", [1, 1, 2] + [1] * 7))
        with self.assertRaises(StaleRevision):  # a whole-quiz write from this read is refused
            await service.save(ADMIN_USER, sid, {"revision": info.revision, "settings": {"title": "Mine"}})
        # A save to the question it read as saved, at the version it read, is not a lost update.
        await service.save(ADMIN_USER, sid, {"questions": [
            {"position": 3, "version": versions[2], "question": choice("On top of what was read")}]})
        self.assertEqual((await self.prompts(sid))[2], "On top of what was read")


class DeleteTest(SaveCase):
    async def test_a_delete_moves_the_later_questions_up(self):
        sid = await self.made()
        read = await self.detail(sid)

        answer = await self.save(sid, {"revision": read["revision"], "delete": [2]})

        self.assertEqual(await self.prompts(sid), ["Q1", "Q3", "Q4", "Q5", "Q6", "Q7", "Q8", "Q9", "Q10"])
        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["question_count"]), (2, 9))
        # Every question that moved is at the new revision; the one before the gap is not.
        self.assertEqual(after["question_versions"], [1] + [2] * 8)
        self.assertEqual(answer["questions"], [{"position": n, "version": 2} for n in range(2, 10)])
        self.assertEqual([q["position"] for q in (await stored(self.db, sid))["questions"]], list(range(9)))

    async def test_a_delete_takes_the_questions_options_with_it(self):
        sid = await self.made()
        await self.save(sid, {"revision": 1, "delete": [2]})
        self.assertEqual(len((await stored(self.db, sid))["options"]), 18)
        self.assertEqual((await self.db.prepare("SELECT COUNT(*) AS n FROM options").first())["n"], 18)

    async def test_editing_question_8_while_someone_deletes_question_8_is_refused(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "delete": [8]})

        await self.refused(sid, {"questions": [self.edit(read, 8, prompt="Edited")]}, "stale_questions", [8])

        self.assertEqual((await self.prompts(sid))[7], "Q9")  # what is at position 8 now

    async def test_editing_question_8_while_someone_deletes_question_2_is_refused(self):
        # The editor's question 8 is the set's question 7 now, and its position 8 holds
        # the old question 9: a save by position would land on the wrong question.
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "delete": [2]})

        await self.refused(sid, {"questions": [self.edit(read, 8, prompt="Edited")]}, "stale_questions", [8])

    async def test_editing_question_1_while_someone_deletes_question_2_saves(self):
        # Nothing about question 1 changed: not its text and not its place.
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "delete": [2]})

        await self.save_question(sid, read, 1, "Edited")

        self.assertEqual((await self.prompts(sid))[:2], ["Edited", "Q3"])

    async def test_editing_the_last_question_after_it_was_deleted_is_refused(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "delete": [10]})

        await self.refused(sid, {"questions": [self.edit(read, 10, prompt="Edited")]}, "stale_questions", [10])
        await self.save_question(sid, read, 9, "Edited")  # nothing moved

    async def test_several_deletes_name_the_questions_as_they_were_read(self):
        sid = await self.made()
        await self.save(sid, {"revision": 1, "delete": [9, 2, 5]})
        self.assertEqual(await self.prompts(sid), ["Q1", "Q3", "Q4", "Q6", "Q7", "Q8", "Q10"])
        self.assertEqual((await self.detail(sid))["question_versions"], [1] + [2] * 6)

    async def test_a_delete_needs_the_sets_revision_and_is_refused_from_a_stale_read(self):
        sid = await self.made()
        read = await self.detail(sid)
        answer = await self.save(sid, {"delete": [2]}, status=422)
        self.assertIn("revision is required", answer["error"])
        await self.save_question(sid, await self.detail(sid), 5, "Edited by someone else")

        await self.refused(sid, {"revision": read["revision"], "delete": [2]}, "stale_revision")

    async def test_a_delete_cannot_leave_the_set_empty_or_name_a_question_it_has_not_got(self):
        sid = await self.made(questions=ten()[:2])
        before = await stored(self.db, sid)

        empty = await self.save(sid, {"revision": 1, "delete": [1, 2]}, status=422)
        missing = await self.save(sid, {"revision": 1, "delete": [3]}, status=422)

        self.assertIn("a set needs at least 1 question", empty["error"])
        self.assertIn("there is no question 3 to delete: the set has 2", missing["error"])
        self.assertEqual(await stored(self.db, sid), before)

    async def test_a_delete_and_an_edit_of_another_question_are_one_save(self):
        sid = await self.made()
        read = await self.detail(sid)

        answer = await self.save(sid, {"revision": 1, "delete": [2], "questions": [self.edit(read, 8, prompt="Edited")]})

        self.assertEqual(await self.prompts(sid), ["Q1", "Q3", "Q4", "Q5", "Q6", "Q7", "Edited", "Q9", "Q10"])
        self.assertEqual(answer["questions"], [{"position": n, "version": 2} for n in range(2, 10)])


class AddTest(SaveCase):
    async def test_adds_go_at_the_end_in_the_order_listed(self):
        sid = await self.made(questions=ten()[:3])

        answer = await self.save(sid, {"revision": 1, "add": [
            {"question": choice("New, first")},
            {"question": written("New, second", key_points=["One point"])},
        ]})

        after = await self.detail(sid)
        self.assertEqual([q["prompt"] for q in after["questions"]], ["Q1", "Q2", "Q3", "New, first", "New, second"])
        self.assertEqual(after["questions"][3], choice("New, first"))
        self.assertEqual(after["questions"][4], written("New, second", key_points=["One point"]))
        self.assertEqual((after["revision"], after["question_versions"]), (2, [1, 1, 1, 2, 2]))
        self.assertEqual(answer["questions"], [{"position": 4, "version": 2}, {"position": 5, "version": 2}])
        self.assertEqual([q["position"] for q in (await stored(self.db, sid))["questions"]], list(range(5)))

    async def test_an_add_at_the_end_does_not_refuse_a_save_to_a_question_already_there(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save(sid, {"revision": read["revision"], "add": [{"question": choice("Q11")}]})

        await self.save_question(sid, read, 8, "Edited")

        self.assertEqual((await self.prompts(sid))[7:], ["Edited", "Q9", "Q10", "Q11"])

    async def test_an_add_that_names_a_position_is_refused(self):
        sid = await self.made(questions=ten()[:3])
        before = await stored(self.db, sid)

        for position in (2, 4, None):
            answer = await self.save(
                sid, {"revision": 1, "add": [{"question": choice("New"), "position": position}]}, status=422)
            self.assertEqual(answer["error"], "added question 1: unknown field 'position'")

        self.assertEqual(await stored(self.db, sid), before)

    async def test_an_add_needs_the_sets_revision(self):
        sid = await self.made(questions=ten()[:3])
        before = await stored(self.db, sid)

        unchecked = await self.save(sid, {"add": [{"question": choice("New")}]}, status=422)

        self.assertIn("revision is required", unchecked["error"])
        self.assertEqual(await stored(self.db, sid), before)
        await self.refused(sid, {"revision": 7, "add": [{"question": choice("New")}]}, "stale_revision")

    async def test_every_question_can_be_deleted_when_the_same_save_adds_one(self):
        sid = await self.made(questions=ten()[:2])

        answer = await self.save(sid, {"revision": 1, "delete": [1, 2], "add": [{"question": choice("New")}]})

        self.assertEqual(await self.prompts(sid), ["New"])
        self.assertEqual(answer["questions"], [{"position": 1, "version": 2}])

    async def test_deletes_adds_and_edits_together_replace_what_a_whole_set_edit_did(self):
        # What the editor page sends when questions were removed, added and changed at once.
        sid = await self.made(questions=ten()[:5])
        read = await self.detail(sid)

        await self.save(sid, {
            "revision": read["revision"],
            "settings": {"title": "Reworked"},
            "questions": [self.edit(read, 4, prompt="Q4, edited")],
            "delete": [1, 3],
            "add": [{"question": choice("New A")}, {"question": choice("New B")}],
        })

        after = await self.detail(sid)
        self.assertEqual([q["prompt"] for q in after["questions"]], ["Q2", "Q4, edited", "Q5", "New A", "New B"])
        self.assertEqual((after["title"], after["revision"], after["question_versions"]), ("Reworked", 2, [2] * 5))
        self.assertEqual(after["question_count"], 5)


class ContentTest(SaveCase):
    """A question saved by itself is stored as a whole-set edit would have stored it."""

    async def test_a_choice_question_can_be_replaced_with_a_written_one_and_back(self):
        sid = await self.made()
        read = await self.detail(sid)
        as_written = written("Explain Q3.", "Model answer.", key_points=["First point", "Second point"])
        as_written["explanation"] = "Why."

        await self.save(sid, {"questions": [{"position": 3, "version": 1, "question": as_written}]})

        after = await self.detail(sid)
        self.assertEqual(after["questions"][2], as_written)
        state = await stored(self.db, sid)
        self.assertEqual(len(state["options"]), 18)  # its two options went with it
        self.assertEqual((state["questions"][2]["kind"], state["questions"][2]["points"]), ("subjective", 1))

        back = choice("Q3 again", ("a", False), ("b", True), ("c", True))
        back["points"] = 2
        await self.save(sid, {"questions": [{"position": 3, "version": after["question_versions"][2], "question": back}]})

        again = await self.detail(sid)
        self.assertEqual(again["questions"][2], back)
        row = (await stored(self.db, sid))["questions"][2]
        self.assertEqual((row["kind"], row["model_answer"], row["key_points"]), ("choice", None, None))
        self.assertEqual(again["questions"][:2] + again["questions"][3:], read["questions"][:2] + read["questions"][3:])

    async def test_options_can_be_added_removed_and_marked_correct(self):
        sid = await self.made()
        read = await self.detail(sid)
        more = choice("Q3", ("yes", False), ("no", True), ("maybe", True), ("never", False))

        await self.save(sid, {"questions": [{"position": 3, "version": 1, "question": more}]})

        self.assertEqual((await self.detail(sid))["questions"][2], more)
        rows = [o for o in (await stored(self.db, sid))["options"]
                if o["question_id"] == (await stored(self.db, sid))["questions"][2]["id"]]
        self.assertEqual([(o["position"], o["body"], o["is_correct"]) for o in rows],
                         [(0, "yes", 0), (1, "no", 1), (2, "maybe", 1), (3, "never", 0)])
        self.assertEqual(read["questions"][3], (await self.detail(sid))["questions"][3])

    async def test_a_question_is_held_to_the_imports_rules_and_nothing_is_written(self):
        sid = await self.made()
        before = await stored(self.db, sid)
        bad = {
            "empty prompt": choice("  "),
            "needs at least 2 options": choice("One option", ("only", True)),
            "needs at least 1 correct option": choice("None correct", ("a", False), ("b", False)),
            "a subjective question needs a model_answer": written("No model answer", "  "),
            "model_answer is only for subjective questions": {**choice("Mixed"), "model_answer": "x"},
            "key_points must be a list of 1 to 6 short texts": written("Too many", key_points=["p"] * 7),
            "points must be a positive number": {**choice("No points"), "points": 0},
            "type must be one of choice, subjective": {**choice("Odd"), "type": "essay"},
        }
        for problem, question in bad.items():
            answer = await self.save(sid, {"questions": [{"position": 3, "version": 1, "question": question}]}, 422)
            self.assertEqual(answer["error"], f"question 3: {problem}")
        added = await self.save(sid, {"revision": 1, "add": [{"question": choice("ok")}, {"question": choice(" ")}]}, 422)
        self.assertEqual(added["error"], "added question 2: empty prompt")
        self.assertEqual(await stored(self.db, sid), before)

    async def test_every_problem_in_a_save_is_reported_at_once(self):
        sid = await self.made()
        answer = await self.save(sid, {
            "questions": [{"position": 3, "version": 1, "question": choice(" ", ("only", True))},
                          {"position": 4, "version": 0, "question": choice("Q4")}],
            "settings": {"difficulty": "brutal"},
            "colour": "red",
        }, status=422)
        self.assertEqual(answer["error"], "unknown field 'colour'; difficulty must be one of easy, medium, hard; "
                         "question 3: empty prompt; question 3: needs at least 2 options; "
                         "question 4: version must be a positive whole number")


class SettingsTest(SaveCase):
    async def test_only_the_settings_named_change(self):
        sid = await self.made(title="Original", description="Kept", time_limit_minutes=15, max_attempts=3,
                              visibility="private", shuffle_options=False)
        read = await self.detail(sid)

        answer = await self.save(sid, {"revision": 1, "settings": {"title": "Renamed", "time_limit_minutes": None}})

        after = await self.detail(sid)
        self.assertEqual(answer, {"id": sid, "name": "Renamed", "revision": 2, "questions": []})
        changed = {"title": "Renamed", "time_limit_minutes": None, "revision": 2, "name": "Renamed"}
        self.assertEqual(after, {**read, **changed})
        self.assertEqual(after["question_versions"], [1] * 10)  # no question was touched

    async def test_a_null_title_brings_the_derived_name_back(self):
        sid = await self.made(title="Typed")
        answer = await self.save(sid, {"revision": 1, "settings": {"title": None}})
        self.assertEqual(answer["name"], "Embeddings and vector space · Set 1")

    async def test_every_setting_can_be_changed(self):
        sid = await self.made()
        new = {"title": "T", "description": "D", "difficulty": "hard", "style": "scenario", "time_limit_minutes": 5,
               "scoring_policy": "partial", "max_attempts": 2, "shuffle_questions": False, "shuffle_options": False,
               "reveal_answers": False, "visibility": "private"}

        await self.save(sid, {"revision": 1, "settings": new})

        after = await self.detail(sid)
        self.assertEqual({k: after[k] for k in new}, new)

    async def test_settings_are_held_to_the_imports_rules(self):
        sid = await self.made()
        before = await stored(self.db, sid)
        bad = {
            "time_limit_minutes must be a positive whole number or null": {"time_limit_minutes": 0},
            "max_attempts must be a positive whole number or null": {"max_attempts": 1.5},
            "style must be one of standard, scenario": {"style": None},
            "visibility must be one of public, private": {"visibility": "hidden"},
            "shuffle_options must be true or false": {"shuffle_options": "yes"},
            "title must be text": {"title": 7},
            "settings: unknown field 'topic'": {"topic": {"slug": "raft", "name": "Raft"}},
            "settings: unknown field 'status'": {"status": "published"},
        }
        for problem, settings in bad.items():
            answer = await self.save(sid, {"revision": 1, "settings": settings}, status=422)
            self.assertEqual(answer["error"], problem)
        null = await self.save(sid, {"revision": 1, "settings": {"visibility": None}}, status=422)
        self.assertEqual(null["error"], "visibility must be one of public, private")
        self.assertEqual(await stored(self.db, sid), before)

    async def test_settings_need_the_sets_revision(self):
        sid = await self.made()
        answer = await self.save(sid, {"settings": {"title": "Unchecked"}}, status=422)
        self.assertIn("revision is required", answer["error"])

    async def test_a_change_of_difficulty_or_style_takes_the_next_number_in_the_new_group(self):
        # ADR 0016, through this route: the same statement writes the set row.
        first = await self.made(difficulty="hard")
        await self.made(difficulty="hard")       # "Hard · Set 2"
        moving = await self.made()                # no difficulty: "Set 1" of its own group
        staying = await self.made()               # "Set 2" of that group

        answer = await self.save(moving, {"revision": 1, "settings": {"difficulty": "hard"}})

        self.assertEqual(answer["name"], "Embeddings and vector space · Hard · Set 3")
        self.assertEqual((await self.detail(staying))["seq"], 2)  # not renumbered
        self.assertEqual((await self.detail(first))["seq"], 1)
        alone = await self.save(moving, {"revision": 2, "settings": {"style": "scenario"}})
        self.assertEqual(alone["name"], "Embeddings and vector space · Hard · Scenario · Set 1")
        kept = await self.save(moving, {"revision": 3, "settings": {"title": None, "description": "Same group"}})
        self.assertEqual(kept["name"], "Embeddings and vector space · Hard · Scenario · Set 1")

    async def test_a_number_still_taken_is_a_conflict_and_nothing_is_written(self):
        # Unreachable by ordinary requests (ADR 0016): a trigger writes a rival row inside
        # the statement that takes the number.
        sid = await self.made()
        self.db.executescript(
            "CREATE TRIGGER rival BEFORE UPDATE OF seq ON quiz_sets BEGIN "
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, scoring_policy, status, "
            "created_by, created_at, updated_at) VALUES (NEW.topic_id, NEW.subtopic_id, NEW.difficulty, "
            "NEW.style, NEW.seq, 'partial', 'draft', NEW.created_by, 1, 1); END;"
        )
        before = await stored(self.db, sid)

        status, body = await self.call("PATCH", f"/admin/sets/{sid}", {"revision": 1, "settings": {"difficulty": "hard"}})

        self.assertEqual(status, 409, body)
        self.assertEqual(list(body), ["error"])
        self.assertIn("nothing was saved", body["error"])
        self.assertEqual(await stored(self.db, sid), before)


class RequestTest(SaveCase):
    async def test_a_body_that_is_not_a_change_is_422(self):
        sid = await self.made()
        before = await stored(self.db, sid)
        bad = [
            (None, "request body must be a JSON object"),
            ([], "request body must be a JSON object"),
            ({}, "nothing to save: name settings, questions, delete or add"),
            ({"revision": 1}, "nothing to save: name settings, questions, delete or add"),
            ({"revision": 1, "settings": {}, "questions": [], "delete": [], "add": []},
             "nothing to save: name settings, questions, delete or add"),
            ({"revision": "1", "delete": [1]}, "revision must be a positive whole number"),
            ({"questions": {}}, "questions must be a list"),
            ({"questions": ["x"]}, "questions item 1 must be an object with position, version and question"),
            ({"questions": [{"position": 0, "version": 1, "question": choice("Q")}]},
             "questions item 1: position must be a whole number from 1"),
            ({"questions": [{"position": 3, "question": choice("Q")}]}, "question 3: version must be a positive whole number"),
            ({"questions": [{"position": 3, "version": True, "question": choice("Q")}]},
             "question 3: version must be a positive whole number"),
            ({"questions": [{"position": 3, "version": 1}]}, "question 3 must be an object"),
            ({"questions": [{"position": 3, "version": 1, "question": choice("a")},
                            {"position": 3, "version": 1, "question": choice("b")}]}, "question 3 is named twice"),
            ({"revision": 1, "delete": 2}, "delete must be a list of question positions"),
            ({"revision": 1, "delete": [2, 2]}, "delete names question 2 twice"),
            ({"revision": 1, "delete": ["2"]}, "delete: a position must be a whole number from 1"),
            ({"revision": 1, "delete": [3], "questions": [{"position": 3, "version": 1, "question": choice("Q")}]},
             "question 3 is both changed and deleted"),
            ({"revision": 1, "add": {}}, "add must be a list"),
            ({"revision": 1, "add": ["x"]}, "added question 1 must be an object with question"),
            ({"revision": 1, "add": [{}]}, "added question 1 must be an object"),
            ({"questions": [{"position": 3, "version": 1, "question": choice("Q"), "colour": "red"}]},
             "question 3: unknown field 'colour'"),
            ({"revision": 1, "settings": []}, "settings must be an object"),
        ]
        for body, problem in bad:
            answer = await self.save(sid, body, status=422)
            self.assertEqual(answer["error"], problem, body)
        self.assertEqual(await stored(self.db, sid), before)

    async def test_a_body_that_is_not_json_is_422(self):
        from quiz_app.api import MALFORMED

        sid = await self.made()
        answer = await self.save(sid, MALFORMED, status=422)
        self.assertEqual(answer["error"], "request body must be a JSON object")

    async def test_a_solver_is_refused_before_the_body_is_looked_at(self):
        sid = await self.made()
        for body in ({"questions": [{"position": 3, "version": 1, "question": choice("Q")}]}, {"nonsense": 1}, None):
            status, answer = await self.call("PATCH", f"/admin/sets/{sid}", body, SOLVER)
            self.assertEqual((status, answer), (403, {"error": "admin only"}))

    async def test_a_missing_set_is_404_whatever_is_sent(self):
        for body in ({"questions": [{"position": 3, "version": 1, "question": choice("Q")}]},
                     {"revision": 1, "delete": [1]}, {"nonsense": 1}):
            status, answer = await self.call("PATCH", "/admin/sets/999", body)
            self.assertEqual((status, answer), (404, {"error": "quiz set not found"}))

    async def test_a_question_the_set_has_not_got_is_stale_not_a_crash(self):
        sid = await self.made(questions=ten()[:3])
        await self.refused(sid, {"questions": [{"position": 7, "version": 1, "question": choice("Q")}]},
                           "stale_questions", [7])
        await self.refused(sid, {"questions": [{"position": 3, "version": 5, "question": choice("Q")}]},
                           "stale_questions", [3])  # a version ahead of the question is stale too


class RepositoryTest(SaveCase):
    """Straight at the repository: the check is made by the write, not before it."""

    def new_db(self):
        self.conn = sqlite3.connect(":memory:", factory=FlakyConnection)
        self.addCleanup(self.conn.close)
        return fresh_db(self.conn)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.repo = D1QuizAuthoring(self.db, self.clock)
        self.service = AuthoringService(self.repo, self.clock)

    def edit_of(self, position: int, version: int, prompt: str) -> SetChange:
        [question] = QuizValidator.parse_update(sample_import(questions=[choice(prompt, ("a", True), ("b", False), ("c", True))])).questions
        return SetChange(None, {}, (QuestionEdit(position - 1, version, question),))

    async def test_two_writers_of_one_question_cannot_both_get_past_the_check(self):
        # As two requests that have both already passed every check the service makes.
        sid = await self.made()

        self.assertEqual(await self.repo.save(sid, self.edit_of(3, 1, "First"), None, START), 2)
        saved = await stored(self.db, sid)
        with self.assertRaises(StaleQuestions) as caught:
            await self.repo.save(sid, self.edit_of(3, 1, "Second"), None, START)

        self.assertEqual(caught.exception.positions, (3,))
        self.assertEqual(await stored(self.db, sid), saved)

    async def test_a_failure_at_any_statement_of_a_save_leaves_the_set_exactly_as_it_was(self):
        async def a_save():
            """A fresh five-question set and a save that does everything a save can do to it."""
            a_save.made = getattr(a_save, "made", 0) + 1
            sid = await self.made(questions=ten()[:5],
                                  subtopic={"slug": f"copy-{a_save.made}", "name": f"Copy {a_save.made}"})
            read = await self.detail(sid)
            change, _ = placed(parse_change({
                "revision": 1, "settings": {"title": "Reworked", "difficulty": "hard"},
                "questions": [self.edit(read, 4, prompt="Q4, edited")],
                "delete": [1, 3],
                "add": [{"question": choice("New A", ("a", True), ("b", False), ("c", True))},
                        {"question": written("New B")}],
            }), 5)
            settings = replace(_settings_of(await self.repo.get(sid)), **change.settings)
            return sid, change, settings

        # How many statements the save sends: arm far past its end and see how many it ran.
        sid, change, settings = await a_save()
        before = await stored(self.db, sid)
        self.conn.arm(10_000)
        await self.repo.save(sid, change, settings, START)
        statements = self.conn._seen
        self.conn.disarm()
        self.assertNotEqual(await stored(self.db, sid), before)
        self.assertEqual(await self.prompts(sid), ["Q2", "Q4, edited", "Q5", "New A", "New B"])
        self.assertGreater(statements, 15)

        for fail_at in range(1, statements + 1):
            sid, change, settings = await a_save()
            before = await stored(self.db, sid)
            self.conn.arm(fail_at)
            with self.assertRaises(RuntimeError):
                await self.repo.save(sid, change, settings, START)
            self.conn.disarm()
            self.assertEqual(await stored(self.db, sid), before, f"statement {fail_at} of {statements}")

    async def test_a_stale_question_stops_the_save_before_anything_is_written(self):
        sid = await self.made()
        read = await self.detail(sid)
        await self.save_question(sid, read, 8, "Someone else's")
        before = await stored(self.db, sid)
        change = parse_change({"questions": [self.edit(read, 3, prompt="Mine 3"), self.edit(read, 8, prompt="Mine 8")]})

        self.conn.arm(10_000)
        with self.assertRaises(StaleQuestions) as caught:
            await self.repo.save(sid, change, None, START)
        ran = self.conn._seen
        self.conn.disarm()

        # Statement 1 raises the revision, 2 and 3 are the two guards, and the batch ends at
        # the second of them: nothing after it ran but the two reads that word the refusal.
        self.assertEqual(ran, 3 + 2)
        self.assertEqual(caught.exception.positions, (8,))
        self.assertEqual(await stored(self.db, sid), before)

    async def test_a_save_that_fails_part_way_leaves_every_version_where_it_was(self):
        sid = await self.made()
        [good] = self.edit_of(3, 1, "Good").edits
        [bad] = self.edit_of(8, 1, "Bad").edits
        bad = QuestionEdit(bad.index, bad.version, type(bad.question)(
            prompt="Bad", options=bad.question.options + (("x", 2),)))  # violates the CHECK on is_correct
        before = await stored(self.db, sid)

        with self.assertRaises(sqlite3.IntegrityError):
            await self.repo.save(sid, SetChange(None, {}, (good, bad)), None, START)

        self.assertEqual(await stored(self.db, sid), before)
        self.assertEqual(await self.repo.save(sid, SetChange(None, {}, (good,)), None, START), 2)

    async def test_a_save_that_loses_the_race_with_a_delete_of_the_set_is_not_found(self):
        sid = await self.made()
        other = await self.made(subtopic=None)
        await self.repo.delete(sid)
        with self.assertRaises(NotFound):
            await self.repo.save(sid, self.edit_of(3, 1, "Too late"), None, START)
        added = parse_change({"revision": 1, "add": [{"question": choice("Too late")}]})
        with self.assertRaises(NotFound):
            await self.repo.save(sid, placed(added, 10)[0], None, START)
        self.assertEqual((await self.db.prepare("SELECT COUNT(*) AS n FROM questions").first())["n"], 10)
        self.assertEqual(len((await stored(self.db, other))["questions"]), 10)

    async def test_a_save_leaves_every_other_set_alone(self):
        sid = await self.made()
        other = await self.made(subtopic=None)
        before = await stored(self.db, other)
        read = await self.detail(sid)

        await self.save(sid, {"revision": 1, "delete": [2], "add": [{"question": choice("New")}],
                              "questions": [self.edit(read, 5, prompt="Edited")]})

        self.assertEqual(await stored(self.db, other), before)


if __name__ == "__main__":
    unittest.main()
