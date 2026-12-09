"""In-memory Taiga, Gmail, and model doubles."""

from __future__ import annotations


class FakeTaiga:
    def __init__(self):
        self.calls: list[tuple] = []
        self._tasks = [
            {
                "id": 101, "ref": 11, "subject": "Login page", "milestone": 7, "user_story": 501,
                "status_extra_info": {"name": "In progress"}, "assigned_to": 1,
                "assigned_to_extra_info": {"full_name_display": "Abhinand K"}, "is_blocked": False,
            },
            {
                "id": 102, "ref": 12, "subject": "Payment API", "milestone": 7, "user_story": 501,
                "status_extra_info": {"name": "New"}, "assigned_to": 2,
                "assigned_to_extra_info": {"full_name_display": "Adithya A K"}, "is_blocked": False,
            },
            {
                "id": 103, "ref": 13, "subject": "Old cleanup", "milestone": 7,
                "status_extra_info": {"name": "Done"}, "is_blocked": False,
            },
        ]
        self._next = 900

    def milestones(self, project_id):
        return [{"id": 7, "name": "Sprint 3", "estimated_start": "2026-12-01", "estimated_finish": "2026-12-14", "closed": False}]

    def tasks(self, project_id):
        return self._tasks

    def user_stories(self, project_id):
        return [{"id": 501, "ref": 5, "subject": "Checkout", "milestone": 7, "total_points": 8, "status_extra_info": {"name": "In progress"}}]

    def task_statuses(self, project_id):
        return [{"id": 1, "name": "New"}, {"id": 2, "name": "In progress"}, {"id": 3, "name": "Ready for test"}, {"id": 4, "name": "Done"}]

    def memberships(self, project_id):
        return [
            {"user": 1, "full_name": "Abhinand K", "email": "abhinand.k@ospyn.com"},
            {"user": 2, "full_name": "Adithya A K", "email": ""},
        ]

    def create_task(self, project_id, subject, description="", **fields):
        self._next += 1
        self.calls.append(("create_task", subject, {k: v for k, v in fields.items() if v not in (None, "", [])}))
        return {"id": self._next, "ref": self._next - 800, "subject": subject, "url": ""}

    def create_user_story(self, project_id, subject, description=""):
        self._next += 1
        self.calls.append(("create_user_story", subject))
        return {"id": self._next, "ref": 50, "subject": subject, "url": ""}

    def update_task(self, task_id, fields):
        self.calls.append(("update_task", task_id, fields))
        task = next(t for t in self._tasks if t["id"] == task_id)
        return {"id": task_id, "ref": task["ref"], "subject": task["subject"], "url": ""}

    def comment_task(self, task_id, comment):
        return self.update_task(task_id, {"comment": comment})


class FakeGmail:
    def __init__(self, messages: list[dict] | None = None):
        self.messages = {m["id"]: m for m in messages or []}
        self.sent: list[dict] = []

    def search(self, query, limit=20):
        return list(self.messages)

    def message(self, message_id):
        return self.messages[message_id]

    def send(self, to, subject, body, cc=None):
        self.sent.append({"to": to, "cc": cc or [], "subject": subject, "body": body})
        return {"id": f"sent{len(self.sent)}", "from": "pm@ospyn.com", "to": to, "cc": cc or []}


class FakeLLM:
    def __init__(self, result=None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.prompts: list = []

    def with_structured_output(self, model, method=None):
        outer = self

        class Runner:
            def invoke(self, messages):
                outer.prompts.append(messages)
                if outer.error:
                    raise outer.error
                return model.model_validate(outer.result)

        return Runner()
