"""Read AI REST API: OAuth setup + full transcript download into raw/meetings/."""
import base64
import datetime
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import wiki
from .config import RAW, ROOT

TOKENS = ROOT / ".readai.json"
API = "https://api.read.ai"
TOKEN_URL = "https://authn.read.ai/oauth2/token"
REDIRECT = "https://api.read.ai/oauth/ui"
EXPAND = ["summary", "chapter_summaries", "action_items", "key_questions", "topics", "transcript"]
_lock = threading.Lock()


def _request(url, data=None, headers=None, method=None):
    body = None
    headers = dict(headers or {})
    if isinstance(data, dict) and headers.get("Content-Type") == "application/json":
        body = json.dumps(data).encode()
    elif isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode()
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(detail)
        except ValueError:
            return e.code, {"error": detail[:500]}


def configured():
    return bool(wiki.load_json(TOKENS, {}).get("refresh_token"))


def register(log=print):
    state = wiki.load_json(TOKENS, {})
    if not state.get("client_id"):
        status, data = _request(API + "/oauth/register", {
            "client_name": "PM Second Brain",
            "redirect_uris": [REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "openid email offline_access profile meeting:read mcp:execute",
            "token_endpoint_auth_method": "client_secret_basic",
        }, {"Content-Type": "application/json"})
        if status >= 300 or "client_id" not in data:
            raise RuntimeError("Read AI client registration failed (%s): %s" % (status, data))
        state = {"client_id": data["client_id"], "client_secret": data["client_secret"]}
        wiki.save_json(TOKENS, state)
    log("Read AI OAuth client is ready.\n")
    log("1. Open %s" % REDIRECT)
    log("2. Client ID:     %s" % state["client_id"])
    log("   Client Secret: %s" % state["client_secret"])
    log("3. Click 'Start OAuth Flow', sign in to Read AI, click 'Allow Access'.")
    log("4. On the final screen click 'Copy Command', then run:")
    log("   python3 brain.py readai-login '<paste the copied command here>'")
    return state


def _basic(state):
    raw = "%s:%s" % (state["client_id"], state["client_secret"])
    return "Basic " + base64.b64encode(raw.encode()).decode()


def _store_tokens(state, data):
    state["access_token"] = data["access_token"]
    state["refresh_token"] = data.get("refresh_token") or state.get("refresh_token")
    state["expires_at"] = time.time() + int(data.get("expires_in", 600)) - 60
    wiki.save_json(TOKENS, state)


def login(pasted, log=print):
    """Accept the 'Copy Command' curl text (or the token JSON) from the Read AI OAuth page."""
    state = wiki.load_json(TOKENS, {})
    if not state.get("client_id"):
        raise RuntimeError("Run `python3 brain.py readai-setup` first.")
    pasted = pasted.strip()
    if pasted.startswith("{"):
        _store_tokens(state, json.loads(pasted))
    else:
        code = re.search(r"code=([^\"'\s&]+)", pasted)
        verifier = re.search(r"code_verifier=([^\"'\s&]+)", pasted)
        if not code:
            raise RuntimeError("Could not find code=... in the pasted text.")
        form = {"grant_type": "authorization_code", "code": code.group(1), "redirect_uri": REDIRECT}
        if verifier:
            form["code_verifier"] = verifier.group(1)
        status, data = _request(TOKEN_URL, form, {"Authorization": _basic(state)})
        if status >= 300 or "access_token" not in data:
            raise RuntimeError("Token exchange failed (%s): %s" % (status, data))
        _store_tokens(state, data)
    status, data = _request(API + "/v1/meetings?limit=1", headers={"Authorization": "Bearer " + access_token()})
    log("Read AI connected." if status == 200 else "Connected, but test call returned %s: %s" % (status, data))


def access_token():
    with _lock:
        state = wiki.load_json(TOKENS, {})
        if not state.get("refresh_token"):
            raise RuntimeError("Read AI is not connected. Run `python3 brain.py readai-setup`.")
        if state.get("access_token") and time.time() < state.get("expires_at", 0):
            return state["access_token"]
        for attempt in range(3):
            status, data = _request(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": state["refresh_token"]},
                                    {"Authorization": _basic(state)})
            if status == 200 and "access_token" in data:
                _store_tokens(state, data)
                return state["access_token"]
            if status < 500:
                break
            time.sleep(2)
        raise RuntimeError("Read AI token refresh failed (%s): %s. Re-run readai-setup." % (status, data))


def _get(path, params=None):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    for attempt in range(4):
        status, data = _request(url, headers={"Authorization": "Bearer " + access_token(), "Accept": "application/json"})
        if status == 429:
            time.sleep(30)
            continue
        if status == 401 and attempt == 0:
            state = wiki.load_json(TOKENS, {})
            state["expires_at"] = 0
            wiki.save_json(TOKENS, state)
            continue
        return status, data
    return status, data


def _as_lines(value):
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    lines = []
    for item in value:
        if isinstance(item, dict):
            text = item.get("text") or item.get("title") or item.get("description") or ""
            extra = item.get("description") if item.get("title") and item.get("description") else ""
            lines.append("%s%s" % (text, (" — " + extra) if extra else ""))
        else:
            lines.append(str(item))
    return [l for l in lines if l]


def _clock(ms, start_ms):
    seconds = max(0, int((ms - start_ms) / 1000)) if ms and start_ms else 0
    return "%02d:%02d:%02d" % (seconds // 3600, seconds % 3600 // 60, seconds % 60)


def render(meeting):
    start = meeting.get("start_time_ms") or 0
    date = datetime.datetime.fromtimestamp(start / 1000).date().isoformat() if start else wiki.today()
    lines = ["# %s" % meeting.get("title", "Untitled meeting"), ""]
    owner = (meeting.get("owner") or {}).get("name")
    lines.append("- **Date:** %s" % date)
    if owner:
        lines.append("- **Owner:** %s" % owner)
    if meeting.get("platform"):
        lines.append("- **Platform:** %s" % meeting["platform"])
    people = [p.get("name") or p.get("email") for p in meeting.get("participants") or [] if p.get("attended", True)]
    if people:
        lines.append("- **Participants:** %s" % ", ".join(p for p in people if p))
    if meeting.get("summary"):
        lines += ["", "## Summary", "", str(meeting["summary"]).strip()]
    for key, heading in (("chapter_summaries", "Chapters"), ("topics", "Topics"),
                         ("action_items", "Action Items"), ("key_questions", "Key Questions")):
        items = _as_lines(meeting.get(key))
        if items:
            lines += ["", "## %s" % heading, ""] + ["- %s" % i for i in items]

    transcript = meeting.get("transcript") or {}
    turns = transcript.get("turns") or []
    if turns:
        lines += ["", "## Transcript", ""]
        current, buffer, stamp = None, [], ""
        for turn in turns:
            speaker = (turn.get("speaker") or {}).get("name") or "Unknown"
            if speaker != current and buffer:
                lines.append("[%s] **%s:** %s" % (stamp, current, " ".join(buffer)))
                buffer = []
            if not buffer:
                stamp = _clock(turn.get("start_time_ms"), start)
            current = speaker
            buffer.append((turn.get("text") or "").strip())
        if buffer:
            lines.append("[%s] **%s:** %s" % (stamp, current, " ".join(buffer)))
    elif transcript.get("text"):
        lines += ["", "## Transcript", "", transcript["text"]]
    return date, "\n".join(lines), bool(turns or transcript.get("text"))


def _raw_by_meeting_id():
    found = {}
    for path in (RAW / "meetings").glob("*.md") if (RAW / "meetings").exists() else []:
        meta, _ = wiki.read_page(path)
        if meta.get("readai_meeting_id"):
            found[meta["readai_meeting_id"]] = (path, meta)
    return found


def fetch_transcripts(discover=True, log=print):
    """Upgrade raw meeting files to full transcripts; optionally add meetings only visible via the API."""
    known = _raw_by_meeting_id()
    ids = list(known)
    if discover:
        cursor, pages = None, 0
        while True:
            params = {"limit": 10}
            if cursor:
                params["cursor"] = cursor
            status, data = _get("/v1/meetings", params)
            if status != 200:
                log("Listing meetings failed (%s): %s" % (status, data))
                break
            for m in data.get("data") or []:
                if m.get("end_time_ms") and m["id"] not in ids:
                    ids.append(m["id"])
            pages += 1
            if not data.get("has_more") or not data.get("data") or pages > 200:
                break
            cursor = data["data"][-1]["id"]
        log("Read AI API: %d meetings (%d already from Gmail)" % (len(ids), len(known)))

    upgraded, added, missing = 0, 0, 0
    out_dir = RAW / "meetings"
    out_dir.mkdir(parents=True, exist_ok=True)
    for meeting_id in ids:
        path, meta = known.get(meeting_id, (None, {}))
        if meta.get("has_transcript") and meta.get("format") == "readai-api":
            continue
        status, data = _get("/v1/meetings/%s" % meeting_id, {"expand[]": EXPAND})
        if status != 200:
            missing += 1
            log("  %s: not accessible (%s)" % (meta.get("title") or meeting_id, status))
            continue
        date, body, has_transcript = render(data)
        if not has_transcript and path:
            missing += 1
            log("  %s %s: no transcript available" % (date, data.get("title")))
            continue
        new_meta = dict(meta) if meta else {"source": "readai-api"}
        new_meta.update({
            "title": data.get("title") or meta.get("title", ""),
            "date": date,
            "readai_meeting_id": meeting_id,
            "report_url": data.get("report_url") or meta.get("report_url", ""),
            "format": "readai-api",
            "has_transcript": has_transcript,
        })
        if not path:
            path = out_dir / ("%s-%s.md" % (date, wiki.slugify(new_meta["title"])[:60]))
            n = 2
            while path.exists():
                path = out_dir / ("%s-%s-%d.md" % (date, wiki.slugify(new_meta["title"])[:60], n))
                n += 1
            added += 1
        else:
            upgraded += 1
        wiki.write_page(path, new_meta, body)
        log("  %s %s: %s" % (date, new_meta["title"], "full transcript" if has_transcript else "summary only"))
        time.sleep(0.7)
    log("Read AI: %d upgraded to full transcripts, %d new meetings, %d unavailable" % (upgraded, added, missing))
    return upgraded + added
