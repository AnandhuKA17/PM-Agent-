"""JSON API for the web app."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from pm_agent import settings, store
from pm_agent.auth import require_admin, require_user

router = APIRouter(prefix="/api")

Email = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)]


def pipeline(request: Request):
    return request.app.state.pipeline


def _not_found(what: str):
    raise HTTPException(status_code=404, detail=f"{what} not found.")


# ── session ──


@router.get("/me")
def me(request: Request):
    from pm_agent.auth import current_user

    user = current_user(request)
    return {"signed_in": user is not None, "user": user, "project": settings.PROJECT_NAME}


# ── dashboard and board ──


@router.get("/dashboard")
def dashboard(request: Request, user: dict = Depends(require_user)):
    return pipeline(request).dashboard()


@router.get("/board/tasks")
def board_tasks(request: Request, user: dict = Depends(require_user)):
    try:
        snapshot = pipeline(request).board()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Taiga is unavailable: {exc}") from exc
    return {
        "tasks": [
            {"id": t["id"], "ref": t["ref"], "subject": t["subject"], "status": t["status"], "assignee": t["assignee"]}
            for t in snapshot["open_tasks"]
        ],
        "statuses": snapshot["statuses"],
        "team": settings.TEAM,
    }


# ── meetings ──


class MeetingIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    meeting_date: str = ""
    content: str = Field(min_length=40)


@router.get("/meetings")
def list_meetings(user: dict = Depends(require_admin)):
    return store.list_meetings(limit=100)


@router.get("/meetings/{meeting_id}")
def get_meeting(meeting_id: int, user: dict = Depends(require_admin)):
    meeting = store.get_meeting(meeting_id) or _not_found("Meeting")
    meeting["proposal"] = store.proposal_for(meeting_id=meeting_id)
    return meeting


@router.post("/meetings")
def add_meeting(body: MeetingIn, request: Request, user: dict = Depends(require_admin)):
    day = body.meeting_date or datetime.now(settings.TIMEZONE).date().isoformat()
    meeting_id = pipeline(request).add_meeting(
        title=body.title.strip(), meeting_date=day, content=body.content.strip(), actor=user["email"]
    )
    return {"id": meeting_id}


@router.post("/meetings/check-inbox")
def check_inbox(request: Request, user: dict = Depends(require_admin)):
    try:
        return pipeline(request).ingest_inbox(actor=user["email"])
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/meetings/{meeting_id}/analyze")
def reanalyze_meeting(meeting_id: int, request: Request, user: dict = Depends(require_admin)):
    store.get_meeting(meeting_id) or _not_found("Meeting")
    store.update_meeting(meeting_id, status="analyzing", error=None)
    pipeline(request).submit(pipeline(request).analyze_meeting, meeting_id, user["email"])
    return {"ok": True}


# ── review ──


class ActionEdit(BaseModel):
    decision: Literal["approve", "reject"] | None = None
    changes: dict | None = None


@router.get("/proposals")
def list_proposals(status: str | None = None, user: dict = Depends(require_admin)):
    return store.list_proposals(status=status, limit=100)


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: int, user: dict = Depends(require_admin)):
    return store.get_proposal(proposal_id) or _not_found("Proposal")


@router.patch("/actions/{action_id}")
def edit_action(action_id: int, body: ActionEdit, request: Request, user: dict = Depends(require_admin)):
    action = store.get_action(action_id) or _not_found("Action")
    proposal = store.get_proposal(action["proposal_id"])
    if proposal["status"] not in {"pending", "partial"}:
        raise HTTPException(status_code=409, detail=f"This proposal is already {proposal['status']}.")
    return pipeline(request).edit_action(action_id, decision=body.decision, changes=body.changes)


@router.post("/proposals/{proposal_id}/apply")
def apply_proposal(proposal_id: int, request: Request, user: dict = Depends(require_admin)):
    try:
        return pipeline(request).apply(proposal_id, user["email"])
    except KeyError:
        _not_found("Proposal")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: int, request: Request, user: dict = Depends(require_admin)):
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
    needs: str = Field(default="", max_length=1000)


class ResolveIn(BaseModel):
    resolution: str = Field(default="", max_length=2000)
    unblock_task: bool = True


@router.get("/blockers")
def list_blockers(open_only: bool = False, user: dict = Depends(require_user)):
    return store.list_blockers(open_only=open_only)


@router.get("/blockers/{blocker_id}")
def get_blocker(blocker_id: int, user: dict = Depends(require_user)):
    blocker = store.get_blocker(blocker_id) or _not_found("Blocker")
    proposal = store.proposal_for(blocker_id=blocker_id)
    blocker["proposal"] = proposal if user["is_admin"] else (
        {"id": proposal["id"], "status": proposal["status"]} if proposal else None
    )
    return blocker


@router.post("/blockers")
def report_blocker(body: BlockerIn, request: Request, user: dict = Depends(require_user)):
    blocker_id = pipeline(request).report_blocker(
        reporter=user["email"],
        title=body.title.strip(),
        description=body.description.strip(),
        severity=body.severity,
        task_id=body.task_id,
        needs=body.needs.strip(),
    )
    return {"id": blocker_id}


@router.post("/blockers/{blocker_id}/resolve")
def resolve_blocker(blocker_id: int, body: ResolveIn, request: Request, user: dict = Depends(require_user)):
    blocker = store.get_blocker(blocker_id) or _not_found("Blocker")
    if not user["is_admin"] and blocker["reporter_email"] != user["email"]:
        raise HTTPException(status_code=403, detail="Only the reporter or the project manager can resolve this.")
    try:
        return pipeline(request).resolve_blocker(
            blocker_id, actor=user["email"], resolution=body.resolution.strip(), unblock_task=body.unblock_task
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/blockers/{blocker_id}/analyze")
def reanalyze_blocker(blocker_id: int, request: Request, user: dict = Depends(require_admin)):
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
def get_settings(user: dict = Depends(require_admin)):
    return {
        **store.get_settings(),
        "environment": {
            "taiga_url": settings.TAIGA_URL,
            "taiga_project_id": settings.TAIGA_PROJECT_ID,
            "taiga_user": settings.TAIGA_USERNAME,
            "mailbox_connected": settings.resolve_path(settings.GOOGLE_WORKSPACE_TOKEN).exists(),
            "model": settings.OPENAI_MODEL,
            "poll_minutes": settings.INBOX_POLL_MINUTES,
            "admins": sorted(settings.ADMINS),
        },
    }


@router.put("/settings")
def put_settings(body: SettingsIn, user: dict = Depends(require_admin)):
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
