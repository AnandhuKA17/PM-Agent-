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


class CommentBlockerTests(unittest.TestCase):
    def test_a_comment_is_shown_even_without_the_word_blocker(self):
        from pm_agent import chat

        text = chat._context(
            [
                {
                    "name": "Workflow",
                    "project_id": 6,
                    "members": [{"name": "Adithyan"}],
                    "sprint": None,
                    "stories": [
                        {
                            "id": 5,
                            "ref": 2,
                            "subject": "create new flow",
                            "status": "New",
                            "assignee": "Adithyan",
                            "comments": [
                                {"by": "Adithyan", "text": "The client has not shared the credentials, so I cannot test this."}
                            ],
                        }
                    ],
                    "open_tasks": [],
                    "issues": [],
                    "epics": [],
                }
            ],
            {"name": "Anandhu", "role": "admin"},
        )
        self.assertIn("cannot test this", text)
        self.assertIn("Adithyan", text)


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

    def test_asking_for_a_new_project_does_not_add_a_task_on_the_current_one(self):
        self.login("anandhu.ka@ospyn.com")
        reply = self.client.post(
            "/api/chat",
            json={"text": 'Create a new project Workflow and assign "create new flow" to Adithyan'},
        ).json()["reply"]
        self.assertIn("Workflow", reply)
        self.assertIn("create new flow", reply)
        self.assertTrue(any(call[0] == "create_project" and call[1] == "Workflow" for call in self.taiga.calls))
        self.assertFalse(any(call[0] == "create_task" and call[1] == "Workflow" for call in self.taiga.calls))

    def test_opening_message_is_a_greeting_and_blockers_can_be_emailed(self):
        self.login("anandhu.ka@ospyn.com")
        opening = self.client.get("/api/chat").json()["messages"][-1]["body"]
        self.assertTrue(opening.endswith("How can I help you?"))
        self.assertNotIn("what do you want to know", opening)
        self.assertNotIn("These need you", opening)
        self.llm.result = {"items": ["Workflow #2 create new flow — Adithyan: the client has not shared the credentials"]}
        asked = self.client.post("/api/chat", json={"text": "Is there any blockers"}).json()
        self.assertIn("create new flow", asked["reply"])
        self.assertIn("the account manager", asked["reply"])
        self.assertIn("Say yes and I will send it from anandhu.ka@ospyn.com.", asked["reply"])
        sent = self.client.post("/api/chat", json={"text": "yes"}).json()
        self.assertIn("Done", sent["reply"])
        self.assertEqual(self.gmail.sent[0]["to"], ["john.b@ospyn.com"])
        self.assertEqual(self.gmail.sent[0]["from"], "anandhu.ka@ospyn.com")
        self.assertIn("create new flow", self.gmail.sent[0]["body"])

    def test_asking_to_mail_the_blocker_sends_from_the_signed_in_user(self):
        self.llm.result = {"items": ["PM Agent kanban check #3 Confirm the client sandbox — Anandhu K A: User is experiencing issues with the package."]}
        self.login("anandhu.ka@ospyn.com")
        offered = self.client.post("/api/chat", json={"text": "can you send a escaltion mail to am about the blocker"}).json()
        self.assertIn("issues with the package", offered["reply"])
        self.assertIn("the account manager, at john.b@ospyn.com", offered["reply"])
        self.assertIn("from anandhu.ka@ospyn.com", offered["reply"])
        self.assertNotIn("apply this in Taiga", offered["reply"])
        self.assertNotIn("cannot", offered["reply"].casefold())
        sent = self.client.post("/api/chat", json={"text": "yes"}).json()
        self.assertIn("Done", sent["reply"])
        self.assertIn("from anandhu.ka@ospyn.com", sent["reply"])
        self.assertEqual(self.gmail.sent[0]["to"], ["john.b@ospyn.com"])
        self.assertEqual(self.gmail.sent[0]["from"], "anandhu.ka@ospyn.com")
        self.assertIn("Anandhu K A", self.gmail.sent[0]["body"])
        self.assertFalse(any(call[0] == "update_task" for call in self.taiga.calls))

    def test_a_mail_request_replaces_a_waiting_taiga_change(self):
        self.llm.result = {
            "reply": "I will propose an action to update the task regarding the issue with the package.",
            "actions": [{
                "type": "update_task",
                "task_id": 102,
                "project_id": 18,
                "is_blocked": True,
                "blocked_note": "User is experiencing issues with the package",
                "rationale": "Escalate in Taiga",
            }],
        }
        self.login("anandhu.ka@ospyn.com")
        taiga = self.client.post("/api/chat", json={"text": "Update the sandbox task about the package issue"}).json()
        self.assertIn("apply this in Taiga", taiga["reply"])
        self.llm.result = {"items": ["PM Agent kanban check #3 Confirm the client sandbox — Anandhu K A: User is experiencing issues with the package."]}
        mailed = self.client.post("/api/chat", json={"text": "No i want to send a mail"}).json()
        self.assertIn("from anandhu.ka@ospyn.com", mailed["reply"])
        self.assertNotIn("cannot", mailed["reply"].casefold())
        sent = self.client.post("/api/chat", json={"text": "yes"}).json()
        self.assertIn("Done", sent["reply"])
        self.assertEqual(self.gmail.sent[0]["from"], "anandhu.ka@ospyn.com")
        self.assertFalse(any(call[0] == "update_task" for call in self.taiga.calls))

    def test_a_longer_yes_sends_the_waiting_email(self):
        self.llm.result = {"items": ["Project PM Agent kanban check Story #3 Confirm the client sandbox — Anandhu K A: User is experiencing issues with the package."]}
        self.login("anandhu.ka@ospyn.com")
        asked = self.client.post("/api/chat", json={"text": "is there any blocker?"}).json()
        self.assertIn("Confirm the client sandbox in PM Agent kanban check.", asked["reply"])
        self.assertIn('Anandhu K A wrote: "User is experiencing issues with the package."', asked["reply"])
        self.assertNotIn("Say yes and I will email the account manager (john.b@ospyn.com) from anandhu.ka@ospyn.com.", asked["reply"])
        sent = self.client.post("/api/chat", json={"text": "Yes, I want to send into AM."}).json()
        self.assertIn("Done", sent["reply"])
        self.assertNotIn("apply this in Taiga", sent["reply"])
        self.assertEqual(self.gmail.sent[0]["to"], ["john.b@ospyn.com"])
        self.assertEqual(self.gmail.sent[0]["from"], "anandhu.ka@ospyn.com")
        self.assertIn("Confirm the client sandbox in PM Agent kanban check.", self.gmail.sent[0]["body"])

    def test_send_as_a_mail_does_not_repeat_the_taiga_suggestion(self):
        self.llm.result = {
            "reply": "The user is experiencing issues with the package in Project PM Agent kanban check. I will update the task to reflect this issue.",
            "actions": [{
                "type": "update_task",
                "task_id": 102,
                "project_id": 18,
                "is_blocked": True,
                "blocked_note": "User is experiencing issues with the package",
                "rationale": "Escalate in Taiga",
            }],
        }
        self.login("anandhu.ka@ospyn.com")
        first = self.client.post("/api/chat", json={"text": "The package issue should be updated"}).json()
        self.assertIn("apply this in Taiga", first["reply"])
        self.llm.result = {"items": ["Project PM Agent kanban check Story #3 Confirm the client sandbox — Anandhu K A: User is experiencing issues with the package."]}
        mailed = self.client.post("/api/chat", json={"text": "can you please send as a mail?"}).json()
        self.assertIn("Say yes and I will send it from anandhu.ka@ospyn.com.", mailed["reply"])
        self.assertNotIn("apply this in Taiga", mailed["reply"])
        self.assertNotIn("I will update the task", mailed["reply"])

    def test_a_declined_suggestion_is_not_asked_again(self):
        self.llm.result = {
            "reply": "The user is experiencing issues with the package in Project PM Agent kanban check. I will update the task to reflect this issue.",
            "actions": [{
                "type": "update_task",
                "task_id": 102,
                "project_id": 18,
                "is_blocked": True,
                "blocked_note": "User is experiencing issues with the package",
                "rationale": "Escalate in Taiga",
            }],
        }
        self.login("anandhu.ka@ospyn.com")
        first = self.client.post("/api/chat", json={"text": "The package issue should be updated"}).json()
        self.assertIn("apply this in Taiga", first["reply"])
        declined = self.client.post("/api/chat", json={"text": "no"}).json()
        self.assertIn("will not ask again", declined["reply"])
        again = self.client.post("/api/chat", json={"text": "what about the package issue"}).json()
        self.assertIn("will not suggest it again", again["reply"])
        self.assertNotIn("apply this in Taiga", again["reply"])
        self.assertNotIn("I will update the task", again["reply"])
        self.assertFalse(any(call[0] == "update_task" for call in self.taiga.calls))

    def test_clear_chat_removes_the_messages(self):
        self.login("abhinand.k@ospyn.com")
        self.client.get("/api/chat")
        self.client.post("/api/chat", json={"text": "hello from the test"})
        cleared = self.client.post("/api/chat/clear").json()["messages"]
        self.assertFalse(any("hello from the test" in message["body"] for message in cleared))
        self.assertTrue(cleared)

    def test_a_tiny_voice_clip_is_rejected(self):
        self.login("anandhu.ka@ospyn.com")
        response = self.client.post("/api/chat/voice", content=b"123", headers={"content-type": "audio/webm"})
        self.assertEqual(response.status_code, 400)

    def test_developer_morning_message_lists_their_task(self):
        self.login("abhinand.k@ospyn.com")
        opening = self.client.get("/api/chat").json()["messages"][-1]["body"]
        self.assertIn("Login page", opening)
        self.assertNotIn("Payment API", opening)

    def test_unknown_colleague_has_no_role(self):
        self.login("stranger@ospyn.com")
        self.assertEqual(self.client.get("/api/me").json()["user"]["role"], "")
        self.assertEqual(self.client.get("/api/dashboard").json()["projects"], [])


class MailTests(Base):
    def setUp(self):
        super().setUp()
        self.taiga._tasks[0]["due_date"] = "2026-12-10"
        self.taiga._tasks[1]["due_date"] = "2026-12-30"
        self.taiga.notes[("task", 101)] = [
            {"by": "Abhinand K", "at": "2026-12-07T06:00:00Z", "text": "Started the form."},
            {"by": "Abhinand K", "at": "2026-12-08T06:00:00Z", "text": "The login API keeps returning 500, I cannot continue."},
        ]
        self.llm.result = {"keys": ["c0_0"], "items": ["Project Management Tool Task #11 Login page — Abhinand K: The login API keeps returning 500, I cannot continue."]}
        self.today_mail = mock.patch("pm_agent.digest._today", return_value=date(2026, 12, 9))
        self.today_mail.start()
        self.pipeline = Pipeline(self.services, inline=True)
        self.pipeline.sync_projects(force=True)
        store.update_project(18, slug="pmt")

    def tearDown(self):
        self.today_mail.stop()
        super().tearDown()

    def test_developer_mail_is_task_wise_with_deadline_status_issue_and_chat_link(self):
        from pm_agent import digest

        mail = digest.developer_mail(self.pipeline, store.get_user("abhinand.k@ospyn.com"))
        html = mail["html"]
        self.assertEqual(mail["to"], ["abhinand.k@ospyn.com"])
        self.assertEqual(mail["from"], "anandhu.ka@ospyn.com")
        self.assertIn("Login page", html)
        self.assertNotIn("Payment API", html)
        self.assertIn("In progress", html)
        self.assertIn("Due tomorrow", html)
        self.assertIn("Issue: ", html)
        self.assertIn("login API keeps returning 500", html)
        self.assertNotIn("Started the form", html)
        self.assertIn("/project/pmt/task/11", html)
        self.assertIn("login_hint=abhinand.k%40ospyn.com", html)
        self.assertIn("Open my PM Agent chat", html)
        self.assertIn("1 pending", mail["subject"])

    def test_developer_mail_goes_out_once_a_day(self):
        from pm_agent import digest

        first = digest.send_developer_mails(self.pipeline)
        self.assertIn("abhinand.k@ospyn.com", first)
        self.assertNotIn("john.b@ospyn.com", first)
        self.assertNotIn("anandhu.ka@ospyn.com", first)
        self.assertTrue(self.gmail.sent[0]["html"])
        self.assertEqual(digest.send_developer_mails(self.pipeline), [])

    def test_manager_mail_lists_each_person_blockers_and_summary_from_admin(self):
        from pm_agent import digest

        store.upsert_user("pm.one@ospyn.com", "PM One", "pm")
        sent = digest.send_manager_mail(self.pipeline)
        self.assertIn("john.b@ospyn.com", sent)
        self.assertIn("pm.one@ospyn.com", sent)
        mail = self.gmail.sent[0]
        self.assertEqual(mail["from"], "anandhu.ka@ospyn.com")
        html = mail["html"]
        for text in ("Project summary", "Needs attention", "Blockers", "Each person", "Abhinand K", "Adithya A K", "Payment API"):
            self.assertIn(text, html)
        self.assertIn("Login page in Project Management Tool.", html)
        self.assertEqual(digest.send_manager_mail(self.pipeline), [])

    def test_a_blocker_counts_only_for_its_own_project(self):
        from pm_agent import digest

        self.taiga.catalog.append({"id": 30, "name": "Project", "slug": "short"})
        self.pipeline.sync_projects(force=True)
        html = digest.manager_mail(self.pipeline, recipient={"email": "anandhu.ka@ospyn.com"})["html"]
        self.assertEqual(html.count("Needs attention"), 1)


class AttributionTests(Base):
    def setUp(self):
        super().setUp()
        self.pipeline = Pipeline(self.services, inline=True)
        self.pipeline.sync_projects(force=True)

    def _comment_proposal(self):
        return store.create_proposal(
            kind="chat",
            summary="comment",
            actions=[{"type": "comment_task", "payload": {"task_id": 101, "project_id": 18, "comment": "Login form is done."}}],
        )

    def test_shared_login_signs_the_comment_with_the_person(self):
        self.pipeline.apply(self._comment_proposal(), "abhinand.k@ospyn.com")
        comment = [call for call in self.taiga.calls if call[0] == "update_task"][-1][2]["comment"]
        self.assertIn("Login form is done.", comment)
        self.assertIn("Abhinand K (via PM Agent)", comment)

    def test_personal_login_writes_as_the_person(self):
        personal = FakeTaiga()
        self.services.taiga_as = lambda email: personal if email == "abhinand.k@ospyn.com" else None
        self.pipeline.apply(self._comment_proposal(), "abhinand.k@ospyn.com")
        self.assertFalse(any(call[0] == "update_task" for call in self.taiga.calls))
        comment = [call for call in personal.calls if call[0] == "update_task"][-1][2]["comment"]
        self.assertEqual(comment, "Login form is done.")

    def test_taiga_tokens_are_stored_encrypted(self):
        store.save_taiga_login("abhinand.k@ospyn.com", username="abhinand", full_name="Abhinand K", taiga_user_id=9, token="tok-123", refresh="ref-456")
        with db.connect() as conn:
            raw = conn.execute("SELECT secret FROM taiga_logins").fetchone()["secret"]
        self.assertNotIn("tok-123", raw)
        self.assertEqual(store.get_taiga_login("abhinand.k@ospyn.com", with_tokens=True)["token"], "tok-123")
        self.assertNotIn("token", store.get_taiga_login("abhinand.k@ospyn.com"))


if __name__ == "__main__":
    unittest.main()
