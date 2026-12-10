"""Pull Read AI meeting emails from Gmail (IMAP) into raw/meetings/."""
import datetime
import email
import html as htmllib
import imaplib
import re
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from . import wiki
from .config import RAW, env

LEDGER = RAW / ".fetched.json"
DEFAULT_QUERY = "from:read.ai"
DEFAULT_SKIP = (
    r"pre-read|insights from|welcome|trial|upgrade|invoice|receipt|password|verify|"
    r"subscription|weekly|digest|newsletter"
)
SKIP_BODY = re.compile(r"haven.t viewed the meeting report|your report is ready", re.I)
MIN_BODY_CHARS = 1500
SUBJECT_PREFIX = re.compile(
    r"^\s*((re|fwd?|fw)\s*:\s*|read\s*ai\s*(meeting\s*)?(report|recap|notes|summary)\s*[:\-|]\s*"
    r"|(meeting\s*)?(report|recap|notes|summary)\s*(for|:)\s*)",
    re.I,
)
SUBJECT_SUFFIX = re.compile(r"\s*\|\s*read\s*(ai\s*)?meeting\s*report\s*$", re.I)
SUBJECT_DATE = re.compile(r"\s+on\s+([A-Z][a-z]+ \d{1,2}, \d{4})\s*$")
TEXT_ATTACHMENT = re.compile(r"\.(txt|vtt|srt|md)$", re.I)
SESSION_ID = re.compile(r"session_id:([0-9A-HJKMNP-TV-Z]{26})")
NOISE = [
    (re.compile(r"\(\s*https?://[^)]*\)"), ""),
    (re.compile(r"https?://\S+"), ""),
    (re.compile(r"\b[\w-]*(token|statsig_id|_id)[\w-]*:\S{40,}"), ""),
    (re.compile(r"\S{80,}"), ""),
    (re.compile(r"%!s\((?:float64|bool|int)=([^)]*)\)"), r"\1"),
    (re.compile(r"<nil>"), ""),
    (re.compile(r"^[\s\u034f\u200c\u00ad]+$", re.M), ""),
]


def _bracket_value(text, key):
    """Return the contents of `key:[...]` from Read AI's embedded Go-map dump, bracket-matched."""
    start = text.find(" %s:[" % key)
    if start == -1:
        start = text.find("[%s:[" % key)
    if start == -1:
        return None
    i = text.index("[", start + len(key) + 1) + 1
    depth, j = 1, i
    while j < len(text) and depth:
        depth += {"[": 1, "]": -1}.get(text[j], 0)
        j += 1
    return text[i:j - 1]


def _scalar(text, key):
    match = re.search(r"(?:^|[\s\[])%s:(.*?)(?= [a-z_]+:|\]|$)" % key, text)
    return match.group(1).strip() if match else ""


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.?!])\s+(?=[A-Z])", text or "") if s.strip()]


def readai_recap(text):
    """Turn Read AI's recap email (which embeds a Go map dump) into clean markdown, or None."""
    start = text.find("map[action_items:")
    if start == -1:
        start = text.find("map[")
    if start == -1 or "meeting_title:" not in text[start:]:
        return None
    dump = htmllib.unescape(text[start:text.find("\n", start) if "\n" in text[start:] else len(text)])
    dump = re.sub(r"%!s\((?:float64|bool|int)=([^)]*)\)", r"\1", dump).replace("<nil>", "")

    title = _scalar(dump, "meeting_title") or "Untitled meeting"
    lines = ["# %s" % title, ""]
    info = [
        ("Date", _scalar(dump, "meeting_date_string")),
        ("Start", _scalar(dump, "raw_meeting_start_time")),
        ("End", _scalar(dump, "raw_meeting_end_time")),
        ("Platform", _scalar(dump, "meeting_platform")),
        ("Shared by", _scalar(dump, "distributor_names_string")),
    ]
    lines += ["- **%s:** %s" % (k, v) for k, v in info if v]
    summary = _bracket_value(dump, "summary_paragraphs") or _scalar(dump, "summary")
    if summary:
        lines += ["", "## Summary", "", summary.strip()]

    chapters = _bracket_value(dump, "chapters")
    if chapters:
        lines += ["", "## Chapters", ""]
        for name, topics in re.findall(r"map\[chapter:(.*?) topics:\[(.*?)\]\]", chapters):
            lines.append("- **%s**" % name.strip())
            lines += ["  - %s" % t for t in _sentences(topics)]
    for key, heading in (("topics", "Topics"), ("action_items", "Action Items"), ("key_questions", "Key Questions")):
        value = _bracket_value(dump, key) if key != "topics" else _bracket_value(dump[dump.rfind("top_talkers:"):], key)
        items = _sentences(value)
        if items:
            lines += ["", "## %s" % heading, ""] + ["- %s" % i for i in items]
    talkers = _bracket_value(dump, "top_talkers")
    if talkers:
        speakers = re.findall(r"name:(.*?) rank:\S+ talk_time_percentage:(\S+) talk_time_string:([^\]]*)", talkers)
        if speakers:
            lines += ["", "## Speakers (talk time)", ""]
            lines += ["- %s — %s%% (%s)" % (n.strip(), p, t.strip()) for n, p, t in speakers]
    lines += ["", "_Source: Read AI recap email (summary is truncated by Read AI; no full transcript)._"]
    return "\n".join(lines)


def _strip_noise(text):
    text = htmllib.unescape(text)
    for pattern, repl in NOISE:
        text = pattern.sub(repl, text)
    return _clean_text(text)


class _HTMLText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "ul", "ol"}
    SKIP = {"style", "script", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self._skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        elif tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _clean_text(text):
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(html):
    parser = _HTMLText()
    parser.feed(html)
    return _clean_text("".join(parser.parts)), parser.links


def _decode(value):
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _payload_text(part):
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def parse_message(raw_bytes):
    msg = email.message_from_bytes(raw_bytes)
    plain, html, attachments = [], [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        filename = _decode(part.get_filename() or "")
        ctype = part.get_content_type()
        if filename:
            if TEXT_ATTACHMENT.search(filename):
                attachments.append((filename, _payload_text(part)))
        elif ctype == "text/plain":
            plain.append(_payload_text(part))
        elif ctype == "text/html":
            html.append(_payload_text(part))

    links = []
    if html:
        body, links = html_to_text("\n".join(html))
        plain_body = _clean_text("\n".join(plain))
        if len(plain_body) > len(body) * 1.2:
            body = plain_body
    else:
        body = _clean_text("\n".join(plain))
        links = re.findall(r"https?://\S+", body)

    session = SESSION_ID.search(body)
    meeting_id = session.group(1) if session else ""
    recap = readai_recap(body)
    body = recap or _strip_noise(body)
    for name, content in attachments:
        body += "\n\n## Attachment: %s\n\n%s" % (name, content.strip())

    report_url = "https://app.read.ai/analytics/meetings/%s" % meeting_id if meeting_id else next(
        (l for l in links if l.startswith("http") and "read.ai" in l and re.search(r"meeting|report|analytics", l, re.I)),
        "",
    )
    try:
        date = parsedate_to_datetime(msg.get("Date")).date().isoformat()
    except (TypeError, ValueError):
        date = wiki.today()

    subject = _decode(msg.get("Subject"))
    title = SUBJECT_SUFFIX.sub("", subject)
    title = re.sub(r"^[^\w(]+", "", title)
    subject_date = SUBJECT_DATE.search(title)
    if subject_date:
        try:
            date = datetime.datetime.strptime(subject_date.group(1), "%B %d, %Y").date().isoformat()
            title = title[: subject_date.start()]
        except ValueError:
            pass
    title = SUBJECT_PREFIX.sub("", title).strip() or subject or "Untitled meeting"
    timestamps = len(re.findall(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", body))
    has_transcript = bool(attachments) or timestamps >= 15 or bool(
        re.search(r"^\s*(full\s+)?transcript\s*:?\s*$", body, re.I | re.M)
    )
    return {
        "message_id": (msg.get("Message-ID") or "").strip(),
        "subject": subject,
        "title": title,
        "from": _decode(msg.get("From")),
        "date": date,
        "report_url": report_url,
        "readai_meeting_id": meeting_id,
        "format": "readai-recap" if recap else "email",
        "has_transcript": has_transcript,
        "body": body,
    }


def _select_all_mail(conn):
    for box in ('"[Gmail]/All Mail"', '"[Google Mail]/All Mail"', "INBOX"):
        status, _ = conn.select(box, readonly=True)
        if status == "OK":
            return box
    raise RuntimeError("Could not open a Gmail mailbox")


def fetch(query=None, limit=None, log=print):
    user = env("GMAIL_USER", required=True)
    password = env("GMAIL_PASS", required=True).replace(" ", "")
    query = query or env("READAI_GMAIL_QUERY", DEFAULT_QUERY)
    skip = re.compile(env("READAI_SKIP_SUBJECT", DEFAULT_SKIP), re.I)
    ledger = wiki.load_json(LEDGER, {})
    out_dir = RAW / "meetings"
    out_dir.mkdir(parents=True, exist_ok=True)

    conn = imaplib.IMAP4_SSL("imap.gmail.com")
    try:
        conn.login(user, password)
    except imaplib.IMAP4.error as e:
        raise RuntimeError(
            "Gmail login failed (%s). GMAIL_PASS must be a Google App Password with IMAP enabled." % e
        )
    try:
        box = _select_all_mail(conn)
        status, data = conn.uid("SEARCH", "X-GM-RAW", '"%s"' % query.replace('"', '\\"'))
        if status != "OK":
            raise RuntimeError("Gmail search failed: %s" % data)
        uids = data[0].split()
        log("Found %d emails matching '%s' in %s" % (len(uids), query, box))

        saved, without_transcript = 0, 0
        for uid in reversed(uids):
            if limit and saved >= limit:
                break
            key = uid.decode()
            if key in ledger:
                continue
            status, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            item = parse_message(parts[0][1])
            too_short = item["format"] != "readai-recap" and len(item["body"]) < MIN_BODY_CHARS
            if skip.search(item["subject"]) or SKIP_BODY.search(item["body"]) or too_short:
                ledger[key] = {"skipped": item["subject"]}
                continue

            path = out_dir / ("%s-%s.md" % (item["date"], wiki.slugify(item["title"])[:60]))
            if path.exists():
                existing_len = len(wiki.read_page(path)[1])
                if existing_len >= len(item["body"]):
                    ledger[key] = {"duplicate_of": path.name}
                    continue
            body = item.pop("body")
            wiki.write_page(path, dict(item, source="gmail-readai"), body)
            ledger[key] = {"file": path.name, "message_id": item["message_id"]}
            saved += 1
            if not item["has_transcript"]:
                without_transcript += 1
            log("Saved %s" % path.name)
            wiki.save_json(LEDGER, ledger)

        wiki.save_json(LEDGER, ledger)
        log("Fetched %d new meeting emails into raw/meetings/" % saved)
        if without_transcript:
            log(
                "Note: %d emails look like recaps without a full transcript. Turn on "
                "'Include transcript' in Read AI > Account Settings > Report Content, "
                "or download transcripts (.txt) into raw/<project>/." % without_transcript
            )
        return saved
    finally:
        try:
            conn.logout()
        except Exception:
            pass
