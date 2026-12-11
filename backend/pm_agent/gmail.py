"""The PM mailbox: reads Read.ai recap emails and sends status and blocker mail."""

from __future__ import annotations

import base64
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from pm_agent import settings

MAILBOX_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.modify",
]


def load_mailbox_credentials(token_path: str = settings.GOOGLE_WORKSPACE_TOKEN):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    path = settings.resolve_path(token_path)
    if not path.exists():
        raise RuntimeError(
            f"Mailbox token not found at {path}. Run `python -m pm_agent auth` once to connect Gmail."
        )
    # Keep the scopes stored in the token. Passing a different list makes refresh fail.
    creds = Credentials.from_authorized_user_file(str(path))
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as exc:
            raise RuntimeError(
                "The Gmail connection expired or was revoked. Run `python -m pm_agent auth` again."
            ) from exc
        path.write_text(creds.to_json())
    if not creds.valid:
        raise RuntimeError("The Gmail connection is not valid. Run `python -m pm_agent auth` again.")
    return creds


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script", "head"}:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in {"style", "script", "head"} and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _body_text(payload: dict) -> str:
    """Prefer text/plain, fall back to text/html, walking nested multipart parts."""
    plain: list[str] = []
    html: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            html.append(_decode(data))
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    if plain and any(chunk.strip() for chunk in plain):
        return "\n".join(plain).strip()
    return html_to_text("\n".join(html))


class GmailClient:
    def __init__(self, token_path: str = settings.GOOGLE_WORKSPACE_TOKEN):
        self.token_path = token_path
        self._service = None
        self._address = ""

    def _api(self):
        if self._service is None:
            from googleapiclient.discovery import build

            creds = load_mailbox_credentials(self.token_path)
            self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    def address(self) -> str:
        if not self._address:
            profile = self._api().users().getProfile(userId="me").execute()
            self._address = profile.get("emailAddress") or ""
        return self._address

    def search(self, query: str, limit: int = 20) -> list[str]:
        result = self._api().users().messages().list(userId="me", q=query, maxResults=limit).execute()
        return [item["id"] for item in result.get("messages") or []]

    def message(self, message_id: str) -> dict:
        raw = self._api().users().messages().get(userId="me", id=message_id, format="full").execute()
        payload = raw.get("payload") or {}
        headers = {h["name"].casefold(): h["value"] for h in payload.get("headers") or []}
        sent = None
        if headers.get("date"):
            try:
                sent = parsedate_to_datetime(headers["date"]).astimezone(settings.TIMEZONE)
            except (TypeError, ValueError):
                sent = None
        return {
            "id": raw.get("id"),
            "subject": headers.get("subject", ""),
            "from": headers.get("from", ""),
            "date": sent.isoformat(timespec="minutes") if sent else "",
            "text": _body_text(payload),
        }

    def send(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        sender: str | None = None,
        reply_to: str | None = None,
        html: str | None = None,
    ) -> dict:
        mailbox = self.address()
        if html:
            message = MIMEMultipart("alternative")
            message.attach(MIMEText(body, "plain", "utf-8"))
            message.attach(MIMEText(html, "html", "utf-8"))
        else:
            message = MIMEText(body)
        message["From"] = sender or mailbox
        message["To"] = ", ".join(to)
        if cc:
            message["Cc"] = ", ".join(cc)
        if reply_to:
            message["Reply-To"] = reply_to
        elif sender and mailbox and sender.casefold() != mailbox.casefold():
            message["Reply-To"] = sender
        message["Subject"] = subject
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        sent = self._api().users().messages().send(userId="me", body={"raw": raw}).execute()
        return {"id": sent.get("id"), "from": sender or mailbox, "to": to, "cc": cc or []}
