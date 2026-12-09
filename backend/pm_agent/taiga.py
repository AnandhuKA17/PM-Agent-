"""Taiga REST client. Uses the shared Taiga login from .env."""

from __future__ import annotations

import re

import requests

from pm_agent import settings


def _api_root(base_url: str) -> str:
    base = base_url.rstrip("/")
    if not base:
        raise RuntimeError("TAIGA_API_URL is not set in .env.")
    return base if base.endswith("/api/v1") else base + "/api/v1"


class TaigaError(RuntimeError):
    pass


class TaigaClient:
    def __init__(
        self,
        base_url: str = settings.TAIGA_API_URL,
        username: str = settings.TAIGA_USERNAME,
        password: str = settings.TAIGA_PASSWORD,
        web_url: str = settings.TAIGA_URL,
        *,
        token: str = "",
        refresh: str = "",
        on_refresh=None,
    ):
        self.base_url = base_url
        self.username = username
        self.password = password
        self.web_url = web_url.rstrip("/")
        self._token = token
        self._refresh = refresh
        self._on_refresh = on_refresh
        self._session = requests.Session()
        self._slugs: dict[int, str] = {}

    @classmethod
    def sign_in(cls, username: str, password: str) -> dict:
        """Check a person's own Taiga login. Returns their tokens and profile; the password is not kept."""
        response = requests.post(
            _api_root(settings.TAIGA_API_URL) + "/auth",
            json={"type": "normal", "username": username, "password": password},
            timeout=30,
        )
        if response.status_code in (400, 401):
            raise TaigaError("Taiga did not accept that username and password.")
        response.raise_for_status()
        found = response.json()
        if not found.get("auth_token"):
            raise TaigaError("Taiga login returned no auth token.")
        return {
            "token": found.get("auth_token") or "",
            "refresh": found.get("refresh") or "",
            "id": found.get("id"),
            "username": found.get("username") or username,
            "full_name": found.get("full_name_display") or found.get("full_name") or found.get("username") or username,
        }

    def _login(self) -> None:
        if self._refresh:
            response = self._session.post(_api_root(self.base_url) + "/auth/refresh", json={"refresh": self._refresh}, timeout=30)
            if response.ok and response.json().get("auth_token"):
                self._token = response.json()["auth_token"]
                self._refresh = response.json().get("refresh") or self._refresh
                if self._on_refresh:
                    self._on_refresh(self._token, self._refresh)
                return
            raise TaigaError("Your Taiga connection expired. Connect your Taiga account again in My Taiga.")
        if not self.username or not self.password:
            raise TaigaError("TAIGA_USERNAME and TAIGA_PASSWORD are not set in .env.")
        response = self._session.post(
            _api_root(self.base_url) + "/auth",
            json={"type": "normal", "username": self.username, "password": self.password},
            timeout=30,
        )
        if response.status_code in (400, 401):
            raise TaigaError("Taiga did not accept the username and password in .env.")
        response.raise_for_status()
        self._token = response.json().get("auth_token") or ""
        if not self._token:
            raise TaigaError("Taiga login returned no auth token.")

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        if not self._token:
            self._login()
        url = _api_root(self.base_url) + path
        headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
        response = self._session.request(method, url, headers=headers, timeout=30, **kwargs)
        if response.status_code == 401:
            self._login()
            headers["Authorization"] = f"Bearer {self._token}"
            response = self._session.request(method, url, headers=headers, timeout=30, **kwargs)
        return response

    def _json(self, method: str, path: str, **kwargs):
        response = self._request(method, path, **kwargs)
        if not response.ok:
            detail = (response.text or "").strip().replace("\n", " ")[:300]
            raise TaigaError(f"Taiga {method} {path} failed ({response.status_code}): {detail}")
        return response.json() if response.content else {}

    def _get_all(self, path: str, params: dict | None = None) -> list[dict]:
        found: list[dict] = []
        seen: set = set()
        for page in range(1, 50):
            query = {**(params or {}), "page": page, "page_size": 100}
            response = self._request("GET", path, params=query)
            if page > 1 and not response.ok:
                break
            if not response.ok:
                detail = (response.text or "").strip()[:300]
                raise TaigaError(f"Taiga GET {path} failed ({response.status_code}): {detail}")
            batch = response.json()
            if isinstance(batch, dict):
                batch = batch.get("results") or []
            fresh = [item for item in batch if item.get("id") not in seen]
            seen.update(item.get("id") for item in fresh)
            found.extend(fresh)
            if not fresh or len(batch) < 100:
                break
        return found

    # ── reads ──

    def project(self, project_id: int) -> dict:
        return self._json("GET", f"/projects/{project_id}")

    def list_projects(self) -> list[dict]:
        return self._get_all("/projects")

    def _template_id(self, slug: str) -> int | None:
        found = self._json("GET", "/project-templates")
        if isinstance(found, dict):
            found = found.get("results") or []
        for template in found:
            if (template.get("slug") or "").casefold() == slug.casefold():
                return template.get("id")
        return None

    def create_project(self, name: str, description: str = "") -> dict:
        # This Taiga rejects a project when description is missing or blank.
        description = (description or "").strip() or f"Kanban project {name}."
        payload = {"name": name, "description": description, "is_private": True}
        template_id = self._template_id("kanban")
        if template_id:
            payload["creation_template"] = template_id
        created = self._json("POST", "/projects", json=payload)
        return {"id": created.get("id"), "name": created.get("name") or name, "slug": created.get("slug") or ""}

    def roles(self, project_id: int) -> list[dict]:
        return self._get_all("/roles", {"project": project_id})

    def slug(self, project_id: int) -> str:
        if project_id not in self._slugs:
            self._slugs[project_id] = self.project(project_id).get("slug") or str(project_id)
        return self._slugs[project_id]

    def milestones(self, project_id: int) -> list[dict]:
        return self._get_all("/milestones", {"project": project_id})

    def tasks(self, project_id: int) -> list[dict]:
        return self._get_all("/tasks", {"project": project_id})

    def user_stories(self, project_id: int) -> list[dict]:
        return self._get_all("/userstories", {"project": project_id})

    def task_statuses(self, project_id: int) -> list[dict]:
        return self._get_all("/task-statuses", {"project": project_id})

    def memberships(self, project_id: int) -> list[dict]:
        return self._get_all("/memberships", {"project": project_id})

    def _username_for(self, email: str) -> str:
        """This Taiga invites by username, and only if that person already exists."""
        local = email.split("@", 1)[0]
        token = local.split(".")[0]
        try:
            found = self._json("GET", "/users", params={"search": token})
        except Exception:
            return local
        if isinstance(found, dict):
            found = found.get("results") or []
        token_cf = token.casefold()
        for user in found:
            username = user.get("username") or ""
            full = (user.get("full_name") or "").casefold()
            if username.casefold() in {local.casefold(), token_cf} or token_cf in full.split():
                return username
        return local

    def add_member(self, project_id: int, email: str, role_id: int) -> dict:
        return self._json(
            "POST",
            "/memberships",
            json={"project": project_id, "email": email, "username": self._username_for(email), "role": role_id},
        )

    def update_member_role(self, membership_id: int, role_id: int) -> dict:
        return self._json("PATCH", f"/memberships/{membership_id}", json={"role": role_id})

    def remove_member(self, membership_id: int) -> dict:
        return self._json("DELETE", f"/memberships/{membership_id}")

    def task(self, task_id: int) -> dict:
        return self._json("GET", f"/tasks/{task_id}")

    def task_url(self, project_id: int, ref: int | None) -> str:
        if not ref:
            return ""
        return f"{self.web_url}/project/{self.slug(project_id)}/task/{ref}"

    def story_url(self, project_id: int, ref: int | None) -> str:
        if not ref:
            return ""
        return f"{self.web_url}/project/{self.slug(project_id)}/us/{ref}"

    # ── writes ──

    def create_user_story(self, project_id: int, subject: str, description: str = "") -> dict:
        created = self._json(
            "POST",
            "/userstories",
            json={"project": project_id, "subject": subject, "description": description},
        )
        return {
            "id": created.get("id"),
            "ref": created.get("ref"),
            "subject": created.get("subject"),
            "url": self.story_url(project_id, created.get("ref")),
        }

    def _kanban_project(self, project_id: int) -> bool:
        project = self.project(project_id)
        return bool(project.get("is_kanban_activated")) and not project.get("is_backlog_activated")

    def _first_story_status(self, project_id: int) -> int | None:
        statuses = [item for item in self._get_all("/userstory-statuses", {"project": project_id}) if not item.get("is_closed")]
        if not statuses:
            return None
        return sorted(statuses, key=lambda item: item.get("order") or 0)[0].get("id")

    def _kanban_card(self, project_id: int, subject: str, description: str, assigned_to: int | None) -> dict:
        """The Kanban board shows a user story in a column. A bare task does not appear there."""
        payload = {"project": project_id, "subject": subject, "description": description}
        status_id = self._first_story_status(project_id)
        if status_id:
            payload["status"] = status_id
        if assigned_to:
            payload["assigned_to"] = assigned_to
        return self._json("POST", "/userstories", json=payload)

    def create_task(self, project_id: int, subject: str, description: str = "", **fields) -> dict:
        payload = {"project": project_id, "subject": subject, "description": description}
        payload.update({key: value for key, value in fields.items() if value not in (None, "", [])})
        if payload.get("user_story"):
            story = self._request("GET", f"/userstories/{payload['user_story']}")
            if story.status_code == 404:
                raise TaigaError(f"User story {payload['user_story']} does not exist in Taiga.")
        created = self._json("POST", "/tasks", json=payload)
        if self._kanban_project(project_id) and not payload.get("user_story"):
            card = self._kanban_card(project_id, subject, description, payload.get("assigned_to"))
            self.update_task(created["id"], {"user_story": card.get("id")})
        return {
            "id": created.get("id"),
            "ref": created.get("ref"),
            "subject": created.get("subject"),
            "url": self.task_url(project_id, created.get("ref")),
        }

    def update_task(self, task_id: int, fields: dict) -> dict:
        """PATCH with the current version, which Taiga requires for optimistic locking."""
        current = self.task(task_id)
        body = {"version": current.get("version"), **fields}
        updated = self._json("PATCH", f"/tasks/{task_id}", json=body)
        project_id = updated.get("project") or current.get("project")
        return {
            "id": task_id,
            "ref": updated.get("ref") or current.get("ref"),
            "subject": updated.get("subject") or current.get("subject"),
            "url": self.task_url(project_id, updated.get("ref") or current.get("ref")) if project_id else "",
        }

    def comments(self, kind: str, item_id: int) -> list[dict]:
        """Comments in the order they were written. kind is task, userstory, issue, or epic."""
        history = self._json("GET", f"/history/{kind}/{item_id}")
        if isinstance(history, dict):
            history = history.get("results") or []
        notes = []
        for entry in reversed(history):
            text = (entry.get("comment") or "").strip()
            if not text:
                text = re.sub(r"<[^>]+>", " ", entry.get("comment_html") or "").strip()
            text = re.sub(r"\s+", " ", text).strip()
            if not text:
                continue
            author = entry.get("user") or {}
            notes.append(
                {
                    "by": author.get("name") or author.get("username") or "someone",
                    "at": entry.get("created_at") or "",
                    "text": text,
                }
            )
        return notes

    def issues(self, project_id: int) -> list[dict]:
        try:
            return self._get_all("/issues", {"project": project_id})
        except Exception:
            return []

    def epics(self, project_id: int) -> list[dict]:
        try:
            return self._get_all("/epics", {"project": project_id})
        except Exception:
            return []

    def comment_task(self, task_id: int, comment: str) -> dict:
        return self.update_task(task_id, {"comment": comment})
