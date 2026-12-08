"""Standup, collect, reminder, digest, and stale skills for LangGraph nodes."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from pm_agent.config import (
    AM_EMAIL,
    AM_NAME,
    BLOCKER_SHEET_ID,
    CHAT_PUBSUB_SUBSCRIPTION,
    CONFIG_SHEET_ID,
    MEMORY_DIR,
    PROJECT_NAME,
    SHEET_TAB,
    TAIGA_PROJECT_ID,
    TRACKER_HEADERS,
    TRACKER_SHEET_ID,
    am_space_id,
    first_name,
    standup_members,
)
from pm_agent.logic import (
    active_milestone,
    blocked_task_lines,
    compose_digest,
    config_pairs,
    consecutive_nonresponse,
    default_stale_hours,
    default_threshold,
    find_tracker_row,
    heuristic_parse,
    human_replies,
    in_sprint,
    reply_still_open,
    is_holiday,
    is_weekend,
    match_member_name,
    normalize_work_item,
    now_ist,
    nudge_message,
    open_blocker_lines,
    pad_row,
    reminder_message,
    select_stale_tasks,
    sprint_position,
    standup_message,
    story_points,
    task_buckets,
    tracker_snapshot,
    within_stale_window,
)


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def _save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))


def _parse_reply(text: str) -> dict[str, str]:
    try:
        from langchain_openai import ChatOpenAI

        from pm_agent.config import OPENAI_MODEL

        model = ChatOpenAI(model=OPENAI_MODEL, temperature=0)
        prompt = (
            "Extract a standup from the teammate's reply. Use only words they wrote. "
            "If a field was not mentioned, use an empty string. Do not invent work. "
            'Return JSON with keys yesterday, today, blockers.\n\n'
            f"Reply:\n{text}"
        )
        raw = model.invoke(prompt).content
        if isinstance(raw, list):
            raw = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in raw)
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            parsed = json.loads(raw[start : end + 1])
            return {
                "yesterday": str(parsed.get("yesterday") or ""),
                "today": str(parsed.get("today") or ""),
                "blockers": str(parsed.get("blockers") or ""),
            }
    except Exception:
        pass
    return heuristic_parse(text)


def _read_config(sheets) -> list[tuple[str, str]]:
    rows = sheets.get_values(CONFIG_SHEET_ID, SHEET_TAB, "A:B")
    return config_pairs(rows)


def _read_tracker(sheets) -> list[list]:
    return sheets.get_values(TRACKER_SHEET_ID, SHEET_TAB, "A:H")


def _upsert_tracker(sheets, rows: list[list], values: list[str]) -> str:
    day, name = values[0], values[1]
    existing = find_tracker_row(rows, day, name)
    if existing is None:
        sheets.append_values(TRACKER_SHEET_ID, SHEET_TAB, [values])
        rows.append(values)
        return "appended"
    sheets.update_values(TRACKER_SHEET_ID, SHEET_TAB, f"A{existing}:H{existing}", [values])
    rows[existing - 1] = values
    return "updated"


def _space_mismatch(chat, member: dict) -> str:
    """Refuse a send when the Chat space belongs to a different person."""
    lookup = getattr(chat, "human_member_name", None)
    if lookup is None:
        return ""
    try:
        occupant = (lookup(member["space_id"]) or "").strip()
    except Exception as exc:
        return f"could not confirm who is in this chat: {exc}"
    if not occupant:
        return "this chat has no person in it"
    if first_name(occupant).casefold() != first_name(member["name"]).casefold():
        return f"this chat belongs to {occupant}, not {member['name']}"
    return ""


def run_standup(sheets, chat, *, now: datetime | None = None, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR) -> str:
    moment = now or now_ist()
    day = moment.date()
    if not force and is_weekend(day):
        return "Standup skipped: weekend."
    pairs = _read_config(sheets)
    if not force and is_holiday(pairs, day):
        return "Standup skipped: today is listed as a holiday in Project Config."

    state_path = memory_dir / "standup-state.json"
    state = _load_json(state_path)
    sent = state.setdefault(day.isoformat(), {})
    lines = [f"Standup collection for {day.isoformat()}"]
    for member in standup_members():
        if member["name"] in sent and not force:
            lines.append(f"- {member['name']}: already sent today")
            continue
        if not member.get("space_id"):
            lines.append(f"- {member['name']}: no Chat DM. The Chat app is not in a conversation with this person.")
            continue
        mismatch = _space_mismatch(chat, member)
        if mismatch:
            lines.append(f"- {member['name']}: not sent. {mismatch}")
            continue
        text = standup_message(member["name"], day)
        if dry_run:
            lines.append(f"- dry run, would DM {member['name']} ({member['space_id']})")
        else:
            try:
                chat.send(member["space_id"], text)
            except Exception as exc:
                lines.append(f"- {member['name']}: send failed: {exc}")
                continue
            lines.append(f"- DM sent to {member['name']}")
        sent[member["name"]] = moment.isoformat()
    _save_json(state_path, state)
    lines.append(f"{AM_NAME} was not contacted. Replies are logged by the collect step.")
    return "\n".join(lines)


REQUEST_STARTS = (
    "send", "create", "add", "make", "list", "show", "tell", "what", "who", "when", "where",
    "why", "how", "can you", "could you", "please", "run", "check", "find", "update", "email", "mail",
)
GREETINGS = {
    "hi", "hii", "hiii", "hello", "hey", "hey there", "good morning", "good afternoon",
    "good evening", "yo", "sup", "thanks", "thank you", "ok", "okay", "bye",
}


def _inbox_path(memory_dir: Path) -> Path:
    return memory_dir / "chat-inbox.json"


def inbox_reply(member: dict, day, memory_dir: Path = MEMORY_DIR) -> str:
    entry = _load_json(_inbox_path(memory_dir)).get(day.isoformat(), {}).get(member["name"], {})
    return "\n".join(item["text"] for item in entry.get("messages", []) if item.get("text")).strip()


def standup_pending(member: dict, moment: datetime, memory_dir: Path = MEMORY_DIR) -> bool:
    """True when this person was asked today and has not answered through Chat yet."""
    day = moment.date().isoformat()
    if not _load_json(memory_dir / "standup-state.json").get(day, {}).get(member["name"]):
        return False
    entry = _load_json(_inbox_path(memory_dir)).get(day, {}).get(member["name"], {})
    return not entry.get("logged")


def looks_like_request(text: str) -> bool:
    """True when the message is chat with the agent, not a standup answer."""
    probe = " ".join(text.casefold().split())
    if any(word in probe for word in ("yesterday", "today", "blocker", "blocked")):
        return False
    if probe in GREETINGS or probe.rstrip("!.") in GREETINGS:
        return True
    return probe.startswith(REQUEST_STARTS) or probe.endswith("?")


def record_standup_reply(
    sheets,
    member: dict,
    text: str,
    *,
    now: datetime | None = None,
    memory_dir: Path = MEMORY_DIR,
    parse_reply=None,
) -> str:
    """Log a standup the moment it arrives in Chat, so collect does not have to read the DM."""
    moment = now or now_ist()
    day = moment.date().isoformat()
    path = _inbox_path(memory_dir)
    inbox = _load_json(path)
    entry = inbox.setdefault(day, {}).setdefault(member["name"], {"messages": []})
    entry["messages"].append({"text": text.strip(), "at": moment.isoformat()})
    reply = "\n".join(item["text"] for item in entry["messages"] if item.get("text"))
    fields = (parse_reply or _parse_reply)(reply)
    rows = _read_tracker(sheets) or [TRACKER_HEADERS]
    _upsert_tracker(
        sheets,
        rows,
        [
            day,
            member["name"],
            member["role"],
            fields.get("yesterday", ""),
            fields.get("today", ""),
            fields.get("blockers", ""),
            moment.isoformat(timespec="minutes"),
            "Submitted",
        ],
    )
    entry["logged"] = True
    _save_json(path, inbox)
    return fields.get("blockers", "")


def _already_submitted(rows: list[list], day: str, name: str) -> bool:
    index = find_tracker_row(rows, day, name)
    if index is None:
        return False
    return pad_row(rows[index - 1], 8)[7].strip().casefold() == "submitted"


def run_collect(sheets, chat, *, now: datetime | None = None, dry_run: bool = False, memory_dir: Path = MEMORY_DIR, parse_reply=None) -> str:
    moment = now or now_ist()
    day = moment.date()
    parser = parse_reply or _parse_reply
    state = _load_json(memory_dir / "standup-state.json")
    sent = state.get(day.isoformat(), {})
    rows = _read_tracker(sheets)
    if not rows:
        rows = [TRACKER_HEADERS]
    lines = [f"Standup collect for {day.isoformat()}"]
    for member in standup_members():
        sent_at_raw = sent.get(member["name"])
        if not sent_at_raw and not member.get("space_id"):
            lines.append(f"- {member['name']}: no Chat DM, standup was not sent")
            continue
        if sent_at_raw and _already_submitted(rows, day.isoformat(), member["name"]):
            lines.append(f"- {member['name']}: Submitted")
            continue
        reply = inbox_reply(member, day, memory_dir) if sent_at_raw else ""
        if sent_at_raw and not reply and not dry_run:
            try:
                messages = chat.list_messages(member["space_id"])
                reply = human_replies(messages, datetime.fromisoformat(sent_at_raw))
            except Exception as exc:
                if not CHAT_PUBSUB_SUBSCRIPTION:
                    lines.append(f"- {member['name']}: could not read replies: {exc}")
                    continue
                # Chat delivers replies to the agent directly, so an empty inbox means no reply yet.
                reply = ""
        if reply:
            fields = parser(reply)
            action = "would write" if dry_run else _upsert_tracker(
                sheets,
                rows,
                [
                    day.isoformat(),
                    member["name"],
                    member["role"],
                    fields.get("yesterday", ""),
                    fields.get("today", ""),
                    fields.get("blockers", ""),
                    moment.isoformat(timespec="minutes"),
                    "Submitted",
                ],
            )
            lines.append(f"- {member['name']}: {action} Submitted")
        elif sent_at_raw and reply_still_open(datetime.fromisoformat(sent_at_raw), moment):
            lines.append(f"- {member['name']}: waiting for reply")
        else:
            action = "would write" if dry_run else _upsert_tracker(
                sheets,
                rows,
                [
                    day.isoformat(),
                    member["name"],
                    member["role"],
                    "",
                    "",
                    "",
                    "",
                    "Missing",
                ],
            )
            lines.append(f"- {member['name']}: {action} Missing")
    return "\n".join(lines)


def run_reminder(sheets, chat, *, now: datetime | None = None, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR, parse_reply=None) -> str:
    moment = now or now_ist()
    day = moment.date()
    if not force and is_weekend(day):
        return "Reminder skipped: weekend."
    # Refresh the tracker from replies that arrived after the wait window.
    collect_report = run_collect(
        sheets, chat, now=moment, dry_run=dry_run, memory_dir=memory_dir, parse_reply=parse_reply
    )
    rows = _read_tracker(sheets)
    iso = day.isoformat()
    lines = [collect_report, f"Non-response reminders for {iso}"]
    reminded = 0
    for row_index, row in enumerate(rows[1:], start=2):
        padded = pad_row(row, 8)
        if padded[0].strip() != iso or padded[7].strip().casefold() != "missing":
            continue
        name = padded[1].strip()
        member = next((item for item in standup_members() if item["name"].casefold() == name.casefold()), None)
        if member is None or not member.get("space_id"):
            lines.append(f"- {name}: no Chat DM, skipped")
            continue
        mismatch = _space_mismatch(chat, member)
        if mismatch:
            lines.append(f"- {name}: not reminded. {mismatch}")
            continue
        if not dry_run:
            chat.send(member["space_id"], reminder_message(name))
            sheets.update_values(TRACKER_SHEET_ID, SHEET_TAB, f"H{row_index}", [["Reminded"]])
        padded[7] = "Reminded"
        rows[row_index - 1] = padded
        streak = consecutive_nonresponse(rows, name, day, "Reminded")
        note = ""
        if streak >= 3:
            note = " 3-day streak — flag for AM digest"
            blockers = padded[5].strip()
            flagged = (blockers + "\n" if blockers else "") + "3-day streak — flag for AM digest"
            if not dry_run:
                sheets.update_values(TRACKER_SHEET_ID, SHEET_TAB, f"F{row_index}", [[flagged]])
        reminded += 1
        lines.append(f"- reminded {first_name(name)}{note}")
    if reminded == 0:
        lines.append("- nobody with Status Missing today")
    return "\n".join(lines)


def _awaiting_reply(sheets, memory_dir: Path, moment: datetime) -> list[str]:
    """People who were asked and have not replied, still inside the standup wait window."""
    sent = _load_json(memory_dir / "standup-state.json").get(moment.date().isoformat(), {})
    if not sent:
        return []
    replied = {
        name.casefold()
        for name in tracker_snapshot(_read_tracker(sheets), moment.date())["responded"]
    }
    waiting = []
    for member in standup_members():
        raw = sent.get(member["name"])
        if not raw or member["name"].casefold() in replied:
            continue
        if reply_still_open(datetime.fromisoformat(raw), moment):
            waiting.append(member["name"])
    return waiting


def run_digest(sheets, chat, taiga, mail, *, now: datetime | None = None, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR, parse_reply=None) -> str:
    moment = now or now_ist()
    day = moment.date()
    if not force and is_weekend(day):
        return "Digest skipped: weekend. Digests are Monday to Friday only."

    collect_report = run_collect(
        sheets, chat, now=moment, dry_run=dry_run, memory_dir=memory_dir, parse_reply=parse_reply
    )
    if not force:
        waiting = _awaiting_reply(sheets, memory_dir, moment)
        if waiting:
            return (
                f"{collect_report}\n"
                f"Digest held: still waiting on {', '.join(waiting)}. "
                "The mail is drafted after those replies arrive, or once the wait window has passed."
            )
    pairs = _read_config(sheets)
    threshold = default_threshold(pairs)
    tracker = _read_tracker(sheets)
    snapshot = tracker_snapshot(tracker, day)
    members = standup_members()
    roster = {member["name"].casefold() for member in members}
    no_space = {member["name"].casefold() for member in members if not member.get("space_id")}
    responded = [name for name in snapshot["responded"] if name.casefold() in roster and name.casefold() not in no_space]
    pending = _pending_names(memory_dir, moment, {"responded": responded, "missing": []})
    waiting = {name.casefold() for name in pending}
    missing = [
        name
        for name in snapshot["missing"]
        if name.casefold() in roster and name.casefold() not in no_space and name.casefold() not in waiting
    ]
    uncontacted = [member["name"] for member in members if not member.get("space_id")]
    streaks = [
        member["name"]
        for member in members
        if consecutive_nonresponse(tracker, member["name"], day) >= 3
    ]

    sprint_unavailable = False
    sprint_name = None
    day_n = None
    total_days = None
    completed_points = None
    total_points = None
    counts = None
    blocked = []
    try:
        milestones = [normalize_milestone(item) for item in taiga.milestones(TAIGA_PROJECT_ID)]
        milestone = active_milestone(milestones, day)
        tasks = [normalize_work_item(item) for item in taiga.tasks(TAIGA_PROJECT_ID)]
        stories = [normalize_work_item(item) for item in taiga.user_stories(TAIGA_PROJECT_ID)]
        if milestone is None:
            sprint_unavailable = True
        else:
            sprint_name = milestone.get("name") or "Active sprint"
            position = sprint_position(milestone, day)
            if position:
                day_n, total_days = position
            sprint_tasks = in_sprint(tasks, milestone.get("id"))
            sprint_stories = in_sprint(stories, milestone.get("id"))
            point_source = sprint_stories or sprint_tasks
            completed_points, total_points = story_points(point_source)
            counts = task_buckets(sprint_tasks)
            blocked = blocked_task_lines(sprint_tasks)
    except Exception as exc:
        sprint_unavailable = True
        sprint_error = str(exc)
    else:
        sprint_error = ""

    try:
        blocker_rows = sheets.get_values(BLOCKER_SHEET_ID, SHEET_TAB, "A:L")
        open_blockers = open_blocker_lines(blocker_rows, day)
    except Exception as exc:
        open_blockers = [f"Blocker log unavailable: {exc}"]

    digest = compose_digest(
        day=day,
        team_size=len(members),
        responded=responded,
        missing=missing,
        pending=pending,
        uncontacted=uncontacted,
        standup_blockers=snapshot["blockers"],
        sprint_name=sprint_name,
        day_n=day_n,
        total_days=total_days,
        completed_points=completed_points,
        total_points=total_points,
        threshold=threshold,
        task_counts=counts,
        blocked_tasks=blocked,
        open_blockers=open_blockers,
        streaks=streaks,
        sprint_unavailable=sprint_unavailable,
    )
    lines = [collect_report, digest["subject"], digest["body"], "", digest["summary"]]
    if sprint_error:
        lines.append(f"Taiga error: {sprint_error}")
    if dry_run:
        lines.append(f"Dry run: would email {AM_EMAIL} and post to {am_space_id() or 'no Chat DM'}.")
        return "\n".join(lines)
    try:
        mail.send(AM_EMAIL, digest["subject"], digest["body"])
    except Exception as exc:
        lines.append(f"Email failed: {exc}")
        return "\n".join(lines)
    _mark_digest_sent(memory_dir, day)
    am_space = am_space_id()
    if not am_space:
        lines.append(f"Email sent to {AM_EMAIL}. No Chat DM with {AM_NAME}, so no Chat summary was posted.")
        return "\n".join(lines)
    try:
        chat.send(am_space, digest["summary"])
        lines.append(f"Email sent to {AM_EMAIL}. Summary posted to {AM_NAME}.")
    except Exception as exc:
        lines.append(f"Email sent to {AM_EMAIL}. Chat summary failed: {exc}")
    return "\n".join(lines)


def _pending_names(memory_dir: Path, moment: datetime, snapshot: dict) -> list[str]:
    sent = _load_json(memory_dir / "standup-state.json").get(moment.date().isoformat(), {})
    logged = {name.casefold() for name in snapshot["responded"] + snapshot["missing"]}
    pending = []
    for member in standup_members():
        raw = sent.get(member["name"])
        if not raw or member["name"].casefold() in logged:
            continue
        if reply_still_open(datetime.fromisoformat(raw), moment):
            pending.append(member["name"])
    return pending


def _digest_already_sent(memory_dir: Path, day) -> bool:
    state = _load_json(memory_dir / "day-state.json")
    return state.get("digest") == day.isoformat()


def _mark_digest_sent(memory_dir: Path, day) -> None:
    state = _load_json(memory_dir / "day-state.json")
    state["digest"] = day.isoformat()
    _save_json(memory_dir / "day-state.json", state)


def run_day(*, now: datetime | None = None, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR, clients: dict | None = None) -> str:
    """One PM pass: ask for standups, log replies, remind if the hour is up, mail the AM, nudge stale tasks."""
    from pm_agent.clients import build_clients

    moment = now or now_ist()
    bundle = clients or build_clients()
    sheets, chat, taiga, mail = bundle["sheets"], bundle["chat"], bundle["taiga"], bundle["mail"]
    sections = [
        run_standup(sheets, chat, now=moment, dry_run=dry_run, force=force, memory_dir=memory_dir),
        run_collect(sheets, chat, now=moment, dry_run=dry_run, memory_dir=memory_dir),
    ]
    sent = _load_json(memory_dir / "standup-state.json").get(moment.date().isoformat(), {})
    hour_is_up = any(
        not reply_still_open(datetime.fromisoformat(raw), moment) for raw in sent.values()
    )
    if hour_is_up or force:
        sections.append(
            run_reminder(sheets, chat, now=moment, dry_run=dry_run, force=force, memory_dir=memory_dir)
        )
    else:
        sections.append("Reminders held: standup replies are still inside the wait window.")

    if _digest_already_sent(memory_dir, moment.date()) and not force:
        sections.append("Digest already sent today.")
    else:
        digest_report = run_digest(
            sheets, chat, taiga, mail, now=moment, dry_run=dry_run, force=force, memory_dir=memory_dir
        )
        sections.append(digest_report)
        if not dry_run and "Email sent" in digest_report:
            _mark_digest_sent(memory_dir, moment.date())
    sections.append(run_stale(sheets, chat, taiga, now=moment, dry_run=dry_run, force=force, memory_dir=memory_dir))
    return "\n\n".join(sections)


def normalize_milestone(raw: dict) -> dict:
    return {
        "id": raw.get("id"),
        "name": raw.get("name") or "",
        "estimated_start": raw.get("estimated_start"),
        "estimated_finish": raw.get("estimated_finish"),
        "closed": raw.get("closed") or False,
    }


def run_stale(sheets, chat, taiga, *, now: datetime | None = None, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR) -> str:
    moment = now or now_ist()
    day = moment.date()
    if not force and is_weekend(day):
        return "Stale-task nudge skipped: weekend."
    if not force and not within_stale_window(moment):
        return "Stale-task nudge skipped: outside 9:00–18:00 IST."

    pairs = _read_config(sheets)
    threshold = default_stale_hours(pairs)
    log_path = memory_dir / "nudge-log.json"
    log = _load_json(log_path)
    nudged = set(log.get(day.isoformat(), []))

    milestones = [normalize_milestone(item) for item in taiga.milestones(TAIGA_PROJECT_ID)]
    milestone = active_milestone(milestones, day)
    if milestone is None:
        return "Stale-task nudge skipped: no active sprint in Taiga."
    tasks = in_sprint(
        [normalize_work_item(item) for item in taiga.tasks(TAIGA_PROJECT_ID)],
        milestone.get("id"),
    )
    stale = select_stale_tasks(tasks, now=moment, threshold_hours=threshold, nudged_ids=nudged)
    lines = [f"Stale-task nudge for {day.isoformat()} (threshold {threshold:g}h, sprint {milestone.get('name')})"]
    if not stale:
        lines.append("- no stale assigned tasks")
        return "\n".join(lines)

    members = standup_members()
    sent_ids = list(nudged)
    for task in stale:
        member = match_member_name(task["assignee"], members)
        if member is None:
            lines.append(f"- {task['subject']}: assignee '{task['assignee']}' is not on the standup roster")
            continue
        if not member.get("space_id"):
            lines.append(f"- {task['subject']}: {member['name']} has no Chat DM")
            continue
        mismatch = _space_mismatch(chat, member)
        if mismatch:
            lines.append(f"- {task['subject']}: not nudged. {mismatch}")
            continue
        text = nudge_message(member["name"], task["subject"], task["status"], int(task["hours"]))
        comment = f"Stale task nudge sent at {moment.isoformat(timespec='minutes')}"
        if dry_run:
            lines.append(f"- would nudge {first_name(member['name'])} about {task['subject']}")
            continue
        try:
            chat.send(member["space_id"], text)
        except Exception as exc:
            lines.append(f"- {member['name']}: nudge failed: {exc}")
            continue
        taiga.add_task_comment(task["id"], comment)
        sent_ids.append(task["id"])
        lines.append(f"- nudged {first_name(member['name'])} about {task['subject']}")
    log[day.isoformat()] = sent_ids
    _save_json(log_path, log)
    return "\n".join(lines)


def execute(skill: str, *, dry_run: bool = False, force: bool = False, memory_dir: Path = MEMORY_DIR, clients: dict | None = None) -> str:
    from pm_agent.clients import build_clients

    bundle = clients or build_clients()
    sheets = bundle["sheets"]
    chat = bundle["chat"]
    if skill == "standup":
        return run_standup(sheets, chat, dry_run=dry_run, force=force, memory_dir=memory_dir)
    if skill == "collect":
        return run_collect(sheets, chat, dry_run=dry_run, memory_dir=memory_dir)
    if skill == "reminder":
        return run_reminder(sheets, chat, dry_run=dry_run, force=force, memory_dir=memory_dir)
    if skill == "digest":
        return run_digest(
            sheets, chat, bundle["taiga"], bundle["mail"], dry_run=dry_run, force=force, memory_dir=memory_dir
        )
    if skill == "stale":
        return run_stale(
            sheets, chat, bundle["taiga"], dry_run=dry_run, force=force, memory_dir=memory_dir
        )
    if skill == "day":
        return run_day(dry_run=dry_run, force=force, memory_dir=memory_dir, clients=bundle)
    raise ValueError(f"Unknown skill '{skill}'. Expected day, standup, collect, reminder, digest, or stale.")
