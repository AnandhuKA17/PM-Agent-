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
    "create_task": {"subject", "description", "assignee_email", "status", "user_story_id", "is_blocked", "blocked_note", "project_id"},
    "update_task": {"status", "assignee_email", "is_blocked", "blocked_note", "comment", "project_id", "task_id", "task_label"},
    "comment_task": {"comment", "project_id", "task_id", "task_label"},
    "create_user_story": {"subject", "description", "project_id"},
    "send_email": {"to", "cc", "subject", "body", "from"},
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


def _personal_taiga(email: str):
    """The person's own Taiga session, so their comments and changes carry their name in Taiga."""
    login = store.get_taiga_login(email, with_tokens=True)
    if not login or not login.get("token"):
        return None
    from pm_agent.taiga import TaigaClient

    address = settings.normalize_email(email)
    return TaigaClient(
        token=login["token"],
        refresh=login.get("refresh") or "",
        on_refresh=lambda token, refresh: store.update_taiga_tokens(address, token, refresh),
    )


@dataclass
class Services:
    taiga: Callable[[], Any] = _default_taiga
    gmail: Callable[[], Any] = _default_gmail
    llm: Callable[[], Any] = _default_llm
    taiga_as: Callable[[str], Any] = _personal_taiga


class Pipeline:
    def __init__(self, services: Services | None = None, *, inline: bool = False):
        self.services = services or Services()
        self.inline = inline
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pm-job")
        self._board_cache: dict[int, tuple[float, dict]] = {}
        self._synced_at = 0.0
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

    def writer(self, actor: str) -> tuple[Any, str]:
        """Taiga client for a write, and the name to sign it with when it goes through the shared login."""
        address = settings.normalize_email(actor or "")
        if "@" in address:
            try:
                personal = self.services.taiga_as(address)
            except Exception:
                personal = None
            if personal is not None:
                return personal, ""
        shared = self.services.taiga()
        if "@" not in address or address == settings.AGENT_EMAIL:
            return shared, ""
        return shared, store.person_name(address)

    def sync_projects(self, *, force: bool = False) -> list[dict]:
        """Replace the local project list with the projects this Taiga login can open."""
        if not force and self._synced_at and time.monotonic() - self._synced_at < 60:
            return store.list_projects(active_only=True)
        remote = self.services.taiga().list_projects()
        seen: set[int] = set()
        for item in remote:
            project_id = item.get("id")
            if not isinstance(project_id, int):
                continue
            seen.add(project_id)
            store.upsert_project(
                project_id,
                name=(item.get("name") or f"Project {project_id}").strip(),
                slug=item.get("slug") or "",
                active=True,
            )
        for local in store.list_projects():
            if local["id"] not in seen:
                store.update_project(local["id"], active=False)
        self._synced_at = time.monotonic()
        self.forget_board()
        return store.list_projects(active_only=True)

    def board(self, project_id: int, *, fresh: bool = False) -> dict:
        with self._board_lock:
            cached = self._board_cache.get(project_id)
            if not fresh and cached and time.monotonic() - cached[0] < 120:
                return cached[1]
            snapshot = board_module.snapshot(self.services.taiga(), project_id)
            meta = store.get_project(project_id) or {}
            snapshot["name"] = meta.get("name") or f"Project {project_id}"
            snapshot["aliases"] = meta.get("aliases") or []
            self._board_cache[project_id] = (time.monotonic(), snapshot)
            return snapshot

    def forget_board(self, project_id: int | None = None) -> None:
        with self._board_lock:
            if project_id is None:
                self._board_cache.clear()
            else:
                self._board_cache.pop(project_id, None)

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
        try:
            self.sync_projects()
        except Exception:
            pass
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

    def report_blocker(self, *, reporter: str, title: str, description: str, severity: str, task_id: int | None, needs: str, project_id: int | None = None) -> int:
        try:
            self.sync_projects()
        except Exception:
            pass
        label = ""
        if task_id:
            search = [project_id] if project_id else [project["id"] for project in store.list_projects(active_only=True)]
            for candidate in search:
                try:
                    task = next((t for t in self.board(candidate)["open_tasks"] if t["id"] == task_id), None)
                except Exception:
                    task = None
                if task:
                    project_id = candidate
                    label = f"#{task['ref']} {task['subject']}"
                    break
        blocker_id = store.create_blocker(
            reporter_email=reporter,
            title=title,
            description=description,
            severity=severity,
            task_id=task_id,
            task_label=label,
            needs=needs,
            project_id=project_id,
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
            self.sync_projects()
        except Exception:
            pass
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
            note = f"Blocker resolved by {store.person_name(actor)}: {resolution or blocker['title']}"
            writer, _signer = self.writer(actor)
            writer.update_task(blocker["task_id"], {"is_blocked": False, "blocked_note": "", "comment": note})
            self.forget_board(blocker.get("project_id"))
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
                if key not in allowed:
                    continue
                if key in {"project_id", "task_id", "user_story_id"}:
                    payload[key] = int(value) if value not in (None, "") else None
                else:
                    payload[key] = value
            if payload.get("project_id"):
                payload["needs_project"] = False
                project = store.get_project(int(payload["project_id"]))
                if project:
                    payload["project_name"] = project["name"]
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
        taiga, signer = self.writer(actor)
        lookups: dict[int, _Lookup] = {}
        applied_lines: list[str] = []
        failures = 0

        def lookup_for(project_id: int) -> _Lookup:
            if project_id not in lookups:
                lookups[project_id] = _Lookup(taiga, project_id)
            return lookups[project_id]

        ordered = sorted(proposal["actions"], key=lambda a: (APPLY_ORDER.get(a["type"], 5), a["position"]))
        for action in ordered:
            if action["status"] == "applied":
                if action.get("result", {}).get("line"):
                    applied_lines.append(action["result"]["line"])
                continue
            if action["decision"] != "approve":
                store.update_action(action["id"], status="skipped")
                continue
            if action["type"] != "send_email" and not action["payload"].get("project_id"):
                failures += 1
                store.update_action(action["id"], status="failed", error="Choose a project.")
                continue
            try:
                if action["type"] == "send_email":
                    result = self._send_email(action["payload"], applied_lines)
                else:
                    project_id = int(action["payload"]["project_id"])
                    result = _apply_taiga(taiga, lookup_for(project_id), project_id, action["type"], action["payload"], signer=signer)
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
        self.forget_board()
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
        sender = settings.normalize_email(payload.get("from") or "") or None
        gmail = self.services.gmail()
        try:
            sent = gmail.send(to, payload.get("subject") or "(no subject)", body, cc=payload.get("cc") or [], sender=sender)
        except Exception:
            if not sender:
                raise
            # Gmail only lets the connected mailbox appear in From. Keep the signed-in person on Reply-To.
            sent = gmail.send(
                to,
                payload.get("subject") or "(no subject)",
                body,
                cc=payload.get("cc") or [],
                reply_to=sender,
            )
            sent["from"] = sender
        who = sent.get("from") or sender or "the mailbox"
        return {**sent, "line": f"Emailed {', '.join(to)} from {who}: {payload.get('subject')}"}

    # ── dashboard ──

    def create_task(
        self,
        project_id: int,
        *,
        subject: str,
        description: str,
        assignee_email: str | None,
        status: str | None,
        user_story_id: int | None,
        actor: str,
    ) -> dict:
        """A person typed this task, so it is created immediately rather than queued."""
        taiga, signer = self.writer(actor)
        project = store.get_project(project_id) or {}
        created = _apply_taiga(
            taiga,
            _Lookup(taiga, project_id),
            project_id,
            "create_task",
            {
                "subject": subject,
                "description": description,
                "assignee_email": assignee_email,
                "status": status,
                "user_story_id": user_story_id,
                "project_name": project.get("name") or "",
            },
            signer=signer,
        )
        self.forget_board(project_id)
        store.log(actor, "task", created["line"], f"/projects/{project_id}")
        return created

    def escalate_blocker(self, blocker_id: int, actor: str) -> dict:
        blocker = store.get_blocker(blocker_id)
        if blocker is None:
            raise KeyError(blocker_id)
        from pm_agent.agent import plan

        email = plan.escalation_email(blocker, store.get_settings())
        if email is None:
            raise ValueError("Add at least one escalation contact in Settings first.")
        proposal = store.proposal_for(blocker_id=blocker_id)
        if proposal and proposal["status"] in {"pending", "partial"}:
            pending_mail = any(a["type"] == "send_email" and a["status"] == "pending" for a in proposal["actions"])
            if not pending_mail:
                store.add_action(proposal["id"], email)
            store.log(actor, "blocker", f"Escalation email drafted for {blocker['title']}", f"/blockers/{blocker_id}")
            return store.get_proposal(proposal["id"])
        proposal_id = store.create_proposal(
            kind="blocker", blocker_id=blocker_id, summary=f"Escalation: {blocker['title']}", actions=[email]
        )
        if blocker["status"] not in {"resolved"}:
            store.update_blocker(blocker_id, status="awaiting_review")
        store.log(actor, "blocker", f"Escalation email drafted for {blocker['title']}", f"/review/{proposal_id}")
        return store.get_proposal(proposal_id)

    def dashboard(self, user: dict) -> dict:
        from pm_agent.access import READ_ALL, visible_project_ids

        sync_error = ""
        try:
            self.sync_projects()
        except Exception as exc:
            sync_error = str(exc)[:300]
        try:
            taiga = self.services.taiga()
        except Exception:
            taiga = None
        ids = visible_project_ids(user, taiga)
        manager = user["role"] in READ_ALL
        cards = []
        blocked = []
        board_errors = []
        for project_id in ids:
            project = store.get_project(project_id) or {"id": project_id, "name": str(project_id), "slug": "", "aliases": []}
            try:
                snap = self.board(project_id)
                error = ""
            except Exception as exc:
                if _project_missing(exc):
                    store.update_project(project_id, active=False)
                    store.log("agent", "project", f"Removed {project['name']}: it is not a project this Taiga login can open.")
                    continue
                snap, error = None, str(exc)[:300]
            if error:
                board_errors.append(f"{project['name']}: {error}")
            for task in ((snap or {}).get("blocked_tasks") or [])[:8]:
                blocked.append({**task, "project_id": project_id, "project_name": project["name"]})
            cards.append(
                {
                    "id": project_id,
                    "name": project["name"],
                    "slug": project.get("slug") or "",
                    "aliases": project.get("aliases") or [],
                    "sprint": (snap or {}).get("sprint"),
                    "blocked_count": len((snap or {}).get("blocked_tasks") or []),
                    "open_tasks": len((snap or {}).get("open_tasks") or []),
                    "open_blockers": store.count_open_blockers(project_id),
                    "board_error": error,
                }
            )
        if manager:
            blockers = store.list_blockers(open_only=True, limit=6)
        else:
            blockers = store.list_blockers(open_only=True, limit=6, project_ids=ids, reporter=user["email"])
        return {
            "view": "portfolio" if manager else "mine",
            "projects": cards,
            "sprint": next((card["sprint"] for card in cards if card.get("sprint")), None),
            "blocked_tasks": blocked[:8],
            "board_error": "; ".join([item for item in [sync_error, *board_errors] if item]),
            "pending_reviews": store.pending_count() if user["role"] in {"admin", "pm"} else 0,
            "open_blockers": blockers,
            "meetings": store.list_meetings(limit=5) if user["role"] in {"admin", "pm"} else [],
            "my_tasks": [] if manager else self._assigned_tasks(ids, user),
            "activity": store.recent_activity(limit=15),
            "mailbox_connected": settings.resolve_path(settings.GOOGLE_WORKSPACE_TOKEN).exists(),
        }

    def _assigned_tasks(self, project_ids: list[int], user: dict) -> list[dict]:
        name = (user.get("name") or "").casefold()
        found = []
        for project_id in project_ids:
            try:
                snap = self.board(project_id)
            except Exception:
                continue
            for task in snap["open_tasks"]:
                assignee = (task.get("assignee") or "").casefold()
                if assignee and name and (assignee == name or name in assignee or assignee in name):
                    found.append({**task, "project_id": project_id, "project_name": snap.get("name") or ""})
        return found[:40]


def _project_missing(exc: Exception) -> bool:
    text = str(exc)
    return "No Project matches" in text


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


def _named(payload: dict, text: str) -> str:
    name = (payload.get("project_name") or "").strip()
    return f"{name}: {text}" if name else text


def _signed(text: str, signer: str) -> str:
    """Through the shared Taiga login a comment would read as that account. Say who wrote it."""
    text = (text or "").strip()
    if not signer or not text:
        return text
    return f"{text}\n\n— {signer} (via PM Agent)"


def _apply_taiga(taiga, lookup: _Lookup, project_id: int, kind: str, payload: dict, *, signer: str = "") -> dict:
    if kind == "create_user_story":
        description = _signed(payload.get("description", ""), signer) or (f"Added by {signer} via PM Agent." if signer else "")
        created = taiga.create_user_story(project_id, payload["subject"], description)
        return {**created, "line": _named(payload, f"Created story #{created['ref']} {created['subject']}")}

    if kind == "create_task":
        user_id, who = lookup.user_id(payload.get("assignee_email"))
        description = _signed(payload.get("description", ""), signer) or (f"Added by {signer} via PM Agent." if signer else "")
        created = taiga.create_task(
            project_id,
            payload["subject"],
            description,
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
        return {**created, "line": _named(payload, line)}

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
            fields["comment"] = _signed(payload["comment"], signer)
            notes.append("comment added")
        elif signer and fields:
            fields["comment"] = f"Updated by {signer} via PM Agent: {', '.join(notes)}."
        if not fields:
            raise ValueError("Nothing to update.")
        updated = taiga.update_task(payload["task_id"], fields)
        return {**updated, "line": _named(payload, f"Updated {payload.get('task_label') or payload['task_id']}: {', '.join(notes)}")}

    if kind == "comment_task":
        updated = taiga.comment_task(payload["task_id"], _signed(payload["comment"], signer))
        return {**updated, "line": _named(payload, f"Commented on {payload.get('task_label') or payload['task_id']}")}

    raise ValueError(f"Unknown action type {kind}.")
