"""LangChain tools for Taiga, Google Chat, Sheets, and Gmail.

Each tool acts as the person in the conversation. The graph passes that
person's email in the run config, and the tool builds clients for them.
"""

from __future__ import annotations

import json
from datetime import datetime

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from pm_agent.config import MEMORY_DIR, SHEET_TAB, TAIGA_PROJECT_ID
from pm_agent.logic import now_ist


def _dump(payload) -> str:
    text = json.dumps(payload, indent=2, default=str)
    if len(text) > 12000:
        return text[:12000] + "\n…truncated"
    return text


def acting_user(config: RunnableConfig | None) -> str:
    return str(((config or {}).get("configurable") or {}).get("user_email") or "")


def _clients(config: RunnableConfig | None = None):
    from pm_agent.clients import build_clients
    from pm_agent.users import has_google

    email = acting_user(config)
    # Chat can name the person in the prompt before they sign in. Tools need their token.
    if email and not has_google(email):
        from pm_agent.users import SignInRequired, sign_in_url

        raise SignInRequired(
            f"Sign in once so this runs as you: {sign_in_url(email)}"
        )
    return build_clients(email or None)


@tool
def get_sheet_data(config: RunnableConfig, spreadsheet_id: str, sheet: str = SHEET_TAB, range_a1: str = "A:H") -> str:
    """Read a Google Sheet. Pass the sheet name and the A1 range as separate arguments.

    spreadsheet_id: the id from the sheet URL.
    sheet: tab name, usually Sheet1. Do not include the range here.
    range_a1: cells only, such as A:H. Do not prefix the tab name.
    """
    rows = _clients(config)["sheets"].get_values(spreadsheet_id, sheet, range_a1)
    return _dump(rows)


@tool
def append_sheet_values(config: RunnableConfig, spreadsheet_id: str, sheet: str, values_json: str) -> str:
    """Append rows to a Google Sheet.

    values_json is a JSON list of rows, each row a list of cell values.
    Check for an existing row first. Do not append a duplicate for the same person and date.
    """
    values = json.loads(values_json)
    result = _clients(config)["sheets"].append_values(spreadsheet_id, sheet, values)
    return _dump({"updated": result.get("updates", {}).get("updatedRange", "appended")})


@tool
def update_sheet_cells(config: RunnableConfig, spreadsheet_id: str, sheet: str, range_a1: str, values_json: str) -> str:
    """Overwrite an existing A1 range. range_a1 is the cells only, for example H5 or A5:H5."""
    values = json.loads(values_json)
    result = _clients(config)["sheets"].update_values(spreadsheet_id, sheet, range_a1, values)
    return _dump({"updated": result.get("updatedRange", range_a1)})


@tool
def send_chat_message(config: RunnableConfig, to: str, text: str, via_agent_pm: bool = False) -> str:
    """Send a Google Chat message.

    Default: send from the signed-in person's own Chat to the teammate.
    Set via_agent_pm=True only when they clearly asked to send through Agent PM.
    Standup collection always uses Agent PM on its own and does not use this tool.

    to: teammate name or email. Never invent a space id. Never use abhinand.k as a space id.
    Write the message from what the person said. Do not ask for the exact wording.
    """
    from pm_agent.config import resolve_chat_space, resolve_teammate
    from pm_agent.users import SignInRequired

    clients = _clients(config)
    if via_agent_pm:
        space_id, label = resolve_chat_space(to)
        if not space_id:
            return _dump({"error": label, "to": to, "via": "agent_pm"})
        result = clients["chat"].send(space_id, text)
        return _dump(
            {
                "name": result.get("name", ""),
                "to": label,
                "space_id": space_id,
                "via": "agent_pm",
            }
        )

    member = resolve_teammate(to)
    if member is None:
        return _dump({"error": f"I do not know a teammate named {to}.", "to": to})
    chat_user = clients.get("chat_user")
    if chat_user is None:
        raise SignInRequired("Sign in with Google so Chat can go out from your account.")
    try:
        result = chat_user.send_dm(member["email"], text)
    except Exception as exc:
        return _dump(
            {
                "error": str(exc).splitlines()[0][:500],
                "to": member["name"],
                "via": "user",
                "hint": "You can send email instead, or ask to message through Agent PM.",
            }
        )
    return _dump(
        {
            "name": result.get("name", ""),
            "to": member["name"],
            "to_email": member["email"],
            "space_id": result.get("space_id", ""),
            "via": "user",
        }
    )


@tool
def list_chat_messages(config: RunnableConfig, to: str) -> str:
    """Read recent messages in a teammate's Agent PM Chat DM. Pass their name, email, or real space id."""
    from pm_agent.config import resolve_chat_space

    space_id, label = resolve_chat_space(to)
    if not space_id:
        return _dump({"error": label, "to": to})
    return _dump(
        {
            "to": label,
            "space_id": space_id,
            "messages": _clients(config)["chat"].list_messages(space_id),
        }
    )


@tool
def taiga_list_projects(config: RunnableConfig) -> str:
    """List Taiga projects this person can see. Use this before creating a duplicate."""
    projects = _clients(config)["taiga"].projects()
    brief = [{"id": item.get("id"), "name": item.get("name"), "slug": item.get("slug")} for item in projects]
    return _dump(brief)


@tool
def taiga_create_project(config: RunnableConfig, name: str, description: str = "") -> str:
    """Create a Taiga project with this person's Taiga login. Choose a short name and description from what they said.

    Do not ask them for the exact name or description. Call this only after they asked to create it.
    """
    created = _clients(config)["taiga"].create_project(name, description)
    return _dump(created)


@tool
def taiga_list_milestones(config: RunnableConfig, project_id: int = TAIGA_PROJECT_ID) -> str:
    """List Taiga sprints (milestones) for the project."""
    return _dump(_clients(config)["taiga"].milestones(project_id))


@tool
def taiga_list_tasks(config: RunnableConfig, project_id: int = TAIGA_PROJECT_ID) -> str:
    """List Taiga tasks for the project, including status, assignee, and milestone."""
    return _dump(_clients(config)["taiga"].tasks(project_id))


@tool
def taiga_list_user_stories(config: RunnableConfig, project_id: int = TAIGA_PROJECT_ID) -> str:
    """List Taiga user stories for the project. Story points live on stories."""
    return _dump(_clients(config)["taiga"].user_stories(project_id))


@tool
def taiga_create_user_story(config: RunnableConfig, subject: str, project_id: int = TAIGA_PROJECT_ID, description: str = "") -> str:
    """Add a user story with this person's Taiga login. Write the subject and description from what they said.

    Do not ask them to dictate the subject. Default project is the configured one.
    """
    created = _clients(config)["taiga"].create_user_story(project_id, subject, description)
    return _dump(created)


@tool
def taiga_create_task(config: RunnableConfig, subject: str, project_id: int = TAIGA_PROJECT_ID, description: str = "", user_story_id: int = 0) -> str:
    """Add a task with this person's Taiga login. Write the subject and description from what they said.

    Do not ask them to dictate the subject.
    Pass user_story_id only when attaching to an existing story: use that story's numeric id from
    taiga_list_user_stories or taiga_create_user_story (the id field, never invent or guess, never use ref).
    Omit user_story_id (0) for a standalone task, or create the story first then use the returned id.
    """
    created = _clients(config)["taiga"].create_task(project_id, subject, description, user_story_id or None)
    return _dump(created)


@tool
def taiga_add_comment(config: RunnableConfig, task_id: int, comment: str) -> str:
    """Add a comment on a Taiga task with this person's Taiga login. Write the comment from what they said.

    The task must already be known. Do not ask them for the exact wording.
    """
    return _dump(_clients(config)["taiga"].add_task_comment(task_id, comment))


@tool
def send_gmail(config: RunnableConfig, to: str, subject: str, body: str) -> str:
    """Send an email from this person's own Google account.

    Write the subject and body from what they said. Do not ask them for either.
    Call this only when the recipient is already known.
    """
    result = _clients(config)["mail"].send(to, subject, body)
    return _dump(
        {
            "id": result.get("id", ""),
            "from": result.get("from", ""),
            "to": to,
            "subject": subject,
        }
    )


@tool
def remember(note: str) -> str:
    """Write a note into today's memory file so the next session can read it."""
    day = now_ist().date().isoformat()
    path = MEMORY_DIR / f"{day}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else f"# {day}\n"
    stamp = datetime.now().strftime("%H:%M")
    path.write_text(existing.rstrip() + f"\n- {stamp} {note.strip()}\n")
    return f"Remembered in {path.name}"


@tool
def run_pm_skill(skill: str, force: bool = False) -> str:
    """Run one PM workflow exactly: standup, collect, reminder, digest, or stale.

    These are the team's scheduled jobs. They always run with the agent owner's accounts.
    Use this for scheduled skills instead of calling the lower-level tools yourself.
    force=True runs on a weekend or outside the stale-task window.
    """
    from pm_agent.skills import execute

    name = skill.strip().casefold()
    return execute(name, force=force)


TOOLS = [
    get_sheet_data,
    append_sheet_values,
    update_sheet_cells,
    send_chat_message,
    list_chat_messages,
    taiga_list_projects,
    taiga_create_project,
    taiga_list_milestones,
    taiga_list_tasks,
    taiga_list_user_stories,
    taiga_create_user_story,
    taiga_create_task,
    taiga_add_comment,
    send_gmail,
    remember,
    run_pm_skill,
]
