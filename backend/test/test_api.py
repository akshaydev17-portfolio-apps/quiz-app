"""The HTTP API over a fresh SQLite-backed D1: routes, status codes, wire shapes, answer secrecy.

Run:  python3 test/test_api.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "test"))

from helpers import authored_key, fresh_db, sample_import  # noqa: E402

from quiz_app.api import MALFORMED, decode_body  # noqa: E402
from quiz_app.auth import CloudflareAccessIdentity, Identity, parse_emails  # noqa: E402
from quiz_app.clock import FakeClock  # noqa: E402
from quiz_app.composition import build_api  # noqa: E402

ADMIN = Identity("admin@example.com")
ALICE = Identity("alice@example.com")
BOB = Identity("bob@example.com")
START = 1_700_000_000_000
LIMIT_MS = 15 * 60_000
P = "/quiz/api"
SECRET_KEYS = ('"is_correct"', '"correct"', '"explanation"', '"awarded_points"')


class ApiCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = fresh_db()
        self.clock = FakeClock(START)
        self.api = build_api(self.db, [ADMIN.email], self.clock)

    async def call(self, method, path, body=None, ident=ALICE):
        return await self.api.handle(method, P + path, body, ident)

    async def ok(self, method, path, body=None, ident=ALICE, status=200):
        got, payload = await self.call(method, path, body, ident)
        self.assertEqual(got, status, payload)
        return payload

    async def publish(self, **overrides) -> int:
        made = await self.ok("POST", "/admin/sets", sample_import(**overrides), ADMIN, 201)
        await self.ok("POST", f"/admin/sets/{made['id']}/publish", None, ADMIN)
        return made["id"]

    async def start(self, sid, ident=ALICE) -> dict:
        return await self.ok("POST", f"/sets/{sid}/attempts", None, ident, 201)

    async def key(self, aid):
        """The paper's questions with their correct options, by paper id, in authored order."""
        return await authored_key(self.db, aid)

    async def answer(self, aid, qid, option_ids, ident=ALICE):
        return await self.call("PUT", f"/attempts/{aid}/answers/{qid}", {"option_ids": sorted(option_ids)}, ident)


class AuthAndMeTest(ApiCase):
    async def test_no_identity_401(self):
        status, body = await self.call("GET", "/topics", ident=None)
        self.assertEqual((status, body), (401, {"error": "sign-in required"}))

    async def test_paths_outside_the_api_are_404_even_anonymous(self):
        self.assertEqual((await self.api.handle("GET", "/quiz/admin", None, None))[0], 404)
        self.assertEqual((await self.api.handle("GET", "/other/me", None, ALICE))[0], 404)

    async def test_me_and_rename(self):
        self.assertEqual(
            await self.ok("GET", "/me"),
            {"email": "alice@example.com", "display_name": None, "role": "solver"},
        )
        renamed = await self.ok("PATCH", "/me", {"display_name": " A "})
        self.assertEqual(renamed["display_name"], "A")
        self.assertEqual((await self.ok("GET", "/me"))["display_name"], "A")
        for bad in ({"display_name": ""}, {"display_name": "x" * 61}, {"display_name": 5}, {}):
            self.assertEqual((await self.call("PATCH", "/me", bad))[0], 422, bad)
        self.assertEqual((await self.call("PATCH", "/me", ["x"]))[0], 422)

    async def test_admin_role_comes_from_admin_emails(self):
        self.assertEqual((await self.ok("GET", "/me", ident=ADMIN))["role"], "admin")

    async def test_every_route_upserts_the_user(self):
        await self.ok("GET", "/topics", ident=BOB)
        row = await self.db.prepare("SELECT email FROM users WHERE email = ?").bind(BOB.email).first()
        self.assertIsNotNone(row)

    async def test_solver_cannot_use_admin_routes(self):
        sid = await self.publish()
        calls = [
            ("GET", "/admin/sets", None),
            ("POST", "/admin/sets", sample_import()),
            ("POST", f"/admin/sets/{sid}/publish", None),
            ("POST", f"/admin/sets/{sid}/archive", None),
            ("POST", f"/admin/sets/{sid}/clone", None),
            ("GET", f"/admin/sets/{sid}", None),
            ("PUT", f"/admin/sets/{sid}", sample_import(revision=1)),
            ("DELETE", f"/admin/sets/{sid}", {"revision": 1}),
        ]
        for method, path, body in calls:
            status, payload = await self.call(method, path, body, ALICE)
            self.assertEqual((status, payload), (403, {"error": "admin only"}), path)

    async def test_unknown_route_404_and_bad_json_422(self):
        self.assertEqual(await self.call("GET", "/nope"), (404, {"error": "not found"}))
        self.assertEqual((await self.call("DELETE", "/me"))[0], 404)
        self.assertEqual((await self.call("GET", "/sets/abc"))[0], 404)
        self.assertEqual((await self.call("GET", "/sets/1/attempts"))[0], 404)
        self.assertEqual((await self.call("PATCH", "/me", MALFORMED))[0], 422)
        self.assertEqual((await self.call("POST", "/admin/sets", MALFORMED, ADMIN))[0], 422)
        self.assertEqual((await self.call("POST", "/admin/sets", [1], ADMIN))[0], 422)
        self.assertEqual((await self.call("POST", "/admin/sets", {"topic": 1}, ADMIN))[0], 422)

    async def test_trailing_slash_is_ignored(self):
        self.assertEqual((await self.call("GET", "/me/"))[0], 200)

    async def test_decode_body(self):
        self.assertIsNone(decode_body(None))
        self.assertIsNone(decode_body("  "))
        self.assertEqual(decode_body('{"a": 1}'), {"a": 1})
        self.assertIs(decode_body("{nope"), MALFORMED)

    async def test_cloudflare_access_fails_closed_when_get_identity_raises(self):
        class _Access:
            async def getIdentity(self):
                raise RuntimeError("Access lookup failed")

        provider = CloudflareAccessIdentity(SimpleNamespace(access=_Access()), retry_delay_s=0, log=lambda _: None)
        self.assertIsNone(await provider.identify(None))

    async def test_cloudflare_access_fails_closed_on_an_unreadable_identity(self):
        class _Identity:
            @property
            def email(self):
                raise RuntimeError("proxy gone")

        class _Access:
            async def getIdentity(self):
                return _Identity()

        provider = CloudflareAccessIdentity(SimpleNamespace(access=_Access()), retry_delay_s=0, log=lambda _: None)
        self.assertIsNone(await provider.identify(None))

    def test_parse_emails(self):
        self.assertEqual(parse_emails(" A@x.com, ,b@Y.com,"), frozenset({"a@x.com", "b@y.com"}))
        self.assertEqual(parse_emails(None), frozenset())
        self.assertEqual(parse_emails(""), frozenset())


class AdminTest(ApiCase):
    async def test_import_publish_clone_archive_list(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN, 201)
        self.assertEqual(made["name"], "Embeddings and vector space · Set 1")
        listed = await self.ok("GET", "/admin/sets", ident=ADMIN)
        self.assertEqual(
            listed["sets"],
            [{
                "id": made["id"], "topic": "RAG", "subtopic": "Embeddings and vector space",
                "name": made["name"], "status": "draft", "visibility": "public",
                "question_count": 3, "attempt_count": 0, "revision": 1,
            }],
        )
        self.assertEqual(await self.ok("POST", f"/admin/sets/{made['id']}/publish", ident=ADMIN),
                         {"id": made["id"], "status": "published", "revision": 2})
        clone = await self.ok("POST", f"/admin/sets/{made['id']}/clone", ident=ADMIN)
        self.assertEqual((clone["status"], clone["revision"]), ("draft", 1))
        self.assertNotEqual(clone["id"], made["id"])
        self.assertEqual(await self.ok("POST", f"/admin/sets/{made['id']}/archive", ident=ADMIN),
                         {"id": made["id"], "status": "archived", "revision": 3})

    async def test_missing_set_404(self):
        for action in ("publish", "archive", "clone"):
            self.assertEqual((await self.call("POST", f"/admin/sets/999/{action}", None, ADMIN))[0], 404)

    async def test_edit_into_a_group_where_the_number_is_taken_renumbers(self):
        plain = await self.ok("POST", "/admin/sets", sample_import(), ADMIN, 201)
        await self.ok("POST", "/admin/sets", sample_import(difficulty="hard"), ADMIN, 201)

        edited = await self.ok("PUT", f"/admin/sets/{plain['id']}", sample_import(difficulty="hard"), ADMIN)

        # The id, the (re-derived) name, and the revision the edit raised the set to.
        self.assertEqual(
            edited, {"id": plain["id"], "name": "Embeddings and vector space · Hard · Set 2", "revision": 2})

    async def test_edit_whose_number_is_still_taken_is_409_and_changes_nothing(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN, 201)
        # A rival row takes, in the destination group, the number this edit takes
        # (see GroupChangeTest in test_authoring.py).
        self.db.executescript(
            "CREATE TRIGGER rival_set AFTER UPDATE OF difficulty ON quiz_sets BEGIN "
            "INSERT INTO quiz_sets (topic_id, subtopic_id, difficulty, style, seq, created_by, created_at, updated_at) "
            "VALUES (NEW.topic_id, NEW.subtopic_id, NEW.difficulty, NEW.style, NEW.seq, NEW.created_by, 0, 0); END;"
        )
        before = await self.ok("GET", f"/admin/sets/{made['id']}", ident=ADMIN)

        status, body = await self.call(
            "PUT", f"/admin/sets/{made['id']}", sample_import(difficulty="hard", title="Edited title"), ADMIN
        )

        self.assertEqual(status, 409, body)
        self.assertEqual(list(body), ["error"])
        self.assertIn("nothing was saved", body["error"])
        self.assertEqual(await self.ok("GET", f"/admin/sets/{made['id']}", ident=ADMIN), before)


#: The settings an edit sends back, as the admin editor picks them out of what it read.
EDITABLE = ("title", "description", "difficulty", "style", "scoring_policy", "time_limit_minutes",
            "max_attempts", "shuffle_questions", "shuffle_options", "reveal_answers", "visibility")


class RevisionTest(ApiCase):
    """The revision on the wire: where the admin routes return it, how a write sends it
    back, and what a stale one gets (ADR 0015)."""

    async def made(self, **overrides) -> dict:
        return await self.ok("POST", "/admin/sets", sample_import(**overrides), ADMIN, 201)

    async def detail(self, sid: int) -> dict:
        return await self.ok("GET", f"/admin/sets/{sid}", ident=ADMIN)

    def edit_of(self, detail: dict, **changes) -> dict:
        """What an editor that read ``detail`` sends to save it, with ``changes``."""
        return {**{k: detail[k] for k in EDITABLE}, "questions": detail["questions"],
                "revision": detail["revision"], **changes}

    async def test_the_detail_adds_the_revision_the_attempt_count_and_the_slugs(self):
        sid = await self.publish()
        await self.start(sid)
        await self.start(sid, BOB)

        detail = await self.detail(sid)

        self.assertEqual(
            {k: detail[k] for k in ("revision", "attempt_count", "topic", "topic_slug", "subtopic", "subtopic_slug")},
            {"revision": 2, "attempt_count": 2, "topic": "RAG", "topic_slug": "rag",
             "subtopic": "Embeddings and vector space", "subtopic_slug": "embeddings"},
        )
        # Every field the editor read before is still there, under the same name.
        self.assertLessEqual(
            {"id", "name", "topic", "subtopic", "status", "seq", "question_count", "difficulty", "style",
             "title", "description", "time_limit_minutes", "scoring_policy", "max_attempts",
             "shuffle_questions", "shuffle_options", "reveal_answers", "visibility", "questions"},
            set(detail),
        )

    async def counts(self, sid: int) -> tuple[int, int]:
        detail = await self.detail(sid)
        return detail["attempt_count"], detail["open_attempt_count"]

    async def test_a_set_nobody_has_started_has_no_open_attempt(self):
        self.assertEqual(await self.counts(await self.publish()), (0, 0))

    async def test_an_attempt_in_progress_is_open_until_it_is_submitted(self):
        sid, other = await self.publish(), await self.publish()
        mine = await self.start(sid)
        await self.start(sid, BOB)
        self.assertEqual(await self.counts(sid), (2, 2))
        self.assertEqual(await self.counts(other), (0, 0))

        await self.ok("POST", f"/attempts/{mine['attempt']['id']}/submit")

        self.assertEqual(await self.counts(sid), (2, 1))

    async def test_an_attempt_is_not_open_from_its_deadline_on_whether_or_not_it_has_been_closed(self):
        sid = await self.publish()
        await self.start(sid)
        self.clock.advance(LIMIT_MS - 1)
        self.assertEqual(await self.counts(sid), (1, 1))
        self.clock.advance(1)
        self.assertEqual(await self.counts(sid), (1, 0))
        [row] = (await self.db.prepare("SELECT status FROM attempts").all()).results
        self.assertEqual(row["status"], "in_progress")  # counting it closed nothing

        await self.ok("GET", "/attempts")  # the solver's own read expires it

        self.assertEqual(await self.counts(sid), (1, 0))

    async def test_an_untimed_attempt_stays_open_however_long_it_runs(self):
        sid = await self.publish(time_limit_minutes=None)
        mine = await self.start(sid)
        self.clock.advance(1000 * LIMIT_MS)
        self.assertEqual(await self.counts(sid), (1, 1))
        await self.ok("POST", f"/attempts/{mine['attempt']['id']}/submit")
        self.assertEqual(await self.counts(sid), (1, 0))

    async def test_a_paused_attempt_stays_open_past_its_deadline_and_runs_out_once_resumed(self):
        sid = await self.publish()
        path = f"/attempts/{(await self.start(sid))['attempt']['id']}"
        self.clock.advance(LIMIT_MS // 3)
        await self.ok("POST", f"{path}/pause")
        self.clock.advance(10 * LIMIT_MS)
        self.assertEqual(await self.counts(sid), (1, 1))
        await self.ok("POST", f"{path}/resume")
        self.assertEqual(await self.counts(sid), (1, 1))
        self.clock.advance(LIMIT_MS)
        self.assertEqual(await self.counts(sid), (1, 0))

    async def test_a_whole_topic_set_has_no_subtopic_and_no_subtopic_slug(self):
        made = await self.made(subtopic=None)
        detail = await self.detail(made["id"])
        self.assertEqual((detail["subtopic"], detail["subtopic_slug"], detail["topic_slug"]), (None, None, "rag"))
        [listed] = (await self.ok("GET", "/admin/sets", ident=ADMIN))["sets"]
        self.assertIsNone(listed["subtopic"])

    async def test_the_list_gives_each_sets_subtopic_and_revision(self):
        first = await self.made()
        second = await self.made(subtopic={"slug": "chunking", "name": "Chunking"})
        await self.ok("POST", f"/admin/sets/{first['id']}/publish", None, ADMIN)

        listed = {s["id"]: s for s in (await self.ok("GET", "/admin/sets", ident=ADMIN))["sets"]}

        self.assertEqual((listed[first["id"]]["subtopic"], listed[first["id"]]["revision"]),
                         ("Embeddings and vector space", 2))
        self.assertEqual((listed[second["id"]]["subtopic"], listed[second["id"]]["revision"]), ("Chunking", 1))

    async def test_what_the_detail_returns_can_be_imported_again_as_written(self):
        made = await self.made(title="Original", difficulty="hard")
        detail = await self.detail(made["id"])

        # An export: the detail, with the topic and subtopic named as an import names them.
        exported = {
            **{k: detail[k] for k in EDITABLE}, "questions": detail["questions"],
            "topic": {"slug": detail["topic_slug"], "name": detail["topic"]},
            "subtopic": {"slug": detail["subtopic_slug"], "name": detail["subtopic"]},
        }
        again = await self.ok("POST", "/admin/sets", exported, ADMIN, 201)

        copy = await self.detail(again["id"])
        same = EDITABLE + ("questions", "topic", "topic_slug", "subtopic", "subtopic_slug")
        self.assertEqual({k: copy[k] for k in same}, {k: detail[k] for k in same})
        self.assertEqual((await self.db.prepare("SELECT COUNT(*) AS n FROM topics").first())["n"], 1)
        self.assertEqual((await self.db.prepare("SELECT COUNT(*) AS n FROM subtopics").first())["n"], 1)

    async def test_every_write_answers_with_the_new_revision(self):
        made = await self.made()
        sid = made["id"]
        self.assertEqual(made["revision"], 1)
        seen = [
            (await self.ok("PUT", f"/admin/sets/{sid}", sample_import(title="T"), ADMIN))["revision"],
            (await self.ok("POST", f"/admin/sets/{sid}/publish", None, ADMIN))["revision"],
            (await self.ok("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private"}, ADMIN))["revision"],
            (await self.ok("POST", f"/admin/sets/{sid}/archive", {}, ADMIN))["revision"],
        ]
        self.assertEqual(seen, [2, 3, 4, 5])
        self.assertEqual((await self.detail(sid))["revision"], 5)

    async def test_an_edit_from_a_stale_read_is_409_and_changes_nothing(self):
        made = await self.made()
        path = f"/admin/sets/{made['id']}"
        first, second = await self.detail(made["id"]), await self.detail(made["id"])

        await self.ok("PUT", path, self.edit_of(first, title="The first editor's title"), ADMIN)
        saved = await self.detail(made["id"])
        status, body = await self.call("PUT", path, self.edit_of(second, questions=second["questions"][:1]), ADMIN)

        self.assertEqual(status, 409, body)
        self.assertEqual(sorted(body), ["code", "error"])
        self.assertEqual(body["code"], "stale_revision")
        self.assertIn("nothing was saved", body["error"])
        self.assertEqual(await self.detail(made["id"]), saved)
        self.assertEqual((saved["title"], len(saved["questions"])), ("The first editor's title", 3))

    async def test_an_edit_that_sends_no_revision_still_saves(self):
        # The admin page and the upload script as they were before the revision existed.
        made = await self.made()
        path = f"/admin/sets/{made['id']}"
        old = {k: v for k, v in self.edit_of(await self.detail(made["id"])).items() if k != "revision"}

        await self.ok("PUT", path, {**old, "title": "One"}, ADMIN)
        got = await self.ok("PUT", path, {**old, "title": "Two"}, ADMIN)

        self.assertEqual((got["revision"], (await self.detail(made["id"]))["title"]), (3, "Two"))

    async def test_the_other_writes_take_the_revision_in_their_body(self):
        made = await self.made()
        sid = made["id"]
        await self.ok("PUT", f"/admin/sets/{sid}", sample_import(title="Edited since"), ADMIN)  # now at 2
        before = await self.detail(sid)
        stale = [
            ("POST", f"/admin/sets/{sid}/publish", {"revision": 1}),
            ("POST", f"/admin/sets/{sid}/archive", {"revision": 1}),
            ("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private", "revision": 1}),
            ("DELETE", f"/admin/sets/{sid}", {"revision": 1}),
        ]
        for method, path, body in stale:
            status, payload = await self.call(method, path, body, ADMIN)
            self.assertEqual((status, payload.get("code")), (409, "stale_revision"), path)
        self.assertEqual(await self.detail(sid), before)

        self.assertEqual(await self.ok("POST", f"/admin/sets/{sid}/publish", {"revision": 2}, ADMIN),
                         {"id": sid, "status": "published", "revision": 3})
        await self.ok("DELETE", f"/admin/sets/{sid}", {"revision": 3}, ADMIN, 204)
        self.assertEqual((await self.call("GET", f"/admin/sets/{sid}", None, ADMIN))[0], 404)

    async def test_a_delete_with_no_body_is_not_checked(self):
        made = await self.made()
        await self.ok("PUT", f"/admin/sets/{made['id']}", sample_import(title="Edited since"), ADMIN)
        await self.ok("DELETE", f"/admin/sets/{made['id']}", None, ADMIN, 204)
        self.assertEqual((await self.ok("GET", "/admin/sets", ident=ADMIN))["sets"], [])

    async def test_a_revision_that_is_not_a_positive_whole_number_is_422(self):
        made = await self.made()
        sid = made["id"]
        for bad in (0, -3, "1", 1.5, True):
            for method, path, body in (
                ("PUT", f"/admin/sets/{sid}", sample_import(revision=bad)),
                ("POST", f"/admin/sets/{sid}/publish", {"revision": bad}),
                ("POST", f"/admin/sets/{sid}/visibility", {"visibility": "private", "revision": bad}),
                ("DELETE", f"/admin/sets/{sid}", {"revision": bad}),
            ):
                got = await self.call(method, path, body, ADMIN)
                self.assertEqual(got, (422, {"error": "revision must be a positive whole number"}), (path, bad))
        self.assertEqual((await self.detail(sid))["revision"], 1)

    async def test_a_body_that_is_not_an_object_is_422_not_an_unchecked_write(self):
        # A caller that meant to send a revision and sent broken JSON must not be let
        # through as if it had sent none.
        made = await self.made()
        sid = made["id"]
        for body in (MALFORMED, [1], "1", 1):
            for method, path in (("POST", f"/admin/sets/{sid}/publish"), ("POST", f"/admin/sets/{sid}/archive"),
                                 ("DELETE", f"/admin/sets/{sid}"), ("PUT", f"/admin/sets/{sid}")):
                status, payload = await self.call(method, path, body, ADMIN)
                self.assertEqual(status, 422, (method, path, body, payload))
        detail = await self.detail(sid)
        self.assertEqual((detail["revision"], detail["status"]), (1, "draft"))

    async def test_taking_a_quiz_does_not_raise_its_revision(self):
        sid = await self.publish()
        before = (await self.detail(sid))["revision"]
        aid = (await self.start(sid))["attempt"]["id"]
        await self.ok("POST", f"/attempts/{aid}/submit")
        after = await self.detail(sid)
        self.assertEqual((after["revision"], after["attempt_count"]), (before, 1))


class FlowTest(ApiCase):
    async def test_full_flow(self):
        sid = await self.publish()
        topics = await self.ok("GET", "/topics")
        self.assertEqual(len(topics["topics"]), 1)
        [group] = topics["topics"][0]["groups"]
        [card] = group["sets"]
        self.assertEqual(group["subtopic"]["name"], "Embeddings and vector space")
        self.assertEqual(
            (card["id"], card["short_name"], card["question_count"], card["last"], card["open_attempt"]),
            (sid, "Set 1", 3, None, None),
        )

        started = await self.start(sid)
        aid = started["attempt"]["id"]
        self.assertEqual(started["attempt"]["deadline_at"], START + LIMIT_MS)
        self.assertEqual(started["server_now"], START)
        self.assertEqual(started["set"], {"name": card["name"], "topic": "RAG", "subtopic": "Embeddings and vector space"})
        resumed = await self.ok("POST", f"/sets/{sid}/attempts")
        self.assertEqual(resumed["attempt"]["id"], aid)

        q1, q2, q3 = await self.key(aid)
        status, body = await self.answer(aid, q1.question_id, q1.correct)
        self.assertEqual((status, body), (204, None))
        await self.answer(aid, q2.question_id, q2.correct)
        again = await self.ok("GET", f"/attempts/{aid}")
        self.assertEqual(again["selections"][str(q1.question_id)], sorted(q1.correct))
        self.assertTrue(all(isinstance(k, str) for k in again["selections"]))

        self.assertEqual(await self.call("GET", f"/attempts/{aid}/results"), (409, {"error": "attempt in progress"}))
        self.assertEqual(await self.ok("POST", f"/attempts/{aid}/submit"), {"attempt_id": aid, "status": "submitted"})
        self.assertEqual(await self.ok("POST", f"/attempts/{aid}/submit"), {"attempt_id": aid, "status": "submitted"})

        results = await self.ok("GET", f"/attempts/{aid}/results")
        self.assertEqual(results["attempt"]["status"], "submitted")
        # +2 per correct tick: q1 3 x 2 + q2 2 x 2, and q3 left blank costs 2. Max = 2 x 6 correct options.
        self.assertEqual((results["attempt"]["score"], results["attempt"]["max_score"]), (8, 12))
        self.assertEqual(
            results["set"],
            {"id": sid, "name": card["name"], "topic": "RAG", "scoring_policy": "negative_marking", "reveal_answers": True},
        )
        served = {q["id"]: q for q in results["questions"]}
        first = served[q1.question_id]
        self.assertEqual((first["points"], first["awarded_points"], first["is_correct"]), (6, 6, True))
        self.assertEqual(first["explanation"], "Vectors from different models are not comparable.")
        self.assertEqual(
            {o["id"] for o in first["options"] if o["correct"]}, set(q1.correct)
        )
        self.assertEqual({o["id"] for o in first["options"] if o["selected"]}, set(q1.correct))
        last_q = served[q3.question_id]
        self.assertEqual((last_q["awarded_points"], last_q["is_correct"]), (-2, False))
        self.assertTrue(all(not o["selected"] for o in last_q["options"]))

        [card] = (await self.ok("GET", "/topics"))["topics"][0]["groups"][0]["sets"]
        self.assertEqual(card["last"], {"attempt_id": aid, "status": "submitted", "score": 8, "max_score": 12,
                                        "provisional": False})
        self.assertIsNone(card["open_attempt"])

        intro = await self.ok("GET", f"/sets/{sid}")
        self.assertEqual(
            intro,
            {
                "id": sid, "topic": "RAG", "subtopic": "Embeddings and vector space", "name": card["name"],
                "description": None, "time_limit_minutes": 15, "question_count": 3,
                "subjective_count": 0, "max_attempts": None, "attempts_used": 1, "open_attempt_id": None,
                "marking_unavailable": None,
            },
        )

        [row] = (await self.ok("GET", "/attempts"))["attempts"]
        self.assertEqual(
            row,
            {
                "id": aid, "set_id": sid, "name": card["name"], "topic": "RAG", "status": "submitted",
                "started_at": START, "finished_at": START, "score": 8, "max_score": 12,
                "awaiting_count": 0, "unmarked_count": 0, "provisional": False, "ask_again_count": 0,
            },
        )
        status, body = await self.answer(aid, q3.question_id, q3.correct)
        self.assertEqual((status, body), (409, {"error": "attempt finished"}))

    async def test_open_attempt_shows_on_card_and_intro(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        [card] = (await self.ok("GET", "/topics"))["topics"][0]["groups"][0]["sets"]
        self.assertEqual(card["open_attempt"], {"attempt_id": aid, "remaining_ms": LIMIT_MS})
        self.assertEqual((await self.ok("GET", f"/sets/{sid}"))["open_attempt_id"], aid)

    async def test_a_paused_attempt_shows_the_time_it_was_frozen_at(self):
        # The card used to derive this from deadline_at, which for a paused attempt is
        # already in the past — it showed "00:00 left" on an attempt with 14:30 left.
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        self.clock.advance(30_000)
        await self.ok("POST", f"/attempts/{aid}/pause", None)
        self.clock.advance(LIMIT_MS * 2)          # paused far past the deadline

        [card] = (await self.ok("GET", "/topics"))["topics"][0]["groups"][0]["sets"]
        self.assertEqual(card["open_attempt"]["remaining_ms"], LIMIT_MS - 30_000)

        # ...and the time is still there when they come back.
        resumed = await self.ok("POST", f"/attempts/{aid}/resume")
        self.assertEqual(resumed["attempt"]["paused_at"], None)

    async def test_answer_validation(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        q1, q2, _ = await self.key(aid)
        for bad in (None, {}, {"option_ids": "x"}, {"option_ids": [1.5]}, {"option_ids": [True]}, [1]):
            status, _ = await self.call("PUT", f"/attempts/{aid}/answers/{q1.question_id}", bad)
            self.assertEqual(status, 422, bad)
        status, _ = await self.answer(aid, q1.question_id, q2.correct)
        self.assertEqual(status, 422)
        status, _ = await self.answer(aid, 999_999, [1])
        self.assertEqual(status, 422)

    async def test_unpublished_set_is_404_for_solvers(self):
        made = await self.ok("POST", "/admin/sets", sample_import(), ADMIN, 201)
        self.assertEqual((await self.call("GET", f"/sets/{made['id']}"))[0], 404)
        self.assertEqual((await self.call("POST", f"/sets/{made['id']}/attempts"))[0], 404)
        self.assertEqual((await self.ok("GET", "/topics"))["topics"], [])

    async def test_max_attempts_409(self):
        sid = await self.publish(max_attempts=1)
        aid = (await self.start(sid))["attempt"]["id"]
        await self.ok("POST", f"/attempts/{aid}/submit")
        status, body = await self.call("POST", f"/sets/{sid}/attempts")
        self.assertEqual((status, body), (409, {"error": "no attempts left"}))

    async def test_timeout_flow(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        q1, _, _ = await self.key(aid)
        await self.answer(aid, q1.question_id, q1.correct)
        self.clock.advance(LIMIT_MS)
        fetched = await self.ok("GET", f"/attempts/{aid}")
        self.assertEqual(fetched["attempt"]["status"], "expired")
        results = await self.ok("GET", f"/attempts/{aid}/results")
        self.assertEqual(results["attempt"]["status"], "expired")
        self.assertEqual((results["attempt"]["score"], results["attempt"]["finished_at"]), (2, START + LIMIT_MS))  # 6 - 2 - 2
        [row] = (await self.ok("GET", "/attempts"))["attempts"]
        self.assertEqual(row["status"], "expired")

    async def test_pause_carries_the_pending_answers(self):
        # The browser's unsaved answers ride along with the pause, so the freeze and
        # the answers commit together and nothing is lost behind the paused state.
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        q1, q2, _ = await self.key(aid)

        paused = await self.ok("POST", f"/attempts/{aid}/pause", {"answers": [
            {"question_id": q1.question_id, "option_ids": sorted(q1.correct)},
            {"question_id": q2.question_id, "option_ids": sorted(q2.correct)},
        ]})

        self.assertIsNotNone(paused["attempt"]["paused_at"])
        self.assertEqual(paused["selections"][str(q1.question_id)], sorted(q1.correct))
        self.assertEqual(paused["selections"][str(q2.question_id)], sorted(q2.correct))

        # A write that arrives after the freeze is still refused.
        self.assertEqual(await self.call("PUT", f"/attempts/{aid}/answers/{q1.question_id}",
                                         {"option_ids": []}), (409, {"error": "attempt paused"}))

    async def test_pause_with_a_bad_answer_is_rejected_and_does_not_freeze(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        q1, q2, _ = await self.key(aid)

        status, _ = await self.call("POST", f"/attempts/{aid}/pause", {"answers": [
            {"question_id": q1.question_id, "option_ids": sorted(q2.correct)},  # wrong question's options
        ]})
        self.assertEqual(status, 422)

        session = await self.ok("GET", f"/attempts/{aid}")
        self.assertIsNone(session["attempt"]["paused_at"])
        self.assertEqual(session["selections"], {})

    async def test_pause_without_a_body_still_freezes(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        paused = await self.ok("POST", f"/attempts/{aid}/pause", None)
        self.assertIsNotNone(paused["attempt"]["paused_at"])

    async def test_topics_runs_lazy_expiry(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        self.clock.advance(LIMIT_MS)
        [card] = (await self.ok("GET", "/topics"))["topics"][0]["groups"][0]["sets"]
        self.assertIsNone(card["open_attempt"])
        self.assertEqual((card["last"]["attempt_id"], card["last"]["status"]), (aid, "expired"))


class SecrecyTest(ApiCase):
    async def test_no_answer_leak_before_finish(self):
        sid = await self.publish()
        other = await self.publish()
        started = await self.start(sid)
        aid = started["attempt"]["id"]
        q1, _, _ = await self.key(aid)
        await self.answer(aid, q1.question_id, q1.correct)
        bodies = [
            await self.ok("GET", "/topics"),
            await self.ok("GET", f"/sets/{sid}"),
            await self.ok("GET", f"/sets/{other}"),
            started,
            await self.ok("POST", f"/sets/{sid}/attempts"),
            await self.ok("GET", f"/attempts/{aid}"),
            await self.ok("GET", "/attempts"),
        ]
        for body in bodies:
            text = json.dumps(body)
            for key in SECRET_KEYS:
                self.assertNotIn(key, text)
            self.assertNotIn('"score": ', text.replace('"score": null', ""))
            self.assertNotIn('"max_score": ', text.replace('"max_score": null', ""))
        [row] = (await self.ok("GET", "/attempts"))["attempts"]
        self.assertEqual((row["score"], row["max_score"], row["finished_at"]), (None, None, None))

    async def test_foreign_attempt_is_404_everywhere(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        q1, _, _ = await self.key(aid)
        mine_before = await self.ok("GET", f"/attempts/{aid}")
        probes = [
            ("GET", f"/attempts/{aid}", None),
            ("PUT", f"/attempts/{aid}/answers/{q1.question_id}", {"option_ids": sorted(q1.correct)}),
            ("POST", f"/attempts/{aid}/submit", None),
            ("GET", f"/attempts/{aid}/results", None),
            ("GET", f"/attempts/{aid}/marking", None),
        ]
        for method, path, body in probes:
            self.assertEqual(await self.call(method, path, body, BOB), (404, {"error": "attempt not found"}), path)
        self.assertEqual(await self.ok("GET", f"/attempts/{aid}"), mine_before)
        self.assertEqual((await self.ok("GET", "/attempts", ident=BOB))["attempts"], [])
        self.assertEqual((await self.call("GET", "/attempts/doesnotexist"))[0], 404)

    async def test_reveal_answers_false_hides_correct_and_explanation(self):
        sid = await self.publish(reveal_answers=False)
        aid = (await self.start(sid))["attempt"]["id"]
        q1, q2, q3 = await self.key(aid)
        await self.answer(aid, q1.question_id, q1.correct)
        await self.ok("POST", f"/attempts/{aid}/submit")
        results = await self.ok("GET", f"/attempts/{aid}/results")
        self.assertFalse(results["set"]["reveal_answers"])
        for q in results["questions"]:
            self.assertIsNone(q["explanation"])
            self.assertTrue(all(o["correct"] is None for o in q["options"]))
        served = {q["id"]: q for q in results["questions"]}
        first = served[q1.question_id]
        self.assertEqual((first["is_correct"], first["awarded_points"]), (True, 6))
        self.assertEqual([served[k.question_id]["points"] for k in (q1, q2, q3)], [6, 4, 2])
        self.assertEqual(results["attempt"]["max_score"], 12)
        self.assertEqual({o["id"] for o in first["options"] if o["selected"]}, set(q1.correct))
        self.assertEqual(results["attempt"]["score"], 2)  # 6, then two blanks at -2


class TopicsOrderTest(ApiCase):
    async def test_topics_grouping_order(self):
        def spec(topic, subtopic):
            kw = {"topic": {"slug": topic.lower(), "name": topic}}
            kw["subtopic"] = {"slug": subtopic.lower(), "name": subtopic} if subtopic else None
            return kw

        # Imported out of display order; topic/subtopic positions follow first appearance.
        a1 = await self.publish(**spec("Alpha", "Zeta"))
        a2 = await self.publish(**spec("Alpha", None))
        a3 = await self.publish(**spec("Alpha", "Beta"))
        a4 = await self.publish(**spec("Alpha", "Zeta"))
        b1 = await self.publish(**spec("Bravo", None))
        topics = (await self.ok("GET", "/topics"))["topics"]
        self.assertEqual([t["name"] for t in topics], ["Alpha", "Bravo"])
        alpha = topics[0]["groups"]
        self.assertEqual([g["subtopic"] and g["subtopic"]["name"] for g in alpha], [None, "Zeta", "Beta"])
        self.assertEqual([[c["id"] for c in g["sets"]] for g in alpha], [[a2], [a1, a4], [a3]])
        self.assertEqual([[c["id"] for c in g["sets"]] for g in topics[1]["groups"]], [[b1]])

    async def test_short_name_drops_subtopic_keeps_difficulty_and_style(self):
        await self.publish(difficulty="hard", style="scenario")
        [card] = (await self.ok("GET", "/topics"))["topics"][0]["groups"][0]["sets"]
        self.assertEqual(card["short_name"], "Hard · Scenario · Set 1")
        self.assertEqual((card["difficulty"], card["style"]), ("hard", "scenario"))


#: One concrete request per signed-in route. Any route added to ``Api`` without a row here
#: fails ``test_every_route_has_an_anonymous_probe``.
SIGNED_IN_PROBES = [
    ("GET", "/me"),
    ("PATCH", "/me"),
    ("GET", "/topics"),
    ("GET", "/sets/1"),
    ("POST", "/sets/1/attempts"),
    ("GET", "/attempts"),
    ("GET", "/attempts/abc"),
    ("PUT", "/attempts/abc/answers/1"),
    ("POST", "/attempts/abc/submit"),
    ("POST", "/attempts/abc/pause"),
    ("POST", "/attempts/abc/resume"),
    ("GET", "/attempts/abc/results"),
    ("GET", "/attempts/abc/marking"),
    ("POST", "/attempts/abc/retry-marking"),
    ("POST", "/attempts/abc/answers/1/retry-marking"),
    ("GET", "/alerts"),
    ("POST", "/attempts/abc/alerts/paused/dismiss"),
    ("GET", "/admin/sets"),
    ("POST", "/admin/sets"),
    ("GET", "/admin/sets/1"),
    ("PUT", "/admin/sets/1"),
    ("PATCH", "/admin/sets/1"),
    ("POST", "/admin/sets/1/publish"),
    ("POST", "/admin/sets/1/archive"),
    ("POST", "/admin/sets/1/visibility"),
    ("POST", "/admin/sets/1/clone"),
    ("DELETE", "/admin/sets/1"),
    ("POST", "/admin/sets/1/topic"),
    ("GET", "/admin/topics"),
    ("GET", "/admin/evaluators"),
    ("POST", "/admin/evaluators"),
    ("POST", "/admin/evaluators/order"),
    ("PUT", "/admin/evaluators/1"),
    ("DELETE", "/admin/evaluators/1"),
    ("POST", "/admin/evaluators/keys"),
    ("PUT", "/admin/evaluators/keys/1"),
    ("DELETE", "/admin/evaluators/keys/1"),
    ("POST", "/admin/evaluators/keys/1/check"),
    ("POST", "/admin/evaluations/rerun"),
    ("POST", "/admin/attempts/abc/answers/1/retry-marking"),
]

#: Keys that belong to a person or an attempt; none may appear in a public payload.
PERSONAL_KEYS = ("email", "score", "max_score", "last", "open_attempt", "attempt_id", "attempts_used")


def _keys(value) -> set[str]:
    """Every dict key anywhere in a JSON-shaped value."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


class AnonymousTest(ApiCase):
    async def test_every_route_has_an_anonymous_probe(self):
        registered = {(m, p.pattern) for m, p, _ in self.api._routes}
        probed = {
            (m, p.pattern)
            for m, p, _ in self.api._routes
            for method, path in SIGNED_IN_PROBES
            if m == method and p.match(path)
        }
        self.assertEqual(registered - probed, set())

    async def test_every_signed_in_route_is_401_without_an_identity(self):
        sid = await self.publish()
        for method, path in SIGNED_IN_PROBES:
            path = path.replace("/1", f"/{sid}", 1) if path.startswith(("/sets/", "/admin/sets/")) else path
            got = await self.call(method, path, {}, ident=None)
            self.assertEqual(got, (401, {"error": "sign-in required"}), f"{method} {path}")
        self.assertEqual(await self.users(), 1)  # only the admin who published

    async def users(self) -> int:
        return (await self.db.prepare("SELECT COUNT(*) AS n FROM users").first())["n"]


class PublicTest(ApiCase):
    async def test_topics_are_todays_cards_without_a_solvers_data(self):
        sid = await self.publish()
        draft = (await self.ok("POST", "/admin/sets", sample_import(difficulty="hard"), ADMIN, 201))["id"]
        await self.start(sid)  # alice has an open attempt
        signed_in = await self.ok("GET", "/topics")
        self.assertIsNotNone(signed_in["topics"][0]["groups"][0]["sets"][0]["open_attempt"])
        public = await self.ok("GET", "/public/topics", ident=None)

        for topic in signed_in["topics"]:
            for group in topic["groups"]:
                for card in group["sets"]:
                    del card["last"], card["open_attempt"]
        self.assertEqual(public, signed_in)
        ids = [c["id"] for t in public["topics"] for g in t["groups"] for c in g["sets"]]
        self.assertEqual(ids, [sid])
        self.assertNotIn(draft, ids)

    async def test_set_is_the_authored_key_in_order_without_points(self):
        sid = await self.publish(shuffle_questions=True, shuffle_options=True)
        view = await self.ok("GET", f"/public/sets/{sid}", ident=None)
        authored = sample_import()["questions"]
        self.assertEqual(
            view["set"],
            {
                "id": sid, "name": "Embeddings and vector space · Set 1", "topic": "RAG",
                "subtopic": "Embeddings and vector space", "description": None,
                "time_limit_minutes": 15, "question_count": 3, "reveal_answers": True,
            },
        )
        self.assertEqual([q["prompt"] for q in view["questions"]], [q["prompt"] for q in authored])
        for got, want in zip(view["questions"], authored):
            self.assertEqual(set(got), {"id", "kind", "prompt", "explanation", "model_answer", "options"})
            self.assertEqual((got["kind"], got["model_answer"]), ("choice", None))
            self.assertEqual(got["explanation"], want["explanation"])
            self.assertEqual([(o["body"], o["correct"]) for o in got["options"]],
                             [(o["body"], o["correct"]) for o in want["options"]])

    async def test_reveal_answers_false_hides_the_key_and_explanations(self):
        sid = await self.publish(reveal_answers=False)
        view = await self.ok("GET", f"/public/sets/{sid}", ident=None)
        self.assertFalse(view["set"]["reveal_answers"])
        for q in view["questions"]:
            self.assertIsNone(q["explanation"])
            self.assertTrue(q["options"])
            self.assertTrue(all(o["correct"] is None for o in q["options"]))

    async def test_drafts_archived_and_missing_sets_are_404(self):
        draft = (await self.ok("POST", "/admin/sets", sample_import(), ADMIN, 201))["id"]
        archived = await self.publish(difficulty="hard")
        await self.ok("POST", f"/admin/sets/{archived}/archive", None, ADMIN)
        for sid in (draft, archived, 999):
            self.assertEqual(
                await self.call("GET", f"/public/sets/{sid}", ident=None),
                (404, {"error": "quiz set not found"}),
            )
        self.assertEqual((await self.call("GET", "/public/sets/abc", ident=None))[0], 404)
        self.assertEqual((await self.call("GET", "/public", ident=None))[0], 404)
        self.assertEqual((await self.call("GET", "/public/me", ident=None))[0], 404)

    async def test_only_get_is_allowed(self):
        sid = await self.publish()
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD"):
            for path in ("/public/topics", f"/public/sets/{sid}", "/public/nope"):
                got = await self.call(method, path, {}, ident=None)
                self.assertEqual(got, (405, {"error": "method not allowed"}), f"{method} {path}")

    async def test_public_routes_never_create_or_read_a_user(self):
        sid = await self.publish()
        for ident in (None, BOB):
            await self.ok("GET", "/public/topics", ident=ident)
            await self.ok("GET", f"/public/sets/{sid}", ident=ident)
        self.assertEqual((await self.db.prepare("SELECT COUNT(*) AS n FROM users").first())["n"], 1)

    async def test_public_payloads_carry_nothing_of_a_person(self):
        sid = await self.publish()
        aid = (await self.start(sid))["attempt"]["id"]
        await self.ok("POST", f"/attempts/{aid}/submit")
        await self.start(await self.publish(difficulty="hard"))  # and one still open
        for path in ("/public/topics", f"/public/sets/{sid}"):
            payload = await self.ok("GET", path, ident=None)
            self.assertEqual(_keys(payload) & set(PERSONAL_KEYS), set(), path)
            text = json.dumps(payload)
            self.assertNotIn("@example.com", text, path)
            self.assertNotIn(aid, text, path)

    def test_response_headers(self):
        from quiz_app.api import response_headers

        self.assertEqual(response_headers(f"{P}/public/topics", 200), {"cache-control": "public, max-age=60"})
        self.assertEqual(response_headers(f"{P}/public/sets/1/", 200), {"cache-control": "public, max-age=60"})
        self.assertEqual(response_headers(f"{P}/public/sets/1", 404), {})
        self.assertEqual(response_headers(f"{P}/public/topics", 405), {"allow": "GET"})
        self.assertEqual(response_headers(f"{P}/topics", 200), {})
        self.assertEqual(response_headers(f"{P}/publicity", 200), {})


if __name__ == "__main__":
    unittest.main()
