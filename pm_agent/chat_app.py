"""Google Chat as a front door to the agent.

Agent PM can deliver events two ways:
- HTTP POST /googlechat on this process (public HTTPS URL in Chat app Connection)
- Cloud Pub/Sub pull (GOOGLE_CHAT_PUBSUB_SUBSCRIPTION)

Each message is answered as the person who sent it.
"""

from __future__ import annotations

import base64
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from langchain_core.messages import HumanMessage

from pm_agent.config import (
    CHAT_PUBSUB_SUBSCRIPTION,
    GOOGLE_CHAT_SERVICE_ACCOUNT,
    MEMORY_DIR,
    first_name,
    member_by_email,
    remember_space,
)
from pm_agent.users import allowed, display_name, has_google, sign_in_url

PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"
CHAT_LIMIT = 3900


def parse_event(raw: dict) -> dict:
    """Read the classic Chat event and the Workspace add-on shape into one dict."""
    if isinstance(raw.get("chat"), dict):
        payload = raw["chat"]
        user = payload.get("user") or {}
        message_payload = payload.get("messagePayload") or {}
        message = message_payload.get("message") or {}
        space = message_payload.get("space") or message.get("space") or {}
        if message:
            kind = "MESSAGE"
        elif "addedToSpacePayload" in payload:
            kind = "ADDED_TO_SPACE"
            space = (payload.get("addedToSpacePayload") or {}).get("space") or space
        else:
            kind = ""
    else:
        kind = raw.get("type") or ""
        user = raw.get("user") or {}
        message = raw.get("message") or {}
        space = raw.get("space") or message.get("space") or {}
    space_type = space.get("spaceType") or space.get("type") or ""
    return {
        "type": kind,
        "email": (user.get("email") or "").strip(),
        "name": user.get("displayName") or "",
        "user_type": user.get("type") or "",
        "space": space.get("name") or "",
        "direct": space_type in {"DM", "DIRECT_MESSAGE"} or bool(space.get("singleUserBotDm")),
        "text": (message.get("argumentText") or message.get("text") or "").strip(),
    }


def split_reply(text: str, limit: int = CHAT_LIMIT) -> list[str]:
    remaining = text.strip() or "Done."
    parts = []
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    parts.append(remaining)
    return parts


class ChatFrontDoor:
    def __init__(self, graph, *, chat_factory=None, sheets_factory=None, memory_dir: Path = MEMORY_DIR, parse_reply=None):
        self.graph = graph
        self.chat_factory = chat_factory or _default_chat
        self.sheets_factory = sheets_factory or _default_sheets
        self.memory_dir = memory_dir
        self.parse_reply = parse_reply

    def reply(self, space: str, text: str) -> None:
        chat = self.chat_factory()
        for part in split_reply(text):
            chat.send(space, part)

    def handle(self, raw: dict) -> str:
        """Returns what the app said, for logging and tests."""
        event = parse_event(raw)
        if event["type"] not in {"MESSAGE", "ADDED_TO_SPACE"}:
            return ""
        if not event["email"] or event["user_type"] == "BOT" or not event["space"]:
            return ""
        email = event["email"]
        if not allowed(email):
            answer = "This agent is only for the delivery team's work accounts."
            self.reply(event["space"], answer)
            return answer

        member = member_by_email(email)
        if event["direct"]:
            remember_space(email, event["space"])

        if event["type"] == "ADDED_TO_SPACE":
            answer = self._welcome(email)
            self.reply(event["space"], answer)
            return answer

        text = event["text"]
        if not text:
            return ""

        if member and event["direct"]:
            from pm_agent.logic import now_ist
            from pm_agent.skills import looks_like_request, record_standup_reply, standup_pending

            moment = now_ist()
            if standup_pending(member, moment, self.memory_dir) and not looks_like_request(text):
                blockers = record_standup_reply(
                    self.sheets_factory(),
                    member,
                    text,
                    now=moment,
                    memory_dir=self.memory_dir,
                    parse_reply=self.parse_reply,
                )
                answer = f"Thanks, {first_name(member['name'])}. Your standup is logged."
                if blockers.strip():
                    answer += " I noted the blocker for today's update."
                self.reply(event["space"], answer)
                return answer

        # Ordinary chat always gets an LLM reply. Mail/Taiga tools need a one-time Google sign-in.
        tool_user = email if has_google(email) else ""
        result = self.graph.invoke(
            {"messages": [HumanMessage(content=text)], "skill": "chat", "user_email": email},
            {"configurable": {"thread_id": f"chat:{email.casefold()}", "user_email": tool_user or email}},
        )
        answer = (result.get("report") or "").strip() or "Hi — I'm here. What do you need?"
        if not has_google(email) and _needs_account(text):
            answer = (
                f"{answer}\n\nTo send mail or change Taiga as you, sign in once: {sign_in_url(email)}"
            )
        self.reply(event["space"], answer)
        return answer

    def _welcome(self, email: str) -> str:
        name = first_name(display_name(email))
        lines = [f"Hi {name}. I'm the PM agent for the delivery team."]
        lines.append("Standup questions arrive here. Reply in this chat and I log your answer.")
        lines.append("Say hi any time — I answer here. Ask me to send mail, add Taiga tasks, or check the sprint.")
        if not has_google(email):
            lines.append(f"Sign in once so mail and Taiga changes go out as you: {sign_in_url(email)}")
        return "\n".join(lines)

    def safe_handle(self, raw: dict) -> None:
        try:
            self.handle(raw)
        except Exception as exc:
            event = parse_event(raw)
            sys.stderr.write(f"Chat event failed for {event.get('email') or 'unknown'}: {exc}\n")
            if event.get("space"):
                try:
                    self.reply(event["space"], f"That did not work: {str(exc).splitlines()[0][:300]}")
                except Exception:
                    pass


def _needs_account(text: str) -> bool:
    probe = text.casefold()
    return any(
        word in probe
        for word in ("mail", "email", "taiga", "project", "task", "story", "send", "create")
    )


def _default_chat():
    from pm_agent.clients import ChatClient

    return ChatClient()


def _default_sheets():
    from pm_agent.clients import SheetsClient

    return SheetsClient()


def _pubsub_service():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    from pm_agent.clients import _resolve

    creds = service_account.Credentials.from_service_account_file(
        str(_resolve(GOOGLE_CHAT_SERVICE_ACCOUNT)), scopes=[PUBSUB_SCOPE]
    )
    return build("pubsub", "v1", credentials=creds, cache_discovery=False)


def listen(door: ChatFrontDoor, stop: threading.Event, subscription: str = CHAT_PUBSUB_SUBSCRIPTION) -> None:
    """Pull Chat events until stop is set. Each event is acknowledged, then handled on a worker."""
    if not subscription:
        sys.stderr.write("GOOGLE_CHAT_PUBSUB_SUBSCRIPTION is not set, so Google Chat messages are not read.\n")
        return
    service = _pubsub_service()
    workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="chat-event")
    subscriptions = service.projects().subscriptions()
    print(f"Listening for Google Chat messages on {subscription}")
    while not stop.is_set():
        try:
            pulled = subscriptions.pull(subscription=subscription, body={"maxMessages": 10}).execute()
        except Exception as exc:
            sys.stderr.write(f"Chat pull failed: {str(exc)[:300]}\n")
            stop.wait(5)
            continue
        received = pulled.get("receivedMessages") or []
        if not received:
            continue
        try:
            subscriptions.acknowledge(
                subscription=subscription, body={"ackIds": [item["ackId"] for item in received]}
            ).execute()
        except Exception as exc:
            sys.stderr.write(f"Chat acknowledge failed: {str(exc)[:300]}\n")
        for item in received:
            data = (item.get("message") or {}).get("data") or ""
            try:
                event = json.loads(base64.b64decode(data).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            workers.submit(door.safe_handle, event)
    workers.shutdown(wait=False)
