"""The daily conversation. Taiga and mail are tools behind it, not pages the team operates."""

from __future__ import annotations

import re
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
    _attach_comments(pipeline, found)
    return found


def _mine(board: dict, user: dict) -> list[dict]:
    name = (user.get("name") or "").casefold()
    tasks = []
    for task in board.get("open_tasks") or []:
        assignee = (task.get("assignee") or "").casefold()
        if assignee and name and (assignee == name or name in assignee or assignee in name):
            tasks.append(task)
    return tasks


def _comment_text(comment) -> str:
    if isinstance(comment, str):
        return comment
    return (comment or {}).get("text") or ""


def _comment_by(comment) -> str:
    if isinstance(comment, str):
        return ""
    return (comment or {}).get("by") or ""


def _is_open_blocker(item: dict) -> tuple[bool, str]:
    """Only the Taiga blocked flag is decided here. Comment meaning is for the model."""
    if item.get("is_blocked"):
        return True, item.get("blocked_note") or ""
    return False, ""


class BlockerRead(BaseModel):
    items: list[str] = Field(
        default_factory=list,
        description="Each unresolved problem, as 'Project #ref subject — who said what'. Empty if nothing is stopping the work.",
    )


def _attach_comments(pipeline, boards: list[dict]) -> None:
    """Read every open task and user story comment. A blocker is often written there and never flagged."""
    try:
        taiga = pipeline.services.taiga()
    except Exception:
        return
    if not hasattr(taiga, "comments"):
        return
    for board in boards:
        for task in board.get("open_tasks") or []:
            task["comments"] = _safe_comments(taiga, "task", task.get("id"))
        for story in board.get("stories") or []:
            story["comments"] = _safe_comments(taiga, "userstory", story.get("id"))
        try:
            raw_issues = taiga.issues(board["project_id"]) if hasattr(taiga, "issues") else []
        except Exception:
            raw_issues = []
        issues = []
        for issue in raw_issues:
            if ((issue.get("status_extra_info") or {}).get("name") or "").casefold() in {"done", "closed", "archived"}:
                continue
            issues.append(
                {
                    "id": issue.get("id"),
                    "ref": issue.get("ref"),
                    "subject": issue.get("subject") or "",
                    "assignee": (issue.get("assigned_to_extra_info") or {}).get("full_name_display") or "",
                    "comments": _safe_comments(taiga, "issue", issue.get("id")),
                }
            )
        board["issues"] = issues
        try:
            raw_epics = taiga.epics(board["project_id"]) if hasattr(taiga, "epics") else []
        except Exception:
            raw_epics = []
        board["epics"] = [
            {"id": epic.get("id"), "ref": epic.get("ref"), "subject": epic.get("subject") or "", "comments": _safe_comments(taiga, "epic", epic.get("id"))}
            for epic in raw_epics
        ]


def _safe_comments(taiga, kind: str, item_id) -> list:
    if not item_id:
        return []
    try:
        return list(taiga.comments(kind, item_id))
    except Exception:
        return []


def _exceptions(boards: list[dict]) -> list[str]:
    lines = []
    for board in boards:
        label = board.get("name") or "Project"
        seen: set[tuple] = set()
        items = [*(board.get("stories") or []), *(board.get("open_tasks") or []), *(board.get("issues") or []), *(board.get("epics") or [])]
        for item in items:
            open_now, evidence = _is_open_blocker(item)
            key = (item.get("ref"), item.get("subject"))
            if not open_now or key in seen:
                continue
            seen.add(key)
            who = item.get("assignee") or "unassigned"
            note = f" — {evidence}" if evidence else ""
            lines.append(f"{label}: #{item.get('ref')} {item.get('subject')} ({who}){note}")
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
    hour = datetime.now(settings.TIMEZONE).hour
    if hour < 12:
        hello = "Good morning"
    elif hour < 17:
        hello = "Good afternoon"
    else:
        hello = "Good evening"
    return f"{hello}, {first}. How can I help you?"


def ensure_brief(pipeline, user: dict) -> None:
    """Opening the chat during the day should already contain today's question."""
    today = datetime.now(settings.TIMEZONE).date().isoformat()
    kind = "evening" if datetime.now(settings.TIMEZONE).hour >= 17 else "morning"
    latest = store.latest_message(user["email"], speaker="agent", kind=kind)
    if latest and str(latest["created_at"]).startswith(today):
        return
    store.add_message(user["email"], "agent", brief(pipeline, user, kind), kind=kind)


def _offer_escalation(user: dict, problems: list[str]) -> int | None:
    """Only a project manager can mail the account manager, and only about blockers found in comments."""
    if user["role"] not in {"admin", "pm"} or not problems:
        return None
    config = store.get_settings()
    to = settings.normalize_email(config.get("am_email") or "")
    sender = settings.normalize_email(user.get("email") or "")
    if not to or not sender:
        return None
    name = (user.get("name") or sender).strip()
    action = {
        "type": "send_email",
        "payload": {
            "to": [to],
            "cc": [],
            "from": sender,
            "subject": "[Blocker] Work stopped",
            "body": (
                "Hello,\n\nThis work is still stopped:\n\n"
                + "\n\n".join(_pretty_problem(line) for line in problems[:12])
                + f"\n\nRegards,\n{name}\n{sender}"
            ),
            "append_changes": False,
        },
        "rationale": "Escalation email to the account manager, from the comments.",
    }
    return store.create_proposal(kind="chat", summary="Email the account manager about blockers", actions=[action])


def _probe(text: str) -> str:
    return " ".join(text.casefold().replace("?", "").replace("!", "").replace(",", " ").split())


def _wants_escalation_mail(text: str) -> bool:
    """A request to email the account manager. A plain yes or no stays on the proposal already waiting."""
    probe = _probe(text)
    if probe in YES or probe in NO:
        return False
    mentions_mail = any(word in probe for word in ("mail", "email", "e-mail"))
    mentions_am = "account manager" in probe or re.search(r"\b(?:to|into|the|for)\s+am\b", probe) is not None
    mentions_send = re.search(r"\b(?:send|sending)\b", probe) is not None or "escal" in probe
    if mentions_mail and (mentions_send or mentions_am):
        return True
    return mentions_send and mentions_am


def _starts_yes(text: str) -> bool:
    probe = _probe(text)
    return probe in YES or probe.startswith("yes ") or probe.startswith("ok ") or probe.startswith("okay ")


def _is_email(proposal: dict) -> bool:
    actions = proposal.get("actions") or []
    return bool(actions) and all(action["type"] == "send_email" for action in actions)


def _accepts(text: str, proposal: dict) -> bool:
    """Yes to the waiting proposal. A mail request accepts only a waiting email, not a Taiga change."""
    if _no(text):
        return False
    wants_mail = _wants_escalation_mail(text)
    if _is_email(proposal):
        return _yes(text) or _starts_yes(text) or wants_mail
    return (_yes(text) or _starts_yes(text)) and not wants_mail


def _pretty_problem(line: str) -> str:
    match = re.match(
        r"^(?P<project>.+?)\s+(?:Story|Subtask|Task|Issue|Epic)\s+#\d+\s+(?P<subject>.+?)\s+[—–-]\s+(?P<who>.+?):\s+(?P<comment>.+)$",
        line.strip(),
    )
    if not match:
        return line.strip()
    project = match.group("project").strip()
    known = {item["name"].casefold() for item in store.list_projects()}
    if project.casefold().startswith("project ") and project.casefold() not in known:
        project = project[len("project "):].strip()
    comment = match.group("comment").strip().rstrip(".")
    return (
        f"{match.group('subject').strip()} in {project}.\n"
        f"{match.group('who').strip()} wrote: \"{comment}.\""
    )


def _stopped_reply(user: dict, problems: list[str]) -> tuple[str, int | None]:
    shown = [_pretty_problem(line) for line in problems[:6]]
    opening = "One item is still stopped." if len(shown) == 1 else f"{len(shown)} items are still stopped."
    reply = opening + "\n\n" + "\n\n".join(shown)
    proposal_id = _offer_escalation(user, problems)
    if proposal_id:
        config = store.get_settings()
        to = settings.normalize_email(config.get("am_email") or "")
        sender = settings.normalize_email(user.get("email") or "")
        who = settings.display_name(to)
        reply += f"\n\nI can email {who}, the account manager, at {to}.\nSay yes and I will send it from {sender}."
    return reply, proposal_id


def _asking_about_blockers(text: str) -> bool:
    probe = " ".join(text.casefold().replace("?", "").split())
    if probe in {"blockers", "blocker", "any blockers", "any blocker"}:
        return True
    return any(
        phrase in probe
        for phrase in (
            "any blocker",
            "the blockers",
            "what is blocked",
            "what's blocked",
            "whats blocked",
            "what are the blocker",
            "is there a blocker",
            "is there any blocker",
            "are there blocker",
            "are there any blocker",
        )
    )


def _yes(text: str) -> bool:
    return text.strip().casefold().rstrip(".!") in YES


def _no(text: str) -> bool:
    return text.strip().casefold().rstrip(".!") in NO


def _thread(comments: list) -> str:
    if not comments:
        return "no comments"
    parts = []
    for comment in comments[-8:]:
        who = _comment_by(comment) or "someone"
        parts.append(f"{who}: {_comment_text(comment)[:240]}")
    return " | ".join(parts)


def _context(boards: list[dict], user: dict) -> str:
    parts = []
    for board in boards:
        members = ", ".join(member.get("name") or member.get("email") or "" for member in board.get("members") or []) or "none"
        sprint = board.get("sprint") or {}
        sprint_line = sprint.get("name") or "no sprint"
        stories = []
        tasks_by_story: dict = {}
        loose = []
        for task in board.get("open_tasks") or []:
            tasks_by_story.setdefault(task.get("user_story"), []).append(task)
        for story in board.get("stories") or []:
            subtasks = tasks_by_story.pop(story.get("id"), [])
            sub_lines = "\n".join(
                f"    subtask id={task['id']} #{task['ref']} [{task['status']}] {task['subject']} — {task['assignee'] or 'Unassigned'}; comments: {_thread(task.get('comments') or [])}"
                for task in subtasks
            ) or "    no subtasks"
            stories.append(
                f"  story id={story['id']} #{story['ref']} [{story.get('status')}] {story['subject']} — {story.get('assignee') or 'Unassigned'}\n"
                f"    comments: {_thread(story.get('comments') or [])}\n{sub_lines}"
            )
        for task in tasks_by_story.get(None, []) + [task for key, group in tasks_by_story.items() if key is not None for task in group]:
            loose.append(
                f"  task id={task['id']} #{task['ref']} [{task['status']}] {task['subject']} — {task['assignee'] or 'Unassigned'}; comments: {_thread(task.get('comments') or [])}"
            )
        issues = "\n".join(
            f"  issue id={item['id']} #{item['ref']} {item['subject']} — {item.get('assignee') or 'Unassigned'}; comments: {_thread(item.get('comments') or [])}"
            for item in board.get("issues") or []
        ) or "  none"
        epics = "\n".join(
            f"  epic id={item['id']} #{item['ref']} {item['subject']}; comments: {_thread(item.get('comments') or [])}"
            for item in board.get("epics") or []
        ) or "  none"
        parts.append(
            f"Project {board.get('name')} id={board.get('project_id')}. People: {members}. Sprint: {sprint_line}.\n"
            f"User stories and their subtasks:\n" + ("\n".join(stories) or "  none") + "\n"
            f"Tasks not under a story:\n" + ("\n".join(loose) or "  none") + "\n"
            f"Issues:\n{issues}\nEpics:\n{epics}"
        )
    text = "\n\n".join(parts) or "No projects are visible."
    return text[:24000]


def _comment_context(boards: list[dict]) -> str:
    """Status and the blocked flag are left out on purpose. Only the words people wrote count."""
    parts = []
    for board in boards:
        lines = [f"Project {board.get('name')}"]
        tasks_by_story: dict = {}
        for task in board.get("open_tasks") or []:
            tasks_by_story.setdefault(task.get("user_story"), []).append(task)
        for story in board.get("stories") or []:
            lines.append(f"Story #{story.get('ref')} {story.get('subject')} ({story.get('assignee') or 'unassigned'})")
            lines.append(f"  comments: {_thread(story.get('comments') or [])}")
            for task in tasks_by_story.pop(story.get("id"), []):
                lines.append(f"  Subtask #{task.get('ref')} {task.get('subject')} ({task.get('assignee') or 'unassigned'})")
                lines.append(f"    comments: {_thread(task.get('comments') or [])}")
        for task in [item for group in tasks_by_story.values() for item in group]:
            lines.append(f"Task #{task.get('ref')} {task.get('subject')} ({task.get('assignee') or 'unassigned'})")
            lines.append(f"  comments: {_thread(task.get('comments') or [])}")
        for item in board.get("issues") or []:
            lines.append(f"Issue #{item.get('ref')} {item.get('subject')}")
            lines.append(f"  comments: {_thread(item.get('comments') or [])}")
        parts.append("\n".join(lines))
    return "\n\n".join(parts)[:24000] or "No comments."


def _read_blockers(pipeline, boards: list[dict]) -> list[str] | None:
    """The model reads the comments. People will not use the word blocker. Status is ignored."""
    try:
        llm = pipeline.services.llm()
        model = llm.with_structured_output(BlockerRead, method="function_calling")
        found = model.invoke(
            [
                (
                    "system",
                    "You decide blockers only from comments. Ignore status names and ignore whether a task is marked blocked. "
                    "Read every comment in the order it was written. The word blocker will not appear. "
                    "A comment is a blocker when the work cannot continue: someone is having trouble, waiting, missing access, "
                    "or a user is experiencing a problem. Example: 'User is experiencing issues with the package' is a blocker. "
                    "If a later comment says that problem is solved, finished, fixed, or no longer an issue, drop it. "
                    "Return one line per open problem: project, the story or subtask, who wrote the comment, and the comment. "
                    "If no comment describes a problem that is still open, return an empty list. Do not invent comments.",
                ),
                ("human", _comment_context(boards)),
            ]
        )
        return list(found.items)
    except Exception:
        return None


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


def _project_name(text: str) -> str | None:
    """A request to open a project must not become a task on some other board."""
    match = re.search(
        r"(?:create|start|make|add)\s+(?:a\s+)?(?:new\s+)?project\s+(?:called|named)?\s*[\"']?(.+)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    name = re.split(r"\s+and\s+", match.group(1), maxsplit=1, flags=re.IGNORECASE)[0]
    name = name.strip(" .\"'")
    return name[:80] if name else None


def _assignment(text: str) -> tuple[str, str] | None:
    match = re.search(r"assign\s+[\"']?(.+?)[\"']?\s+to\s+([A-Za-z][A-Za-z .'-]{1,40})", text, re.IGNORECASE)
    if not match:
        return None
    subject = match.group(1).strip(" .\"'")
    person = match.group(2).strip(" .\"'")
    if not subject or not person:
        return None
    return subject[:160], person


def _open_project(pipeline, user: dict, name: str, text: str) -> str:
    if user["role"] not in {"admin", "pm"}:
        return "Only a project manager can create a project."
    taiga = pipeline.services.taiga()
    created = taiga.create_project(name)
    store.upsert_project(int(created["id"]), name=created["name"], slug=created.get("slug") or "")
    store.update_project(int(created["id"]), created_by=user["email"])
    pipeline.forget_board()
    pipeline._synced_at = 0
    reply = f"Created the Kanban project {created['name']}."
    base = getattr(taiga, "web_url", "") or ""
    if created.get("slug") and base:
        reply += f"\n{base}/project/{created['slug']}/kanban"
    assignment = _assignment(text)
    if not assignment:
        return reply
    subject, person = assignment
    token = person.split()[0]
    try:
        found = taiga._json("GET", "/users", params={"search": token})
    except Exception:
        found = []
    if isinstance(found, dict):
        found = found.get("results") or []
    match = next(
        (
            item for item in found
            if token.casefold() in (item.get("full_name") or "").casefold() or token.casefold() in (item.get("username") or "").casefold()
        ),
        None,
    )
    if not match:
        return reply + f"\nI could not find {person} in Taiga, so the task was not assigned."
    roles = taiga.roles(created["id"])
    role_id = next((role.get("id") for role in roles if role.get("name") == "Back"), None) or (roles[0].get("id") if roles else None)
    if role_id:
        invited = taiga._request("POST", "/memberships", json={"project": created["id"], "role": role_id, "username": match["username"]})
        if not invited.ok:
            return reply + f"\n{person} could not be added: {(invited.text or '')[:180]}"
        member_id = invited.json().get("user") or match.get("id")
    else:
        member_id = match.get("id")
    task = taiga.create_task(created["id"], subject, f"Assigned to {person}.", assigned_to=member_id)
    return reply + f"\n{task.get('url', '')}\n#{task.get('ref')} {subject} is assigned to {person} and is on the Kanban board."


def _action_key(action: dict) -> tuple:
    payload = action.get("payload") or {}
    return (
        action.get("type"),
        payload.get("project_id"),
        payload.get("task_id"),
        (payload.get("subject") or "").strip().casefold(),
        payload.get("status"),
        payload.get("is_blocked"),
        (payload.get("assignee_email") or "").casefold(),
    )


def _prior_offer(user: dict, actions: list[dict]) -> tuple[str, int] | None:
    """The same Taiga change, if it is still waiting or was already declined."""
    fresh = {_action_key(action) for action in actions}
    if not fresh:
        return None
    declined: set[tuple] = set()
    for message in reversed(store.list_messages(user["email"])[-20:]):
        if message.get("speaker") != "agent" or not message.get("proposal_id"):
            continue
        proposal = store.get_proposal(message["proposal_id"])
        if not proposal or not proposal.get("actions"):
            continue
        offered = {_action_key(action) for action in proposal["actions"]}
        if fresh <= offered and proposal["status"] in {"pending", "rejected"}:
            return proposal["status"], proposal["id"]
        if proposal["status"] == "rejected":
            declined |= offered
    if fresh <= declined:
        return "rejected", 0
    return None


def _propose(pipeline, user: dict, boards: list[dict], turn: ChatTurn) -> tuple[str, int | None]:
    if user["role"] == "am" or not turn.actions:
        return turn.reply, None
    actions, notes = clean_taiga_actions([item.model_dump() for item in turn.actions], {"projects": boards})
    if not actions:
        extra = " " + " ".join(notes) if notes else ""
        return turn.reply + extra, None
    earlier = _prior_offer(user, actions)
    if earlier:
        status, proposal_id = earlier
        if status == "rejected":
            return "You said no to that, so I will not suggest it again. What else can I help you with?", None
        return "That suggestion is already waiting. I will not repeat it.", proposal_id
    proposal_id = store.create_proposal(kind="chat", summary=turn.reply[:240], actions=actions)
    return turn.reply.rstrip() + "\n\nSay yes and I will apply this in Taiga.", proposal_id


def transcribe(audio: bytes, content_type: str) -> str:
    """Turn a recorded clip into text. The browser microphone API reports a network error on this machine."""
    import io

    from openai import OpenAI

    kind = "webm"
    if "mp4" in content_type or "m4a" in content_type:
        kind = "mp4"
    elif "wav" in content_type:
        kind = "wav"
    elif "ogg" in content_type:
        kind = "ogg"
    clip = io.BytesIO(audio)
    clip.name = f"speech.{kind}"
    spoken = OpenAI().audio.transcriptions.create(model="whisper-1", file=clip)
    return (getattr(spoken, "text", "") or "").strip()


def _applied_reply(pipeline, user: dict, proposal_id: int) -> dict:
    applied = pipeline.apply(proposal_id, user["email"])
    lines = [action.get("result", {}).get("line") for action in applied["actions"] if action.get("status") == "applied"]
    body = "Done.\n" + "\n".join(f"- {line}" for line in lines if line) if lines else "Nothing was applied."
    failed = [action for action in applied["actions"] if action.get("status") == "failed"]
    if failed:
        body += "\n" + "\n".join(action.get("error") or "One change failed." for action in failed)
    store.add_message(user["email"], "agent", body, kind="chat")
    return {"reply": body, "messages": store.list_messages(user["email"])}


def answer(pipeline, user: dict, text: str) -> dict:
    store.add_message(user["email"], "user", text.strip(), kind="chat")
    pending = store.latest_message(user["email"], speaker="agent")
    proposal = store.get_proposal(pending["proposal_id"]) if pending and pending.get("proposal_id") else None
    if proposal and proposal["status"] == "pending" and _no(text):
        pipeline.reject(proposal["id"], user["email"])
        body = "All right. I will leave that unchanged, and I will not ask again."
        store.add_message(user["email"], "agent", body, kind="chat")
        return {"reply": body, "messages": store.list_messages(user["email"])}
    if proposal and proposal["status"] == "pending" and _accepts(text, proposal):
        return _applied_reply(pipeline, user, proposal["id"])

    project_name = _project_name(text)
    if project_name:
        try:
            reply = _open_project(pipeline, user, project_name, text)
        except Exception as exc:
            reply = f"The project was not created: {str(exc)[:200]}"
        store.add_message(user["email"], "agent", reply, kind="chat")
        return {"reply": reply, "messages": store.list_messages(user["email"])}

    boards = _boards(pipeline, user)
    if _asking_about_blockers(text):
        problems = _read_blockers(pipeline, boards)
        if problems is None:
            reply = "I could not read the Taiga comments just now."
        elif not problems:
            reply = "I read the comments on the stories and subtasks. None of them describe a problem that is still stopping the work."
        else:
            reply, proposal_id = _stopped_reply(user, problems)
            store.add_message(user["email"], "agent", reply, kind="chat", proposal_id=proposal_id)
            return {"reply": reply, "messages": store.list_messages(user["email"])}
        store.add_message(user["email"], "agent", reply, kind="chat")
        return {"reply": reply, "messages": store.list_messages(user["email"])}

    if _wants_escalation_mail(text):
        if proposal and proposal["status"] == "pending" and _is_email(proposal):
            return _applied_reply(pipeline, user, proposal["id"])
        if proposal and proposal["status"] == "pending":
            pipeline.reject(proposal["id"], user["email"])
        if user["role"] not in {"admin", "pm"}:
            reply = f"Only a project manager can send that email. You are signed in as {user['email']}."
            store.add_message(user["email"], "agent", reply, kind="chat")
            return {"reply": reply, "messages": store.list_messages(user["email"])}
        problems = _read_blockers(pipeline, boards)
        if problems is None:
            reply = "I could not read the Taiga comments just now."
            proposal_id = None
        elif not problems:
            reply = "I read the comments on the stories and subtasks. None of them describe a problem that is still stopping the work, so I did not prepare an email."
            proposal_id = None
        else:
            reply, proposal_id = _stopped_reply(user, problems)
        store.add_message(user["email"], "agent", reply, kind="chat", proposal_id=proposal_id)
        return {"reply": reply, "messages": store.list_messages(user["email"])}

    history = store.list_messages(user["email"])[-8:]
    try:
        llm = pipeline.services.llm()
        model = llm.with_structured_output(ChatTurn, method="function_calling")
        prior = "\n".join(f"{item['speaker']}: {item['body'][:500]}" for item in history)
        turn = model.invoke(
            [
                (
                    "system",
                    "You are the project assistant. The context is the whole Taiga project: people, the sprint, "
                    "epics, issues, user stories, subtasks, and every comment in the order it was written. "
                    "Answer any question from that. Do not invent tasks or people. task_id must be the id= value, never the # number. "
                    "When asked about blockers, ignore status completely. Use only comments. "
                    "People will not write the word blocker. 'User is experiencing issues with the package' is a blocker. "
                    "A later comment that the problem is solved, finished, or fixed means it is no longer a blocker. "
                    "If they ask for a new project, return no actions. A project is not a task on an existing board. "
                    "When the person reports progress or a blocker, propose the matching Taiga action "
                    "with a real project_id and task_id from the context. Otherwise return no actions. "
                    "If a Taiga change was already suggested, return no actions unless they explicitly ask for that change. "
                    "If they ask to send an email, return no actions. Do not say that you cannot send email. "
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
