"""The workflows: ingest Read.ai recaps, analyse, apply approved actions, resolve blockers."""

from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from pm_agent import readai, settings, store
from pm_agent import board as board_module
from pm_agent.agent import flow
from pm_agent.db import now_iso

APPLY_ORDER = {"create_user_story": 0, "create_task": 1, "update_task": 2, "comment_task": 3, "send_email": 9}
EDITABLE = {
    "create_task": {"subject", "description", "assignee_email", "status", "user_story_id", "is_blocked", "blocked_note"},
    "update_task": {"status", "assignee_email", "is_blocked", "blocked_note", "comment"},
    "comment_task": {"comment"},
    "create_user_story": {"subject", "description"},
    "send_email": {"to", "cc", "subject", "body"},
}


def _default_taiga():
    from pm_agent.taiga import TaigaClient

    return TaigaClient()


def _default_gmail():
    from pm_agent.gmail import GmailClient

    return GmailClient()


def _default_llm():
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(model=settings.OPENAI_MODEL, temperature=0)


@dataclass
class Services:
    taiga: Callable[[], Any] = _default_taiga
    gmail: Callable[[], Any] = _default_gmail
    llm: Callable[[], Any] = _default_llm


class Pipeline:
    def __init__(self, services: Services | None = None, *, inline: bool = False):
        self.services = services or Services()
        self.inline = inline
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pm-job")
        self._board_cache: tuple[float, dict] | None = None
        self._board_lock = threading.Lock()
        self._inbox_lock = threading.Lock()

    def submit(self, fn: Callable, *args) -> None:
        if self.inline:
            fn(*args)
            return

        def guarded():
            try:
                fn(*args)
            except Exception as exc:
                sys.stderr.write(f"{fn.__name__} failed: {exc}\n")

        self._pool.submit(guarded)

    # ── board ──

    def board(self, *, fresh: bool = False) -> dict:
        with self._board_lock:
            if not fresh and self._board_cache and time.monotonic() - self._board_cache[0] < 120:
                return self._board_cache[1]
            snapshot = board_module.snapshot(self.services.taiga())
            self._board_cache = (time.monotonic(), snapshot)
            return snapshot

    # ── meetings ──

    def ingest_inbox(self, actor: str = "scheduler") -> dict:
        """Store new Read.ai standup recaps from the PM mailbox. Each one is analysed in the background."""
        if not self._inbox_lock.acquire(blocking=False):
            return {"checked": 0, "added": [], "busy": True}
        try:
            config = store.get_settings()
            gmail = self.services.gmail()
            message_ids = gmail.search(config["readai_query"])
            added = []
            for message_id in message_ids:
                if store.meeting_exists(f"gmail:{message_id}"):
                    continue
                message = gmail.message(message_id)
                if not readai.matches(message, config["readai_keyword"]):
                    continue
                meeting = readai.to_meeting(message)
                if len(meeting["content"]) < 40:
                    continue
                meeting_id = store.create_meeting(source="readai", created_by=actor, **meeting)
                store.log(actor, "meeting", f"Read.ai recap received: {meeting['title']}", f"/meetings/{meeting_id}")
                added.append(meeting_id)
            for meeting_id in added:
                self.submit(self.analyze_meeting, meeting_id, actor)
            return {"checked": len(message_ids), "added": added}
        finally:
            self._inbox_lock.release()

    def add_meeting(self, *, title: str, meeting_date: str, content: str, actor: str) -> int:
        meeting_id = store.create_meeting(
            source="manual", title=title, meeting_date=meeting_date, content=content, created_by=actor
        )
        store.log(actor, "meeting", f"Meeting notes added: {title}", f"/meetings/{meeting_id}")
        self.submit(self.analyze_meeting, meeting_id, actor)
        return meeting_id

    def analyze_meeting(self, meeting_id: int, actor: str = "agent") -> None:
        meeting = store.get_meeting(meeting_id)
        if meeting is None:
            return
        store.update_meeting(meeting_id, status="analyzing", error=None)
        previous = store.proposal_for(meeting_id=meeting_id)
        try:
            result = flow.run(
                "meeting", meeting, store.get_settings(), taiga=self.services.taiga(), llm=self.services.llm()
            )
        except Exception as exc:
            store.update_meeting(meeting_id, status="failed", error=str(exc)[:500])
            store.log("agent", "error", f"Could not analyse {meeting['title']}: {str(exc)[:200]}", f"/meetings/{meeting_id}")
            return
        if previous and previous["status"] == "pending":
            store.update_proposal(previous["id"], status="superseded")
        analysis = {**result["analysis"], "notes": result.get("notes") or []}
        proposal_id = store.create_proposal(
            kind="meeting", meeting_id=meeting_id, summary=analysis.get("overview", ""), actions=result["actions"]
        )
        store.update_meeting(meeting_id, status="review", analysis=analysis)
        store.log(
            "agent",
            "proposal",
            f"{len(result['actions'])} actions proposed from {meeting['title']}",
            f"/review/{proposal_id}",
        )

    # ── blockers ──

    def report_blocker(self, *, reporter: str, title: str, description: str, severity: str, task_id: int | None, needs: str) -> int:
        label = ""
        if task_id:
            try:
                task = next((t for t in self.board()["open_tasks"] if t["id"] == task_id), None)
                label = f"#{task['ref']} {task['subject']}" if task else ""
            except Exception:
                label = ""
        blocker_id = store.create_blocker(
            reporter_email=reporter,
            title=title,
            description=description,
            severity=severity,
            task_id=task_id,
            task_label=label,
            needs=needs,
        )
        store.log(reporter, "blocker", f"{settings.display_name(reporter)} reported a {severity} blocker: {title}", f"/blockers/{blocker_id}")
        self.submit(self.analyze_blocker, blocker_id)
        return blocker_id

    def analyze_blocker(self, blocker_id: int) -> None:
        blocker = store.get_blocker(blocker_id)
        if blocker is None:
            return
        store.update_blocker(blocker_id, status="analyzing", error=None)
        try:
            llm = self.services.llm()
        except Exception:
            llm = None
        try:
            result = flow.run("blocker", blocker, store.get_settings(), taiga=self.services.taiga(), llm=llm)
        except Exception as exc:
            store.update_blocker(blocker_id, status="failed", error=str(exc)[:500])
            store.log("agent", "error", f"Could not analyse blocker {blocker['title']}: {str(exc)[:200]}", f"/blockers/{blocker_id}")
            return
        analysis = {**result["analysis"], "notes": result.get("notes") or []}
        proposal_id = store.create_proposal(
            kind="blocker", blocker_id=blocker_id, summary=analysis.get("summary", ""), actions=result["actions"]
        )
        store.update_blocker(blocker_id, status="awaiting_review", analysis=analysis)
        store.log("agent", "proposal", f"{len(result['actions'])} actions proposed for blocker {blocker['title']}", f"/review/{proposal_id}")

    def resolve_blocker(self, blocker_id: int, *, actor: str, resolution: str, unblock_task: bool) -> dict:
        blocker = store.get_blocker(blocker_id)
        if blocker is None:
            raise KeyError(blocker_id)
        if unblock_task and blocker.get("task_id"):
            note = f"Blocker resolved by {settings.display_name(actor)}: {resolution or blocker['title']}"
            self.services.taiga().update_task(blocker["task_id"], {"is_blocked": False, "blocked_note": "", "comment": note})
            self._board_cache = None
        store.update_blocker(
            blocker_id, status="resolved", resolution=resolution, resolved_by=actor, resolved_at=now_iso()
        )
        store.log(actor, "blocker", f"Blocker resolved: {blocker['title']}", f"/blockers/{blocker_id}")
        return store.get_blocker(blocker_id)

    # ── review ──

    def edit_action(self, action_id: int, *, decision: str | None, changes: dict | None) -> dict:
        action = store.get_action(action_id)
        if action is None:
            raise KeyError(action_id)
        fields: dict = {}
        if decision in {"approve", "reject"}:
            fields["decision"] = decision
        if changes:
            allowed = EDITABLE.get(action["type"], set())
            payload = dict(action["payload"])
            for key, value in changes.items():
                if key in allowed:
                    payload[key] = value
            fields["payload"] = payload
        if fields:
            store.update_action(action_id, **fields)
        return store.get_action(action_id)

    def reject(self, proposal_id: int, actor: str) -> dict:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        store.update_proposal(proposal_id, status="rejected", reviewed_by=actor, reviewed_at=now_iso())
        if proposal.get("meeting_id"):
            store.update_meeting(proposal["meeting_id"], status="dismissed")
        if proposal.get("blocker_id"):
            store.update_blocker(proposal["blocker_id"], status="open")
        store.log(actor, "review", f"Dismissed proposal for {proposal['source'].get('title')}", f"/review/{proposal_id}")
        return store.get_proposal(proposal_id)

    def apply(self, proposal_id: int, actor: str) -> dict:
        proposal = store.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if proposal["status"] not in {"pending", "partial"}:
            raise ValueError(f"This proposal is already {proposal['status']}.")
        taiga = self.services.taiga()
        project_id = settings.TAIGA_PROJECT_ID
        lookup = _Lookup(taiga, project_id)
        applied_lines: list[str] = []
        failures = 0

        ordered = sorted(proposal["actions"], key=lambda a: (APPLY_ORDER.get(a["type"], 5), a["position"]))
        for action in ordered:
            if action["status"] == "applied":
                if action.get("result", {}).get("line"):
                    applied_lines.append(action["result"]["line"])
                continue
            if action["decision"] != "approve":
                store.update_action(action["id"], status="skipped")
                continue
            try:
                if action["type"] == "send_email":
                    result = self._send_email(action["payload"], applied_lines)
                else:
                    result = _apply_taiga(taiga, lookup, project_id, action["type"], action["payload"])
                    applied_lines.append(result["line"])
                store.update_action(action["id"], status="applied", result=result, error=None, applied_at=now_iso())
            except Exception as exc:
                failures += 1
                store.update_action(action["id"], status="failed", error=str(exc)[:500])

        approved = [a for a in proposal["actions"] if a["decision"] == "approve"]
        status = "rejected" if not approved else ("partial" if failures else "applied")
        store.update_proposal(proposal_id, status=status, reviewed_by=actor, reviewed_at=now_iso())
        if proposal.get("meeting_id"):
            store.update_meeting(proposal["meeting_id"], status="done" if status == "applied" else "review")
        if proposal.get("blocker_id") and status in {"applied", "partial"}:
            store.update_blocker(proposal["blocker_id"], status="actioned")
        self._board_cache = None
        message = f"Applied {len(approved) - failures} of {len(approved)} actions for {proposal['source'].get('title')}"
        store.log(actor, "review", message + (f" ({failures} failed)" if failures else ""), f"/review/{proposal_id}")
        return store.get_proposal(proposal_id)

    def _send_email(self, payload: dict, applied_lines: list[str]) -> dict:
        to = [settings.normalize_email(e) for e in payload.get("to") or [] if e]
        if not to:
            raise ValueError("The email has no recipients.")
        body = payload.get("body") or ""
        if payload.get("append_changes") and applied_lines:
            body = _insert_changes(body, applied_lines)
        sent = self.services.gmail().send(to, payload.get("subject") or "(no subject)", body, cc=payload.get("cc") or [])
        return {**sent, "line": f"Emailed {', '.join(to)}: {payload.get('subject')}"}

    # ── dashboard ──

    def dashboard(self) -> dict:
        try:
            snapshot = self.board()
            board_error = ""
        except Exception as exc:
            snapshot, board_error = None, str(exc)[:300]
        meetings = store.list_meetings(limit=5)
        return {
            "sprint": (snapshot or {}).get("sprint"),
            "blocked_tasks": (snapshot or {}).get("blocked_tasks", [])[:8],
            "board_error": board_error,
            "pending_reviews": store.pending_count(),
            "open_blockers": store.list_blockers(open_only=True, limit=6),
            "meetings": meetings,
            "activity": store.recent_activity(limit=15),
            "mailbox_connected": settings.resolve_path(settings.GOOGLE_WORKSPACE_TOKEN).exists(),
        }


def _insert_changes(body: str, lines: list[str]) -> str:
    section = "Taiga updates made after today's review:\n" + "\n".join(f"- {line}" for line in lines)
    marker = "\nRegards,"
    if marker in body:
        head, tail = body.rsplit(marker, 1)
        return f"{head.rstrip()}\n\n{section}\n{marker}{tail}"
    return f"{body.rstrip()}\n\n{section}"


class _Lookup:
    """Resolves people and statuses to Taiga ids once per apply."""

    def __init__(self, taiga, project_id: int):
        self.taiga = taiga
        self.project_id = project_id
        self._members: list[dict] | None = None
        self._statuses: dict[str, int] | None = None

    def user_id(self, email: str | None) -> tuple[int | None, str]:
        if not email:
            return None, ""
        if self._members is None:
            self._members = self.taiga.memberships(self.project_id)
        address = settings.normalize_email(email)
        name = settings.display_name(address)
        for member in self._members:
            if (member.get("email") or member.get("user_email") or "").casefold() == address:
                return member.get("user"), member.get("full_name") or name
        for member in self._members:
            full = (member.get("full_name") or "").casefold()
            if full and (full == name.casefold() or name.casefold() in full or full in name.casefold()):
                return member.get("user"), member.get("full_name") or name
        return None, name

    def status_id(self, name: str | None) -> int | None:
        if not name:
            return None
        if self._statuses is None:
            self._statuses = {
                (s.get("name") or "").casefold(): s.get("id") for s in self.taiga.task_statuses(self.project_id)
            }
        return self._statuses.get(name.casefold())


def _apply_taiga(taiga, lookup: _Lookup, project_id: int, kind: str, payload: dict) -> dict:
    if kind == "create_user_story":
        created = taiga.create_user_story(project_id, payload["subject"], payload.get("description", ""))
        return {**created, "line": f"Created story #{created['ref']} {created['subject']}"}

    if kind == "create_task":
        user_id, who = lookup.user_id(payload.get("assignee_email"))
        created = taiga.create_task(
            project_id,
            payload["subject"],
            payload.get("description", ""),
            user_story=payload.get("user_story_id"),
            assigned_to=user_id,
            status=lookup.status_id(payload.get("status")),
            tags=payload.get("tags"),
            is_blocked=payload.get("is_blocked"),
            blocked_note=payload.get("blocked_note"),
        )
        line = f"Created task #{created['ref']} {created['subject']}"
        if user_id:
            line += f", assigned to {who}"
        elif payload.get("assignee_email"):
            line += f" (could not assign {who}: not a Taiga member)"
        return {**created, "line": line}

    if kind == "update_task":
        fields: dict = {}
        notes = []
        if payload.get("status"):
            status_id = lookup.status_id(payload["status"])
            if status_id:
                fields["status"] = status_id
                notes.append(f"status → {payload['status']}")
        if payload.get("assignee_email"):
            user_id, who = lookup.user_id(payload["assignee_email"])
            if user_id:
                fields["assigned_to"] = user_id
                notes.append(f"assigned to {who}")
        if payload.get("is_blocked") is not None:
            fields["is_blocked"] = bool(payload["is_blocked"])
            fields["blocked_note"] = payload.get("blocked_note") or ""
            notes.append("marked blocked" if payload["is_blocked"] else "unblocked")
        if payload.get("comment"):
            fields["comment"] = payload["comment"]
            notes.append("comment added")
        if not fields:
            raise ValueError("Nothing to update.")
        updated = taiga.update_task(payload["task_id"], fields)
        return {**updated, "line": f"Updated {payload.get('task_label') or payload['task_id']}: {', '.join(notes)}"}

    if kind == "comment_task":
        updated = taiga.comment_task(payload["task_id"], payload["comment"])
        return {**updated, "line": f"Commented on {payload.get('task_label') or payload['task_id']}"}

    raise ValueError(f"Unknown action type {kind}.")
