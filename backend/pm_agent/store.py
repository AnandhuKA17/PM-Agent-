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


def create_blocker(*, reporter_email: str, title: str, description: str, severity: str, task_id: int | None, task_label: str, needs: str, project_id: int | None = None) -> int:
    stamp = now_iso()
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO blockers (reporter_email, reporter_name, title, description, task_id, task_label, severity, needs, project_id, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'analyzing', ?, ?)",
            (
                settings.normalize_email(reporter_email),
                person_name(reporter_email),
                title,
                description,
                task_id,
                task_label,
                severity,
                needs,
                project_id,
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


def list_blockers(
    *,
    open_only: bool = False,
    limit: int = 100,
    project_ids: list[int] | None = None,
    reporter: str | None = None,
) -> list[dict]:
    """project_ids None means every project. A list (possibly empty) restricts to those projects or the reporter's own rows."""
    clauses: list[str] = []
    params: list = []
    if open_only:
        clauses.append("status != 'resolved'")
    if project_ids is not None or reporter:
        access: list[str] = []
        if project_ids:
            access.append(f"project_id IN ({','.join('?' for _ in project_ids)})")
            params.extend(project_ids)
        if reporter:
            access.append("reporter_email = ?")
            params.append(settings.normalize_email(reporter))
        if not access:
            return []
        clauses.append("(" + " OR ".join(access) + ")")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with connect() as conn:
        return rows(conn.execute(f"SELECT * FROM blockers{where} ORDER BY id DESC LIMIT ?", params))


def count_open_blockers(project_id: int) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM blockers WHERE project_id = ? AND status != 'resolved'", (project_id,)
            ).fetchone()[0]
        )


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
    else:
        proposal["source"] = {"type": "chat", "id": proposal.get("id"), "title": "Chat"}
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


def add_action(proposal_id: int, action: dict) -> int:
    with connect() as conn:
        position = conn.execute(
            "SELECT COALESCE(MAX(position), -1) FROM actions WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()[0]
        cursor = conn.execute(
            "INSERT INTO actions (proposal_id, position, type, payload_json, rationale) VALUES (?, ?, ?, ?, ?)",
            (proposal_id, position + 1, action["type"], json.dumps(action["payload"]), action.get("rationale", "")),
        )
        return int(cursor.lastrowid)


def pending_count() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0])


# ── projects and users ──


def _flag(row: dict | None) -> dict | None:
    if row is None:
        return None
    if "active" in row:
        row["active"] = bool(row["active"])
    if "aliases" in row and row["aliases"] is None:
        row["aliases"] = []
    return row


def seed() -> None:
    """First run: the roster and the configured admins. Projects come from the Taiga API."""
    if list_users():
        return
    for member in settings.TEAM:
        role = "admin" if member["email"] in settings.ADMINS else "developer"
        upsert_user(member["email"], member["name"], role)
    for email in settings.ADMINS:
        if get_user(email) is None:
            upsert_user(email, settings.display_name(email), "admin")


def list_projects(*, active_only: bool = False) -> list[dict]:
    query = "SELECT * FROM projects"
    if active_only:
        query += " WHERE active = 1"
    query += " ORDER BY name"
    with connect() as conn:
        return [_flag(row) for row in rows(conn.execute(query))]


def get_project(project_id: int) -> dict | None:
    with connect() as conn:
        return _flag(to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()))


def upsert_project(project_id: int, *, name: str, slug: str = "", aliases: list[str] | None = None, active: bool = True) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO projects (id, name, slug, aliases_json, active, created_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, slug = excluded.slug, active = excluded.active",
            (project_id, name, slug, json.dumps(aliases or []), 1 if active else 0, now_iso()),
        )
    return get_project(project_id)


def update_project(project_id: int, **fields) -> dict | None:
    if "aliases" in fields:
        fields["aliases_json"] = json.dumps(fields.pop("aliases") or [])
    if "active" in fields:
        fields["active"] = 1 if fields["active"] else 0
    if fields:
        columns = ", ".join(f"{key} = ?" for key in fields)
        with connect() as conn:
            conn.execute(f"UPDATE projects SET {columns} WHERE id = ?", (*fields.values(), project_id))
    return get_project(project_id)


def list_users() -> list[dict]:
    with connect() as conn:
        return [_flag(row) for row in rows(conn.execute("SELECT * FROM users ORDER BY name"))]


def get_user(email: str) -> dict | None:
    with connect() as conn:
        return _flag(
            to_dict(conn.execute("SELECT * FROM users WHERE email = ?", (settings.normalize_email(email),)).fetchone())
        )


def upsert_user(email: str, name: str, role: str, *, active: bool = True) -> dict:
    address = settings.normalize_email(email)
    with connect() as conn:
        conn.execute(
            "INSERT INTO users (email, name, role, active, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(email) DO UPDATE SET name = excluded.name, role = excluded.role, active = excluded.active",
            (address, name.strip() or address.split("@", 1)[0], role, 1 if active else 0, now_iso()),
        )
    return get_user(address)


def add_message(email: str, speaker: str, body: str, *, kind: str = "chat", proposal_id: int | None = None) -> dict:
    address = settings.normalize_email(email)
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO messages (email, speaker, body, kind, proposal_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (address, speaker, body, kind, proposal_id, now_iso()),
        )
        message_id = int(cursor.lastrowid)
    return get_message(message_id)


def get_message(message_id: int) -> dict | None:
    with connect() as conn:
        return to_dict(conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone())


def clear_messages(email: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM messages WHERE email = ?", (settings.normalize_email(email),))


def list_messages(email: str, limit: int = 80) -> list[dict]:
    with connect() as conn:
        return rows(
            conn.execute(
                "SELECT * FROM messages WHERE email = ? ORDER BY id DESC LIMIT ?",
                (settings.normalize_email(email), limit),
            )
        )[::-1]


def latest_message(email: str, *, speaker: str | None = None, kind: str | None = None) -> dict | None:
    query = "SELECT * FROM messages WHERE email = ?"
    params: list = [settings.normalize_email(email)]
    if speaker:
        query += " AND speaker = ?"
        params.append(speaker)
    if kind:
        query += " AND kind = ?"
        params.append(kind)
    query += " ORDER BY id DESC LIMIT 1"
    with connect() as conn:
        return to_dict(conn.execute(query, params).fetchone())


def person_name(email: str) -> str:
    user = get_user(email)
    if user and user.get("name"):
        return user["name"]
    return settings.display_name(email)


# ── personal Taiga logins ──


def _vault():
    import base64
    import hashlib

    from cryptography.fernet import Fernet

    key = hashlib.sha256(b"taiga-login|" + settings.session_secret()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def save_taiga_login(email: str, *, username: str, full_name: str, taiga_user_id: int | None, token: str, refresh: str) -> dict:
    """Only the Taiga session tokens are kept, encrypted. The password is never stored."""
    sealed = _vault().encrypt(json.dumps({"token": token, "refresh": refresh}).encode()).decode()
    with connect() as conn:
        conn.execute(
            "INSERT INTO taiga_logins (email, username, full_name, taiga_user_id, secret, connected_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(email) DO UPDATE SET username = excluded.username, full_name = excluded.full_name, "
            "taiga_user_id = excluded.taiga_user_id, secret = excluded.secret, connected_at = excluded.connected_at",
            (settings.normalize_email(email), username, full_name, taiga_user_id, sealed, now_iso()),
        )
    return get_taiga_login(email) or {}


def get_taiga_login(email: str, *, with_tokens: bool = False) -> dict | None:
    with connect() as conn:
        found = to_dict(
            conn.execute("SELECT * FROM taiga_logins WHERE email = ?", (settings.normalize_email(email),)).fetchone()
        )
    if not found:
        return None
    sealed = found.pop("secret")
    if with_tokens:
        try:
            found.update(json.loads(_vault().decrypt(sealed.encode())))
        except Exception:
            return None
    return found


def update_taiga_tokens(email: str, token: str, refresh: str) -> None:
    sealed = _vault().encrypt(json.dumps({"token": token, "refresh": refresh}).encode()).decode()
    with connect() as conn:
        conn.execute("UPDATE taiga_logins SET secret = ? WHERE email = ?", (sealed, settings.normalize_email(email)))


def delete_taiga_login(email: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM taiga_logins WHERE email = ?", (settings.normalize_email(email),))


# ── scheduled mail ──


def mail_sent(kind: str, email: str, day: str) -> bool:
    with connect() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM mail_log WHERE kind = ? AND email = ? AND day = ?", (kind, settings.normalize_email(email), day)
            ).fetchone()
            is not None
        )


def record_mail(kind: str, email: str, day: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO mail_log (kind, email, day, sent_at) VALUES (?, ?, ?, ?)",
            (kind, settings.normalize_email(email), day, now_iso()),
        )
