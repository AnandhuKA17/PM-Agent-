"""Rules of the PM skills, without calling Taiga, Google, or the model."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from pm_agent.logic import (
    active_milestone,
    classify_request,
    compose_digest,
    consecutive_nonresponse,
    human_replies,
    is_holiday,
    select_stale_tasks,
    standup_message,
)
from pm_agent.skills import run_collect, run_day, run_digest, run_reminder, run_standup, run_stale

IST = ZoneInfo("Asia/Kolkata")
MONDAY = datetime(2026, 12, 7, 9, 5, tzinfo=IST)  # Monday


class FakeSheets:
    def __init__(self):
        self.config = [["Setting", "Value"], ["Stale task threshold hours", "24"], ["Burndown deviation alert %", "20"]]
        self.tracker = [["Date", "Team Member", "Role", "Yesterday", "Today", "Blockers", "Submitted At", "Status"]]
        self.blockers = [["Blocker ID", "Date", "Reported By", "Description", "Affected Tasks", "Severity", "Resolver", "Status", "Escalated?", "Escalated To", "Resolution Date", "Hours Blocked"]]
        self.updates = []

    def get_values(self, spreadsheet_id, sheet, range_a1):
        if range_a1.startswith("A:B"):
            source = self.config
        elif range_a1.startswith("A:L"):
            source = self.blockers
        else:
            source = self.tracker
        return [list(row) for row in source]

    def append_values(self, spreadsheet_id, sheet, values):
        self.tracker.extend(values)
        self.updates.append(("append", values))
        return {}

    def update_values(self, spreadsheet_id, sheet, range_a1, values):
        self.updates.append(("update", range_a1, values))
        if range_a1.startswith("H"):
            row_number = int(range_a1[1:])
            while len(self.tracker[row_number - 1]) < 8:
                self.tracker[row_number - 1].append("")
            self.tracker[row_number - 1][7] = values[0][0]
        elif range_a1.startswith("A"):
            row_number = int(range_a1.split(":")[0][1:])
            self.tracker[row_number - 1] = values[0]
        return {}


class FakeChat:
    def __init__(self, replies=None):
        self.sent = []
        self.replies = replies or {}

    def send(self, space_id, text):
        self.sent.append((space_id, text))
        return {"name": "messages/1"}

    def list_messages(self, space_id):
        return self.replies.get(space_id, [])


class FakeTaiga:
    def __init__(self):
        self.comments = []

    def milestones(self, project_id):
        return [{
            "id": 3,
            "name": "Sprint 4",
            "estimated_start": "2026-12-01",
            "estimated_finish": "2026-12-14",
            "closed": False,
        }]

    def tasks(self, project_id):
        return [
            {
                "id": 10,
                "subject": "Login page",
                "milestone": 3,
                "modified_date": "2026-12-05T09:00:00+05:30",
                "status_extra_info": {"name": "In Progress"},
                "assigned_to_extra_info": {"full_name_display": "Anandhu K A"},
                "total_points": 3,
            },
            {
                "id": 11,
                "subject": "Blocked deploy",
                "milestone": 3,
                "modified_date": "2026-12-01T09:00:00+05:30",
                "status_extra_info": {"name": "Blocked"},
                "assigned_to_extra_info": {"full_name_display": "Sibin S George"},
            },
            {
                "id": 12,
                "subject": "Fresh task",
                "milestone": 3,
                "modified_date": "2026-12-07T08:30:00+05:30",
                "status_extra_info": {"name": "To Do"},
                "assigned_to_extra_info": {"full_name_display": "Varsha Shajan"},
            },
        ]

    def user_stories(self, project_id):
        return [
            {
                "id": 1,
                "subject": "Auth",
                "milestone": 3,
                "total_points": 5,
                "status_extra_info": {"name": "Done"},
                "assigned_to_extra_info": {},
            },
            {
                "id": 2,
                "subject": "Reports",
                "milestone": 3,
                "total_points": 5,
                "status_extra_info": {"name": "In Progress"},
                "assigned_to_extra_info": {},
            },
        ]

    def add_task_comment(self, task_id, comment):
        self.comments.append((task_id, comment))
        return {"status": "comment_added"}


class FakeMail:
    def __init__(self):
        self.sent = []

    def send(self, to, subject, body):
        self.sent.append((to, subject, body))
        return {"id": "m1"}


class LogicTests(unittest.TestCase):
    def test_classify_trigger_phrases(self):
        self.assertEqual(classify_request("send the digest"), "digest")
        self.assertEqual(classify_request("what's the project status"), "digest")
        self.assertEqual(classify_request("please collect standups"), "collect")
        self.assertEqual(classify_request("send a standup"), "standup")
        self.assertEqual(classify_request("nudge stale tasks"), "stale")
        self.assertEqual(classify_request("who is blocked?"), "chat")
        self.assertEqual(classify_request("send a mail to john about the standup"), "chat")

    def test_holiday_and_message(self):
        pairs = [("Holiday list", "2026-12-25, 2026-12-07")]
        self.assertTrue(is_holiday(pairs, date(2026, 12, 7)))
        self.assertFalse(is_holiday(pairs, date(2026, 12, 8)))
        text = standup_message("Anandhu K A", date(2026, 12, 7))
        self.assertIn("Hi Anandhu!", text)
        self.assertNotIn("Venugopal", text)

    def test_replies_ignore_the_prompt_itself(self):
        sent = datetime(2026, 12, 7, 9, 0, tzinfo=IST)
        messages = [
            {"text": standup_message("Anandhu K A", date(2026, 12, 7)), "create_time": "2026-12-07T09:00:01+05:30"},
            {"text": "Yesterday I fixed login. Today: tests. No blockers.", "create_time": "2026-12-07T09:20:00+05:30"},
        ]
        reply = human_replies(messages, sent)
        self.assertIn("fixed login", reply)
        self.assertNotIn("Quick standup", reply)

    def test_all_clear_digest_is_the_short_form(self):
        digest = compose_digest(
            day=date(2026, 12, 7),
            team_size=4,
            responded=["A", "B", "C", "D"],
            missing=[],
            standup_blockers=[],
            sprint_name="Sprint 4",
            day_n=7,
            total_days=14,
            completed_points=7,
            total_points=10,
            threshold=20,
            task_counts={"done": 2, "in_progress": 1, "blocked": 0},
            blocked_tasks=[],
            open_blockers=[],
            streaks=[],
            sprint_unavailable=False,
        )
        self.assertTrue(digest["all_clear"])
        self.assertIn("All clear", digest["body"])
        self.assertLessEqual(len(digest["body"].split()), 500)

    def test_behind_schedule_is_called_out(self):
        digest = compose_digest(
            day=date(2026, 12, 7),
            team_size=4,
            responded=["A"],
            missing=["B"],
            standup_blockers=[],
            sprint_name="Sprint 4",
            day_n=7,
            total_days=14,
            completed_points=1,
            total_points=10,
            threshold=20,
            task_counts={"done": 1, "in_progress": 2, "blocked": 1},
            blocked_tasks=["Deploy — Sibin"],
            open_blockers=[],
            streaks=[],
            sprint_unavailable=False,
        )
        self.assertFalse(digest["all_clear"])
        self.assertIn("behind plan", digest["body"])
        self.assertNotIn("Sprint data unavailable", digest["body"])
        self.assertIn("Action: yes", digest["summary"])

    def test_stale_selection_skips_blocked_and_fresh(self):
        tasks = [
            {"id": 1, "status": "Blocked", "assignee": "A", "modified": datetime(2026, 12, 1, tzinfo=IST), "subject": "x"},
            {"id": 2, "status": "In Progress", "assignee": "A", "modified": datetime(2026, 12, 5, tzinfo=IST), "subject": "old"},
            {"id": 3, "status": "To Do", "assignee": "", "modified": datetime(2026, 12, 1, tzinfo=IST), "subject": "unowned"},
            {"id": 4, "status": "QA Passed", "assignee": "A", "modified": datetime(2026, 12, 1, tzinfo=IST), "subject": "qa"},
        ]
        chosen = select_stale_tasks(tasks, now=MONDAY, threshold_hours=24, nudged_ids={2})
        self.assertEqual(chosen, [])
        chosen = select_stale_tasks(tasks, now=MONDAY, threshold_hours=24, nudged_ids=set())
        self.assertEqual([item["id"] for item in chosen], [2])


class SkillTests(unittest.TestCase):
    def test_first_run_sends_standup_and_mail_without_an_instant_reminder(self):
        sheets, chat, taiga, mail = FakeSheets(), FakeChat(), FakeTaiga(), FakeMail()
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            report = run_day(
                now=MONDAY.replace(hour=14, minute=30),
                memory_dir=memory,
                clients={"sheets": sheets, "chat": chat, "taiga": taiga, "mail": mail},
            )
            standups = [text for _, text in chat.sent if "Quick standup" in text]
            reminders = [text for _, text in chat.sent if "quick reminder" in text]
            self.assertEqual(len(standups), 2)
            self.assertIn("no Chat DM", report)
            self.assertEqual(reminders, [])
            self.assertIn("waiting for reply", report)
            self.assertIn("Reminders held", report)
            self.assertIn("Digest held", report)
            self.assertEqual(mail.sent, [])
            self.assertTrue(taiga.comments)
            later = run_day(
                now=MONDAY.replace(hour=14, minute=42),
                memory_dir=memory,
                clients={"sheets": sheets, "chat": chat, "taiga": taiga, "mail": mail},
            )
        self.assertEqual(len(mail.sent), 1)
        self.assertEqual(mail.sent[0][0], "john.b@ospyn.com")
        self.assertIn("Email sent", later)

    def test_standup_dms_four_people_and_not_the_am(self):
        sheets, chat = FakeSheets(), FakeChat()
        with tempfile.TemporaryDirectory() as tmp:
            report = run_standup(sheets, chat, now=MONDAY, memory_dir=Path(tmp))
        self.assertIn("DM sent", report)
        self.assertEqual(len(chat.sent), 2)
        self.assertTrue(all("ufX2n8AAAAE" not in space for space, _ in chat.sent))
        self.assertIn("John B", report)

    def test_standup_skips_weekend_and_second_send(self):
        sheets, chat = FakeSheets(), FakeChat()
        saturday = datetime(2026, 12, 12, 9, 0, tzinfo=IST)
        self.assertIn("weekend", run_standup(sheets, chat, now=saturday))
        self.assertEqual(chat.sent, [])
        with tempfile.TemporaryDirectory() as tmp:
            run_standup(sheets, chat, now=MONDAY, memory_dir=Path(tmp))
            again = run_standup(sheets, FakeChat(), now=MONDAY, memory_dir=Path(tmp))
        self.assertIn("already sent", again)

    def test_collect_writes_submitted_or_missing(self):
        sheets = FakeSheets()
        chat = FakeChat(replies={
            "4sL81SAAAAE": [
                {"text": "Hi Anandhu! Quick standup for today (2026-12-07).\n\n1. What did you work on yesterday?", "create_time": "2026-12-07T09:00:00+05:30"},
                {"text": "Yesterday: API\nToday: tests\nBlockers: none", "create_time": "2026-12-07T09:30:00+05:30"},
            ]
        })
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            run_standup(sheets, chat, now=MONDAY, memory_dir=memory)
            sent_before = len(chat.sent)
            report = run_collect(
                sheets,
                chat,
                now=MONDAY.replace(hour=10, minute=10),
                memory_dir=memory,
                parse_reply=lambda text: {"yesterday": "API", "today": "tests", "blockers": "none"},
            )
        self.assertIn("Anandhu K A: appended Submitted", report)
        self.assertIn("Adithyan M P: appended Missing", report)
        self.assertEqual(len(chat.sent), sent_before)

    def test_reminder_only_missing_and_flags_a_streak(self):
        sheets = FakeSheets()
        sheets.tracker.append(["2026-12-03", "Anandhu K A", "Senior Developer", "", "", "", "", "Missing"])
        sheets.tracker.append(["2026-12-04", "Anandhu K A", "Senior Developer", "", "", "", "", "Reminded"])
        chat = FakeChat()
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            run_standup(sheets, chat, now=MONDAY, memory_dir=memory)
            report = run_reminder(sheets, chat, now=MONDAY.replace(hour=10, minute=30), memory_dir=memory, parse_reply=lambda text: {"yesterday": "", "today": "", "blockers": ""})
        self.assertIn("reminded Anandhu", report)
        self.assertIn("3-day streak", report)
        reminded = [text for _, text in chat.sent if "quick reminder" in text]
        self.assertEqual(len(reminded), 2)

    def test_digest_emails_the_am_only(self):
        sheets, chat, taiga, mail = FakeSheets(), FakeChat(), FakeTaiga(), FakeMail()
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            run_standup(sheets, chat, now=MONDAY, memory_dir=memory)
            report = run_digest(sheets, chat, taiga, mail, now=MONDAY.replace(hour=11), memory_dir=memory, parse_reply=lambda text: {"yesterday": "", "today": "", "blockers": ""})
        self.assertEqual(mail.sent[0][0], "john.b@ospyn.com")
        self.assertIn("Project Management Tool — daily update, Monday, 7 December 2026", mail.sent[0][1])
        self.assertIn("Dear John B,", mail.sent[0][2])
        self.assertIn("No Chat DM", report)
        self.assertFalse(any("digest sent" in text for _, text in chat.sent))
        self.assertIn("Sprint 4", report)

    def test_stale_nudges_once_and_skips_blocked(self):
        sheets, chat, taiga = FakeSheets(), FakeChat(), FakeTaiga()
        noon = MONDAY.replace(hour=13)
        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            first = run_stale(sheets, chat, taiga, now=noon, memory_dir=memory)
            second = run_stale(sheets, chat, taiga, now=noon, memory_dir=memory)
        self.assertIn("nudged Anandhu", first)
        self.assertNotIn("Blocked deploy", first)
        self.assertEqual(len(taiga.comments), 1)
        self.assertIn("no stale assigned tasks", second)
        night = MONDAY.replace(hour=20)
        self.assertIn("outside", run_stale(sheets, chat, taiga, now=night))

    def test_active_sprint_contains_today(self):
        milestone = active_milestone(
            [
                {"id": 1, "name": "Old", "estimated_start": "2026-11-01", "estimated_finish": "2026-11-14", "closed": True},
                {"id": 3, "name": "Sprint 4", "estimated_start": "2026-12-01", "estimated_finish": "2026-12-14", "closed": False},
            ],
            date(2026, 12, 7),
        )
        self.assertEqual(milestone["name"], "Sprint 4")

    def test_router_uses_the_phrase_or_an_explicit_skill(self):
        from langchain_core.messages import HumanMessage

        from pm_agent.graph import router

        self.assertEqual(
            router({"messages": [HumanMessage(content="send the digest")], "skill": ""})["skill"],
            "digest",
        )
        self.assertEqual(
            router({"messages": [HumanMessage(content="hello")], "skill": "stale"})["skill"],
            "stale",
        )

    def test_streak_counts_logged_days(self):
        rows = [
            ["Date", "Team Member", "Role", "Yesterday", "Today", "Blockers", "Submitted At", "Status"],
            ["2026-12-03", "Anandhu K A", "", "", "", "", "", "Missing"],
            ["2026-12-04", "Anandhu K A", "", "", "", "", "", "Missing"],
        ]
        self.assertEqual(consecutive_nonresponse(rows, "Anandhu K A", date(2026, 12, 7), "Reminded"), 3)


class VoiceTests(unittest.TestCase):
    def test_voice_page_answers_and_rejects_a_bad_token(self):
        import json
        import tempfile
        import threading
        from pathlib import Path
        from unittest import mock
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen

        from pm_agent.server import AgentApp, make_server, seal_session, session_secret

        class FakeGraph:
            def invoke(self, state, config):
                heard = state["messages"][-1].content
                self.session = config["configurable"]["thread_id"]
                self.user = config["configurable"]["user_email"]
                return {"report": f"Heard {heard} as {self.user}"}

        graph = FakeGraph()
        secret = session_secret("secret")
        app = AgentApp(graph, "secret", secret)
        server = make_server(app, "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            page = urlopen(f"http://127.0.0.1:{port}/").read().decode()
            self.assertIn("getUserMedia", page)
            self.assertIn("Press Stop when you are done.", page)
            self.assertIn("Sign in with Google", page)
            self.assertIn('id="log"', page)
            self.assertIn("Press Speak and answer.", page)
            self.assertIn("speechSynthesis", page)
            script = page[page.index("<script>") + 8 : page.index("</script>")]
            import subprocess
            import tempfile as script_tmp

            with script_tmp.NamedTemporaryFile("w", suffix=".js") as handle:
                handle.write(script)
                handle.flush()
                syntax = subprocess.run(["node", "--check", handle.name], capture_output=True, text=True)
            self.assertEqual(syntax.returncode, 0, syntax.stderr)
            self.assertIn(">Standup<", page)
            self.assertIn(">Digest<", page)
            self.assertIn(">Stale<", page)
            self.assertNotIn("What you can ask", page)
            self.assertNotIn("taiga_create_project", page)
            denied = Request(
                f"http://127.0.0.1:{port}/api/turn",
                data=json.dumps({"text": "create a project", "session": "s"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with self.assertRaises(HTTPError) as caught:
                urlopen(denied)
            self.assertEqual(caught.exception.code, 401)
            unsigned = Request(
                f"http://127.0.0.1:{port}/api/turn",
                data=json.dumps({"text": "create a project", "session": "s"}).encode(),
                headers={"Content-Type": "application/json", "X-Voice-Token": "secret"},
            )
            with self.assertRaises(HTTPError) as caught:
                urlopen(unsigned)
            self.assertEqual(caught.exception.code, 401)
            with tempfile.TemporaryDirectory() as tmp:
                token_path = Path(tmp) / "google-token.json"
                token_path.write_text("{}")
                cookie = f"pm_session={seal_session('anandhu.ka@ospyn.com', secret)}"
                with mock.patch("pm_agent.server.has_google", return_value=True):
                    accepted = Request(
                        f"http://127.0.0.1:{port}/api/turn",
                        data=json.dumps(
                            {"text": "create a Taiga project called Atlas", "session": "desk"}
                        ).encode(),
                        headers={
                            "Content-Type": "application/json",
                            "X-Voice-Token": "secret",
                            "Cookie": cookie,
                        },
                    )
                    payload = json.loads(urlopen(accepted).read().decode())
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(
            payload["reply"],
            "Heard [voice] create a Taiga project called Atlas as anandhu.ka@ospyn.com",
        )
        self.assertIn("anandhu.ka@ospyn.com", graph.session)

    def test_googlechat_http_endpoint_accepts_without_voice_token(self):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.request import Request, urlopen

        from pm_agent.server import AgentApp, make_server, session_secret

        class FakeDoor:
            def __init__(self):
                self.events = []

            def safe_handle(self, raw):
                self.events.append(raw)

        door = FakeDoor()
        graph = mock.Mock()
        secret = session_secret("secret")
        app = AgentApp(graph, "secret", secret, chat_door=door)
        server = make_server(app, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            payload = {
                "type": "MESSAGE",
                "user": {"email": "anandhu.ka@ospyn.com", "type": "HUMAN"},
                "space": {"name": "spaces/x", "spaceType": "DIRECT_MESSAGE"},
                "message": {"text": "hi"},
            }
            req = Request(
                f"http://127.0.0.1:{port}/googlechat",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
            )
            body = json.loads(urlopen(req, timeout=3).read().decode())
            for _ in range(50):
                if door.events:
                    break
                import time

                time.sleep(0.02)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(body, {})
        self.assertEqual(door.events[0]["message"]["text"], "hi")

    def test_chat_front_door_logs_standup_and_maps_space(self):
        from pm_agent.chat_app import ChatFrontDoor

        class FakeChat:
            def __init__(self):
                self.sent = []

            def send(self, space_id, text):
                self.sent.append((space_id, text))
                return {"name": "ok"}

        class FakeSheets:
            def __init__(self):
                self.rows = [
                    ["Date", "Team Member", "Role", "Yesterday", "Today", "Blockers", "Submitted At", "Status"]
                ]

            def get_values(self, *_args, **_kwargs):
                return [list(row) for row in self.rows]

            def append_values(self, _sid, _sheet, values):
                self.rows.extend(values)
                return {"updates": {"updatedRange": "A2"}}

            def update_values(self, _sid, _sheet, _range, values):
                return {"updatedRange": "A2"}

        with tempfile.TemporaryDirectory() as tmp:
            memory = Path(tmp)
            spaces_file = memory / "chat-spaces.json"
            (memory / "standup-state.json").write_text(
                json.dumps({"2026-12-08": {"Abhinand K": "2026-12-08T09:00:00+05:30"}})
            )
            chat = FakeChat()
            sheets = FakeSheets()
            door = ChatFrontDoor(
                graph=None,
                chat_factory=lambda: chat,
                sheets_factory=lambda: sheets,
                memory_dir=memory,
                parse_reply=lambda text: {"yesterday": "A", "today": "B", "blockers": "none"},
            )
            moment = datetime(2026, 12, 8, 9, 20, tzinfo=IST)
            with mock.patch("pm_agent.logic.now_ist", return_value=moment):
                with mock.patch("pm_agent.skills.now_ist", return_value=moment):
                    with mock.patch("pm_agent.config.SPACES_FILE", spaces_file):
                        answer = door.handle(
                        {
                            "type": "MESSAGE",
                            "user": {
                                "email": "abhinand.k@ospyn.com",
                                "displayName": "Abhinand K",
                                "type": "HUMAN",
                            },
                                "space": {"name": "spaces/newSpace1", "spaceType": "DIRECT_MESSAGE"},
                                "message": {"text": "Yesterday: A\nToday: B\nBlockers: none"},
                            }
                        )
            self.assertIn("standup is logged", answer.casefold())
            self.assertEqual(chat.sent[0][0], "spaces/newSpace1")
            spaces = json.loads(spaces_file.read_text())
            self.assertEqual(spaces["abhinand.k@ospyn.com"], "newSpace1")

    def test_tool_list_includes_mail_and_taiga_project(self):
        from pm_agent.tools import TOOLS

        names = {item.name for item in TOOLS}
        self.assertIn("send_gmail", names)
        self.assertIn("taiga_create_project", names)
        self.assertIn("taiga_create_task", names)
        self.assertIn("run_pm_skill", names)


if __name__ == "__main__":
    unittest.main()
