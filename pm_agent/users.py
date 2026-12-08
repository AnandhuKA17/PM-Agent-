"""People who sign in to the shared agent.

Each person's Google sign-in and Taiga login are stored apart from everyone
else's, so mail goes out from that person's account and Taiga changes are made
with that person's login. Passwords are never stored. Only the tokens are.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pm_agent.config import ALLOWED_DOMAIN, PUBLIC_URL, TEAM, USERS_DIR

USER_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    # modify covers send + profile. gmail.send alone cannot read the From address.
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/spreadsheets",
    # Personal Chat DMs (ad-hoc messages as the signed-in person).
    "https://www.googleapis.com/auth/chat.messages",
    "https://www.googleapis.com/auth/chat.spaces",
    "https://www.googleapis.com/auth/chat.spaces.create",
]


class SignInRequired(RuntimeError):
    """The person has not connected the account this action needs."""


def normalize(email: str) -> str:
    return (email or "").strip().casefold()


def allowed(email: str) -> bool:
    address = normalize(email)
    if "@" not in address:
        return False
    if any(normalize(member["email"]) == address for member in TEAM):
        return True
    return bool(ALLOWED_DOMAIN) and address.endswith("@" + ALLOWED_DOMAIN)


def display_name(email: str) -> str:
    address = normalize(email)
    for member in TEAM:
        if normalize(member["email"]) == address:
            return member["name"]
    return address.split("@", 1)[0]


def sign_in_url(email: str = "") -> str:
    base = PUBLIC_URL or "the agent page"
    if not PUBLIC_URL:
        return base
    hint = f"?hint={normalize(email)}" if email else ""
    return f"{PUBLIC_URL}/auth/google{hint}"


def user_dir(email: str, root: Path | None = None) -> Path:
    safe = re.sub(r"[^a-z0-9@._-]", "_", normalize(email))
    return (root or USERS_DIR) / safe


def google_token_path(email: str) -> Path:
    return user_dir(email) / "google-token.json"


def taiga_token_path(email: str) -> Path:
    return user_dir(email) / "taiga-token.json"


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_text(text)
    path.chmod(0o600)


def save_google_token(email: str, creds_json: str) -> None:
    _write_private(google_token_path(email), creds_json)


def has_google(email: str) -> bool:
    return bool(email) and google_token_path(email).exists()


def save_taiga_token(email: str, payload: dict) -> None:
    keep = {key: payload.get(key, "") for key in ("auth_token", "refresh", "username", "full_name")}
    _write_private(taiga_token_path(email), json.dumps(keep, indent=2))


def load_taiga_token(email: str) -> dict | None:
    path = taiga_token_path(email)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except ValueError:
        return None


def has_taiga(email: str) -> bool:
    saved = load_taiga_token(email) or {}
    return bool(saved.get("auth_token"))


class TaigaTokenStore:
    """Hands a person's saved Taiga token to TaigaClient and keeps refreshed tokens."""

    def __init__(self, email: str):
        self.email = email

    @property
    def missing_message(self) -> str:
        return (
            f"{display_name(self.email)} has not connected Taiga yet. "
            f"Open {PUBLIC_URL or 'the agent page'}, sign in, and add the Taiga login once."
        )

    def load(self) -> dict | None:
        return load_taiga_token(self.email)

    def save(self, payload: dict) -> None:
        current = self.load() or {}
        current.update({key: value for key, value in payload.items() if value})
        save_taiga_token(self.email, current)


def user_clients(email: str) -> dict:
    """Clients that act as this person. Chat still posts as the Chat app."""
    from pm_agent.clients import ChatClient, GmailClient, SheetsClient, TaigaClient

    if not allowed(email):
        raise SignInRequired(f"{email} is not allowed to use this agent.")
    if not has_google(email):
        raise SignInRequired(
            f"{display_name(email)} has not signed in yet. Sign in once at {sign_in_url(email)}"
        )
    token = str(google_token_path(email))
    return {
        "taiga": TaigaClient(token_store=TaigaTokenStore(email)),
        "sheets": SheetsClient(token_path=token),
        # Agent PM app — standup / explicit "via Agent PM" only.
        "chat": ChatClient(),
        # Signed-in person's own Google Chat.
        "chat_user": ChatClient(token_path=token),
        "mail": GmailClient(token_path=token, from_email=email),
    }
