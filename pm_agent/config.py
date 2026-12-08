"""Operational constants for the PM agent.

Credentials come from the environment. They are never hardcoded and the agent
must not ask the user for them.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# A key already exported in the terminal must not hide the key in this project's .env.
load_dotenv(override=True)

ROOT = Path(__file__).resolve().parent.parent
MEMORY_DIR = ROOT / "memory"
IST_NAME = os.environ.get("PM_TIMEZONE", "Asia/Kolkata")

TAIGA_API_URL = os.environ.get("TAIGA_API_URL", "").rstrip("/")
TAIGA_USERNAME = os.environ.get("TAIGA_USERNAME", "")
TAIGA_PASSWORD = os.environ.get("TAIGA_PASSWORD", "")
TAIGA_PROJECT_ID = int(os.environ.get("TAIGA_PROJECT_ID", "18"))
TAIGA_URL = os.environ.get("TAIGA_URL", "https://taiga.ai.ospyn.com")

GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "agent-pm-491405").strip() or "agent-pm-491405"
GOOGLE_CHAT_TOKEN = os.environ.get("GOOGLE_CHAT_TOKEN", "")
GOOGLE_WORKSPACE_TOKEN = os.environ.get("GOOGLE_WORKSPACE_TOKEN", "")
GOOGLE_OAUTH_CLIENT = os.environ.get("GOOGLE_OAUTH_CLIENT", "")
GOOGLE_CHAT_SERVICE_ACCOUNT = os.environ.get("GOOGLE_CHAT_SERVICE_ACCOUNT", "")

OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

# After standup DMs go out, collect every few minutes, then mail the AM once this wait is over.
STANDUP_WAIT_MINUTES = int(os.environ.get("STANDUP_WAIT_MINUTES", "11"))
COLLECT_EVERY_MINUTES = int(os.environ.get("COLLECT_EVERY_MINUTES", "5"))

# Shared agent. People sign in at PM_PUBLIC_URL with Google, so their mail and Taiga work go out as them.
PUBLIC_URL = os.environ.get("PM_PUBLIC_URL", "").rstrip("/")
ALLOWED_DOMAIN = os.environ.get("PM_ALLOWED_DOMAIN", "ospyn.com").strip().lstrip("@").casefold()
GOOGLE_WEB_OAUTH_CLIENT = os.environ.get("GOOGLE_WEB_OAUTH_CLIENT", "")
CHAT_PUBSUB_SUBSCRIPTION = os.environ.get("GOOGLE_CHAT_PUBSUB_SUBSCRIPTION", "").strip()
USERS_DIR = ROOT / "secrets" / "users"

PROJECT_NAME = "Project Management Tool"
CLIENT_NAME = "Ospyn Technologies (internal)"
BURNDOWN_THRESHOLD_DEFAULT = 20.0
STALE_HOURS_DEFAULT = 24
SPRINT_DAYS_DEFAULT = 14

# Sheet ids from the skills. Every spreadsheet uses a tab named Sheet1.
ROSTER_SHEET_ID = "1hYPymbnB0kOqz-7V1LfCJDPFICmTfOv3qsAVgucmPkM"
CONFIG_SHEET_ID = "1av-di4VX4zk_Mo-g0nL4BIrfjCi58de7Y4OV6wjMFG4"
TRACKER_SHEET_ID = "1RL9H-8Tt08WCyz5TX5Mn-xNSWKdtEe-8n7r0AXQsoDg"
BLOCKER_SHEET_ID = "1MxzGlj1TjrCe5cGiXnvJ_mFgysXhdh3rP6VLvb_rv6c"
SHEET_TAB = "Sheet1"

TRACKER_HEADERS = [
    "Date",
    "Team Member",
    "Role",
    "Yesterday",
    "Today",
    "Blockers",
    "Submitted At",
    "Status",
]

# Active delivery team. The account manager receives the digest only — never a standup DM.
# Space ids are used directly. The agent must not discover participants.
TEAM = [
    {
        "name": "Anandhu K A",
        "role": "Senior Developer",
        "email": "anandhu.ka@ospyn.com",
        "space_id": "4sL81SAAAAE",
        "standup": True,
    },
    {
        "name": "Abhinand K",
        "role": "Developer",
        "email": "abhinand.k@ospyn.com",
        "space_id": "",
        "standup": True,
    },
    {
        "name": "Adithyan M P",
        "role": "QA Engineer",
        "email": "adithyan.mp@ospyn.com",
        "space_id": "rAk51SAAAAE",
        "standup": True,
    },
    {
        "name": "Adithya A K",
        "role": "Developer",
        "email": "adithya.ak@ospyn.com",
        "space_id": "",
        "standup": True,
    },
    {
        "name": "John B",
        "role": "Account Manager",
        "email": "john.b@ospyn.com",
        "space_id": "",
        "standup": False,
    },
]

AM_NAME = "John B"
AM_EMAIL = "john.b@ospyn.com"
AM_SPACE_ID = ""

DONE_STATUSES = {"done", "archived"}
NUDGE_SKIP_STATUSES = {"done", "blocked", "qa passed", "archived"}

SKILL_NAMES = ("standup", "collect", "reminder", "digest", "stale", "chat")


# A person's Chat DM is recorded when that person messages the Chat app themselves.
SPACES_FILE = MEMORY_DIR / "chat-spaces.json"


def learned_spaces() -> dict:
    import json

    if not SPACES_FILE.exists():
        return {}
    try:
        return json.loads(SPACES_FILE.read_text())
    except ValueError:
        return {}


def remember_space(email: str, space_id: str) -> bool:
    """Store the DM a person opened with the Chat app. Returns True when it is new."""
    import json

    key = email.strip().casefold()
    space = space_id.strip().removeprefix("spaces/")
    if not key or not space:
        return False
    spaces = learned_spaces()
    if spaces.get(key) == space:
        return False
    spaces[key] = space
    SPACES_FILE.parent.mkdir(parents=True, exist_ok=True)
    SPACES_FILE.write_text(json.dumps(spaces, indent=2))
    return True


def _with_space(member: dict) -> dict:
    if member.get("space_id"):
        return member
    learned = learned_spaces().get(member["email"].casefold(), "")
    return {**member, "space_id": learned} if learned else member


def standup_members() -> list[dict]:
    return [_with_space(member) for member in TEAM if member["standup"]]


def member_by_name(name: str) -> dict | None:
    target = name.casefold().strip()
    for member in TEAM:
        if member["name"].casefold() == target:
            return _with_space(member)
    return None


def member_by_email(email: str) -> dict | None:
    target = email.casefold().strip()
    for member in TEAM:
        if member["email"].casefold() == target:
            return _with_space(member)
    return None


def am_space_id() -> str:
    return AM_SPACE_ID or learned_spaces().get(AM_EMAIL.casefold(), "")


def first_name(full_name: str) -> str:
    return full_name.split()[0] if full_name.strip() else full_name


def looks_like_space_id(value: str) -> bool:
    token = value.strip().removeprefix("spaces/")
    if not token or "@" in token or "." in token or " " in token:
        return False
    return token.isalnum()


def resolve_teammate(person: str) -> dict | None:
    """Find a roster member by name, email, first name, or email local-part."""
    raw = (person or "").strip()
    if not raw:
        return None
    member = member_by_email(raw) or member_by_name(raw)
    if member is not None:
        return member
    needle = raw.casefold()
    for item in TEAM:
        if first_name(item["name"]).casefold() == needle or item["email"].split("@", 1)[0].casefold() == needle:
            return _with_space(item)
    return None


def resolve_chat_space(person_or_space: str) -> tuple[str, str]:
    """Map a teammate name/email, or a real space id, to (space_id, person_label).

    Returns ("", reason) when there is no Agent PM Chat DM yet.
    """
    raw = (person_or_space or "").strip()
    if not raw:
        return "", "No person or Chat space was given."
    if looks_like_space_id(raw):
        return raw.removeprefix("spaces/"), raw

    member = resolve_teammate(raw)
    if member is None:
        return "", f"I do not know a teammate named {raw}."
    space = member.get("space_id") or ""
    if not space:
        return (
            "",
            f"{member['name']} has not opened a Chat DM with Agent PM yet. "
            "Ask them to message Agent PM once in Google Chat.",
        )
    return space, member["name"]


def chat_roster_lines() -> str:
    lines = []
    for member in TEAM:
        resolved = _with_space(member)
        space = resolved.get("space_id") or "(no Chat DM yet)"
        lines.append(f"- {member['name']} <{member['email']}> space_id={space}")
    return "\n".join(lines)
