"""Instructions for the meeting and blocker analysis."""

from __future__ import annotations

import json

from pm_agent import settings
from pm_agent.board import task_line

TAIGA_RULES = """Taiga action rules:
- Every Taiga action needs project_id, copied from the PROJECT id it belongs to. One standup can cover several projects; split the actions accordingly.
- comment_task: progress, decisions, or context on an existing task. Needs task_id and comment.
- update_task: change status (use an allowed status exactly), reassign (assignee_email of a member of that same project), \
or mark blocked (is_blocked=true with blocked_note) or unblocked (is_blocked=false). Needs task_id.
- create_task: work that was mentioned but has no matching task. Set assignee_email when the owner is clear and is a member of that project. \
Set user_story_id only with an id from that project's story list.
- create_user_story: only for a clearly new feature or requirement, on the project it belongs to.
- Use only task ids, story ids, and project ids from the boards below. Never invent ids. Never use a #ref as an id.
- Never create a task that duplicates an existing one in the same project. Comment on the existing task instead.
- If nothing needs to change, return no actions.
- Every action needs a rationale grounded in what was said."""

MEETING_SYSTEM = """You are Agent PM, the project management assistant for {project} at Ospyn Technologies.
You read the notes of today's standup (a Read.ai recap or transcript) together with the live Taiga board.

1. Summarise each person's update: yesterday, today, blockers. Use only what was said. Leave a field empty when it was not mentioned.
2. Propose the Taiga changes the meeting clearly calls for. A human reviews every action before it is applied.
{rules}
3. Draft the daily status email to the account manager, {am_name}.
   - Plain text, professional, under 350 words, addressed "Dear {am_first},".
   - Cover overall sprint progress, what the team completed and is doing today, blockers and risks, and anything that needs their attention.
   - When the standup touched more than one project, group the email by project.
   - Use the sprint facts exactly as given. Never invent numbers. If sprint facts are missing, say sprint data is unavailable.
   - Do not list the Taiga changes. The app appends the changes that were actually applied when it sends the email.
   - Sign off as "Regards,\\nPM Agent"."""

BLOCKER_SYSTEM = """You are Agent PM, the project management assistant for {project} at Ospyn Technologies.
A team member reported a blocker outside the standup. Decide what should happen. A human reviews every action before it is applied.

- Set project_id to the project this blocker belongs to. Prefer a project the reporter is a member of. Leave project_id empty when you cannot tell.
- Set task_id when an open task in that project is clearly the one they are blocked on.
- If the blocker is about an existing task, comment on it with the details and mark it blocked with a short blocked_note.
- If no existing task covers the problem, create a problem task titled "[Blocker] <short title>" assigned to the person who can resolve it when that is clear, otherwise leave it unassigned.
- Escalate by email when the blocker needs a decision, access, or help from outside the team, or when severity is high or critical. \
Choose recipients only from the escalation contacts. The email is plain text, under 200 words, states the problem, impact, what is needed and by when, and signs off as "Regards,\\nPM Agent".
- Re-assess severity from the description; keep the reporter's severity unless the text clearly says otherwise.
{rules}"""


def _boards(board: dict) -> list[dict]:
    projects = board.get("projects")
    if isinstance(projects, list):
        return projects
    if "open_tasks" in board:
        return [board]
    return []


def _one_board(board: dict) -> str:
    sprint = board.get("sprint")
    sprint_facts = json.dumps(sprint, indent=2) if sprint else "Sprint data is unavailable."
    tasks = "\n".join(task_line(task) for task in (board.get("open_tasks") or [])[:60]) or "(no open tasks)"
    stories = (
        "\n".join(f"id={s['id']} #{s['ref']} [{s['status']}] {s['subject']}" for s in (board.get("stories") or [])[:40])
        or "(no open stories)"
    )
    members = "\n".join(
        f"- {m.get('name') or 'Unknown'} <{m.get('email') or 'no email'}>"
        for m in board.get("members") or []
    ) or "(no members)"
    aliases = ", ".join(board.get("aliases") or []) or "none"
    statuses = ", ".join(board.get("statuses") or []) or "(unknown)"
    return (
        f"PROJECT id={board.get('project_id')} name={board.get('name') or 'Project'} aliases={aliases}\n"
        f"Members:\n{members}\n"
        f"Allowed task statuses: {statuses}\n"
        f"Sprint facts:\n{sprint_facts}\n"
        f"Open tasks:\n{tasks}\n"
        f"Open user stories:\n{stories}"
    )


def _board_text(board: dict) -> str:
    boards = _boards(board)
    body = "\n\n".join(_one_board(item) for item in boards) or "No projects are available."
    return f"Today: {board.get('today') or (boards[0].get('today') if boards else '')}\n\n{body}"


def meeting_messages(meeting: dict, board: dict, config: dict) -> list[tuple[str, str]]:
    am_name = config.get("am_name") or "the account manager"
    system = MEETING_SYSTEM.format(
        project=settings.PROJECT_NAME,
        rules=TAIGA_RULES,
        am_name=am_name,
        am_first=am_name.split()[0],
    )
    content = (meeting.get("content") or "")[:60000]
    human = (
        f"{_board_text(board)}\n\n"
        f"Meeting: {meeting.get('title')} on {meeting.get('meeting_date') or 'today'}\n"
        f"--- meeting notes start ---\n{content}\n--- meeting notes end ---"
    )
    return [("system", system), ("human", human)]


def blocker_messages(blocker: dict, board: dict, config: dict) -> list[tuple[str, str]]:
    contacts = "\n".join(
        f"- {c.get('name')} ({c.get('role') or 'contact'}) <{c.get('email')}>"
        for c in config.get("escalation_contacts") or []
    ) or "(none configured)"
    system = BLOCKER_SYSTEM.format(project=settings.PROJECT_NAME, rules=TAIGA_RULES)
    related = f"task id={blocker['task_id']} ({blocker.get('task_label') or ''})" if blocker.get("task_id") else "none given"
    human = (
        f"{_board_text(board)}\n\n"
        f"Escalation contacts:\n{contacts}\n\n"
        f"Blocker reported by {blocker['reporter_name']} <{blocker['reporter_email']}>\n"
        f"Title: {blocker['title']}\n"
        f"Severity (reporter): {blocker['severity']}\n"
        f"Related task: {related}\n"
        f"What they need: {blocker.get('needs') or 'not stated'}\n"
        f"Description:\n{blocker['description']}"
    )
    return [("system", system), ("human", human)]
