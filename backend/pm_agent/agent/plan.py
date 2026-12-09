"""Turn the model's drafts into actions the app can apply. Anything the board cannot back is dropped."""

from __future__ import annotations

from pm_agent import settings


def _known_emails(board: dict) -> set[str]:
    emails = {member["email"] for member in settings.TEAM}
    emails.update(member["email"] for member in board.get("members") or [] if member.get("email"))
    return emails


def _status(value: str | None, allowed: list[str]) -> str | None:
    if not value:
        return None
    lookup = {name.casefold(): name for name in allowed}
    return lookup.get(value.strip().casefold())


def _task_label(task: dict) -> str:
    return f"#{task['ref']} {task['subject']}"


def clean_taiga_actions(drafts: list[dict], board: dict) -> tuple[list[dict], list[str]]:
    tasks = {task["id"]: task for task in board.get("open_tasks") or []}
    stories = {story["id"] for story in board.get("stories") or []}
    statuses = board.get("statuses") or []
    emails = _known_emails(board)
    open_subjects = {task["subject"].strip().casefold() for task in tasks.values()}
    actions: list[dict] = []
    notes: list[str] = []

    for draft in drafts:
        kind = draft.get("type")
        rationale = (draft.get("rationale") or "").strip()
        assignee = settings.normalize_email(draft.get("assignee_email") or "") or None
        if assignee and assignee not in emails:
            notes.append(f"Ignored unknown assignee {assignee}.")
            assignee = None
        status = _status(draft.get("status"), statuses)
        if draft.get("status") and not status:
            notes.append(f"Ignored unknown status '{draft.get('status')}'.")

        if kind in {"update_task", "comment_task"}:
            task = tasks.get(draft.get("task_id"))
            if task is None:
                notes.append(f"Dropped {kind} for task id {draft.get('task_id')}, which is not an open task on the board.")
                continue
            if kind == "comment_task":
                comment = (draft.get("comment") or "").strip()
                if not comment:
                    continue
                actions.append(
                    {
                        "type": "comment_task",
                        "payload": {"task_id": task["id"], "task_label": _task_label(task), "comment": comment},
                        "rationale": rationale,
                    }
                )
                continue
            payload = {"task_id": task["id"], "task_label": _task_label(task)}
            if status and status.casefold() != task["status"].casefold():
                payload["status"] = status
            if assignee:
                payload["assignee_email"] = assignee
            if draft.get("is_blocked") is not None and bool(draft["is_blocked"]) != task["is_blocked"]:
                payload["is_blocked"] = bool(draft["is_blocked"])
                payload["blocked_note"] = (draft.get("blocked_note") or "").strip()
            if (draft.get("comment") or "").strip():
                payload["comment"] = draft["comment"].strip()
            if len(payload) == 2:
                notes.append(f"Dropped update for {_task_label(task)}: nothing would change.")
                continue
            actions.append({"type": "update_task", "payload": payload, "rationale": rationale})

        elif kind == "create_task":
            subject = (draft.get("subject") or "").strip()
            if not subject:
                continue
            if subject.casefold() in open_subjects:
                notes.append(f"Dropped duplicate task '{subject}'.")
                continue
            story = draft.get("user_story_id")
            if story and story not in stories:
                notes.append(f"Removed unknown story id {story} from task '{subject}'.")
                story = None
            payload = {
                "subject": subject,
                "description": (draft.get("description") or "").strip(),
                "user_story_id": story,
                "assignee_email": assignee,
                "status": status,
            }
            if draft.get("is_blocked"):
                payload["is_blocked"] = True
                payload["blocked_note"] = (draft.get("blocked_note") or "").strip()
            if subject.casefold().startswith("[blocker]"):
                payload["tags"] = ["blocker"]
            open_subjects.add(subject.casefold())
            actions.append({"type": "create_task", "payload": payload, "rationale": rationale})

        elif kind == "create_user_story":
            subject = (draft.get("subject") or "").strip()
            if subject:
                actions.append(
                    {
                        "type": "create_user_story",
                        "payload": {"subject": subject, "description": (draft.get("description") or "").strip()},
                        "rationale": rationale,
                    }
                )
    return actions, notes


def meeting_email(analysis: dict, config: dict) -> dict | None:
    to = settings.normalize_email(config.get("am_email") or "")
    if not to or not (analysis.get("email_body") or "").strip():
        return None
    return {
        "type": "send_email",
        "payload": {
            "to": [to],
            "cc": [],
            "subject": (analysis.get("email_subject") or f"{settings.PROJECT_NAME} — daily status").strip(),
            "body": analysis["email_body"].strip(),
            "append_changes": True,
        },
        "rationale": "Daily status update for the account manager, from the standup and the Taiga board.",
    }


def blocker_email(analysis: dict, blocker: dict, config: dict) -> dict | None:
    contacts = [settings.normalize_email(c.get("email") or "") for c in config.get("escalation_contacts") or []]
    contacts = [email for email in contacts if email]
    severe = analysis.get("severity") in {"high", "critical"}
    if not (analysis.get("escalate") or severe) or not contacts:
        return None
    chosen = [settings.normalize_email(e) for e in analysis.get("escalate_to") or []]
    to = [email for email in chosen if email in contacts] or contacts
    reporter = settings.normalize_email(blocker["reporter_email"])
    subject = (analysis.get("email_subject") or "").strip() or f"[Blocker] {blocker['title']}"
    body = (analysis.get("email_body") or "").strip() or default_blocker_body(blocker)
    return {
        "type": "send_email",
        "payload": {
            "to": to,
            "cc": [reporter] if reporter not in to else [],
            "subject": subject,
            "body": body,
            "append_changes": True,
        },
        "rationale": f"Escalate the {analysis.get('severity', blocker['severity'])} blocker to the people who can unblock it.",
    }


def default_blocker_body(blocker: dict) -> str:
    related = f"\nRelated task: {blocker['task_label']}" if blocker.get("task_label") else ""
    needs = f"\nWhat is needed: {blocker['needs']}" if blocker.get("needs") else ""
    return (
        "Hello,\n\n"
        f"{blocker['reporter_name']} reported a {blocker['severity']} blocker on {settings.PROJECT_NAME}: "
        f"{blocker['title']}.\n\n{blocker['description']}{related}{needs}\n\n"
        "Please help resolve this so the team can continue.\n\n"
        "Regards,\nPM Agent"
    )


def fallback_blocker_analysis(blocker: dict) -> dict:
    """Used when the model is unavailable, so a reported blocker always reaches the review queue."""
    if blocker.get("task_id"):
        actions = [
            {
                "type": "update_task",
                "task_id": blocker["task_id"],
                "is_blocked": True,
                "blocked_note": blocker["title"],
                "comment": f"Blocker reported by {blocker['reporter_name']}: {blocker['description']}",
                "rationale": "The reporter linked this task to the blocker.",
            }
        ]
    else:
        actions = [
            {
                "type": "create_task",
                "subject": f"[Blocker] {blocker['title']}",
                "description": f"Reported by {blocker['reporter_name']}.\n\n{blocker['description']}",
                "rationale": "No existing task was linked, so the problem gets its own task.",
            }
        ]
    return {
        "summary": f"{blocker['reporter_name']} is blocked: {blocker['title']}.",
        "severity": blocker["severity"],
        "actions": actions,
        "escalate": blocker["severity"] in {"high", "critical"},
        "escalate_to": [],
        "email_subject": f"[Blocker] {blocker['title']}",
        "email_body": default_blocker_body(blocker),
    }


def ensure_linked_task(actions: list[dict], blocker: dict, board: dict) -> list[dict]:
    """The reporter's linked task always gets marked blocked, even if the model forgot it."""
    task_id = blocker.get("task_id")
    if not task_id or any(a["payload"].get("task_id") == task_id for a in actions):
        return actions
    task = next((t for t in board.get("open_tasks") or [] if t["id"] == task_id), None)
    if task is None:
        return actions
    payload = {
        "task_id": task_id,
        "task_label": _task_label(task),
        "comment": f"Blocker reported by {blocker['reporter_name']}: {blocker['description']}",
    }
    if not task["is_blocked"]:
        payload["is_blocked"] = True
        payload["blocked_note"] = blocker["title"]
    return [{"type": "update_task", "payload": payload, "rationale": "The reporter linked this task to the blocker."}, *actions]
