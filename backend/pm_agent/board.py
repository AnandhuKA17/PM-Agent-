"""A compact snapshot of the Taiga board: sprint progress, open tasks, stories, statuses, people."""

from __future__ import annotations

from datetime import date, datetime

from pm_agent import settings

DONE_STATUSES = {"done", "closed", "archived"}


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _points(raw: dict) -> float:
    total = raw.get("total_points")
    if isinstance(total, (int, float)):
        return float(total)
    if isinstance(total, dict):
        return float(sum(v for v in total.values() if isinstance(v, (int, float))))
    return 0.0


def _assignee(raw: dict) -> str:
    info = raw.get("assigned_to_extra_info") or {}
    return info.get("full_name_display") or info.get("full_name") or info.get("username") or ""


def _status(raw: dict) -> str:
    return (raw.get("status_extra_info") or {}).get("name") or ""


def active_milestone(milestones: list[dict], today: date) -> dict | None:
    candidates = []
    for milestone in milestones:
        if milestone.get("closed"):
            continue
        start, end = _date(milestone.get("estimated_start")), _date(milestone.get("estimated_finish"))
        if start and end and start <= today <= end:
            return milestone
        candidates.append((start or date.min, milestone))
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])[1]


def task_line(task: dict) -> str:
    story = f" (story {task['user_story']})" if task.get("user_story") else ""
    blocked = " BLOCKED" if task.get("is_blocked") else ""
    return (
        f"id={task['id']} #{task['ref']} [{task['status'] or 'no status'}{blocked}] "
        f"{task['subject']} — {task['assignee'] or 'Unassigned'}{story}"
    )


def snapshot(taiga, project_id: int, today: date | None = None) -> dict:
    today = today or datetime.now(settings.TIMEZONE).date()
    milestones = taiga.milestones(project_id)
    raw_tasks = taiga.tasks(project_id)
    raw_stories = taiga.user_stories(project_id)
    statuses = [s.get("name") for s in taiga.task_statuses(project_id) if s.get("name")]
    members = [
        {
            "user_id": m.get("user"),
            "name": m.get("full_name") or m.get("user_extra_info", {}).get("full_name_display") or "",
            "email": (m.get("email") or m.get("user_email") or "").casefold(),
        }
        for m in taiga.memberships(project_id)
        if m.get("user")
    ]

    tasks = [
        {
            "id": t.get("id"),
            "ref": t.get("ref"),
            "subject": t.get("subject") or "",
            "status": _status(t),
            "assignee": _assignee(t),
            "assignee_id": t.get("assigned_to"),
            "milestone": t.get("milestone"),
            "user_story": t.get("user_story"),
            "is_blocked": bool(t.get("is_blocked")),
            "blocked_note": t.get("blocked_note") or "",
            "modified": t.get("modified_date") or "",
            "due_date": (t.get("due_date") or "")[:10],
        }
        for t in raw_tasks
    ]
    stories = [
        {
            "id": s.get("id"),
            "ref": s.get("ref"),
            "subject": s.get("subject") or "",
            "status": _status(s),
            "assignee": _assignee(s),
            "description": (s.get("description") or "")[:400],
            "milestone": s.get("milestone"),
            "points": _points(s),
            "due_date": (s.get("due_date") or "")[:10],
        }
        for s in raw_stories
    ]

    sprint = None
    milestone = active_milestone(milestones, today)
    if milestone:
        start, end = _date(milestone.get("estimated_start")), _date(milestone.get("estimated_finish"))
        sprint_tasks = [t for t in tasks if t["milestone"] == milestone.get("id")]
        sprint_stories = [s for s in stories if s["milestone"] == milestone.get("id")]
        total_points = sum(s["points"] for s in sprint_stories)
        done_points = sum(s["points"] for s in sprint_stories if s["status"].casefold() in DONE_STATUSES)
        day_n = total_days = None
        if start and end and end >= start:
            total_days = (end - start).days + 1
            day_n = max(0, min((today - start).days + 1, total_days))
        done = sum(1 for t in sprint_tasks if t["status"].casefold() in DONE_STATUSES)
        blocked = sum(1 for t in sprint_tasks if t["is_blocked"] or t["status"].casefold() == "blocked")
        sprint = {
            "id": milestone.get("id"),
            "name": milestone.get("name") or "Current sprint",
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
            "day": day_n,
            "total_days": total_days,
            "expected_pct": round(day_n / total_days * 100, 1) if day_n and total_days else None,
            "points_done": done_points,
            "points_total": total_points,
            "points_pct": round(done_points / total_points * 100, 1) if total_points else None,
            "tasks_total": len(sprint_tasks),
            "tasks_done": done,
            "tasks_blocked": blocked,
            "tasks_open": len(sprint_tasks) - done,
            "tasks_pct": round(done / len(sprint_tasks) * 100, 1) if sprint_tasks else None,
        }

    open_tasks = [t for t in tasks if t["status"].casefold() not in DONE_STATUSES]
    if sprint:
        open_tasks.sort(key=lambda t: (t["milestone"] != sprint["id"], -(t["id"] or 0)))
    else:
        open_tasks.sort(key=lambda t: -(t["id"] or 0))

    return {
        "today": today.isoformat(),
        "project_id": project_id,
        "sprint": sprint,
        "statuses": statuses,
        "members": members,
        "open_tasks": open_tasks[:200],
        "stories": [s for s in stories if s["status"].casefold() not in DONE_STATUSES][:150],
        "blocked_tasks": [t for t in open_tasks if t["is_blocked"]],
    }
