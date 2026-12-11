"""Turn the model's drafts into actions the app can apply. Anything the board cannot back is dropped."""

from __future__ import annotations

from pm_agent import settings


def boards_of(board: dict) -> list[dict]:
    projects = board.get("projects")
    if isinstance(projects, list):
        return projects
    if "open_tasks" in board:
        return [board]
    return []


def _known_emails(board: dict) -> set[str]:
    return {member["email"] for member in board.get("members") or [] if member.get("email")}


def _status(value: str | None, allowed: list[str]) -> str | None:
    if not value:
        return None
    lookup = {name.casefold(): name for name in allowed}
    return lookup.get(value.strip().casefold())


def _task_label(task: dict) -> str:
    return f"#{task['ref']} {task['subject']}"


def _match_task(board: dict, task_id: int) -> dict | None:
    tasks = board.get("open_tasks") or []
    by_id = next((task for task in tasks if task["id"] == task_id), None)
    if by_id:
        return by_id
    # The model sometimes sends the #ref instead of the id. Accept it only when it is unambiguous.
    by_ref = [task for task in tasks if task.get("ref") == task_id]
    return by_ref[0] if len(by_ref) == 1 else None


def _locate_task(boards: list[dict], task_id: int | None, project_id: int | None) -> tuple[dict | None, dict | None]:
    if not task_id:
        return None, None
    if project_id:
        board = next((item for item in boards if item.get("project_id") == project_id), None)
        if board is None:
            return None, None
        task = _match_task(board, task_id)
        return (board, task) if task else (None, None)
    matches = []
    for board in boards:
        task = _match_task(board, task_id)
        if task:
            matches.append((board, task))
    if len(matches) == 1:
        return matches[0]
    return None, None


def _project_fields(board: dict | None, project_id: int | None) -> dict:
    if board is None or not project_id:
        return {"project_id": None, "needs_project": True}
    return {"project_id": project_id, "project_name": board.get("name") or "", "needs_project": False}


def clean_taiga_actions(drafts: list[dict], board: dict) -> tuple[list[dict], list[str]]:
    boards = boards_of(board)
    by_id = {item.get("project_id"): item for item in boards}
    subjects: dict[int | None, set[str]] = {
        item.get("project_id"): {task["subject"].strip().casefold() for task in item.get("open_tasks") or []}
        for item in boards
    }
    actions: list[dict] = []
    notes: list[str] = []

    for draft in drafts:
        kind = draft.get("type")
        rationale = (draft.get("rationale") or "").strip()
        project_id = draft.get("project_id")
        if project_id not in by_id:
            project_id = None
        home = by_id.get(project_id)

        if kind in {"update_task", "comment_task"}:
            home, task = _locate_task(boards, draft.get("task_id"), project_id)
            if task is None or home is None:
                notes.append(f"Dropped {kind} for task id {draft.get('task_id')}, which is not an open task on the board.")
                continue
            project_id = home.get("project_id")
            assignee = settings.normalize_email(draft.get("assignee_email") or "") or None
            if assignee and assignee not in _known_emails(home):
                notes.append(f"Ignored assignee {assignee}: not a member of {home.get('name') or project_id}.")
                assignee = None
            status = _status(draft.get("status"), home.get("statuses") or [])
            if draft.get("status") and not status:
                notes.append(f"Ignored unknown status '{draft.get('status')}'.")
            if kind == "comment_task":
                comment = (draft.get("comment") or "").strip()
                if not comment:
                    continue
                actions.append(
                    {
                        "type": "comment_task",
                        "payload": {
                            "task_id": task["id"],
                            "task_label": _task_label(task),
                            "comment": comment,
                            **_project_fields(home, project_id),
                        },
                        "rationale": rationale,
                    }
                )
                continue
            payload = {"task_id": task["id"], "task_label": _task_label(task), **_project_fields(home, project_id)}
            if status and status.casefold() != task["status"].casefold():
                payload["status"] = status
            if assignee:
                payload["assignee_email"] = assignee
            if draft.get("is_blocked") is not None and bool(draft["is_blocked"]) != task["is_blocked"]:
                payload["is_blocked"] = bool(draft["is_blocked"])
                payload["blocked_note"] = (draft.get("blocked_note") or "").strip()
            if (draft.get("comment") or "").strip():
                payload["comment"] = draft["comment"].strip()
            if set(payload) <= {"task_id", "task_label", "project_id", "project_name", "needs_project"}:
                notes.append(f"Dropped update for {_task_label(task)}: nothing would change.")
                continue
            actions.append({"type": "update_task", "payload": payload, "rationale": rationale})

        elif kind == "create_task":
            subject = (draft.get("subject") or "").strip()
            if not subject:
                continue
            if home is None and len(boards) == 1:
                home = boards[0]
                project_id = home.get("project_id")
            assignee = settings.normalize_email(draft.get("assignee_email") or "") or None
            status = None
            story = draft.get("user_story_id")
            if home is not None:
                if assignee and assignee not in _known_emails(home):
                    notes.append(f"Ignored assignee {assignee}: not a member of {home.get('name') or project_id}.")
                    assignee = None
                status = _status(draft.get("status"), home.get("statuses") or [])
                if draft.get("status") and not status:
                    notes.append(f"Ignored unknown status '{draft.get('status')}'.")
                stories = {item["id"] for item in home.get("stories") or []}
                if story and story not in stories:
                    notes.append(f"Removed unknown story id {story} from task '{subject}'.")
                    story = None
                if subject.casefold() in subjects.get(project_id, set()):
                    notes.append(f"Dropped duplicate task '{subject}'.")
                    continue
            payload = {
                "subject": subject,
                "description": (draft.get("description") or "").strip(),
                "user_story_id": story,
                "assignee_email": assignee,
                "status": status,
                **_project_fields(home, project_id),
            }
            if draft.get("is_blocked"):
                payload["is_blocked"] = True
                payload["blocked_note"] = (draft.get("blocked_note") or "").strip()
            if subject.casefold().startswith("[blocker]"):
                payload["tags"] = ["blocker"]
            if project_id is not None:
                subjects.setdefault(project_id, set()).add(subject.casefold())
            actions.append({"type": "create_task", "payload": payload, "rationale": rationale})

        elif kind == "create_user_story":
            subject = (draft.get("subject") or "").strip()
            if not subject:
                continue
            if home is None and len(boards) == 1:
                home = boards[0]
                project_id = home.get("project_id")
            actions.append(
                {
                    "type": "create_user_story",
                    "payload": {
                        "subject": subject,
                        "description": (draft.get("description") or "").strip(),
                        **_project_fields(home, project_id),
                    },
                    "rationale": rationale,
                }
            )
    return actions, notes


def reporter_projects(board: dict, blocker: dict) -> list[int]:
    email = settings.normalize_email(blocker.get("reporter_email") or "")
    name = (blocker.get("reporter_name") or "").casefold()
    found = []
    for item in boards_of(board):
        for member in item.get("members") or []:
            member_email = (member.get("email") or "").casefold()
            member_name = (member.get("name") or "").casefold()
            if (member_email and member_email == email) or (member_name and name and (member_name == name or name in member_name or member_name in name)):
                found.append(item.get("project_id"))
                break
    return [project_id for project_id in found if project_id]


def apply_project_choice(actions: list[dict], blocker: dict, board: dict, analysis: dict) -> list[dict]:
    """Fill project_id from the linked task, then a guess limited to the reporter's projects."""
    boards = boards_of(board)
    by_id = {item.get("project_id"): item for item in boards}
    forced = None
    task_id = blocker.get("task_id")
    if task_id:
        home, _task = _locate_task(boards, task_id, None)
        if home:
            forced = home.get("project_id")
    guess = analysis.get("project_id")
    if guess not in reporter_projects(board, blocker):
        guess = None
    chosen = forced or blocker.get("project_id") or guess
    if not chosen and len(boards) == 1:
        chosen = boards[0].get("project_id")
    for action in actions:
        if action["type"] == "send_email":
            continue
        payload = action["payload"]
        if payload.get("project_id"):
            payload["needs_project"] = False
            continue
        if chosen and chosen in by_id:
            payload.update(_project_fields(by_id[chosen], chosen))
        else:
            payload["project_id"] = None
            payload["needs_project"] = True
    return actions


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


def _contacts(config: dict) -> list[str]:
    return [email for email in (settings.normalize_email(c.get("email") or "") for c in config.get("escalation_contacts") or []) if email]


def escalation_email(blocker: dict, config: dict) -> dict | None:
    """A status email the PM explicitly asked to draft. It still waits for Apply."""
    contacts = _contacts(config)
    if not contacts:
        return None
    reporter = settings.normalize_email(blocker["reporter_email"])
    return {
        "type": "send_email",
        "payload": {
            "to": contacts,
            "cc": [reporter] if reporter not in contacts else [],
            "subject": f"[Blocker] {blocker['title']}",
            "body": default_blocker_body(blocker),
            "append_changes": True,
        },
        "rationale": "Escalation email requested by the project manager.",
    }


def blocker_email(analysis: dict, blocker: dict, config: dict) -> dict | None:
    contacts = _contacts(config)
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
    home, task = _locate_task(boards_of(board), task_id, blocker.get("project_id"))
    if task is None or home is None:
        return actions
    payload = {
        "task_id": task_id,
        "task_label": _task_label(task),
        "comment": f"Blocker reported by {blocker['reporter_name']}: {blocker['description']}",
        **_project_fields(home, home.get("project_id")),
    }
    if not task["is_blocked"]:
        payload["is_blocked"] = True
        payload["blocked_note"] = blocker["title"]
    return [{"type": "update_task", "payload": payload, "rationale": "The reporter linked this task to the blocker."}, *actions]
