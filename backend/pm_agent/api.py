"""JSON API for the web app."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from pm_agent import settings, store
from pm_agent.access import READ_ALL, can_edit, forget_membership, require_admin, require_manager, require_writer, visible_project_ids
from pm_agent.auth import require_user

router = APIRouter(prefix="/api")

Email = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)]


def pipeline(request: Request):
    return request.app.state.pipeline


def _not_found(what: str):
    raise HTTPException(status_code=404, detail=f"{what} not found.")


def _taiga(request: Request):
    try:
        return pipeline(request).services.taiga()
    except Exception:
        return None


def _visible(request: Request, user: dict) -> list[int]:
    return visible_project_ids(user, _taiga(request))


def _project_or_404(request: Request, user: dict, project_id: int) -> dict:
    project = store.get_project(project_id) or _not_found("Project")
    if project_id not in _visible(request, user):
        _not_found("Project")
    return project


def _member(raw: dict) -> dict:
    return {
        "id": raw.get("id"),
        "user_id": raw.get("user"),
        "name": raw.get("full_name") or (raw.get("user_extra_info") or {}).get("full_name_display") or "",
        "email": (raw.get("email") or raw.get("user_email") or "").casefold(),
        "role": raw.get("role_name") or (raw.get("role_extra_info") or {}).get("name") or "",
        "role_id": raw.get("role"),
    }


# ── session ──


@router.get("/me")
def me(request: Request):
    from pm_agent.auth import current_user

    user = current_user(request)
    return {"signed_in": user is not None, "user": user, "project": settings.PROJECT_NAME}


class TaigaLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=400)


def _taiga_status(email: str) -> dict:
    login = store.get_taiga_login(email)
    if not login:
        return {"connected": False, "taiga_url": settings.TAIGA_URL}
    return {
        "connected": True,
        "taiga_url": settings.TAIGA_URL,
        "username": login["username"],
        "full_name": login["full_name"],
        "connected_at": login["connected_at"],
    }


@router.get("/me/taiga")
def my_taiga(user: dict = Depends(require_user)):
    return _taiga_status(user["email"])


@router.post("/me/taiga")
def connect_my_taiga(body: TaigaLoginIn, request: Request, user: dict = Depends(require_user)):
    from pm_agent.taiga import TaigaClient, TaigaError

    try:
        found = TaigaClient.sign_in(body.username.strip(), body.password)
    except TaigaError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Taiga is not reachable: {str(exc)[:200]}")
    store.save_taiga_login(
        user["email"],
        username=found["username"],
        full_name=found["full_name"],
        taiga_user_id=found["id"],
        token=found["token"],
        refresh=found["refresh"],
    )
    store.log(user["email"], "taiga", f"{user['name']} connected Taiga as {found['username']}")
    return _taiga_status(user["email"])


@router.delete("/me/taiga")
def disconnect_my_taiga(user: dict = Depends(require_user)):
    store.delete_taiga_login(user["email"])
    store.log(user["email"], "taiga", f"{user['name']} disconnected Taiga")
    return _taiga_status(user["email"])


# ── scheduled mail ──


@router.get("/mail/schedule")
def mail_schedule(user: dict = Depends(require_user)):
    require_manager(user)
    developer, manager = settings.DEVELOPER_MAIL_TIME, settings.MANAGER_MAIL_TIME
    return {
        "enabled": settings.SCHEDULED_MAIL,
        "days": settings.MAIL_DAYS,
        "developer_time": f"{developer[0]:02d}:{developer[1]:02d}",
        "manager_time": f"{manager[0]:02d}:{manager[1]:02d}",
        "developer_from": settings.AGENT_EMAIL,
        "manager_from": settings.ADMIN_EMAIL,
        "timezone": str(settings.TIMEZONE),
    }


@router.get("/mail/preview/{kind}")
def mail_preview(kind: Literal["developer", "manager"], request: Request, email: str = "", user: dict = Depends(require_user)):
    """The mail as it would go out now. Nothing is sent."""
    from fastapi.responses import HTMLResponse

    from pm_agent import digest

    require_manager(user)
    if kind == "developer":
        person = store.get_user(email) if email else next((u for u in store.list_users() if u["role"] == "developer" and u["active"]), None)
        if not person:
            _not_found("Developer")
        mail = digest.developer_mail(pipeline(request), person)
    else:
        mail = digest.manager_mail(pipeline(request), recipient=user)
    if mail is None:
        return HTMLResponse("<p style='font-family:system-ui;padding:2rem'>Nothing to send for this person today.</p>")
    return HTMLResponse(mail["html"])


@router.post("/mail/send/{kind}")
def mail_send_now(kind: Literal["developer", "manager"], request: Request, user: dict = Depends(require_user)):
    from pm_agent import digest

    require_admin(user)
    sent = digest.send_developer_mails(pipeline(request), force=True) if kind == "developer" else digest.send_manager_mail(pipeline(request), force=True)
    store.log(user["email"], "mail", f"Sent the {kind} mail now to {len(sent)} people")
    return {"sent": sent}


# ── dashboard and board ──


@router.get("/dashboard")
def dashboard(request: Request, user: dict = Depends(require_user)):
    return pipeline(request).dashboard(user)


@router.get("/board/tasks")
def board_tasks(request: Request, project_id: int | None = None, user: dict = Depends(require_user)):
    ids = _visible(request, user)
    if project_id is not None:
        if project_id not in ids:
            _not_found("Project")
        ids = [project_id]
    tasks = []
    members = []
    statuses: dict[str, list] = {}
    errors = []
    for pid in ids:
        try:
            snapshot = pipeline(request).board(pid)
        except Exception as exc:
            errors.append(str(exc)[:200])
            continue
        statuses[str(pid)] = snapshot["statuses"]
        for member in snapshot["members"]:
            if member.get("email") or member.get("name"):
                members.append({"project_id": pid, "name": member.get("name") or "", "email": member.get("email") or ""})
        for task in snapshot["open_tasks"]:
            tasks.append(
                {
                    "id": task["id"],
                    "ref": task["ref"],
                    "subject": task["subject"],
                    "status": task["status"],
                    "assignee": task["assignee"],
                    "project_id": pid,
                    "project_name": snapshot.get("name") or "",
                }
            )
    visible = {pid for pid in ids}
    return {
        "tasks": tasks,
        "statuses": statuses,
        "members": members,
        "projects": [project for project in store.list_projects(active_only=True) if project["id"] in visible],
        "error": "; ".join(errors),
    }


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.get("/chat")
def get_chat(request: Request, user: dict = Depends(require_user)):
    from pm_agent import chat

    chat.ensure_brief(pipeline(request), user)
    return {"messages": store.list_messages(user["email"])}


@router.post("/chat/clear")
def clear_chat(request: Request, user: dict = Depends(require_user)):
    from pm_agent import chat

    store.clear_messages(user["email"])
    chat.ensure_brief(pipeline(request), user)
    return {"messages": store.list_messages(user["email"])}


@router.post("/chat")
def post_chat(body: ChatIn, request: Request, user: dict = Depends(require_user)):
    from pm_agent import chat

    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Say something first.")
    return chat.answer(pipeline(request), user, text)


@router.post("/chat/voice")
async def post_voice(request: Request, user: dict = Depends(require_user)):
    from pm_agent import chat

    audio = await request.body()
    if len(audio) < 800:
        raise HTTPException(status_code=400, detail="No speech was recorded. Hold Speak, talk, then press Stop.")
    try:
        text = chat.transcribe(audio, request.headers.get("content-type") or "audio/webm")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not hear that: {str(exc)[:180]}") from exc
    if not text:
        raise HTTPException(status_code=400, detail="No words were picked up. Try again.")
    return {"text": text}


# ── meetings ──


class MeetingIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    meeting_date: str = ""
    content: str = Field(min_length=40)


@router.get("/meetings")
def list_meetings(user: dict = Depends(require_manager)):
    return store.list_meetings(limit=100)


@router.get("/meetings/{meeting_id}")
def get_meeting(meeting_id: int, user: dict = Depends(require_manager)):
    meeting = store.get_meeting(meeting_id) or _not_found("Meeting")
    meeting["proposal"] = store.proposal_for(meeting_id=meeting_id)
    return meeting


@router.post("/meetings")
def add_meeting(body: MeetingIn, request: Request, user: dict = Depends(require_manager)):
    day = body.meeting_date or datetime.now(settings.TIMEZONE).date().isoformat()
    meeting_id = pipeline(request).add_meeting(
        title=body.title.strip(), meeting_date=day, content=body.content.strip(), actor=user["email"]
    )
    return {"id": meeting_id}


@router.post("/meetings/check-inbox")
def check_inbox(request: Request, user: dict = Depends(require_manager)):
    try:
        return pipeline(request).ingest_inbox(actor=user["email"])
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/meetings/{meeting_id}/analyze")
def reanalyze_meeting(meeting_id: int, request: Request, user: dict = Depends(require_manager)):
    store.get_meeting(meeting_id) or _not_found("Meeting")
    store.update_meeting(meeting_id, status="analyzing", error=None)
    pipeline(request).submit(pipeline(request).analyze_meeting, meeting_id, user["email"])
    return {"ok": True}


# ── review ──


class ActionEdit(BaseModel):
    decision: Literal["approve", "reject"] | None = None
    changes: dict | None = None


@router.get("/proposals")
def list_proposals(status: str | None = None, user: dict = Depends(require_manager)):
    return store.list_proposals(status=status, limit=100)


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: int, user: dict = Depends(require_manager)):
    return store.get_proposal(proposal_id) or _not_found("Proposal")


@router.patch("/actions/{action_id}")
def edit_action(action_id: int, body: ActionEdit, request: Request, user: dict = Depends(require_manager)):
    action = store.get_action(action_id) or _not_found("Action")
    proposal = store.get_proposal(action["proposal_id"])
    if proposal["status"] not in {"pending", "partial"}:
        raise HTTPException(status_code=409, detail=f"This proposal is already {proposal['status']}.")
    return pipeline(request).edit_action(action_id, decision=body.decision, changes=body.changes)


@router.post("/proposals/{proposal_id}/apply")
def apply_proposal(proposal_id: int, request: Request, user: dict = Depends(require_manager)):
    try:
        return pipeline(request).apply(proposal_id, user["email"])
    except KeyError:
        _not_found("Proposal")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: int, request: Request, user: dict = Depends(require_manager)):
    try:
        return pipeline(request).reject(proposal_id, user["email"])
    except KeyError:
        _not_found("Proposal")


# ── blockers ──


class BlockerIn(BaseModel):
    title: str = Field(min_length=4, max_length=160)
    description: str = Field(min_length=10, max_length=5000)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    task_id: int | None = None
    project_id: int | None = None
    needs: str = Field(default="", max_length=1000)


class ResolveIn(BaseModel):
    resolution: str = Field(default="", max_length=2000)
    unblock_task: bool = True


def _can_see_blocker(request: Request, user: dict, blocker: dict) -> bool:
    if user["role"] in READ_ALL:
        return True
    if blocker["reporter_email"] == user["email"]:
        return True
    return blocker.get("project_id") in _visible(request, user)


@router.get("/blockers")
def list_blockers(request: Request, open_only: bool = False, user: dict = Depends(require_user)):
    if user["role"] in READ_ALL:
        return store.list_blockers(open_only=open_only)
    return store.list_blockers(open_only=open_only, project_ids=_visible(request, user), reporter=user["email"])


@router.get("/blockers/{blocker_id}")
def get_blocker(blocker_id: int, request: Request, user: dict = Depends(require_user)):
    blocker = store.get_blocker(blocker_id) or _not_found("Blocker")
    if not _can_see_blocker(request, user, blocker):
        _not_found("Blocker")
    proposal = store.proposal_for(blocker_id=blocker_id)
    blocker["proposal"] = proposal if user["role"] in {"admin", "pm"} else (
        {"id": proposal["id"], "status": proposal["status"]} if proposal else None
    )
    return blocker


@router.post("/blockers")
def report_blocker(body: BlockerIn, request: Request, user: dict = Depends(require_writer)):
    if body.project_id is not None and body.project_id not in _visible(request, user):
        _not_found("Project")
    blocker_id = pipeline(request).report_blocker(
        reporter=user["email"],
        title=body.title.strip(),
        description=body.description.strip(),
        severity=body.severity,
        task_id=body.task_id,
        needs=body.needs.strip(),
        project_id=body.project_id,
    )
    return {"id": blocker_id}


@router.post("/blockers/{blocker_id}/resolve")
def resolve_blocker(blocker_id: int, body: ResolveIn, request: Request, user: dict = Depends(require_user)):
    blocker = store.get_blocker(blocker_id) or _not_found("Blocker")
    if user["role"] not in {"admin", "pm"} and blocker["reporter_email"] != user["email"]:
        raise HTTPException(status_code=403, detail="Only the reporter or the project manager can resolve this.")
    try:
        return pipeline(request).resolve_blocker(
            blocker_id, actor=user["email"], resolution=body.resolution.strip(), unblock_task=body.unblock_task
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/blockers/{blocker_id}/escalate")
def escalate_blocker(blocker_id: int, request: Request, user: dict = Depends(require_manager)):
    store.get_blocker(blocker_id) or _not_found("Blocker")
    try:
        return pipeline(request).escalate_blocker(blocker_id, user["email"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/blockers/{blocker_id}/analyze")
def reanalyze_blocker(blocker_id: int, request: Request, user: dict = Depends(require_manager)):
    store.get_blocker(blocker_id) or _not_found("Blocker")
    store.update_blocker(blocker_id, status="analyzing", error=None)
    pipeline(request).submit(pipeline(request).analyze_blocker, blocker_id)
    return {"ok": True}


# ── settings ──


class Contact(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: Email
    role: str = Field(default="", max_length=120)


class SettingsIn(BaseModel):
    am_name: str = Field(min_length=1, max_length=120)
    am_email: Email
    escalation_contacts: list[Contact]
    readai_query: str = Field(min_length=3, max_length=300)
    readai_keyword: str = Field(default="", max_length=120)
    auto_poll: bool = True


@router.get("/settings")
def get_settings(user: dict = Depends(require_manager)):
    return {
        **store.get_settings(),
        "environment": {
            "taiga_url": settings.TAIGA_URL,
            "taiga_user": settings.TAIGA_USERNAME,
            "mailbox_connected": settings.resolve_path(settings.GOOGLE_WORKSPACE_TOKEN).exists(),
            "model": settings.OPENAI_MODEL,
            "poll_minutes": settings.INBOX_POLL_MINUTES,
            "admins": sorted(person["email"] for person in store.list_users() if person["role"] == "admin" and person["active"]),
            "projects": len(store.list_projects()),
        },
    }


@router.put("/settings")
def put_settings(body: SettingsIn, user: dict = Depends(require_manager)):
    values = body.model_dump()
    values["am_email"] = settings.normalize_email(values["am_email"])
    values["escalation_contacts"] = [
        {**c, "email": settings.normalize_email(c["email"])} for c in values["escalation_contacts"]
    ]
    saved = store.save_settings(values)
    store.log(user["email"], "settings", "Settings updated")
    return saved


@router.get("/activity")
def activity(user: dict = Depends(require_user)):
    return store.recent_activity(limit=50)


# ── projects, members, tasks, people ──


class ProjectCreate(BaseModel):
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    taiga_id: int | None = None


class ProjectPatch(BaseModel):
    aliases: list[str] | None = None
    active: bool | None = None


class MemberIn(BaseModel):
    email: Email
    role_id: int


class MemberPatch(BaseModel):
    role_id: int


class TaskIn(BaseModel):
    subject: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=8000)
    assignee_email: str = ""
    status: str = ""
    user_story_id: int | None = None


class UserIn(BaseModel):
    name: str = Field(default="", max_length=120)
    role: Literal["admin", "pm", "am", "developer"]
    active: bool = True


@router.post("/projects/sync")
def sync_projects(request: Request, user: dict = Depends(require_manager)):
    try:
        return pipeline(request).sync_projects(force=True)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Taiga is unavailable: {exc}") from exc


@router.get("/projects")
def list_projects(request: Request, user: dict = Depends(require_user)):
    try:
        pipeline(request).sync_projects()
    except Exception:
        pass
    allowed = set(_visible(request, user))
    return [project for project in store.list_projects(active_only=True) if project["id"] in allowed]


@router.get("/projects/taiga")
def taiga_projects(request: Request, user: dict = Depends(require_manager)):
    try:
        remote = pipeline(request).services.taiga().list_projects()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Taiga is unavailable: {exc}") from exc
    known = {project["id"] for project in store.list_projects()}
    return [
        {"id": item.get("id"), "name": item.get("name") or "", "slug": item.get("slug") or ""}
        for item in remote
        if item.get("id") not in known
    ]


@router.post("/projects")
def add_project(body: ProjectCreate, request: Request, user: dict = Depends(require_manager)):
    taiga = pipeline(request).services.taiga()
    try:
        if body.taiga_id:
            remote = taiga.project(body.taiga_id)
            created = {"id": remote.get("id"), "name": remote.get("name") or body.name, "slug": remote.get("slug") or ""}
        else:
            name = body.name.strip()
            if len(name) < 2:
                raise HTTPException(status_code=422, detail="Give the project a name, or pick an existing Taiga project.")
            created = taiga.create_project(name, body.description.strip())
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    saved = store.upsert_project(int(created["id"]), name=created["name"], slug=created.get("slug") or "")
    saved = store.update_project(saved["id"], created_by=user["email"])
    store.log(user["email"], "project", f"Project added: {saved['name']}", f"/projects/{saved['id']}")
    return saved


@router.get("/projects/{project_id}")
def get_project(project_id: int, request: Request, user: dict = Depends(require_user)):
    project = _project_or_404(request, user, project_id)
    try:
        snapshot = pipeline(request).board(project_id)
        error = ""
    except Exception as exc:
        snapshot, error = None, str(exc)[:300]
    return {**project, "sprint": (snapshot or {}).get("sprint"), "board_error": error}


@router.patch("/projects/{project_id}")
def patch_project(project_id: int, body: ProjectPatch, request: Request, user: dict = Depends(require_manager)):
    store.get_project(project_id) or _not_found("Project")
    fields = body.model_dump(exclude_none=True)
    if "aliases" in fields:
        fields["aliases"] = [alias.strip() for alias in fields["aliases"] if alias.strip()]
    saved = store.update_project(project_id, **fields)
    store.log(user["email"], "project", f"Project updated: {saved['name']}", f"/projects/{project_id}")
    return saved


@router.get("/projects/{project_id}/roles")
def project_roles(project_id: int, request: Request, user: dict = Depends(require_manager)):
    _project_or_404(request, user, project_id)
    try:
        return [{"id": role.get("id"), "name": role.get("name") or ""} for role in pipeline(request).services.taiga().roles(project_id)]
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.get("/projects/{project_id}/members")
def project_members(project_id: int, request: Request, user: dict = Depends(require_user)):
    _project_or_404(request, user, project_id)
    try:
        return [_member(item) for item in pipeline(request).services.taiga().memberships(project_id)]
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/projects/{project_id}/members")
def add_member(project_id: int, body: MemberIn, request: Request, user: dict = Depends(require_manager)):
    _project_or_404(request, user, project_id)
    email = settings.normalize_email(body.email)
    try:
        created = pipeline(request).services.taiga().add_member(project_id, email, body.role_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    if store.get_user(email) is None:
        store.upsert_user(email, _member(created).get("name") or email.split("@", 1)[0], "developer")
    forget_membership(email)
    pipeline(request).forget_board(project_id)
    store.log(user["email"], "project", f"Added {email} to project {project_id}", f"/projects/{project_id}")
    return _member(created)


@router.patch("/members/{membership_id}")
def patch_member(membership_id: int, body: MemberPatch, request: Request, user: dict = Depends(require_manager)):
    try:
        updated = pipeline(request).services.taiga().update_member_role(membership_id, body.role_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    forget_membership()
    pipeline(request).forget_board()
    return _member(updated)


@router.delete("/members/{membership_id}")
def delete_member(membership_id: int, request: Request, user: dict = Depends(require_manager)):
    try:
        pipeline(request).services.taiga().remove_member(membership_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    forget_membership()
    pipeline(request).forget_board()
    store.log(user["email"], "project", f"Removed membership {membership_id}")
    return {"ok": True}


@router.get("/projects/{project_id}/tasks")
def project_tasks(project_id: int, request: Request, user: dict = Depends(require_user)):
    project = _project_or_404(request, user, project_id)
    try:
        snapshot = pipeline(request).board(project_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Taiga is unavailable: {exc}") from exc
    return {
        "project": project,
        "tasks": [
            {
                "id": task["id"],
                "ref": task["ref"],
                "subject": task["subject"],
                "status": task["status"],
                "assignee": task["assignee"],
                "is_blocked": task["is_blocked"],
                "blocked_note": task.get("blocked_note") or "",
            }
            for task in snapshot["open_tasks"]
        ],
        "statuses": snapshot["statuses"],
        "stories": [{"id": story["id"], "ref": story["ref"], "subject": story["subject"]} for story in snapshot["stories"]],
        "members": snapshot["members"],
    }


@router.post("/projects/{project_id}/tasks")
def create_task(project_id: int, body: TaskIn, request: Request, user: dict = Depends(require_user)):
    _project_or_404(request, user, project_id)
    if not can_edit(user, project_id, _taiga(request)):
        raise HTTPException(status_code=403, detail="You can view this project. A project manager applies changes from the chat, or edits it here.")
    try:
        return pipeline(request).create_task(
            project_id,
            subject=body.subject.strip(),
            description=body.description.strip(),
            assignee_email=settings.normalize_email(body.assignee_email) or None,
            status=body.status.strip() or None,
            user_story_id=body.user_story_id,
            actor=user["email"],
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.get("/users")
def list_users(user: dict = Depends(require_admin)):
    return store.list_users()


@router.put("/users/{email}")
def put_user(email: str, body: UserIn, user: dict = Depends(require_admin)):
    address = settings.normalize_email(email)
    if not settings.allowed(address):
        raise HTTPException(status_code=422, detail="That email is outside the allowed domain.")
    if address == user["email"] and body.role != "admin":
        raise HTTPException(status_code=409, detail="You cannot remove your own administrator role.")
    name = body.name.strip() or (store.get_user(address) or {}).get("name") or address.split("@", 1)[0]
    saved = store.upsert_user(address, name, body.role, active=body.active)
    store.log(user["email"], "user", f"Set {address} to {body.role}")
    return saved
