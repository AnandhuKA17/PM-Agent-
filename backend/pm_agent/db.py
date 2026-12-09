"""SQLite storage for meetings, blockers, proposals, settings, and activity."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pm_agent import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT UNIQUE,
    title TEXT NOT NULL,
    meeting_date TEXT,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    analysis_json TEXT,
    error TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS blockers (
    id INTEGER PRIMARY KEY,
    reporter_email TEXT NOT NULL,
    reporter_name TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    task_id INTEGER,
    task_label TEXT,
    severity TEXT NOT NULL,
    needs TEXT,
    project_id INTEGER,
    status TEXT NOT NULL DEFAULT 'analyzing',
    analysis_json TEXT,
    error TEXT,
    resolution TEXT,
    resolved_by TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    meeting_id INTEGER REFERENCES meetings(id) ON DELETE CASCADE,
    blocker_id INTEGER REFERENCES blockers(id) ON DELETE CASCADE,
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY,
    proposal_id INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL DEFAULT 'approve',
    status TEXT NOT NULL DEFAULT 'pending',
    result_json TEXT,
    error TEXT,
    applied_at TEXT
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    email TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL,
    speaker TEXT NOT NULL,
    body TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'chat',
    proposal_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS taiga_logins (
    email TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    taiga_user_id INTEGER,
    secret TEXT NOT NULL,
    connected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mail_log (
    kind TEXT NOT NULL,
    email TEXT NOT NULL,
    day TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (kind, email, day)
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    link TEXT
);
"""

_path: Path | None = None


def init(path: Path | None = None) -> None:
    global _path
    _path = path or _path or settings.DATA_DIR / "pm_agent.db"
    _path.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
    from pm_agent import store

    store.seed()


def _migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(blockers)")}
    if columns and "project_id" not in columns:
        conn.execute("ALTER TABLE blockers ADD COLUMN project_id INTEGER")
    project_columns = {row[1] for row in conn.execute("PRAGMA table_info(projects)")}
    if project_columns and "created_by" not in project_columns:
        conn.execute("ALTER TABLE projects ADD COLUMN created_by TEXT NOT NULL DEFAULT ''")


@contextmanager
def connect():
    if _path is None:
        init()
    conn = sqlite3.connect(_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(settings.TIMEZONE).isoformat(timespec="seconds")


def to_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data = dict(row)
    for key in list(data):
        if key.endswith("_json"):
            raw = data.pop(key)
            data[key[: -len("_json")]] = json.loads(raw) if raw else None
    return data


def rows(cursor: sqlite3.Cursor) -> list[dict]:
    return [to_dict(row) for row in cursor.fetchall()]
