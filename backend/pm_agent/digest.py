"""Scheduled morning mail: one per developer, and one summary for the project and account managers."""

from __future__ import annotations

import sys
import urllib.parse
from datetime import date, datetime, timedelta
from html import escape

from pydantic import BaseModel, Field

from pm_agent import settings, store
from pm_agent.access import visible_project_ids

DONE = {"done", "closed", "archived"}

RED = "#b42318"
AMBER = "#b54708"
GREEN = "#067647"
GREY = "#667085"


class IssueRead(BaseModel):
    keys: list[str] = Field(
        default_factory=list,
        description="The keys of comments that describe a problem: someone is stuck, waiting, missing access, or something does not work.",
    )


# ── reading the boards ──


def _today() -> date:
    return datetime.now(settings.TIMEZONE).date()


def last_working_day(today: date) -> date:
    day = today - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _comment_day(comment: dict) -> date | None:
    raw = (comment or {}).get("at") or ""
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None
    if moment.tzinfo is None:
        return moment.date()
    return moment.astimezone(settings.TIMEZONE).date()


def _all_boards(pipeline) -> dict[int, dict]:
    """Every active project once, with comments, so each mail does not read Taiga again."""
    from pm_agent.chat import _attach_comments

    try:
        pipeline.sync_projects()
    except Exception:
        pass
    boards: dict[int, dict] = {}
    for project in store.list_projects(active_only=True):
        try:
            boards[project["id"]] = pipeline.board(project["id"])
        except Exception as exc:
            sys.stderr.write(f"Mail: could not read {project['name']}: {exc}\n")
    _attach_comments(pipeline, list(boards.values()))
    return boards


def _link(board: dict, kind: str, ref) -> str:
    project = store.get_project(board.get("project_id")) or {}
    slug = project.get("slug") or ""
    if not slug or not ref or not settings.TAIGA_URL:
        return ""
    return f"{settings.TAIGA_URL}/project/{slug}/{'us' if kind == 'story' else 'task'}/{ref}"


def _items(board: dict) -> list[dict]:
    """Open work on a board. On a Kanban board the card is the story, so a story with no task counts too."""
    found = []
    tasks = board.get("open_tasks") or []
    linked = {task.get("user_story") for task in tasks if task.get("user_story")}
    for task in tasks:
        found.append({**task, "kind": "task", "url": _link(board, "task", task.get("ref"))})
    for story in board.get("stories") or []:
        if story.get("id") in linked or (story.get("status") or "").casefold() in DONE:
            continue
        found.append({**story, "kind": "story", "url": _link(board, "story", story.get("ref"))})
    return found


def _same_person(assignee: str, name: str) -> bool:
    a, n = (assignee or "").casefold(), (name or "").casefold()
    return bool(a and n and (a == n or n in a or a in n))


def _deadline(item: dict, today: date) -> tuple[str, str, int]:
    """Label, colour, and a sort weight. Lower weight is more urgent."""
    raw = item.get("due_date") or ""
    try:
        due = date.fromisoformat(raw[:10]) if raw else None
    except ValueError:
        due = None
    if due is None:
        return "No due date", GREY, 999
    days = (due - today).days
    if days < 0:
        return f"Overdue by {-days} day{'s' if days != -1 else ''} ({due:%d %b})", RED, days
    if days == 0:
        return "Due today", RED, 0
    if days == 1:
        return f"Due tomorrow ({due:%d %b})", AMBER, 1
    if days <= settings.DEADLINE_DAYS:
        return f"Due in {days} days ({due:%d %b})", AMBER, days
    return f"Due {due:%d %b}", GREY, days


def _close(item: dict, today: date) -> bool:
    return _deadline(item, today)[2] <= settings.DEADLINE_DAYS


def _yesterday(item: dict, day: date) -> list[dict]:
    return [dict(c) for c in item.get("comments") or [] if isinstance(c, dict) and _comment_day(c) == day and (c.get("text") or "").strip()]


def _problem_keys(pipeline, entries: dict[str, dict]) -> set[str] | None:
    """The model decides which comments describe a problem. People do not write the word blocker."""
    if not entries:
        return set()
    lines = "\n".join(f"{key}: {entry.get('by') or 'someone'}: {(entry.get('text') or '')[:300]}" for key, entry in entries.items())
    try:
        model = pipeline.services.llm().with_structured_output(IssueRead, method="function_calling")
        found = model.invoke(
            [
                (
                    "system",
                    "Each line is a key, the author, and a comment written on a task yesterday. "
                    "Return the keys of comments that describe a problem: someone is having trouble, is waiting, is missing access, "
                    "or something is not working. 'User is experiencing issues with the package' is a problem. "
                    "Progress updates, questions without a problem, and comments saying something is fixed are not problems.",
                ),
                ("human", lines[:20000]),
            ]
        )
        return {key for key in found.keys if key in entries}
    except Exception:
        return None


def _annotate(pipeline, items: list[dict], day: date) -> None:
    """Attach yesterday's comments to each item and mark the ones that describe a problem."""
    entries: dict[str, dict] = {}
    for index, item in enumerate(items):
        item["yesterday"] = _yesterday(item, day)
        for position, comment in enumerate(item["yesterday"]):
            entries[f"c{index}_{position}"] = comment
    flagged = _problem_keys(pipeline, entries)
    for index, item in enumerate(items):
        for position, comment in enumerate(item["yesterday"]):
            comment["problem"] = flagged is not None and f"c{index}_{position}" in flagged


def _chat_link(email: str) -> str:
    base = settings.PUBLIC_URL or f"http://localhost:{settings.PORT}"
    return f"{base}/auth/login?" + urllib.parse.urlencode({"login_hint": email, "next": "/"})


# ── HTML pieces ──


def _page(title: str, intro: str, body: str, footer: str) -> str:
    return (
        "<!doctype html><html><body style=\"margin:0;padding:0;background:#f2f4f7;\">"
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"background:#f2f4f7;padding:24px 0;\"><tr><td align=\"center\">"
        "<table role=\"presentation\" width=\"680\" cellpadding=\"0\" cellspacing=\"0\" style=\"max-width:680px;width:100%;background:#ffffff;"
        "border-radius:10px;overflow:hidden;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#101828;font-size:14px;line-height:1.5;\">"
        f"<tr><td style=\"background:#1d4ed8;color:#ffffff;padding:20px 28px;\"><div style=\"font-size:12px;opacity:.85;\">PM Agent</div>"
        f"<div style=\"font-size:20px;font-weight:600;\">{escape(title)}</div></td></tr>"
        f"<tr><td style=\"padding:24px 28px 8px;\">{intro}</td></tr>"
        f"<tr><td style=\"padding:0 28px 8px;\">{body}</td></tr>"
        f"<tr><td style=\"padding:16px 28px 28px;color:{GREY};font-size:12px;border-top:1px solid #eaecf0;\">{footer}</td></tr>"
        "</table></td></tr></table></body></html>"
    )


def _heading(text: str) -> str:
    return f"<h3 style=\"margin:24px 0 8px;font-size:16px;color:#101828;\">{escape(text)}</h3>"


def _tiles(tiles: list[tuple[str, int | str, str]]) -> str:
    cells = "".join(
        f"<td style=\"padding:12px;border:1px solid #eaecf0;border-radius:8px;text-align:center;width:{100 // max(len(tiles), 1)}%;\">"
        f"<div style=\"font-size:22px;font-weight:700;color:{colour};\">{escape(str(value))}</div>"
        f"<div style=\"font-size:12px;color:{GREY};\">{escape(label)}</div></td>"
        for label, value, colour in tiles
    )
    return f"<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"6\"><tr>{cells}</tr></table>"


def _badge(text: str, colour: str) -> str:
    return (
        f"<span style=\"display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;"
        f"border:1px solid {colour};color:{colour};white-space:nowrap;\">{escape(text)}</span>"
    )


def _task_cell(item: dict) -> str:
    label = f"#{item.get('ref')} {item.get('subject') or ''}"
    kind = "Story" if item.get("kind") == "story" else "Task"
    title = f"<a href=\"{escape(item['url'])}\" style=\"color:#1d4ed8;text-decoration:none;font-weight:600;\">{escape(label)}</a>" if item.get("url") else f"<strong>{escape(label)}</strong>"
    return f"{title}<div style=\"font-size:12px;color:{GREY};\">{kind}</div>"


def _yesterday_cell(item: dict) -> str:
    notes = item.get("yesterday") or []
    if not notes:
        return f"<span style=\"color:{GREY};\">No comments</span>"
    parts = []
    for note in notes[:3]:
        colour = RED if note.get("problem") else "#344054"
        tag = f"<strong style=\"color:{RED};\">Issue: </strong>" if note.get("problem") else ""
        parts.append(
            f"<div style=\"margin-bottom:4px;color:{colour};\">{tag}&ldquo;{escape((note.get('text') or '')[:220])}&rdquo;"
            f"<div style=\"font-size:12px;color:{GREY};\">{escape(note.get('by') or 'someone')}</div></div>"
        )
    return "".join(parts)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    head = "".join(
        f"<th align=\"left\" style=\"padding:8px 10px;background:#f9fafb;border-bottom:1px solid #eaecf0;font-size:12px;color:{GREY};font-weight:600;\">{escape(h)}</th>"
        for h in headers
    )
    body = "".join(
        "<tr>" + "".join(f"<td valign=\"top\" style=\"padding:10px;border-bottom:1px solid #eaecf0;\">{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (
        "<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" "
        f"style=\"border:1px solid #eaecf0;border-radius:8px;border-collapse:separate;overflow:hidden;\"><tr>{head}</tr>{body}</table>"
    )


def _button(url: str, label: str) -> str:
    return (
        f"<a href=\"{escape(url)}\" style=\"display:inline-block;background:#1d4ed8;color:#ffffff;text-decoration:none;"
        f"padding:10px 18px;border-radius:8px;font-weight:600;\">{escape(label)}</a>"
    )


def _sprint_line(board: dict) -> str:
    sprint = board.get("sprint") or {}
    if not sprint:
        return ""
    parts = [sprint.get("name") or "Current sprint"]
    if sprint.get("day") and sprint.get("total_days"):
        parts.append(f"day {sprint['day']} of {sprint['total_days']}")
    if sprint.get("tasks_total"):
        parts.append(f"{sprint.get('tasks_done', 0)} of {sprint['tasks_total']} tasks done")
    return ", ".join(parts)


# ── developer mail ──


def developer_mail(pipeline, person: dict, boards: dict[int, dict] | None = None) -> dict | None:
    boards = boards if boards is not None else _all_boards(pipeline)
    today = _today()
    day = last_working_day(today)
    user = {"email": person["email"], "name": person["name"], "role": person.get("role") or "developer"}
    try:
        taiga = pipeline.services.taiga()
    except Exception:
        taiga = None
    ids = [pid for pid in visible_project_ids(user, taiga) if pid in boards]
    first = (person.get("name") or "there").split()[0]

    sections: list[tuple[dict, list[dict]]] = []
    for pid in ids:
        board = boards[pid]
        mine = [item for item in _items(board) if _same_person(item.get("assignee") or "", person["name"])]
        mine.sort(key=lambda item: (_deadline(item, today)[2], -(item.get("id") or 0)))
        sections.append((board, mine))
    every = [item for _, items in sections for item in items]
    _annotate(pipeline, every, day)

    pending = len(every)
    close = [item for item in every if _close(item, today)]
    issues = [item for item in every if any(note.get("problem") for note in item.get("yesterday") or [])]
    link = _chat_link(person["email"])

    intro = (
        f"<p style=\"margin:0 0 12px;font-size:16px;\">Good morning, {escape(first)}.</p>"
        f"<p style=\"margin:0 0 16px;\">Here is your work for {today:%A, %d %B}. Yesterday means {day:%A, %d %B}.</p>"
        + _tiles(
            [
                ("Pending tasks", pending, "#101828"),
                ("Close deadlines", len(close), AMBER if close else GREEN),
                ("Issues yesterday", len(issues), RED if issues else GREEN),
            ]
        )
    )
    body = ""
    if close:
        body += _heading("Close deadlines")
        body += "<ul style=\"margin:0;padding-left:18px;\">" + "".join(
            f"<li style=\"margin-bottom:4px;\">{_badge(_deadline(item, today)[0], _deadline(item, today)[1])} "
            f"#{item.get('ref')} {escape(item.get('subject') or '')}</li>"
            for item in close
        ) + "</ul>"
    for board, items in sections:
        body += _heading(board.get("name") or "Project")
        line = _sprint_line(board)
        if line:
            body += f"<div style=\"color:{GREY};margin:-4px 0 8px;font-size:12px;\">{escape(line)}</div>"
        if not items:
            body += f"<p style=\"color:{GREY};margin:0;\">Nothing is assigned to you on this project.</p>"
            continue
        rows = [
            [
                _task_cell(item),
                _badge(item.get("status") or "No status", "#344054"),
                _badge(*_deadline(item, today)[:2]),
                _yesterday_cell(item),
            ]
            for item in items
        ]
        body += _table(["Task", "Current status", "Deadline", "Yesterday"], rows)
    if not sections:
        body += "<p>You are not a member of a Taiga project yet.</p>"
    body += (
        "<div style=\"margin:24px 0 8px;padding:16px;background:#eff4ff;border-radius:8px;\">"
        "<div style=\"font-weight:600;margin-bottom:4px;\">Tell PM Agent what you will do today</div>"
        f"<div style=\"margin-bottom:12px;color:#344054;\">Reply in your chat: what moved, what you will do today, and anything that is stopping you.</div>"
        f"{_button(link, 'Open my PM Agent chat')}"
        f"<div style=\"font-size:12px;color:{GREY};margin-top:8px;\">Sign in with {escape(person['email'])}.</div></div>"
    )
    footer = f"Sent by PM Agent from {escape(settings.AGENT_EMAIL)} every working day. Task details come from Taiga."

    text = [f"Good morning, {first}.", "", f"Your work for {today:%A, %d %B}.", f"Pending tasks: {pending}. Close deadlines: {len(close)}. Issues yesterday: {len(issues)}.", ""]
    for board, items in sections:
        text.append(board.get("name") or "Project")
        if not items:
            text.append("  Nothing is assigned to you.")
        for item in items:
            text.append(f"  #{item.get('ref')} {item.get('subject')}")
            text.append(f"    Status: {item.get('status') or 'No status'}. {_deadline(item, today)[0]}.")
            for note in item.get("yesterday") or []:
                label = "Issue" if note.get("problem") else "Note"
                text.append(f"    {label} yesterday, {note.get('by')}: {note.get('text')}")
            if item.get("url"):
                text.append(f"    {item['url']}")
        text.append("")
    text += [f"Open your PM Agent chat: {link}", f"Sign in with {person['email']}."]

    return {
        "to": [person["email"]],
        "subject": f"Your tasks for {today:%a %d %b}: {pending} pending" + (f", {len(close)} due soon" if close else ""),
        "html": _page("Your morning task update", intro, body, footer),
        "text": "\n".join(text),
        "from": settings.AGENT_EMAIL,
    }


def _developers() -> list[dict]:
    manager_mail = settings.normalize_email(store.get_settings().get("am_email") or "")
    return [
        person
        for person in store.list_users()
        if person.get("active") and person["role"] == "developer" and person["email"] != manager_mail
    ]


def send_developer_mails(pipeline, *, force: bool = False) -> list[str]:
    today = _today().isoformat()
    boards = _all_boards(pipeline)
    gmail = pipeline.services.gmail()
    sent = []
    for person in _developers():
        if not force and store.mail_sent("developer", person["email"], today):
            continue
        try:
            mail = developer_mail(pipeline, person, boards)
            if mail is None:
                continue
            _send(gmail, mail)
            store.record_mail("developer", person["email"], today)
            sent.append(person["email"])
        except Exception as exc:
            sys.stderr.write(f"Developer mail to {person['email']} failed: {exc}\n")
    if sent:
        store.log("scheduler", "mail", f"Morning task mail sent to {len(sent)} developers")
    return sent


# ── manager mail ──


def _recipients() -> list[str]:
    found = [person["email"] for person in store.list_users() if person.get("active") and person["role"] in {"pm", "am"}]
    manager = settings.normalize_email(store.get_settings().get("am_email") or "")
    if manager:
        found.append(manager)
    return sorted(set(found))


def manager_mail(pipeline, *, recipient: dict | None = None, boards: dict[int, dict] | None = None) -> dict | None:
    from pm_agent.chat import _pretty_problem, _read_blockers

    boards = boards if boards is not None else _all_boards(pipeline)
    today = _today()
    day = last_working_day(today)
    ordered = sorted(boards.values(), key=lambda board: (board.get("name") or "").casefold())

    work: list[tuple[dict, dict]] = []
    for board in ordered:
        for item in _items(board):
            work.append((board, item))
    _annotate(pipeline, [item for _, item in work], day)

    stopped = _read_blockers(pipeline, ordered) or []
    overdue = [pair for pair in work if _deadline(pair[1], today)[2] < 0]
    close = [pair for pair in work if 0 <= _deadline(pair[1], today)[2] <= settings.DEADLINE_DAYS]

    people: dict[str, list[tuple[dict, dict]]] = {}
    for board, item in work:
        people.setdefault(item.get("assignee") or "Unassigned", []).append((board, item))

    intro = (
        "<p style=\"margin:0 0 12px;font-size:16px;\">Good morning.</p>"
        f"<p style=\"margin:0 0 16px;\">This is where every project stands on {today:%A, %d %B}. "
        f"Comments are from {day:%A, %d %B}.</p>"
        + _tiles(
            [
                ("Projects", len(ordered), "#101828"),
                ("Open tasks", len(work), "#101828"),
                ("Stopped", len(stopped), RED if stopped else GREEN),
                ("Overdue", len(overdue), RED if overdue else GREEN),
                ("Due soon", len(close), AMBER if close else GREEN),
            ]
        )
    )

    def home(line: str) -> str:
        """The longest project name in the line, so 'PM agent' does not claim a 'PM Agent kanban check' blocker."""
        names = [board.get("name") or "" for board in ordered if (board.get("name") or "") and (board.get("name") or "").casefold() in line.casefold()]
        return max(names, key=len) if names else ""

    homes = [home(line) for line in stopped]
    body = _heading("Project summary")
    rows = []
    for board in ordered:
        items = [item for b, item in work if b is board]
        name = board.get("name") or "Project"
        stuck = [line for line, where in zip(stopped, homes) if where == name]
        late = [item for item in items if _deadline(item, today)[2] < 0]
        soon = [item for item in items if 0 <= _deadline(item, today)[2] <= settings.DEADLINE_DAYS]
        people_here = sorted({item.get("assignee") for item in items if item.get("assignee")})
        if stuck or late:
            health = _badge("Needs attention", RED)
        elif soon:
            health = _badge("Watch deadlines", AMBER)
        else:
            health = _badge("On track", GREEN)
        detail = f"{len(items)} open, {len(stuck)} stopped, {len(late)} overdue, {len(soon)} due soon"
        sprint = _sprint_line(board)
        rows.append(
            [
                f"<strong>{escape(name)}</strong>" + (f"<div style=\"font-size:12px;color:{GREY};\">{escape(sprint)}</div>" if sprint else ""),
                health,
                escape(detail),
                escape(", ".join(people_here) or "Nobody assigned"),
            ]
        )
    body += _table(["Project", "Health", "Open work", "People"], rows) if rows else "<p>No projects.</p>"

    body += _heading("Blockers")
    if stopped:
        body += "".join(
            f"<div style=\"border-left:3px solid {RED};padding:8px 12px;margin-bottom:8px;background:#fef3f2;\">"
            f"{escape(_pretty_problem(line)).replace(chr(10), '<br>')}</div>"
            for line in stopped[:15]
        )
    else:
        body += f"<p style=\"color:{GREEN};margin:0;\">No comment describes work that is stopped.</p>"

    body += _heading("Each person")
    for person, pairs in sorted(people.items(), key=lambda entry: (entry[0] == "Unassigned", entry[0].casefold())):
        pairs.sort(key=lambda pair: (_deadline(pair[1], today)[2], (pair[0].get("name") or "")))
        flagged = sum(1 for _, item in pairs if any(note.get("problem") for note in item.get("yesterday") or []))
        summary = f"{len(pairs)} open" + (f", {flagged} with an issue yesterday" if flagged else "")
        body += (
            f"<div style=\"margin:16px 0 6px;\"><strong style=\"font-size:15px;\">{escape(person)}</strong> "
            f"<span style=\"color:{GREY};\">· {escape(summary)}</span></div>"
        )
        body += _table(
            ["Project", "Task", "Status", "Deadline", "Yesterday"],
            [
                [
                    escape(board.get("name") or ""),
                    _task_cell(item),
                    _badge(item.get("status") or "No status", "#344054"),
                    _badge(*_deadline(item, today)[:2]),
                    _yesterday_cell(item),
                ]
                for board, item in pairs
            ],
        )

    link = settings.PUBLIC_URL or f"http://localhost:{settings.PORT}"
    body += f"<div style=\"margin:24px 0 8px;\">{_button(link, 'Open PM Agent')}</div>"
    footer = f"Sent by PM Agent from {escape(settings.ADMIN_EMAIL)} every working day. Blockers are read from Taiga comments."

    text = [f"Project status for {today:%A, %d %B}", "", f"{len(ordered)} projects, {len(work)} open tasks, {len(stopped)} stopped, {len(overdue)} overdue, {len(close)} due soon.", ""]
    text.append("Blockers")
    text += [f"  {_pretty_problem(line)}".replace("\n", "\n  ") for line in stopped] or ["  None."]
    text.append("")
    for person, pairs in people.items():
        text.append(person)
        for board, item in pairs:
            text.append(f"  {board.get('name')}: #{item.get('ref')} {item.get('subject')} - {item.get('status') or 'No status'}, {_deadline(item, today)[0]}")
        text.append("")

    to = [recipient["email"]] if recipient else _recipients()
    if not to:
        return None
    return {
        "to": to,
        "subject": f"Project status {today:%a %d %b}: {len(stopped)} stopped, {len(overdue)} overdue, {len(work)} open",
        "html": _page("Daily project status", intro, body, footer),
        "text": "\n".join(text),
        "from": settings.ADMIN_EMAIL,
    }


def send_manager_mail(pipeline, *, force: bool = False) -> list[str]:
    today = _today().isoformat()
    if not force and store.mail_sent("manager", "all", today):
        return []
    mail = manager_mail(pipeline)
    if mail is None:
        return []
    _send(pipeline.services.gmail(), mail)
    store.record_mail("manager", "all", today)
    store.log("scheduler", "mail", f"Project status mail sent to {', '.join(mail['to'])}")
    return mail["to"]


def _send(gmail, mail: dict) -> dict:
    return gmail.send(mail["to"], mail["subject"], mail["text"], html=mail["html"], sender=mail["from"])
