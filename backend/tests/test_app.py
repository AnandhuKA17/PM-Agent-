"""Workflow and API tests. No network: Taiga, Gmail, and the model are fakes."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from pm_agent import db, readai, store
from pm_agent.agent import plan
from pm_agent.auth import SESSION_COOKIE, seal, unseal
from pm_agent.board import snapshot
from pm_agent.main import create_app
from pm_agent.services import Pipeline, Services
from tests.fakes import FakeGmail, FakeLLM, FakeTaiga

MEETING_RESULT = {
    "overview": "Login is nearly done; payments are blocked on sandbox keys.",
    "people": [
        {"name": "Abhinand K", "yesterday": "Login form", "today": "Login tests", "blockers": ""},
        {"name": "Adithya A K", "yesterday": "Payment API", "today": "Waiting", "blockers": "No sandbox keys"},
    ],
    "risks": ["Payment integration may slip"],
    "actions": [
        {"type": "update_task", "task_id": 101, "status": "Ready for test", "rationale": "Abhinand finished login"},
        {"type": "update_task", "task_id": 102, "is_blocked": True, "blocked_note": "Sandbox keys", "rationale": "Adithya blocked"},
        {"type": "comment_task", "task_id": 999, "comment": "ghost", "rationale": "invented id"},
        {"type": "create_task", "subject": "Write login tests", "assignee_email": "abhinand.k@ospyn.com", "user_story_id": 777, "rationale": "Mentioned new work"},
        {"type": "create_task", "subject": "Login page", "rationale": "duplicate"},
    ],
    "email_subject": "Daily status — 9 Dec",
    "email_body": "Dear John,\n\nLogin is nearly done.\n\nRegards,\nPM Agent",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db._path = None
        db.init(Path(self.tmp.name) / "test.db")
        self.taiga = FakeTaiga()
        self.gmail = FakeGmail()
        self.llm = FakeLLM(MEETING_RESULT)
        self.services = Services(taiga=lambda: self.taiga, gmail=lambda: self.gmail, llm=lambda: self.llm)
        self.today = mock.patch("pm_agent.board.datetime")
        moment = self.today.start()
        moment.now.return_value.date.return_value = date(2026, 12, 9)

    def tearDown(self):
        self.today.stop()
        db._path = None
        self.tmp.cleanup()


class ReadAiTests(unittest.TestCase):
    def test_title_footer_and_keyword(self):
        message = {
            "id": "m1",
            "subject": "Meeting recap: Daily Standup",
            "date": "2026-12-09T10:05+05:30",
            "text": "Summary\nAbhinand finished login.\n\nUnsubscribe from these emails\nsecret footer",
        }
        self.assertTrue(readai.matches(message, "standup"))
        self.assertFalse(readai.matches(message, "retro"))
        meeting = readai.to_meeting(message)
        self.assertEqual(meeting["title"], "Daily Standup")
        self.assertEqual(meeting["meeting_date"], "2026-12-09")
        self.assertNotIn("footer", meeting["content"])


class PlanTests(Base):
    def test_unknown_ids_statuses_and_duplicates_are_dropped(self):
        board = snapshot(self.taiga, 18, date(2026, 12, 9))
        actions, notes = plan.clean_taiga_actions(MEETING_RESULT["actions"], board)
        kinds = [(a["type"], a["payload"].get("task_id") or a["payload"].get("subject")) for a in actions]
        self.assertEqual(kinds, [("update_task", 101), ("update_task", 102), ("create_task", "Write login tests")])
        self.assertIsNone(actions[2]["payload"]["user_story_id"])
        self.assertTrue(any("999" in note for note in notes))
        self.assertTrue(any("duplicate" in note for note in notes))
        by_ref, _ignored = plan.clean_taiga_actions(
            [{"type": "comment_task", "task_id": 12, "comment": "Using the ref by mistake", "rationale": "mentioned"}],
            board,
        )
        self.assertEqual(by_ref[0]["payload"]["task_id"], 102)

    def test_sprint_facts(self):
        board = snapshot(self.taiga, 18, date(2026, 12, 9))
        self.assertEqual(board["sprint"]["day"], 9)
        self.assertEqual(board["sprint"]["total_days"], 14)
        self.assertEqual(board["sprint"]["tasks_done"], 1)
        self.assertEqual([t["id"] for t in board["open_tasks"]], [102, 101])


class MeetingFlowTests(Base):
    def test_meeting_to_review_to_apply(self):
        pipeline = Pipeline(self.services, inline=True)
        meeting_id = pipeline.add_meeting(title="Daily Standup", meeting_date="2026-12-09", content="x" * 60, actor="anandhu.ka@ospyn.com")
        meeting = store.get_meeting(meeting_id)
        self.assertEqual(meeting["status"], "review")
        proposal = store.proposal_for(meeting_id=meeting_id)
        types = [a["type"] for a in proposal["actions"]]
        self.assertEqual(types, ["update_task", "update_task", "create_task", "send_email"])
        email = proposal["actions"][-1]["payload"]
        self.assertEqual(email["to"], ["john.b@ospyn.com"])

        # Reviewer drops the blocked-task change and edits the new task title.
        pipeline.edit_action(proposal["actions"][1]["id"], decision="reject", changes=None)
        pipeline.edit_action(proposal["actions"][2]["id"], decision=None, changes={"subject": "Login test suite", "type": "hack"})

        applied = pipeline.apply(proposal["id"], "anandhu.ka@ospyn.com")
        self.assertEqual(applied["status"], "applied")
        self.assertEqual([c[0] for c in self.taiga.calls], ["create_task", "update_task"])
        self.assertEqual(self.taiga.calls[0][1], "Login test suite")
        self.assertEqual(self.taiga.calls[0][2]["assigned_to"], 1)
        self.assertEqual(self.taiga.calls[1][2], {"status": 3})
        statuses = [a["status"] for a in applied["actions"]]
        self.assertEqual(statuses, ["applied", "skipped", "applied", "applied"])

        body = self.gmail.sent[0]["body"]
        self.assertIn("Taiga updates made after today's review", body)
        self.assertIn("Created task", body)
        self.assertLess(body.index("Taiga updates"), body.index("Regards,"))
        self.assertNotIn("marked blocked", body)
        self.assertEqual(store.get_meeting(meeting_id)["status"], "done")

        with self.assertRaises(ValueError):
            pipeline.apply(proposal["id"], "anandhu.ka@ospyn.com")

    def test_model_failure_marks_meeting_failed(self):
        self.llm.error = RuntimeError("no key")
        pipeline = Pipeline(self.services, inline=True)
        meeting_id = pipeline.add_meeting(title="Standup", meeting_date="2026-12-09", content="y" * 60, actor="a@ospyn.com")
        meeting = store.get_meeting(meeting_id)
        self.assertEqual(meeting["status"], "failed")
        self.assertIn("no key", meeting["error"])

    def test_inbox_ingest_dedupes_and_filters(self):
        self.gmail.messages = {
            "g1": {"id": "g1", "subject": "Meeting recap: Daily Standup", "date": "2026-12-09T10:00", "text": "Standup notes " * 10},
            "g2": {"id": "g2", "subject": "Meeting recap: Client demo", "date": "2026-12-09T12:00", "text": "Demo notes " * 10},
        }
        pipeline = Pipeline(self.services, inline=True)
        first = pipeline.ingest_inbox()
        second = pipeline.ingest_inbox()
        self.assertEqual(len(first["added"]), 1)
        self.assertEqual(second["added"], [])
        self.assertEqual(store.list_meetings()[0]["title"], "Daily Standup")


class BlockerFlowTests(Base):
    def test_fallback_marks_linked_task_and_escalates(self):
        self.llm.error = RuntimeError("model down")
        pipeline = Pipeline(self.services, inline=True)
        blocker_id = pipeline.report_blocker(
            reporter="adithya.ak@ospyn.com",
            title="No sandbox keys",
            description="Cannot test payments without the provider sandbox keys.",
            severity="high",
            task_id=102,
            needs="Keys from the client",
        )
        blocker = store.get_blocker(blocker_id)
        self.assertEqual(blocker["status"], "awaiting_review")
        self.assertEqual(blocker["task_label"], "#12 Payment API")
        proposal = store.proposal_for(blocker_id=blocker_id)
        self.assertEqual([a["type"] for a in proposal["actions"]], ["update_task", "send_email"])
        self.assertTrue(proposal["actions"][0]["payload"]["is_blocked"])
        email = proposal["actions"][1]["payload"]
        self.assertEqual(email["to"], ["anandhu.ka@ospyn.com", "john.b@ospyn.com"])
        self.assertEqual(email["cc"], ["adithya.ak@ospyn.com"])

        pipeline.apply(proposal["id"], "anandhu.ka@ospyn.com")
        self.assertEqual(store.get_blocker(blocker_id)["status"], "actioned")
        self.assertTrue(self.taiga.calls[0][2]["is_blocked"])

        pipeline.resolve_blocker(blocker_id, actor="adithya.ak@ospyn.com", resolution="Keys received", unblock_task=True)
        self.assertEqual(self.taiga.calls[-1][2]["is_blocked"], False)
        self.assertEqual(store.get_blocker(blocker_id)["status"], "resolved")

    def test_low_blocker_without_task_creates_problem_task_only(self):
        self.llm.error = RuntimeError("model down")
        pipeline = Pipeline(self.services, inline=True)
        blocker_id = pipeline.report_blocker(
            reporter="abhinand.k@ospyn.com", title="Flaky CI runner", description="Builds fail randomly on runner 2.",
            severity="low", task_id=None, needs="",
        )
        proposal = store.proposal_for(blocker_id=blocker_id)
        self.assertEqual([a["type"] for a in proposal["actions"]], ["create_task"])
        self.assertEqual(proposal["actions"][0]["payload"]["subject"], "[Blocker] Flaky CI runner")
        self.assertEqual(proposal["actions"][0]["payload"]["tags"], ["blocker"])


class MultiProjectTests(Base):
    def test_projects_are_taken_from_the_taiga_account(self):
        store.upsert_project(99, name="Not on Taiga", slug="nope")
        found = Pipeline(self.services, inline=True).sync_projects(force=True)
        self.assertEqual([item["id"] for item in found], [18])
        self.assertEqual(store.get_project(18)["name"], "Project Management Tool")
        self.assertFalse(store.get_project(99)["active"])

    def test_standup_actions_keep_their_project(self):
        self.taiga.catalog.append({"id": 19, "name": "Payments", "slug": "pay"})
        store.upsert_project(19, name="Payments", slug="pay")
        self.taiga._by_project[19] = [
            {"id": 201, "ref": 3, "subject": "Refund flow", "status_extra_info": {"name": "New"}, "is_blocked": False}
        ]
        self.llm.result = {
            "overview": "Login on the main project, refunds on Payments.",
            "people": [],
            "risks": [],
            "actions": [
                {"type": "update_task", "project_id": 18, "task_id": 101, "status": "Ready for test", "rationale": "Login is done"},
                {"type": "create_task", "project_id": 19, "subject": "Refund emails", "assignee_email": "adithyan.mp@ospyn.com", "rationale": "New payments work"},
                {"type": "create_task", "subject": "Mystery work", "rationale": "No project was named"},
            ],
            "email_subject": "Status",
            "email_body": "Dear John,\n\nTwo projects today.\n\nRegards,\nPM Agent",
        }
        pipeline = Pipeline(self.services, inline=True)
        meeting_id = pipeline.add_meeting(title="Daily Standup", meeting_date="2026-12-09", content="z" * 60, actor="anandhu.ka@ospyn.com")
        actions = store.proposal_for(meeting_id=meeting_id)["actions"]
        by_subject = {a["payload"].get("subject") or a["payload"].get("task_id"): a["payload"].get("project_id") for a in actions if a["type"] != "send_email"}
        self.assertEqual(by_subject[101], 18)
        self.assertEqual(by_subject["Refund emails"], 19)
        self.assertIsNone(by_subject["Mystery work"])
        self.assertTrue(next(a for a in actions if a["payload"].get("subject") == "Mystery work")["payload"]["needs_project"])

    def test_unresolved_blocker_is_not_applied_until_a_project_is_chosen(self):
        self.taiga.catalog.append({"id": 19, "name": "Payments", "slug": "pay"})
        store.upsert_project(19, name="Payments", slug="pay")
        self.llm.error = RuntimeError("model down")
        pipeline = Pipeline(self.services, inline=True)
        blocker_id = pipeline.report_blocker(
            reporter="abhinand.k@ospyn.com", title="Build machine dead", description="CI cannot reach the build agent.",
            severity="low", task_id=None, needs="",
        )
        proposal = store.proposal_for(blocker_id=blocker_id)
        self.assertTrue(proposal["actions"][0]["payload"]["needs_project"])
        applied = pipeline.apply(proposal["id"], "anandhu.ka@ospyn.com")
        self.assertEqual(applied["actions"][0]["error"], "Choose a project.")
        self.assertEqual(applied["status"], "partial")
        self.assertEqual(self.taiga.calls, [])

        pipeline.edit_action(proposal["actions"][0]["id"], decision=None, changes={"project_id": 19})
        retried = pipeline.apply(proposal["id"], "anandhu.ka@ospyn.com")
        self.assertEqual(retried["status"], "applied")
        self.assertEqual(self.taiga.calls[0][0], "create_task")

    def test_linked_task_picks_the_project(self):
        self.taiga.catalog.append({"id": 19, "name": "Payments", "slug": "pay"})
        store.upsert_project(19, name="Payments", slug="pay")
        self.taiga._by_project[19] = [
            {"id": 201, "ref": 3, "subject": "Refund flow", "status_extra_info": {"name": "New"}, "is_blocked": False}
        ]
        self.llm.error = RuntimeError("model down")
        pipeline = Pipeline(self.services, inline=True)
        blocker_id = pipeline.report_blocker(
            reporter="adithya.ak@ospyn.com", title="No sandbox keys", description="Cannot test payments.",
            severity="low", task_id=102, needs="",
        )
        payload = store.proposal_for(blocker_id=blocker_id)["actions"][0]["payload"]
        self.assertEqual(payload["project_id"], 18)
        self.assertFalse(payload["needs_project"])


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        self.app = create_app(self.services, inline_jobs=True)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def login(self, email):
        self.client.cookies.set(SESSION_COOKIE, seal(email, self.app.state.secret))

    def test_session_tamper_is_rejected(self):
        token = seal("anandhu.ka@ospyn.com", b"k")
        self.assertEqual(unseal(token, b"k"), "anandhu.ka@ospyn.com")
        flipped = token[:-1] + ("1" if token[-1] == "0" else "0")
        self.assertEqual(unseal(flipped, b"k"), "")
        self.assertEqual(unseal(seal("someone@gmail.com", b"k"), b"k"), "")

    def test_roles(self):
        self.assertEqual(self.client.get("/api/dashboard").status_code, 401)
        self.login("abhinand.k@ospyn.com")
        self.assertFalse(self.client.get("/api/me").json()["user"]["is_admin"])
        self.assertEqual(self.client.get("/api/meetings").status_code, 403)
        created = self.client.post(
            "/api/blockers",
            json={"title": "DB access", "description": "Need read access to staging DB.", "severity": "medium"},
        )
        self.assertEqual(created.status_code, 200)
        detail = self.client.get(f"/api/blockers/{created.json()['id']}").json()
        self.assertEqual(set(detail["proposal"]), {"id", "status"})

        self.login("anandhu.ka@ospyn.com")
        meeting = self.client.post(
            "/api/meetings", json={"title": "Daily Standup", "content": "Notes from the standup meeting " * 3}
        ).json()
        proposal = self.client.get(f"/api/meetings/{meeting['id']}").json()["proposal"]
        applied = self.client.post(f"/api/proposals/{proposal['id']}/apply").json()
        self.assertEqual(applied["status"], "applied")
        dashboard = self.client.get("/api/dashboard").json()
        self.assertEqual(dashboard["sprint"]["name"], "Sprint 3")
        self.assertEqual(dashboard["pending_reviews"], 1)

    def test_settings_roundtrip(self):
        self.login("anandhu.ka@ospyn.com")
        current = self.client.get("/api/settings").json()
        current.pop("environment")
        current["escalation_contacts"].append({"name": "CTO", "email": "CTO@Ospyn.com", "role": "Escalation"})
        saved = self.client.put("/api/settings", json=current).json()
        self.assertEqual(saved["escalation_contacts"][-1]["email"], "cto@ospyn.com")
        bad = self.client.put("/api/settings", json={**current, "am_email": "nope"})
        self.assertEqual(bad.status_code, 422)

    def test_developer_only_sees_member_projects_and_can_create_a_task(self):
        store.upsert_project(19, name="Payments", slug="pay")
        self.login("abhinand.k@ospyn.com")
        self.assertEqual(self.client.get("/api/me").json()["user"]["role"], "developer")
        self.assertEqual([item["id"] for item in self.client.get("/api/projects").json()], [18])
        self.login("anandhu.ka@ospyn.com")
        self.taiga.catalog.append({"id": 19, "name": "Payments", "slug": "pay"})
        self.client.post("/api/projects/sync")
        listed = [item["id"] for item in self.client.get("/api/projects").json()]
        self.assertIn(18, listed)
        self.assertIn(19, listed)
        self.login("abhinand.k@ospyn.com")
        self.assertEqual(self.client.get("/api/projects/19").status_code, 404)
        self.assertEqual(self.client.post("/api/projects/19/tasks", json={"subject": "Nope here"}).status_code, 404)
        denied = self.client.post("/api/projects/18/tasks", json={"subject": "Cover the login edge cases", "assignee_email": "abhinand.k@ospyn.com"})
        self.assertEqual(denied.status_code, 403)

    def test_manager_can_create_a_project_and_invite_a_member(self):
        self.login("anandhu.ka@ospyn.com")
        created = self.client.post("/api/projects", json={"name": "Mobile app", "description": "New client"}).json()
        self.assertEqual(created["id"], 77)
        invited = self.client.post("/api/projects/77/members", json={"email": "new.dev@ospyn.com", "role_id": 1})
        self.assertEqual(invited.status_code, 200)
        self.assertEqual(store.get_user("new.dev@ospyn.com")["role"], "developer")
        self.assertEqual(self.taiga.calls[0][0], "create_project")
        self.assertEqual(self.taiga.calls[1][0], "add_member")

    def test_account_manager_is_read_only_across_projects(self):
        store.upsert_user("john.b@ospyn.com", "John B", "am")
        self.login("john.b@ospyn.com")
        self.assertEqual(self.client.get("/api/me").json()["user"]["role"], "am")
        self.assertGreaterEqual(len(self.client.get("/api/projects").json()), 1)
        self.assertEqual(self.client.get("/api/meetings").status_code, 403)
        blocked = self.client.post("/api/blockers", json={"title": "Cannot report", "description": "Account managers only watch.", "severity": "low"})
        self.assertEqual(blocked.status_code, 403)

    def test_chat_applies_taiga_only_after_yes(self):
        self.llm.result = {
            "reply": "I can mark the payment task blocked.",
            "actions": [{
                "type": "update_task",
                "task_id": 102,
                "project_id": 18,
                "is_blocked": True,
                "blocked_note": "No sandbox keys",
                "rationale": "Adithya is blocked",
            }],
        }
        self.login("anandhu.ka@ospyn.com")
        asked = self.client.post("/api/chat", json={"text": "Adithya is blocked on the payment API"}).json()
        self.assertIn("Say yes", asked["reply"])
        self.assertFalse(any(call[0] == "update_task" for call in self.taiga.calls))
        done = self.client.post("/api/chat", json={"text": "yes"}).json()
        self.assertIn("Done", done["reply"])
        self.assertTrue(any(call[0] == "update_task" for call in self.taiga.calls))

    def test_developer_morning_message_lists_their_task(self):
        self.login("abhinand.k@ospyn.com")
        opening = self.client.get("/api/chat").json()["messages"][-1]["body"]
        self.assertIn("Login page", opening)
        self.assertNotIn("Payment API", opening)

    def test_unknown_colleague_has_no_role(self):
        self.login("stranger@ospyn.com")
        self.assertEqual(self.client.get("/api/me").json()["user"]["role"], "")
        self.assertEqual(self.client.get("/api/dashboard").json()["projects"], [])


if __name__ == "__main__":
    unittest.main()
