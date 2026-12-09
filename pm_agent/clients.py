"""Taiga, Google Chat, Google Sheets, and Gmail clients."""

from __future__ import annotations

import base64
from email.mime.text import MIMEText
from pathlib import Path

import requests

from pm_agent.config import (
    GOOGLE_CHAT_SERVICE_ACCOUNT,
    GOOGLE_CHAT_TOKEN,
    GOOGLE_CLOUD_PROJECT,
    GOOGLE_WORKSPACE_TOKEN,
    PUBLIC_URL,
    ROOT,
    TAIGA_API_URL,
    TAIGA_PASSWORD,
    TAIGA_USERNAME,
    USERS_DIR,
)


def _resolve(path: str) -> Path:
    token_path = Path(path)
    if not token_path.is_absolute():
        token_path = ROOT / token_path
    return token_path

CHAT_SCOPES = [
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/chat.messages",
    "https://www.googleapis.com/auth/chat.messages.create",
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/chat.spaces",
]
WORKSPACE_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/chat.messages",
    "https://www.googleapis.com/auth/chat.spaces",
]


def space_name(space_id: str) -> str:
    token = space_id.strip()
    if token.startswith("spaces/"):
        return token
    return f"spaces/{token}"


def _load_credentials(path: str):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_path = _resolve(path) if path else Path()
    if not path or not token_path.exists():
        raise FileNotFoundError(
            f"Google token file not found at {path or '(unset)'}. "
            "Set the path in .env or run `python pm_agent.py --auth`."
        )
    personal = USERS_DIR in token_path.parents
    # Keep the scopes stored in the token file. Passing a different list makes refresh fail.
    creds = Credentials.from_authorized_user_file(str(token_path))
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as exc:
            if personal:
                from pm_agent.users import SignInRequired

                raise SignInRequired(
                    f"Your Google sign-in expired. Sign in again at {PUBLIC_URL or 'the agent page'}."
                ) from exc
            raise RuntimeError(
                "Google login expired or was revoked. Sheets, Gmail, and Chat cannot run until you sign in again.\n"
                "In this terminal run:\n"
                "  python pm_agent.py --auth\n"
                "Approve the permissions, then run python pm_agent.py again."
            ) from exc
        token_path.write_text(creds.to_json())
    if not creds.valid:
        if personal:
            from pm_agent.users import SignInRequired

            raise SignInRequired(f"Sign in again at {PUBLIC_URL or 'the agent page'}.")
        raise RuntimeError(
            "Google credentials are not valid. Run `python pm_agent.py --auth`, then run the agent again."
        )
    return creds


def _taiga_root(base_url: str) -> str:
    base = base_url.rstrip("/")
    if not base:
        raise RuntimeError("TAIGA_API_URL is not set.")
    return base if base.endswith("/api/v1") else base + "/api/v1"


def taiga_sign_in(username: str, password: str, base_url: str = TAIGA_API_URL) -> dict:
    """Trade a Taiga username and password for tokens. The password is not kept."""
    response = requests.post(
        _taiga_root(base_url) + "/auth",
        json={"type": "normal", "username": username, "password": password},
        timeout=30,
    )
    if response.status_code in (400, 401):
        raise RuntimeError("Taiga did not accept that username and password.")
    response.raise_for_status()
    payload = response.json()
    token = payload.get("auth_token") or payload.get("token") or ""
    if not token:
        raise RuntimeError("Taiga login succeeded but no auth token was returned.")
    return {
        "auth_token": token,
        "refresh": payload.get("refresh") or "",
        "username": payload.get("username") or username,
        "full_name": payload.get("full_name") or "",
    }


class TaigaClient:
    """Uses the shared login from .env, or a person's saved token when token_store is given."""

    def __init__(
        self,
        base_url: str = TAIGA_API_URL,
        username: str = TAIGA_USERNAME,
        password: str = TAIGA_PASSWORD,
        token_store=None,
    ):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.token_store = token_store
        self._token = ""
        self._refresh = ""
        self._session = requests.Session()

    def _api_root(self) -> str:
        return _taiga_root(self.base_url)

    def login(self) -> None:
        if self.token_store is not None:
            saved = self.token_store.load() or {}
            if not saved.get("auth_token"):
                from pm_agent.users import SignInRequired

                raise SignInRequired(self.token_store.missing_message)
            self._token = saved["auth_token"]
            self._refresh = saved.get("refresh") or ""
            return
        if not self.username or not self.password:
            raise RuntimeError("TAIGA_USERNAME and TAIGA_PASSWORD are not set.")
        payload = taiga_sign_in(self.username, self.password, self.base_url)
        self._token = payload["auth_token"]

    def _renew(self) -> bool:
        if self.token_store is None:
            self._token = ""
            self.login()
            return True
        if not self._refresh:
            return False
        response = self._session.post(
            self._api_root() + "/auth/refresh",
            json={"refresh": self._refresh},
            timeout=30,
        )
        if not response.ok:
            return False
        payload = response.json()
        self._token = payload.get("auth_token") or ""
        self._refresh = payload.get("refresh") or self._refresh
        if not self._token:
            return False
        self.token_store.save({"auth_token": self._token, "refresh": self._refresh})
        return True

    def _headers(self) -> dict:
        if not self._token:
            self.login()
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        url = self._api_root() + path
        response = self._session.request(method, url, headers=self._headers(), timeout=30, **kwargs)
        if response.status_code == 401:
            if not self._renew():
                from pm_agent.users import SignInRequired

                if self.token_store is not None:
                    raise SignInRequired(
                        "Your Taiga login has expired. Open the agent page and add the Taiga login again."
                    )
                response.raise_for_status()
            response = self._session.request(method, url, headers=self._headers(), timeout=30, **kwargs)
        return response

    def _get_all(self, path: str, params: dict | None = None) -> list:
        page = 1
        found: list = []
        seen: set = set()
        while page < 50:
            query = dict(params or {})
            query.update({"page": page, "page_size": 100})
            response = self._request("GET", path, params=query)
            if page > 1 and not response.ok:
                break
            response.raise_for_status()
            batch = response.json()
            if isinstance(batch, dict):
                batch = batch.get("results") or batch.get("data") or []
            fresh = []
            for item in batch:
                marker = item.get("id", id(item))
                if marker in seen:
                    continue
                seen.add(marker)
                fresh.append(item)
            found.extend(fresh)
            if not fresh or len(batch) < 100:
                break
            page += 1
        return found

    def _post(self, path: str, payload: dict) -> dict:
        response = self._request("POST", path, json=payload)
        if not response.ok:
            detail = (response.text or "").strip().replace("\n", " ")[:300]
            raise RuntimeError(f"Taiga {path} failed ({response.status_code}): {detail}")
        return response.json()

    def projects(self) -> list:
        return self._get_all("/projects")

    def create_project(self, name: str, description: str = "", private: bool = False) -> dict:
        created = self._post(
            "/projects",
            {"name": name, "description": description, "is_private": private},
        )
        return {"id": created.get("id"), "name": created.get("name"), "slug": created.get("slug")}

    def milestones(self, project_id: int) -> list:
        return self._get_all("/milestones", {"project": project_id})

    def tasks(self, project_id: int) -> list:
        return self._get_all("/tasks", {"project": project_id})

    def user_stories(self, project_id: int) -> list:
        return self._get_all("/userstories", {"project": project_id})

    def create_user_story(self, project_id: int, subject: str, description: str = "") -> dict:
        created = self._post(
            "/userstories",
            {"project": project_id, "subject": subject, "description": description},
        )
        return {"id": created.get("id"), "ref": created.get("ref"), "subject": created.get("subject")}

    def create_task(self, project_id: int, subject: str, description: str = "", user_story_id: int | None = None) -> dict:
        payload = {"project": project_id, "subject": subject, "description": description}
        if user_story_id:
            story = self._request("GET", f"/userstories/{user_story_id}")
            if story.status_code == 404:
                raise RuntimeError(
                    f"Taiga user story id {user_story_id} does not exist. "
                    "List stories with taiga_list_user_stories and use the story's id field "
                    "(not ref), or create the story first, or omit user_story_id for a standalone task."
                )
            if not story.ok:
                detail = (story.text or "").strip().replace("\n", " ")[:200]
                raise RuntimeError(f"Taiga /userstories/{user_story_id} failed ({story.status_code}): {detail}")
            body = story.json()
            if body.get("project") not in (None, project_id) and int(body.get("project") or 0) != int(project_id):
                raise RuntimeError(
                    f"Taiga user story id {user_story_id} belongs to project {body.get('project')}, "
                    f"not project {project_id}."
                )
            payload["user_story"] = user_story_id
        created = self._post("/tasks", payload)
        return {"id": created.get("id"), "ref": created.get("ref"), "subject": created.get("subject")}

    def add_task_comment(self, task_id: int, comment: str) -> dict:
        current = self._request("GET", f"/tasks/{task_id}")
        current.raise_for_status()
        version = current.json().get("version")
        response = self._request("PATCH", f"/tasks/{task_id}", json={"version": version, "comment": comment})
        response.raise_for_status()
        return {"status": "comment_added", "object_id": task_id}


class SheetsClient:
    def __init__(self, token_path: str = GOOGLE_WORKSPACE_TOKEN):
        self.token_path = token_path
        self._service = None

    def _service_handle(self):
        if self._service is None:
            from googleapiclient.discovery import build

            creds = _load_credentials(self.token_path)
            self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return self._service

    def get_values(self, spreadsheet_id: str, sheet: str, range_a1: str) -> list[list]:
        sheet_name, cells = _split_range(sheet, range_a1)
        result = (
            self._service_handle()
            .spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"{sheet_name}!{cells}")
            .execute()
        )
        return result.get("values", [])

    def append_values(self, spreadsheet_id: str, sheet: str, values: list[list]) -> dict:
        return (
            self._service_handle()
            .spreadsheets()
            .values()
            .append(
                spreadsheetId=spreadsheet_id,
                range=f"{sheet}!A:H",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": values},
            )
            .execute()
        )

    def update_values(self, spreadsheet_id: str, sheet: str, range_a1: str, values: list[list]) -> dict:
        sheet_name, cells = _split_range(sheet, range_a1)
        return (
            self._service_handle()
            .spreadsheets()
            .values()
            .update(
                spreadsheetId=spreadsheet_id,
                range=f"{sheet_name}!{cells}",
                valueInputOption="USER_ENTERED",
                body={"values": values},
            )
            .execute()
        )


def _load_chat_credentials():
    """The standup spaces belong to the Chat app, so Chat uses that app's service account.

    The user OAuth token is a different Google project and Chat rejects it with
    "Chat app not found".
    """
    if GOOGLE_CHAT_SERVICE_ACCOUNT:
        from google.oauth2 import service_account

        path = _resolve(GOOGLE_CHAT_SERVICE_ACCOUNT)
        if not path.exists():
            raise FileNotFoundError(
                f"Chat service account not found at {path}. "
                "Set GOOGLE_CHAT_SERVICE_ACCOUNT in .env."
            )
        return service_account.Credentials.from_service_account_file(
            str(path),
            scopes=["https://www.googleapis.com/auth/chat.bot"],
        )
    return _load_credentials(GOOGLE_CHAT_TOKEN or GOOGLE_WORKSPACE_TOKEN)


class ChatClient:
    def __init__(self, token_path: str = ""):
        self.token_path = token_path
        self._send_service = None
        self._read_service = None

    def _build(self, creds):
        from googleapiclient.discovery import build

        return build("chat", "v1", credentials=creds, cache_discovery=False)

    def _send_handle(self):
        if self._send_service is None:
            creds = _load_credentials(self.token_path) if self.token_path else _load_chat_credentials()
            self._send_service = self._build(creds)
        return self._send_service

    def _read_handle(self):
        """Listing messages requires a user token. The Chat app token cannot do it."""
        if self._read_service is None:
            creds = _load_credentials(self.token_path or GOOGLE_WORKSPACE_TOKEN or GOOGLE_CHAT_TOKEN)
            self._read_service = self._build(creds)
        return self._read_service

    def human_member_name(self, space_id: str) -> str:
        """Display name of the person in a direct message. Used so a standup is never addressed to the wrong teammate."""
        result = (
            self._send_handle()
            .spaces()
            .members()
            .list(parent=space_name(space_id))
            .execute()
        )
        for item in result.get("memberships", []):
            member = item.get("member") or {}
            if member.get("type") == "HUMAN" and member.get("displayName"):
                return member["displayName"]
        return ""

    def send(self, space_id: str, text: str) -> dict:
        parent = space_name(space_id)
        return (
            self._send_handle()
            .spaces()
            .messages()
            .create(parent=parent, body={"text": text})
            .execute()
        )

    def _personal_chat_unconfigured(self, exc: Exception) -> bool:
        text = str(exc).casefold()
        return "chat app not found" in text or "missing or malformed space" in text

    def find_or_create_dm(self, user_email: str) -> str:
        """Open a 1:1 Chat DM as the signed-in person. Returns the space id without spaces/."""
        email = (user_email or "").strip()
        if not email or "@" not in email:
            raise RuntimeError("A full email is required to open a personal Chat DM.")
        if not self.token_path:
            raise RuntimeError("Personal Chat DMs need the signed-in user's Google login.")
        try:
            existing = self._find_existing_dm(email)
            if existing:
                return existing
            result = (
                self._send_handle()
                .spaces()
                .setup(
                    body={
                        "space": {"spaceType": "DIRECT_MESSAGE"},
                        "memberships": [
                            {"member": {"name": f"users/{email}", "type": "HUMAN"}},
                        ],
                    }
                )
                .execute()
            )
        except Exception as exc:
            if self._personal_chat_unconfigured(exc):
                raise RuntimeError(
                    f"Personal Google Chat is not enabled for project {GOOGLE_CLOUD_PROJECT}. "
                    "In Google Cloud Console open that project, enable the Chat API, "
                    "and keep the Agent PM Chat app configured. "
                    "Then sign out and sign in again with the Agent PM OAuth client. "
                    "Until then, send mail, or say to message through Agent PM."
                ) from exc
            raise
        name = (result.get("name") or "").strip()
        space = name.removeprefix("spaces/")
        if not space:
            raise RuntimeError(f"Google Chat did not return a DM space for {email}.")
        return space

    def _find_existing_dm(self, user_email: str) -> str:
        """Reuse an existing human DM if the signed-in person already has one."""
        try:
            listed = self._send_handle().spaces().list(pageSize=100).execute()
        except Exception as exc:
            if self._personal_chat_unconfigured(exc):
                raise
            return ""
        target = user_email.casefold()
        for space in listed.get("spaces") or []:
            space_type = (space.get("spaceType") or space.get("type") or "").upper()
            if space_type not in {"DIRECT_MESSAGE", "DM"}:
                continue
            space_id = (space.get("name") or "").removeprefix("spaces/")
            if not space_id:
                continue
            try:
                members = (
                    self._send_handle()
                    .spaces()
                    .members()
                    .list(parent=space_name(space_id))
                    .execute()
                )
            except Exception:
                continue
            for item in members.get("memberships") or []:
                member = item.get("member") or {}
                if member.get("type") != "HUMAN":
                    continue
                name = (member.get("name") or "").casefold()
                email = (member.get("email") or "").casefold()
                if target == email or name.endswith("/" + target) or f"users/{target}" == name:
                    return space_id
        return ""

    def send_dm(self, user_email: str, text: str) -> dict:
        """Send a Chat message from the signed-in person to another person."""
        space_id = self.find_or_create_dm(user_email)
        sent = self.send(space_id, text)
        sent["space_id"] = space_id
        sent["to_email"] = user_email
        return sent

    def list_messages(self, space_id: str, page_size: int = 50) -> list[dict]:
        parent = space_name(space_id)
        result = (
            self._read_handle()
            .spaces()
            .messages()
            .list(parent=parent, pageSize=page_size)
            .execute()
        )
        messages = []
        for item in result.get("messages", []):
            messages.append(
                {
                    "text": item.get("text") or "",
                    "create_time": item.get("createTime") or "",
                    "sender": (item.get("sender") or {}).get("displayName")
                    or (item.get("sender") or {}).get("name")
                    or "",
                }
            )
        return messages


class GmailClient:
    """Sends through the signed-in Google account. Digest mail and any other mail share this client."""

    def __init__(self, token_path: str = GOOGLE_WORKSPACE_TOKEN, from_email: str = ""):
        self.token_path = token_path
        self._service = None
        self._email = (from_email or "").strip()

    def _service_handle(self):
        if self._service is None:
            from googleapiclient.discovery import build

            creds = _load_credentials(self.token_path)
            self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    def account_email(self) -> str:
        if self._email:
            return self._email
        try:
            profile = self._service_handle().users().getProfile(userId="me").execute()
            self._email = profile.get("emailAddress") or ""
        except Exception:
            # gmail.send tokens cannot read profile; sending still works as the signed-in user.
            self._email = ""
        return self._email

    def send(self, to: str, subject: str, body: str) -> dict:
        message = MIMEText(body)
        sender = self.account_email()
        if sender:
            message["From"] = sender
        message["To"] = to
        message["Subject"] = subject
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        sent = (
            self._service_handle()
            .users()
            .messages()
            .send(userId="me", body={"raw": raw})
            .execute()
        )
        sent["from"] = sender
        return sent


def _split_range(sheet: str, range_a1: str) -> tuple[str, str]:
    """Skills pass sheet and range separately. Accept an accidental combined range too."""
    if "!" in sheet and (not range_a1 or range_a1 == sheet):
        name, cells = sheet.split("!", 1)
        return name, cells
    if "!" in range_a1:
        name, cells = range_a1.split("!", 1)
        return name, cells
    return sheet, range_a1


def build_clients(user_email: str | None = None):
    """The owner's clients for scheduled work, or one person's clients when they asked."""
    if user_email:
        from pm_agent.users import user_clients

        return user_clients(user_email)
    return {
        "taiga": TaigaClient(),
        "sheets": SheetsClient(),
        "chat": ChatClient(),
        "mail": GmailClient(),
    }
