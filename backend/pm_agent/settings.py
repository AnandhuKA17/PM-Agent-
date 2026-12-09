"""Environment settings and the delivery team roster.

Secrets come from the .env file at the repository root. They are never hardcoded.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
# A key already exported in the shell must not hide the key in this project's .env.
load_dotenv(ROOT / ".env", override=True)


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


OPENAI_MODEL = _env("OPENAI_MODEL", "gpt-4o-mini")

TAIGA_API_URL = _env("TAIGA_API_URL").rstrip("/")
TAIGA_USERNAME = _env("TAIGA_USERNAME")
TAIGA_PASSWORD = _env("TAIGA_PASSWORD")
TAIGA_URL = _env("TAIGA_URL", "https://taiga.ai.ospyn.com").rstrip("/")

# Sign-in client for the web app, and the mailbox token that reads Read.ai recaps and sends mail.
GOOGLE_OAUTH_CLIENT = _env("GOOGLE_OAUTH_CLIENT", "secrets/google-oauth-client.json")
GOOGLE_WORKSPACE_TOKEN = _env("GOOGLE_WORKSPACE_TOKEN", "secrets/google-workspace-token.json")

HOST = _env("PM_HOST", "0.0.0.0")
PORT = int(_env("PM_PORT") or _env("PM_VOICE_PORT") or "8765")
PUBLIC_URL = _env("PM_PUBLIC_URL").rstrip("/")
ALLOWED_DOMAIN = _env("PM_ALLOWED_DOMAIN", "ospyn.com").lstrip("@").casefold()
ADMINS = {
    email.strip().casefold()
    for email in _env("PM_ADMINS", "anandhu.ka@ospyn.com").split(",")
    if email.strip()
}
TIMEZONE = ZoneInfo(_env("PM_TIMEZONE", "Asia/Kolkata"))
PROJECT_NAME = _env("PM_PROJECT_NAME", "Project Management Tool")

DATA_DIR = resolve_path(_env("PM_DATA_DIR", "data"))
FRONTEND_DIST = ROOT / "frontend" / "dist"


def _clock(name: str, default: str) -> tuple[int, int]:
    raw = _env(name, default)
    try:
        hour, minute = (int(part) for part in raw.split(":", 1))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour, minute
    except ValueError:
        pass
    hour, minute = (int(part) for part in default.split(":", 1))
    return hour, minute


# The PM Agent mailbox. Developer mail goes out from here; the summary goes out from the admin account.
AGENT_EMAIL = _env("PM_AGENT_EMAIL", "anandhu.ka@ospyn.com").casefold()
ADMIN_EMAIL = _env("PM_ADMIN_EMAIL", sorted(ADMINS)[0] if ADMINS else AGENT_EMAIL).casefold()
DEVELOPER_MAIL_TIME = _clock("PM_DEVELOPER_MAIL_TIME", "09:00")
MANAGER_MAIL_TIME = _clock("PM_MANAGER_MAIL_TIME", "09:30")
MAIL_DAYS = _env("PM_MAIL_DAYS", "mon-fri")
DEADLINE_DAYS = int(_env("PM_DEADLINE_DAYS", "2") or 2)
SCHEDULED_MAIL = _env("PM_SCHEDULED_MAIL", "on").casefold() not in {"off", "false", "0", "no"}

READAI_GMAIL_QUERY = _env("READAI_GMAIL_QUERY", "from:read.ai newer_than:3d")
READAI_TITLE_KEYWORD = _env("READAI_TITLE_KEYWORD", "standup")
INBOX_POLL_MINUTES = int(_env("INBOX_POLL_MINUTES", "10"))

TEAM = [
    {"name": "Anandhu K A", "role": "Senior Developer", "email": "anandhu.ka@ospyn.com"},
    {"name": "Abhinand K", "role": "Developer", "email": "abhinand.k@ospyn.com"},
    {"name": "Adithyan M P", "role": "QA Engineer", "email": "adithyan.mp@ospyn.com"},
    {"name": "Adithya A K", "role": "Developer", "email": "adithya.ak@ospyn.com"},
    {"name": "John B", "role": "Account Manager", "email": "john.b@ospyn.com"},
]

DEFAULT_SETTINGS = {
    "am_name": "John B",
    "am_email": "john.b@ospyn.com",
    "escalation_contacts": [
        {"name": "Anandhu K A", "email": "anandhu.ka@ospyn.com", "role": "Project lead"},
        {"name": "John B", "email": "john.b@ospyn.com", "role": "Account Manager"},
    ],
    "readai_query": READAI_GMAIL_QUERY,
    "readai_keyword": READAI_TITLE_KEYWORD,
    "auto_poll": True,
}


def session_secret() -> bytes:
    """Keep sessions valid across restarts without asking for a secret in .env."""
    configured = _env("PM_SESSION_SECRET")
    if configured:
        return configured.encode()
    key_file = DATA_DIR / "session.key"
    if key_file.exists():
        return key_file.read_bytes()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    key_file.write_bytes(key)
    key_file.chmod(0o600)
    return key


def normalize_email(email: str) -> str:
    return (email or "").strip().casefold()


def team_member(email: str) -> dict | None:
    address = normalize_email(email)
    return next((m for m in TEAM if m["email"] == address), None)


def display_name(email: str) -> str:
    member = team_member(email)
    return member["name"] if member else normalize_email(email).split("@", 1)[0]


def allowed(email: str) -> bool:
    address = normalize_email(email)
    if "@" not in address:
        return False
    return team_member(address) is not None or (
        bool(ALLOWED_DOMAIN) and address.endswith("@" + ALLOWED_DOMAIN)
    )


def is_admin(email: str) -> bool:
    return normalize_email(email) in ADMINS
