"""The daily conversation. Taiga and mail are tools behind it, not pages the team operates."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from pm_agent import settings, store
from pm_agent.access import visible_project_ids
from pm_agent.agent.models import TaigaActionDraft
from pm_agent.agent.plan import clean_taiga_actions

YES = {"yes", "y", "ok", "okay", "approve", "send", "send it", "do it", "go ahead", "confirm"}
NO = {"no", "n", "cancel", "stop", "don't", "do not", "leave it"}


class ChatTurn(BaseModel):
    reply: str = Field(description="What to say back, in plain sentences. No markdown.")
    actions: list[TaigaActionDraft] = Field(default_factory=list)


def _boards(pipeline, user: dict) -> list[dict]:
    try:
        pipeline.sync_projects()
    except Exception:
        pass
    try:
        taiga = pipeline.services.taiga()
    except Exception:
        taiga = None
    found = []
    for project_id in visible_project_ids(user, taiga):
        try:
            found.append(pipeline.board(project_id))
        except Exception:
            continue
    return found


def _mine(board: dict, user: dict) -> list[dict]:
    name = (user.get("name") or "").casefold()
    tasks = []
    for task in board.get("open_tasks") or []:
        assignee = (task.get("assignee") or "").casefold()
        if assignee and name and (assignee == name or name in assignee or assignee in name):
            tasks.append(task)
    return tasks


def _exceptions(boards: list[dict]) -> list[str]:
    lines = []
    for board in boards:
        label = board.get("name") or "Project"
        for task in board.get("blocked_tasks") or []:
            who = task.get("assignee") or "unassigned"
            note = f" — {task['blocked_note']}" if task.get("blocked_note") else ""
            lines.append(f"{label}: #{task['ref']} {task['subject']} is blocked ({who}){note}")
    return lines


def brief(pipeline, user: dict, moment: str) -> str:
    """Morning or evening message. Built from Taiga so it still works if the model is down."""
    boards = _boards(pipeline, user)
    first = (user.get("name") or "there").split()[0]
    if not boards and user["role"] not in {"admin", "am"}:
        return f"Good morning, {first}. You are not a member of a project yet, so there is nothing to report."
    if moment == "evening" and user["role"] == "developer":
        tasks = [task for board in boards for task in _mine(board, user)]
        if not tasks:
            return f"Evening, {first}. Did anything finish today, and is anything blocked?"
        lines = "\n".join(f"- #{task['ref']} {task['subject']}" for task in tasks[:8])
        return f"Evening, {first}. Did these finish?\n{lines}\n\nTell me what moved and if anything is blocked."
    if user["role"] == "developer":
        tasks = [task for board in boards for task in _mine(board, user)]
        if not tasks:
            return f"Good morning, {first}. You have no open task assigned. What are you working on, and is anything blocked?"
        lines = "\n".join(f"- #{task['ref']} {task['subject']} ({task['status']})" for task in tasks[:8])
        return f"Good morning, {first}. This is what's left for you:\n{lines}\n\nWhat will you do today, and is anything blocked?"
    problems = _exceptions(boards)
    if not problems:
        scope = "all projects" if user["role"] in {"admin", "am"} else "your projects"
        return f"Good morning, {first}. Nothing is blocked across {scope}."
    scope = "These need you" if user["role"] != "am" else "This is off track"
    body = "\n".join(f"- {line}" for line in problems[:12])
    tail = "" if user["role"] == "am" else "\n\nSay what you want done and I will prepare it. Say yes when it should be applied."
    return f"Good morning, {first}. {scope}:\n{body}{tail}"


def ensure_brief(pipeline, user: dict) -> None:
    """Opening the chat during the day should already contain today's question."""
    today = datetime.now(settings.TIMEZONE).date().isoformat()
    kind = "evening" if datetime.now(settings.TIMEZONE).hour >= 17 else "morning"
    latest = store.latest_message(user["email"], speaker="agent", kind=kind)
    if latest and str(latest["created_at"]).startswith(today):
        return
    store.add_message(user["email"], "agent", brief(pipeline, user, kind), kind=kind)


def _yes(text: str) -> bool:
    return text.strip().casefold().rstrip(".!") in YES


def _no(text: str) -> bool:
    return text.strip().casefold().rstrip(".!") in NO


def _context(boards: list[dict], user: dict) -> str:
    parts = []
    for board in boards:
        blocked = _exceptions([board]) or ["nothing blocked"]
        tasks = board.get("open_tasks") or []
        mine = _mine(board, user)
        shown = mine or tasks[:12]
        lines = "\n".join(
            f"id={task['id']} #{task['ref']} [{task['status']}] {task['subject']} — {task['assignee'] or 'Unassigned'}"
            for task in shown
        ) or "(no open tasks)"
        parts.append(f"{board.get('name')} (project {board.get('project_id')})\nBlocked: {'; '.join(blocked)}\nTasks:\n{lines}")
    return "\n\n".join(parts) or "No projects are visible."


def _fallback(text: str, boards: list[dict], user: dict) -> str:
    probe = text.casefold()
    problems = _exceptions(boards)
    if any(word in probe for word in ("block", "wrong", "status", "stuck", "fire", "risk", "how")):
        if not problems:
            return "Nothing is blocked in the projects you can see."
        return "This is off track:\n" + "\n".join(f"- {line}" for line in problems[:12])
    if user["role"] == "developer" or any(word in probe for word in ("my task", "today", "finish", "done")):
        tasks = [task for board in boards for task in _mine(board, user)]
        if tasks:
            lines = "\n".join(f"- #{task['ref']} {task['subject']}" for task in tasks[:8])
            return f"What's left for you:\n{lines}"
    if problems:
        return "The main issue is " + problems[0] + "."
    return "Tell me what changed, or ask what is blocked. I can read it from Taiga."


def _propose(pipeline, user: dict, boards: list[dict], turn: ChatTurn) -> tuple[str, int | None]:
    if user["role"] == "am" or not turn.actions:
        return turn.reply, None
    actions, notes = clean_taiga_actions([item.model_dump() for item in turn.actions], {"projects": boards})
    if not actions:
        extra = " " + " ".join(notes) if notes else ""
        return turn.reply + extra, None
    proposal_id = store.create_proposal(kind="chat", summary=turn.reply[:240], actions=actions)
    return turn.reply.rstrip() + "\n\nSay yes and I will apply this in Taiga.", proposal_id


def answer(pipeline, user: dict, text: str) -> dict:
    store.add_message(user["email"], "user", text.strip(), kind="chat")
    pending = store.latest_message(user["email"], speaker="agent")
    proposal = store.get_proposal(pending["proposal_id"]) if pending and pending.get("proposal_id") else None
    if proposal and proposal["status"] == "pending" and _yes(text):
        applied = pipeline.apply(proposal["id"], user["email"])
        lines = [action.get("result", {}).get("line") for action in applied["actions"] if action.get("status") == "applied"]
        body = "Done.\n" + "\n".join(f"- {line}" for line in lines if line) if lines else "Nothing was applied."
        failed = [action for action in applied["actions"] if action.get("status") == "failed"]
        if failed:
            body += "\n" + "\n".join(action.get("error") or "One change failed." for action in failed)
        store.add_message(user["email"], "agent", body, kind="chat")
        return {"reply": body, "messages": store.list_messages(user["email"])}
    if proposal and proposal["status"] == "pending" and _no(text):
        pipeline.reject(proposal["id"], user["email"])
        body = "Left it unchanged."
        store.add_message(user["email"], "agent", body, kind="chat")
        return {"reply": body, "messages": store.list_messages(user["email"])}

    boards = _boards(pipeline, user)
    history = store.list_messages(user["email"])[-8:]
    try:
        llm = pipeline.services.llm()
        model = llm.with_structured_output(ChatTurn, method="function_calling")
        prior = "\n".join(f"{item['speaker']}: {item['body'][:500]}" for item in history)
        turn = model.invoke(
            [
                (
                    "system",
                    "You are the project assistant. Answer from the Taiga context only. "
                    "Do not invent tasks. task_id must be the id= value, never the # number. "
                    "When the person reports progress or a blocker, propose the matching Taiga action "
                    "with a real project_id and task_id from the context. Otherwise return no actions. "
                    "The account manager never changes Taiga. Keep the reply under 120 words.",
                ),
                ("human", f"Role: {user['role']}\n\n{_context(boards, user)}\n\nConversation:\n{prior}\n\nLatest: {text}"),
            ]
        )
        reply, proposal_id = _propose(pipeline, user, boards, turn)
    except Exception:
        reply, proposal_id = _fallback(text, boards, user), None
    store.add_message(user["email"], "agent", reply, kind="chat", proposal_id=proposal_id)
    return {"reply": reply, "messages": store.list_messages(user["email"])}


def run_checkins(pipeline, moment: str) -> int:
    """Post the morning or evening question once per person per day."""
    today = datetime.now(settings.TIMEZONE).date().isoformat()
    sent = 0
    for person in store.list_users():
        if not person.get("active"):
            continue
        user = {
            "email": person["email"],
            "name": person["name"],
            "role": person["role"],
        }
        if moment == "evening" and user["role"] != "developer":
            continue
        latest = store.latest_message(user["email"], speaker="agent", kind=moment)
        if latest and str(latest["created_at"]).startswith(today):
            continue
        store.add_message(user["email"], "agent", brief(pipeline, user, moment), kind=moment)
        sent += 1
    return sent
