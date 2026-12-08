"""Pure rules for the four PM skills. No network, no LangGraph."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pm_agent.config import (
    AM_NAME,
    BURNDOWN_THRESHOLD_DEFAULT,
    DONE_STATUSES,
    IST_NAME,
    NUDGE_SKIP_STATUSES,
    PROJECT_NAME,
    STALE_HOURS_DEFAULT,
    first_name,
)

IST = ZoneInfo(IST_NAME)


def now_ist() -> datetime:
    return datetime.now(IST)


def as_ist(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=IST)
    return moment.astimezone(IST)


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text[:10] if fmt == "%Y-%m-%d" else text, fmt).date()
        except ValueError:
            continue
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def is_weekend(day: date) -> bool:
    return day.weekday() >= 5


def config_pairs(rows: list[list]) -> list[tuple[str, str]]:
    pairs = []
    for row in rows[1:]:
        if not row or not str(row[0]).strip():
            continue
        key = str(row[0]).strip()
        value = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
        pairs.append((key, value))
    return pairs


def config_number(pairs: list[tuple[str, str]], needles: tuple[str, ...], default: float) -> float:
    for key, value in pairs:
        haystack = key.casefold()
        if any(needle in haystack for needle in needles):
            match = re.search(r"\d+(?:\.\d+)?", value)
            if match:
                return float(match.group())
    return default


def is_holiday(pairs: list[tuple[str, str]], day: date) -> bool:
    iso = day.isoformat()
    for key, value in pairs:
        if "holiday" not in key.casefold() and "holiday" not in value.casefold():
            continue
        blob = f"{key} {value}"
        if iso in blob:
            return True
        for token in re.findall(r"\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{4}", blob):
            parsed = parse_date(token)
            if parsed == day:
                return True
    return False


def pad_row(row: list, width: int) -> list[str]:
    values = ["" if cell is None else str(cell) for cell in row]
    if len(values) < width:
        values.extend([""] * (width - len(values)))
    return values


def find_tracker_row(rows: list[list], day: str, name: str) -> int | None:
    """Return the 1-based sheet row for this person on this date, if present."""
    target = name.casefold().strip()
    for index, row in enumerate(rows[1:], start=2):
        padded = pad_row(row, 2)
        if padded[0].strip() == day and padded[1].strip().casefold() == target:
            return index
    return None


def status_of(row: list) -> str:
    padded = pad_row(row, 8)
    return padded[7].strip()


def is_nonresponse(status: str) -> bool:
    text = status.strip().casefold()
    return text.startswith("missing") or text.startswith("reminded")


def consecutive_nonresponse(rows: list[list], name: str, today: date, today_status: str | None = None) -> int:
    """Count the latest streak of Missing/Reminded entries inside the last 5 logged days."""
    target = name.casefold().strip()
    by_date: dict[str, str] = {}
    for row in rows[1:]:
        padded = pad_row(row, 8)
        if padded[1].strip().casefold() != target:
            continue
        if padded[0].strip():
            by_date[padded[0].strip()] = padded[7].strip()
    if today_status is not None:
        by_date[today.isoformat()] = today_status
    recent = [
        status
        for day, status in sorted(by_date.items())
        if parse_date(day) is not None and parse_date(day) <= today
    ][-5:]
    streak = 0
    for status in reversed(recent):
        if is_nonresponse(status):
            streak += 1
        else:
            break
    return streak


def standup_message(full_name: str, day: date) -> str:
    return (
        f"Hi {first_name(full_name)}! Quick standup for today ({day.isoformat()}).\n\n"
        "1. What did you work on yesterday?\n"
        "2. What are you working on today?\n"
        "3. Any blockers?\n\n"
        "Just reply naturally — no special format needed."
    )


def reminder_message(full_name: str) -> str:
    return (
        f"Hey {first_name(full_name)} — just a quick reminder to drop your standup when you get "
        "a chance. No special format needed, just what you're working on today "
        "and any blockers. Thanks!"
    )


def nudge_message(full_name: str, title: str, status: str, hours: int) -> str:
    return (
        f"Hey {first_name(full_name)} — {title} has been in '{status}' for {hours} hours. "
        "Everything okay? Any blockers I should know about?"
    )


def is_agent_message(text: str) -> bool:
    body = text.strip()
    if "Quick standup for today" in body:
        return True
    if "just a quick reminder to drop your standup" in body:
        return True
    if "Everything okay? Any blockers I should know about?" in body:
        return True
    if "digest sent." in body and "standups." in body:
        return True
    return False


def human_replies(messages: list[dict], sent_at: datetime) -> str:
    """Join teammate replies that arrived after the standup DM."""
    sent = as_ist(sent_at)
    chosen = []
    for message in messages:
        text = (message.get("text") or "").strip()
        if not text or is_agent_message(text):
            continue
        created = parse_dt(message.get("create_time"))
        if created is None or as_ist(created) <= sent:
            continue
        chosen.append((as_ist(created), text))
    chosen.sort(key=lambda item: item[0])
    return "\n".join(text for _, text in chosen).strip()


def heuristic_parse(text: str) -> dict[str, str]:
    """Map a reply onto yesterday/today/blockers without inventing content."""
    buckets = {"yesterday": [], "today": [], "blockers": []}
    current = None
    for line in text.splitlines():
        probe = line.strip()
        low = probe.casefold()
        if not probe:
            if current:
                buckets[current].append("")
            continue
        if low.startswith("1") or low.startswith("yesterday") or "yesterday" in low[:48]:
            current = "yesterday"
        elif low.startswith("2") or low.startswith("today") or low.startswith("working on today"):
            current = "today"
        elif low.startswith("3") or "blocker" in low[:48]:
            current = "blockers"
        if current:
            buckets[current].append(probe)
    if not any(buckets.values()):
        return {"yesterday": "", "today": text.strip(), "blockers": ""}
    return {key: "\n".join(lines).strip() for key, lines in buckets.items()}


def points_of(raw: dict) -> float:
    total = raw.get("total_points")
    if isinstance(total, (int, float)):
        return float(total)
    if isinstance(total, dict):
        score = 0.0
        for value in total.values():
            if isinstance(value, (int, float)):
                score += float(value)
        return score
    return 0.0


def normalize_work_item(raw: dict) -> dict:
    status_info = raw.get("status_extra_info") or {}
    assignee_info = raw.get("assigned_to_extra_info") or {}
    assignee = (
        assignee_info.get("full_name_display")
        or assignee_info.get("full_name")
        or assignee_info.get("username")
        or ""
    )
    modified = parse_dt(raw.get("modified_date") or raw.get("created_date"))
    return {
        "id": raw.get("id"),
        "ref": raw.get("ref"),
        "subject": raw.get("subject") or "",
        "status": status_info.get("name") or "",
        "assignee": assignee,
        "milestone": raw.get("milestone"),
        "modified": modified,
        "points": points_of(raw),
        "version": raw.get("version"),
    }


def active_milestone(milestones: list[dict], today: date) -> dict | None:
    open_dated = []
    for milestone in milestones:
        start = parse_date(milestone.get("estimated_start"))
        end = parse_date(milestone.get("estimated_finish"))
        if milestone.get("closed"):
            continue
        if start and end and start <= today <= end:
            return milestone
        open_dated.append((start or date.min, milestone))
    if not open_dated:
        return None
    open_dated.sort(key=lambda item: item[0], reverse=True)
    return open_dated[0][1]


def sprint_position(milestone: dict, today: date) -> tuple[int, int] | None:
    start = parse_date(milestone.get("estimated_start"))
    end = parse_date(milestone.get("estimated_finish"))
    if not start or not end or end < start:
        return None
    total = (end - start).days + 1
    elapsed = (today - start).days + 1
    elapsed = max(0, min(elapsed, total))
    return elapsed, total


def in_sprint(items: list[dict], milestone_id: int) -> list[dict]:
    return [item for item in items if item.get("milestone") == milestone_id]


def story_points(items: list[dict]) -> tuple[float, float]:
    total = sum(item["points"] for item in items)
    done = sum(item["points"] for item in items if item["status"].casefold() in DONE_STATUSES)
    return done, total


def task_buckets(tasks: list[dict]) -> dict[str, int]:
    counts = {"done": 0, "in_progress": 0, "blocked": 0}
    for task in tasks:
        status = task["status"].casefold()
        if status in DONE_STATUSES:
            counts["done"] += 1
        elif status == "blocked":
            counts["blocked"] += 1
        else:
            counts["in_progress"] += 1
    return counts


def blocked_task_lines(tasks: list[dict]) -> list[str]:
    lines = []
    for task in tasks:
        if task["status"].casefold() != "blocked":
            continue
        who = task["assignee"] or "Unassigned"
        lines.append(f"{task['subject']} — {who}")
    return lines


def reply_still_open(sent_at: datetime, now: datetime, minutes: int | None = None) -> bool:
    """A standup is not Missing until this long after the DM."""
    from pm_agent.config import STANDUP_WAIT_MINUTES

    wait = STANDUP_WAIT_MINUTES if minutes is None else minutes
    return as_ist(now) - as_ist(sent_at) < timedelta(minutes=wait)


def hours_since(modified: datetime | None, now: datetime) -> int | None:
    if modified is None:
        return None
    delta = as_ist(now) - as_ist(modified)
    return int(delta.total_seconds() // 3600)


def select_stale_tasks(
    tasks: list[dict],
    *,
    now: datetime,
    threshold_hours: float,
    nudged_ids: set[int],
) -> list[dict]:
    chosen = []
    for task in tasks:
        if task["status"].casefold() in NUDGE_SKIP_STATUSES:
            continue
        if not task["assignee"]:
            continue
        if task["id"] in nudged_ids:
            continue
        hours = hours_since(task["modified"], now)
        if hours is None or hours < threshold_hours:
            continue
        chosen.append({**task, "hours": hours})
    return chosen


def within_stale_window(moment: datetime) -> bool:
    local = as_ist(moment)
    return 9 <= local.hour <= 17


def _name_list(items: list[str]) -> str:
    names = [item.strip() for item in items if item and item.strip()]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _pct(value: float | None) -> str:
    if value is None:
        return "n/a"
    rounded = round(value, 1)
    if abs(rounded - round(rounded)) < 0.05:
        return str(int(round(rounded)))
    return f"{rounded:.1f}"


def compose_digest(
    *,
    day: date,
    team_size: int,
    responded: list[str],
    missing: list[str],
    pending: list[str] | None = None,
    uncontacted: list[str] | None = None,
    standup_blockers: list[str],
    sprint_name: str | None,
    day_n: int | None,
    total_days: int | None,
    completed_points: float | None,
    total_points: float | None,
    threshold: float,
    task_counts: dict[str, int] | None,
    blocked_tasks: list[str],
    open_blockers: list[str],
    streaks: list[str],
    sprint_unavailable: bool,
) -> dict[str, str | bool]:
    """Build the AM email, the short Chat line, and whether the day is all clear."""
    actual = None
    expected = None
    deviation = None
    if (
        not sprint_unavailable
        and completed_points is not None
        and total_points
        and total_days
        and day_n is not None
    ):
        actual = (completed_points / total_points) * 100
        expected = (day_n / total_days) * 100
        deviation = expected - actual

    blocker_lines = list(open_blockers)
    for line in blocked_tasks:
        if line not in blocker_lines:
            blocker_lines.append(line)
    for line in standup_blockers:
        if line and line not in blocker_lines:
            blocker_lines.append(line)

    pending = pending or []
    uncontacted = uncontacted or []
    behind = deviation is not None and deviation > threshold
    all_clear = (
        not missing
        and not pending
        and not uncontacted
        and not blocker_lines
        and not streaks
        and not sprint_unavailable
        and not behind
        and task_counts is not None
    )

    written = day.strftime("%A") + f", {day.day} " + day.strftime("%B %Y")
    subject = f"{PROJECT_NAME} — daily update, {written}"
    action_yes = not all_clear
    summary = (
        f"{PROJECT_NAME} digest sent. {len(responded)}/{team_size} standups. "
        f"Blockers: {len(blocker_lines)}. Action: {'yes' if action_yes else 'no'}"
    )
    greeting = f"Dear {AM_NAME},"
    close = "Regards,\nPM Agent"

    if all_clear:
        body = (
            f"{greeting}\n\n"
            f"I am writing with the daily update for {PROJECT_NAME} on {written}.\n\n"
            "All clear. Every standup is in, there are no open blockers, and the sprint is within plan. "
            "No action is needed today.\n\n"
            f"{close}"
        )
        return {"subject": subject, "body": body, "summary": summary, "all_clear": True}

    standup_bits = [f"{len(responded)} of {team_size} team members have submitted a standup."]
    if responded:
        standup_bits.append(f"Received from {_name_list(responded)}.")
    if missing:
        standup_bits.append(f"We have not yet heard from {_name_list(missing)}.")
    if pending:
        standup_bits.append(
            f"A standup was requested from {_name_list(pending)}, and their replies are still within the waiting window."
        )
    if uncontacted:
        standup_bits.append(
            f"{_name_list(uncontacted)} could not be contacted, because the Chat app does not yet have a direct message with them."
        )

    if sprint_unavailable or sprint_name is None or day_n is None or total_days is None or actual is None or expected is None:
        sprint_text = "Sprint data is unavailable, so I cannot report a burndown or task counts."
    else:
        counts = task_counts or {"done": 0, "in_progress": 0, "blocked": 0}
        sprint_text = (
            f"{sprint_name} is on day {day_n} of {total_days}. "
            f"Completed work is {_pct(actual)}% against a target of {_pct(expected)}%. "
        )
        if behind:
            sprint_text += (
                f"That is {_pct(deviation)} percentage points behind plan, "
                f"beyond the {_pct(threshold)}% threshold. "
            )
        else:
            sprint_text += "The sprint is within plan. "
        sprint_text += (
            f"Tasks stand at {counts['done']} done, {counts['in_progress']} in progress, "
            f"and {counts['blocked']} blocked."
        )

    if blocker_lines:
        blocker_text = "The open blockers are: " + "; ".join(blocker_lines) + "."
    else:
        blocker_text = "There are no open blockers."

    follow_up = []
    if missing:
        follow_up.append(f"standups still outstanding from {_name_list(missing)}")
    if streaks:
        follow_up.append(f"a three-day missed-standup streak for {_name_list(streaks)}")
    if behind:
        follow_up.append("the sprint is behind plan")
    if blocked_tasks:
        follow_up.append("blocked tasks: " + "; ".join(blocked_tasks))
    if follow_up:
        closing = "Please review the following: " + "; ".join(follow_up) + "."
    elif pending or uncontacted:
        closing = "No further action is needed until the outstanding replies come in."
    else:
        closing = "No further action is needed today."

    body = (
        f"{greeting}\n\n"
        f"I am writing with the daily update for {PROJECT_NAME} on {written}.\n\n"
        f"{' '.join(standup_bits)}\n\n"
        f"{sprint_text}\n\n"
        f"{blocker_text}\n\n"
        f"{closing}\n\n"
        f"{close}"
    )
    words = body.split()
    if len(words) > 500:
        body = " ".join(words[:500])
    return {"subject": subject, "body": body, "summary": summary, "all_clear": False}


def classify_request(text: str) -> str:
    """Route a chat message to a skill. Anything else stays a conversation."""
    raw = text.strip().casefold()
    if raw in {"standup", "collect", "reminder", "digest", "stale"}:
        return raw
    if "collect" in raw and "standup" in raw:
        return "collect"
    digest_phrases = (
        "send the digest",
        "compile the digest",
        "send daily digest",
        "daily digest",
        "update venugopal",
        "send report to am",
        "send report to the am",
        "what's the project status",
        "whats the project status",
        "project status",
    )
    if any(phrase in raw for phrase in digest_phrases):
        return "digest"
    if any(phrase in raw for phrase in ("send mail", "send email", "send an email", "send a mail", "email to", "mail to")):
        return "chat"
    if "stale" in raw or "nudge" in raw:
        return "stale"
    if "reminder" in raw or "nonresponse" in raw or "non-response" in raw:
        return "reminder"
    if "standup" in raw:
        return "standup"
    return "chat"


def match_member_name(assignee: str, members: list[dict]) -> dict | None:
    target = assignee.casefold().strip()
    if not target:
        return None
    for member in members:
        if not member["standup"]:
            continue
        name = member["name"].casefold()
        if target == name or target in name or name in target:
            return member
    return None


def open_blocker_lines(rows: list[list], today: date) -> list[str]:
    lines = []
    for row in rows[1:]:
        padded = pad_row(row, 12)
        status = padded[7].strip().casefold()
        if status != "open":
            continue
        description = padded[3].strip() or "(no description)"
        resolver = padded[6].strip() or "Unassigned"
        hours = padded[11].strip()
        if not hours:
            logged = parse_date(padded[1].strip())
            if logged:
                hours = str(max((today - logged).days, 0) * 24)
            else:
                hours = "?"
        lines.append(f"{description} — {hours}h open — {resolver}")
    return lines


def tracker_snapshot(rows: list[list], day: date) -> dict:
    responded = []
    missing = []
    blockers = []
    iso = day.isoformat()
    for row in rows[1:]:
        padded = pad_row(row, 8)
        if padded[0].strip() != iso:
            continue
        name = padded[1].strip()
        status = padded[7].strip()
        blocker = padded[5].strip()
        if status.casefold().startswith("submitted"):
            responded.append(name)
        elif is_nonresponse(status):
            missing.append(name)
        if blocker and not blocker.casefold().startswith("3-day streak"):
            blockers.append(f"{name}: {blocker}")
    return {"responded": responded, "missing": missing, "blockers": blockers}


def default_threshold(pairs: list[tuple[str, str]]) -> float:
    return config_number(pairs, ("burndown", "deviation"), BURNDOWN_THRESHOLD_DEFAULT)


def default_stale_hours(pairs: list[tuple[str, str]]) -> float:
    return config_number(pairs, ("stale",), STALE_HOURS_DEFAULT)


def dates_back(today: date, days: int) -> list[date]:
    return [today - timedelta(days=offset) for offset in range(days)]
