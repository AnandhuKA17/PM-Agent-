"""Turn a Read.ai recap email into a meeting record."""

from __future__ import annotations

import re

# Read.ai recap footers carry no meeting content.
FOOTER_MARKERS = (
    "unsubscribe",
    "manage your notification",
    "manage notifications",
    "you received this email because",
    "update your preferences",
    "read ai, inc",
    "read.ai, inc",
)

TITLE_PREFIXES = (
    "meeting recap:",
    "meeting report:",
    "recap:",
    "report:",
    "your meeting report for",
    "your meeting recap for",
    "summary:",
)


def matches(message: dict, keyword: str) -> bool:
    """Only recaps of the standup meeting. An empty keyword accepts every Read.ai recap."""
    probe = keyword.strip().casefold()
    if not probe:
        return True
    return probe in (message.get("subject") or "").casefold() or probe in (message.get("text") or "")[:600].casefold()


def meeting_title(subject: str) -> str:
    title = (subject or "").strip()
    lowered = title.casefold()
    for prefix in TITLE_PREFIXES:
        if lowered.startswith(prefix):
            title = title[len(prefix):].strip(" -–—:")
            break
    return title or "Standup"


def clean_text(text: str) -> str:
    kept = []
    for line in (text or "").splitlines():
        low = line.strip().casefold()
        if any(marker in low for marker in FOOTER_MARKERS):
            break
        kept.append(line.rstrip())
    cleaned = "\n".join(kept)
    cleaned = re.sub(r"https?://\S{120,}", "[link]", cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def to_meeting(message: dict) -> dict:
    return {
        "external_id": f"gmail:{message['id']}",
        "title": meeting_title(message.get("subject", "")),
        "meeting_date": (message.get("date") or "")[:10],
        "content": clean_text(message.get("text", "")),
    }
