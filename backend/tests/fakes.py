"""In-memory Taiga, Gmail, and model doubles."""

from __future__ import annotations


class FakeTaiga:
    def __init__(self):
        self.calls: list[tuple] = []
        self._by_project: dict[int, list] = {}
        self.catalog = [{"id": 18, "name": "Project Management Tool", "slug": "pmt"}]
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
        self.notes: dict[tuple[str, int], list[dict]] = {}

    def comments(self, kind, item_id):
        return list(self.notes.get((kind, item_id), []))

    def project(self, project_id):
        return {"id": project_id, "name": f"Project {project_id}", "slug": f"p{project_id}"}

    def list_projects(self):
        return list(self.catalog)

    def create_project(self, name, description=""):
        self.calls.append(("create_project", name))
        created = {"id": 77, "name": name, "slug": "new"}
        self.catalog.append(created)
        return created

    def milestones(self, project_id):
        return [{"id": 7, "name": "Sprint 3", "estimated_start": "2026-12-01", "estimated_finish": "2026-12-14", "closed": False}]

    def tasks(self, project_id):
        if project_id in self._by_project:
            return self._by_project[project_id]
        return self._tasks

    def user_stories(self, project_id):
        return [{"id": 501, "ref": 5, "subject": "Checkout", "milestone": 7, "total_points": 8, "status_extra_info": {"name": "In progress"}}]

    def task_statuses(self, project_id):
        return [{"id": 1, "name": "New"}, {"id": 2, "name": "In progress"}, {"id": 3, "name": "Ready for test"}, {"id": 4, "name": "Done"}]

    def roles(self, project_id):
        return [{"id": 1, "name": "Back"}, {"id": 2, "name": "Product Owner"}]

    def _json(self, method, path, params=None, json=None):
        if path == "/users":
            return [{"id": 6, "username": "Adithyan3k", "full_name": "Adithyan"}]
        return {}

    def _request(self, method, path, json=None):
        self.calls.append(("invite", (json or {}).get("username")))

        class Response:
            ok = True
            text = ""

            def json(self):
                return {"user": 6}

        return Response()

    def memberships(self, project_id):
        if project_id == 19:
            return [{"id": 9, "user": 3, "full_name": "Adithyan M P", "email": "adithyan.mp@ospyn.com", "role": 1, "role_name": "Developer"}]
        return [
            {"id": 1, "user": 1, "full_name": "Abhinand K", "email": "abhinand.k@ospyn.com", "role": 1, "role_name": "Developer"},
            {"id": 2, "user": 2, "full_name": "Adithya A K", "email": "", "role": 1, "role_name": "Developer"},
            {"id": 3, "user": 4, "full_name": "Anandhu K A", "email": "anandhu.ka@ospyn.com", "role": 2, "role_name": "Product Owner"},
            {"id": 4, "user": 5, "full_name": "John B", "email": "john.b@ospyn.com", "role": 2, "role_name": "Product Owner"},
        ]

    def add_member(self, project_id, email, role_id):
        self.calls.append(("add_member", project_id, email, role_id))
        return {"id": 501, "email": email, "role": role_id, "full_name": email.split("@")[0], "role_name": "Developer"}

    def update_member_role(self, membership_id, role_id):
        self.calls.append(("update_member_role", membership_id, role_id))
        return {"id": membership_id, "role": role_id, "role_name": "Developer"}

    def remove_member(self, membership_id):
        self.calls.append(("remove_member", membership_id))
        return {}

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

    def send(self, to, subject, body, cc=None, sender=None, reply_to=None, html=None):
        who = sender or reply_to or "pm@ospyn.com"
        self.sent.append({"to": to, "cc": cc or [], "subject": subject, "body": body, "from": who, "reply_to": reply_to, "html": html})
        return {"id": f"sent{len(self.sent)}", "from": who, "to": to, "cc": cc or []}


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
