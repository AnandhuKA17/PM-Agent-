"""Taiga REST client. Uses the shared Taiga login from .env."""

from __future__ import annotations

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
    ):
        self.base_url = base_url
        self.username = username
        self.password = password
        self.web_url = web_url.rstrip("/")
        self._token = ""
        self._session = requests.Session()
        self._slugs: dict[int, str] = {}

    def _login(self) -> None:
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

    def create_project(self, name: str, description: str = "") -> dict:
        created = self._json(
            "POST", "/projects", json={"name": name, "description": description, "is_private": True}
        )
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

    def create_task(self, project_id: int, subject: str, description: str = "", **fields) -> dict:
        payload = {"project": project_id, "subject": subject, "description": description}
        payload.update({key: value for key, value in fields.items() if value not in (None, "", [])})
        if payload.get("user_story"):
            story = self._request("GET", f"/userstories/{payload['user_story']}")
            if story.status_code == 404:
                raise TaigaError(f"User story {payload['user_story']} does not exist in Taiga.")
        created = self._json("POST", "/tasks", json=payload)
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

    def comment_task(self, task_id: int, comment: str) -> dict:
        return self.update_task(task_id, {"comment": comment})
