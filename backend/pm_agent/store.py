"""Reads and writes for every table. Keeps SQL out of the routes and services."""

from __future__ import annotations

import json

from pm_agent import settings
from pm_agent.db import connect, now_iso, rows, to_dict

# ── settings ──


def get_settings() -> dict:
    with connect() as conn:
        stored = {row["key"]: json.loads(row["value_json"]) for row in conn.execute("SELECT * FROM settings")}
    merged = json.loads(json.dumps(settings.DEFAULT_SETTINGS))
    merged.update({key: value for key, value in stored.items() if key in merged})
    return merged


def save_settings(values: dict) -> dict:
    allowed = set(settings.DEFAULT_SETTINGS)
    with connect() as conn:
        for key, value in values.items():
            if key in allowed:
                conn.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps(value)),
                )
    return get_settings()


# ── activity ──


def log(actor: str, kind: str, message: str, link: str = "") -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO activity (at, actor, kind, message, link) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), actor, kind, message, link),
        )


def recent_activity(limit: int = 20) -> list[dict]:
    with connect() as conn:
        return rows(conn.execute("SELECT * FROM activity ORDER BY id DESC LIMIT ?", (limit,)))


# ── meetings ──


def meeting_exists(external_id: str) -> bool:
    with connect() as conn:
        found = conn.execute("SELECT 1 FROM meetings WHERE external_id = ?", (external_id,)).fetchone()
    return found is not None


def create_meeting(*, source: str, title: str, content: str, meeting_date: str, external_id: str | None = None, created_by: str = "") -> int:
    stamp = now_iso()
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO meetings (source, external_id, title, meeting_date, content, status, created_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'new', ?, ?, ?)",
            (source, external_id, title, meeting_date, content, created_by, stamp, stamp),
        )
        return int(cursor.lastrowid)


def update_meeting(meeting_id: int, **fields) -> None:
    if "analysis" in fields:
        fields["analysis_json"] = json.dumps(fields.pop("analysis"))
    fields["updated_at"] = now_iso()
    columns = ", ".join(f"{key} = ?" for key in fields)
    with connect() as conn:
        conn.execute(f"UPDATE meetings SET {columns} WHERE id = ?", (*fields.values(), meeting_id))


def get_meeting(meeting_id: int) -> dict | None:
    with connect() as conn:
        return to_dict(conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone())


def list_meetings(limit: int = 50) -> list[dict]:
    with connect() as conn:
        return rows(
            conn.execute(
                "SELECT id, source, title, meeting_date, status, error, created_at, updated_at "
                "FROM meetings ORDER BY COALESCE(meeting_date, created_at) DESC, id DESC LIMIT ?",
                (limit,),
            )
        )


# ── blockers ──


def create_blocker(*, reporter_email: str, title: str, description: str, severity: str, task_id: int | None, task_label: str, needs: str) -> int:
    stamp = now_iso()
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO blockers (reporter_email, reporter_name, title, description, task_id, task_label, severity, needs, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'analyzing', ?, ?)",
            (
                settings.normalize_email(reporter_email),
                settings.display_name(reporter_email),
                title,
                description,
                task_id,
                task_label,
                severity,
                needs,
                stamp,
                stamp,
            ),
        )
        return int(cursor.lastrowid)


def update_blocker(blocker_id: int, **fields) -> None:
    if "analysis" in fields:
        fields["analysis_json"] = json.dumps(fields.pop("analysis"))
    fields["updated_at"] = now_iso()
    columns = ", ".join(f"{key} = ?" for key in fields)
    with connect() as conn:
        conn.execute(f"UPDATE blockers SET {columns} WHERE id = ?", (*fields.values(), blocker_id))


def get_blocker(blocker_id: int) -> dict | None:
    with connect() as conn:
        return to_dict(conn.execute("SELECT * FROM blockers WHERE id = ?", (blocker_id,)).fetchone())


def list_blockers(*, open_only: bool = False, limit: int = 100) -> list[dict]:
    query = "SELECT * FROM blockers"
    if open_only:
        query += " WHERE status != 'resolved'"
    query += " ORDER BY id DESC LIMIT ?"
    with connect() as conn:
        return rows(conn.execute(query, (limit,)))


# ── proposals and actions ──


def create_proposal(*, kind: str, summary: str, actions: list[dict], meeting_id: int | None = None, blocker_id: int | None = None) -> int:
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO proposals (kind, meeting_id, blocker_id, summary, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (kind, meeting_id, blocker_id, summary, now_iso()),
        )
        proposal_id = int(cursor.lastrowid)
        for position, action in enumerate(actions):
            conn.execute(
                "INSERT INTO actions (proposal_id, position, type, payload_json, rationale) VALUES (?, ?, ?, ?, ?)",
                (proposal_id, position, action["type"], json.dumps(action["payload"]), action.get("rationale", "")),
            )
    return proposal_id


def get_proposal(proposal_id: int) -> dict | None:
    with connect() as conn:
        proposal = to_dict(conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone())
        if proposal is None:
            return None
        proposal["actions"] = rows(
            conn.execute("SELECT * FROM actions WHERE proposal_id = ? ORDER BY position", (proposal_id,))
        )
    return _with_source(proposal)


def list_proposals(status: str | None = None, limit: int = 50) -> list[dict]:
    query = "SELECT * FROM proposals"
    params: list = []
    if status:
        query += " WHERE status = ?"
        params.append(status)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        found = rows(conn.execute(query, params))
        for proposal in found:
            proposal["actions"] = rows(
                conn.execute("SELECT * FROM actions WHERE proposal_id = ? ORDER BY position", (proposal["id"],))
            )
    return [_with_source(proposal) for proposal in found]


def proposal_for(*, meeting_id: int | None = None, blocker_id: int | None = None) -> dict | None:
    column, value = ("meeting_id", meeting_id) if meeting_id is not None else ("blocker_id", blocker_id)
    with connect() as conn:
        found = conn.execute(
            f"SELECT id FROM proposals WHERE {column} = ? ORDER BY id DESC LIMIT 1", (value,)
        ).fetchone()
    return get_proposal(found["id"]) if found else None


def _with_source(proposal: dict) -> dict:
    if proposal.get("meeting_id"):
        meeting = get_meeting(proposal["meeting_id"]) or {}
        proposal["source"] = {
            "type": "meeting",
            "id": meeting.get("id"),
            "title": meeting.get("title"),
            "date": meeting.get("meeting_date"),
        }
    elif proposal.get("blocker_id"):
        blocker = get_blocker(proposal["blocker_id"]) or {}
        proposal["source"] = {
            "type": "blocker",
            "id": blocker.get("id"),
            "title": blocker.get("title"),
            "reporter": blocker.get("reporter_name"),
            "severity": blocker.get("severity"),
        }
    return proposal


def update_action(action_id: int, **fields) -> None:
    for key in ("payload", "result"):
        if key in fields:
            fields[f"{key}_json"] = json.dumps(fields.pop(key))
    columns = ", ".join(f"{key} = ?" for key in fields)
    with connect() as conn:
        conn.execute(f"UPDATE actions SET {columns} WHERE id = ?", (*fields.values(), action_id))


def get_action(action_id: int) -> dict | None:
    with connect() as conn:
        return to_dict(conn.execute("SELECT * FROM actions WHERE id = ?", (action_id,)).fetchone())


def update_proposal(proposal_id: int, **fields) -> None:
    columns = ", ".join(f"{key} = ?" for key in fields)
    with connect() as conn:
        conn.execute(f"UPDATE proposals SET {columns} WHERE id = ?", (*fields.values(), proposal_id))


def pending_count() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0])
