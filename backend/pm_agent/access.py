"""Roles and which Taiga projects a signed-in person may see.

admin    everything, including assigning roles
pm       every project, members, standups, review, tasks, blockers, settings
am       every project and the dashboard, read only
developer  only projects they belong to in Taiga; can report blockers and create tasks
"""

from __future__ import annotations

import time

from fastapi import Depends, HTTPException

from pm_agent import settings, store
from pm_agent.auth import require_user

MANAGERS = {"admin", "pm"}
READ_ALL = {"admin", "am"}
WRITERS = {"admin", "pm", "developer"}
ROLES = {"admin", "pm", "am", "developer"}

_member_cache: dict[str, tuple[float, list[int]]] = {}


def account(email: str) -> dict:
    address = settings.normalize_email(email)
    record = store.get_user(address)
    role = record["role"] if record and record.get("active") else ""
    name = record["name"] if record and record.get("name") else settings.display_name(address)
    return {
        "email": address,
        "name": name,
        "role": role if role in ROLES else "",
        "is_admin": role == "admin",
    }


def require_manager(user: dict = Depends(require_user)) -> dict:
    if user["role"] not in MANAGERS:
        raise HTTPException(status_code=403, detail="Only a project manager can do this.")
    return user


def require_admin(user: dict = Depends(require_user)) -> dict:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only an administrator can do this.")
    return user


def require_writer(user: dict = Depends(require_user)) -> dict:
    if user["role"] not in WRITERS:
        raise HTTPException(status_code=403, detail="Your role cannot change Taiga.")
    return user


def can_edit(user: dict, project_id: int, taiga=None) -> bool:
    """PM admin can edit every project. A project manager can edit the projects they belong to."""
    if user["role"] == "admin":
        return True
    if user["role"] == "pm":
        return project_id in visible_project_ids(user, taiga)
    return False


def visible_project_ids(user: dict, taiga=None) -> list[int]:
    """PM admin and the account manager see every project. A project manager or developer sees the ones they belong to."""
    projects = store.list_projects(active_only=True)
    if user["role"] in READ_ALL:
        return [project["id"] for project in projects]
    if taiga is None:
        return []
    cached = _member_cache.get(user["email"])
    if cached and time.monotonic() - cached[0] < 120:
        allowed = set(cached[1])
        extra = [project["id"] for project in projects if project.get("created_by") == user["email"]]
        return [project["id"] for project in projects if project["id"] in allowed or project["id"] in extra]
    found: list[int] = []
    name = (user.get("name") or "").casefold()
    for project in projects:
        try:
            members = taiga.memberships(project["id"])
        except Exception:
            continue
        for member in members:
            email = (member.get("email") or member.get("user_email") or "").casefold()
            full = (member.get("full_name") or "").casefold()
            if email and email == user["email"]:
                found.append(project["id"])
                break
            if full and name and (full == name or name in full or full in name):
                found.append(project["id"])
                break
    for project in projects:
        if project.get("created_by") == user["email"] and project["id"] not in found:
            found.append(project["id"])
    _member_cache[user["email"]] = (time.monotonic(), found)
    return found


def forget_membership(email: str = "") -> None:
    if email:
        _member_cache.pop(settings.normalize_email(email), None)
    else:
        _member_cache.clear()


def can_see_project(user: dict, project_id: int, taiga=None) -> bool:
    return project_id in visible_project_ids(user, taiga)
