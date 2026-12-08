"""Shared agent page: voice/text chat, Google sign-in, and Google Chat listening.

People open this from their own machine, sign in once, then speak or type.
Mail and Taiga changes go out as that person. Google Chat DMs with Agent PM
are answered through HTTP /googlechat and/or Cloud Pub/Sub.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from langchain_core.messages import HumanMessage

from pm_agent.config import (
    GOOGLE_OAUTH_CLIENT,
    GOOGLE_WEB_OAUTH_CLIENT,
    PUBLIC_URL,
    ROOT,
)  # GOOGLE_WEB_OAUTH_CLIENT used for public HTTPS sign-in
from pm_agent.users import (
    USER_SCOPES,
    allowed,
    display_name,
    has_google,
    has_taiga,
    normalize,
    save_google_token,
    save_taiga_token,
)
from pm_agent.voice import PAGE, VoiceApp, _lan_ip


SESSION_COOKIE = "pm_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30


def session_secret(link_token: str) -> bytes:
    raw = (os.environ.get("PM_SESSION_SECRET") or link_token or "pm-agent").encode()
    return hashlib.sha256(raw).digest()


def seal_session(email: str, secret: bytes) -> str:
    payload = normalize(email).encode()
    body = payload.hex()
    sig = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def open_session(value: str, secret: bytes) -> str:
    if not value or "." not in value:
        return ""
    body, sig = value.rsplit(".", 1)
    expected = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return ""
    try:
        email = bytes.fromhex(body).decode()
    except (ValueError, UnicodeDecodeError):
        return ""
    return email if allowed(email) else ""


def public_base(host_header: str, port: int) -> str:
    if PUBLIC_URL:
        return PUBLIC_URL
    host = (host_header or "").split(":", 1)[0].strip() or "127.0.0.1"
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    if host in {"127.0.0.1", "localhost"}:
        return f"http://{host}:{port}"
    return f"http://{host}:{port}"


def oauth_client_is_installed(path: Path | None = None) -> bool:
    """Desktop (installed) clients only allow http://localhost:PORT/ — not /auth/callback."""
    chosen = path or oauth_client_path()
    if not chosen.exists():
        return True
    try:
        data = json.loads(chosen.read_text())
    except (OSError, json.JSONDecodeError):
        return True
    return "installed" in data


def oauth_redirect_uri(port: int) -> str:
    """Local desktop clients use loopback root. Web clients use /auth/callback."""
    if PUBLIC_URL and GOOGLE_WEB_OAUTH_CLIENT:
        return f"{PUBLIC_URL.rstrip('/')}/auth/callback"
    # Prefer localhost over 127.0.0.1 so the session cookie sticks after Google returns.
    if oauth_client_is_installed():
        return f"http://localhost:{port}/"
    return f"http://localhost:{port}/auth/callback"


def oauth_console_hint(port: int) -> str:
    """What to register in Google Cloud Console when redirect_uri_mismatch appears."""
    project = "agent-pm-491405"
    try:
        from pm_agent.config import GOOGLE_CLOUD_PROJECT

        project = GOOGLE_CLOUD_PROJECT or project
    except Exception:
        pass
    redirect = oauth_redirect_uri(port)
    return (
        f"In Google Cloud Console → APIs & Services → Credentials → this OAuth client "
        f"(project {project}), add Authorized redirect URI exactly:\n  {redirect}\n"
        "Also add Authorized JavaScript origin: "
        f"http://localhost:{port}\n"
        "Save, wait ~1 minute, then sign in again from http://localhost "
        f"(not 127.0.0.1)."
    )


def oauth_client_path() -> Path:
    chosen = GOOGLE_WEB_OAUTH_CLIENT or GOOGLE_OAUTH_CLIENT
    path = Path(chosen) if chosen else Path()
    if chosen and not path.is_absolute():
        path = ROOT / path
    return path


def build_oauth_flow(redirect_uri: str):
    from google_auth_oauthlib.flow import Flow

    # Local sign-in uses http://localhost. google-auth-oauthlib blocks that unless this is set.
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    path = oauth_client_path()
    if not path.exists():
        raise FileNotFoundError(
            "Set GOOGLE_OAUTH_CLIENT or GOOGLE_WEB_OAUTH_CLIENT to the OAuth client JSON."
        )
    return Flow.from_client_secrets_file(
        str(path),
        scopes=USER_SCOPES,
        redirect_uri=redirect_uri,
    )


def safe_return_to(candidate: str, token: str, port: int) -> str:
    """Send the browser back on localhost so the session cookie matches the OAuth callback host."""
    # Cookie is set on localhost during /auth/callback. 127.0.0.1 is a different host, so
    # always land on localhost after sign-in or the page looks signed out.
    fallback = f"http://localhost:{port}/?token={token}"
    raw = (candidate or "").strip()
    if not raw:
        return fallback
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return fallback
    host = (parsed.hostname or "").casefold()
    if host in {"127.0.0.1", "localhost"}:
        return fallback
    if host.startswith("192.168."):
        # Office-network pages still finish sign-in on localhost (same machine as the agent).
        return fallback
    if PUBLIC_URL and raw.startswith(PUBLIC_URL):
        query = urllib.parse.parse_qs(parsed.query)
        query["token"] = [token]
        new_query = urllib.parse.urlencode({key: values[0] for key, values in query.items()})
        return urllib.parse.urlunparse(
            (parsed.scheme, parsed.netloc, parsed.path or "/", "", new_query, "")
        )
    return fallback


class AgentApp(VoiceApp):
    """Voice page plus per-person Google and Taiga sign-in."""

    def __init__(self, graph, token: str, secret: bytes, chat_door=None):
        super().__init__(graph, token)
        self.secret = secret
        self.chat_door = chat_door
        # state -> {"redirect": oauth callback URI, "return_to": browser page after sign-in}
        self.oauth_states: dict[str, dict] = {}

    def turn(self, text: str, session: str, user_email: str = "") -> str:
        spoken = text.strip()
        if not spoken:
            return "I did not hear a request."
        if not user_email:
            return "Sign in with Google first so I can work as you."
        if not has_google(user_email):
            return f"Sign in with Google first, {display_name(user_email)}."
        result = self.graph.invoke(
            {
                "messages": [HumanMessage(content=f"[voice] {spoken}")],
                "skill": "",
                "dry_run": False,
                "force": False,
                "user_email": user_email,
            },
            {
                "configurable": {
                    "thread_id": f"voice:{normalize(user_email)}:{session or 'desk'}",
                    "user_email": user_email,
                }
            },
        )
        report = (result.get("report") or "").strip()
        return report or "I finished, but there was nothing to read aloud."

    def whoami(self, email: str) -> dict:
        if not email:
            return {"signed_in": False}
        return {
            "signed_in": True,
            "email": email,
            "name": display_name(email),
            "google": has_google(email),
            "taiga": has_taiga(email),
        }


AUTH_BANNER = """
  <div id="identity" class="identity">
    <p id="who">Sign in with your work Google account. Mail and Taiga then run as you.</p>
    <div class="identity-actions">
      <a id="signin" class="btn" href="/auth/google">Sign in with Google</a>
      <button id="signout" type="button" class="btn ghost" hidden>Sign out</button>
    </div>
    <form id="taiga" class="taiga" hidden>
      <p>Connect Taiga once. The password is used only to create a token and is not stored.</p>
      <input id="taiga-user" name="username" autocomplete="username" placeholder="Taiga username">
      <input id="taiga-pass" name="password" type="password" autocomplete="current-password" placeholder="Taiga password">
      <button type="submit">Connect Taiga</button>
    </form>
  </div>
"""

AUTH_CSS = """
  .identity { flex: 0 0 auto; background: var(--card); border: 1px solid var(--line); border-radius: 1rem; padding: 0.85rem 1rem; }
  .identity p { margin: 0 0 0.55rem; color: var(--muted); font-size: 0.92rem; line-height: 1.4; }
  .identity-actions { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; }
  .btn, .taiga button {
    display: inline-block; font: inherit; border: 0; border-radius: 999px;
    padding: 0.55rem 0.95rem; background: var(--ink); color: #f6f4f0; text-decoration: none; cursor: pointer;
  }
  .btn.ghost { background: transparent; color: var(--ink); border: 1px solid var(--line); }
  .taiga { display: grid; gap: 0.45rem; margin-top: 0.7rem; }
  .taiga input { font: inherit; padding: 0.55rem 0.75rem; border: 1px solid var(--line); border-radius: 0.7rem; background: #fff; }
  #log { min-height: 14rem; flex: 1 1 auto; border: 1px solid var(--line); border-radius: 1rem; background: #fff; padding: 0.75rem; }
  .skills { flex: 0 0 auto; order: 5; }
  .stage { flex: 0 0 auto; }
  main { min-height: 100vh; }
"""

AUTH_SCRIPT = """
let me = { signed_in: false };

async function refreshMe() {
  const response = await fetch("/api/me", { credentials: "include", headers: { "X-Voice-Token": token } });
  me = await response.json();
  const who = document.getElementById("who");
  const signin = document.getElementById("signin");
  const signout = document.getElementById("signout");
  const taiga = document.getElementById("taiga");
  signin.href = "/auth/google?return=" + encodeURIComponent(location.href);
  if (!me.signed_in) {
    who.textContent = "Sign in with your work Google account. Mail and Taiga then run as you.";
    signin.hidden = false;
    signout.hidden = true;
    taiga.hidden = true;
    return;
  }
  who.textContent = "Signed in as " + me.name + " (" + me.email + "). Mail goes out from this account.";
  signin.hidden = true;
  signout.hidden = false;
  taiga.hidden = !!me.taiga;
}

document.getElementById("signout").addEventListener("click", async () => {
  await fetch("/auth/logout", { method: "POST", credentials: "include", headers: { "X-Voice-Token": token } });
  me = { signed_in: false };
  refreshMe();
});

document.getElementById("taiga").addEventListener("submit", async (event) => {
  event.preventDefault();
  const username = document.getElementById("taiga-user").value.trim();
  const password = document.getElementById("taiga-pass").value;
  if (!username || !password) return;
  const response = await fetch("/api/taiga", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", "X-Voice-Token": token },
    body: JSON.stringify({ username, password })
  });
  const payload = await response.json();
  document.getElementById("taiga-pass").value = "";
  if (!response.ok) {
    pushMessage("agent", payload.error || "Taiga login failed.");
    return;
  }
  pushMessage("agent", "Taiga is connected as " + (payload.username || username) + ".");
  refreshMe();
});

refreshMe();
"""


def agent_page() -> str:
    page = PAGE
    skills_block = """  <section class="skills">
    <h2>Skills</h2>
    <div class="grid">
      <div class="skill"><time>09:00</time><strong>Standup</strong><span>Asks the delivery team.</span></div>
      <div class="skill"><time>10:00</time><strong>Collect</strong><span>Logs the replies.</span></div>
      <div class="skill"><time>10:30</time><strong>Reminder</strong><span>One reminder if someone is missing.</span></div>
      <div class="skill"><time>11:00</time><strong>Digest</strong><span>Writes the account manager.</span></div>
      <div class="skill"><time>09:00 · 13:00 · 17:00</time><strong>Stale</strong><span>Nudges tasks that have sat too long.</span></div>
    </div>
  </section>
"""
    # Header, identity, chat, composer, then skills — so the conversation stays on screen.
    page = page.replace(skills_block, "", 1)
    page = page.replace(
        "  </header>\n  <section id=\"log\"",
        "  </header>\n" + AUTH_BANNER + "  <section id=\"log\"",
        1,
    )
    page = page.replace(
        "  </section>\n</main>",
        "  </section>\n" + skills_block + "</main>",
        1,
    )
    page = page.replace(
        "  @media (max-width: 720px) {",
        AUTH_CSS + "  @media (max-width: 720px) {",
        1,
    )
    page = page.replace(
        'headers: { "Content-Type": "application/json", "X-Voice-Token": token },',
        'credentials: "include", headers: { "Content-Type": "application/json", "X-Voice-Token": token },',
        1,
    )
    page = page.replace(
        'headers: { "Content-Type": blob.type || "audio/webm", "X-Voice-Token": token, "X-Voice-Session": session },',
        'credentials: "include", headers: { "Content-Type": blob.type || "audio/webm", "X-Voice-Token": token, "X-Voice-Session": session },',
        1,
    )
    page = page.replace(
        "document.getElementById(\"typed\").addEventListener(\"submit\", (event) => {",
        AUTH_SCRIPT + "\ndocument.getElementById(\"typed\").addEventListener(\"submit\", (event) => {",
        1,
    )
    page = page.replace(
        "async function ask(text) {\n  stopSpeaking();",
        "async function ask(text) {\n  if (!me.signed_in) { pushMessage(\"agent\", \"Sign in with Google first.\"); return; }\n  stopSpeaking();",
        1,
    )
    page = page.replace(
        "async function askAudio(blob) {\n  const mine = pushMessage(\"user\", \"…\");",
        "async function askAudio(blob) {\n  if (!me.signed_in) { pushMessage(\"agent\", \"Sign in with Google first.\"); setState(\"ready\", \"Sign in first.\"); return; }\n  const mine = pushMessage(\"user\", \"…\");",
        1,
    )
    return page


def make_server(app: AgentApp, host: str, port: int) -> ThreadingHTTPServer:
    page = agent_page()

    class Handler(BaseHTTPRequestHandler):
        def _query(self) -> dict:
            parsed = urllib.parse.urlparse(self.path)
            return urllib.parse.parse_qs(parsed.query)

        def _path(self) -> str:
            return urllib.parse.urlparse(self.path).path

        def _cookie_email(self) -> str:
            raw = self.headers.get("Cookie", "")
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(SESSION_COOKIE)
            if not morsel:
                return ""
            return open_session(morsel.value, app.secret)

        def _set_session(self, email: str) -> None:
            self.send_header(
                "Set-Cookie",
                f"{SESSION_COOKIE}={seal_session(email, app.secret)}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_MAX_AGE}",
            )

        def _clear_session(self) -> None:
            self.send_header(
                "Set-Cookie",
                f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
            )

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self._path()
            query = self._query()
            # Desktop OAuth returns to http://localhost:PORT/?code=...&state=...
            if path in {"/", "/index.html", "/auth/callback"} and (query.get("code") or query.get("error")):
                self._auth_callback()
                return
            if path in {"/", "/index.html"}:
                self._send(200, page.encode(), "text/html; charset=utf-8")
                return
            if path == "/api/me":
                if self.headers.get("X-Voice-Token", "") != app.token:
                    self._json(401, {"error": "This link is missing its access token."})
                    return
                self._json(200, app.whoami(self._cookie_email()))
                return
            if path == "/auth/google":
                try:
                    port = self.server.server_address[1]
                    redirect = oauth_redirect_uri(port)
                    return_to = safe_return_to(
                        (query.get("return") or [""])[0],
                        app.token,
                        port,
                    )
                    flow = build_oauth_flow(redirect)
                    auth_url, state = flow.authorization_url(
                        access_type="offline",
                        prompt="consent",
                        login_hint=(query.get("hint") or [""])[0],
                    )
                    # Google requires the same PKCE verifier on the token exchange.
                    app.oauth_states[state] = {
                        "redirect": redirect,
                        "return_to": return_to,
                        "code_verifier": getattr(flow, "code_verifier", None) or "",
                    }
                    self.send_response(302)
                    self.send_header("Location", auth_url)
                    self.end_headers()
                except Exception as exc:
                    sys.stderr.write(f"auth/google failed: {exc}\n")
                    port = self.server.server_address[1]
                    self._auth_error(
                        f"Could not start Google sign-in: {exc}\n\n{oauth_console_hint(port)}"
                    )
                return
            self._send(404, b"Not found", "text/plain; charset=utf-8")

        def _auth_error(self, message: str) -> None:
            port = self.server.server_address[1]
            home = f"http://localhost:{port}/?token={urllib.parse.quote(app.token)}"
            safe = (
                message.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            body = (
                "<!DOCTYPE html><html><body style='font-family:sans-serif;padding:2rem'>"
                f"<p>{safe}</p>"
                f"<p><a href='{home}'>Back to the agent</a></p>"
                "</body></html>"
            ).encode()
            self._send(400, body, "text/html; charset=utf-8")

        def _auth_callback(self) -> None:
            query = self._query()
            state = (query.get("state") or [""])[0]
            code = (query.get("code") or [""])[0]
            port = self.server.server_address[1]
            home = f"http://localhost:{port}/?token={app.token}"
            pending = app.oauth_states.pop(state, None)
            if query.get("error"):
                detail = (query.get("error_description") or query.get("error") or ["unknown"])[0]
                self._auth_error(f"Google sign-in was denied: {detail}")
                return
            if not code:
                self._auth_error("Google did not return a sign-in code. Open the agent link and try again.")
                return
            if not pending:
                # Refreshing the callback reuses a spent state. Send them home.
                self.send_response(302)
                self.send_header("Location", home)
                self.end_headers()
                return
            redirect = pending["redirect"]
            return_to = pending.get("return_to") or home
            try:
                flow = build_oauth_flow(redirect)
                verifier = pending.get("code_verifier") or ""
                if verifier:
                    flow.code_verifier = verifier
                flow.fetch_token(code=code)
                creds = flow.credentials
                from googleapiclient.discovery import build

                profile = (
                    build("oauth2", "v2", credentials=creds, cache_discovery=False)
                    .userinfo()
                    .get()
                    .execute()
                )
                email = normalize(profile.get("email") or "")
                if not allowed(email):
                    self._auth_error("This agent is only for the delivery team's work accounts.")
                    return
                save_google_token(email, creds.to_json())
            except Exception as exc:
                sys.stderr.write(f"auth/callback failed: {exc}\n")
                self._auth_error(
                    f"Sign-in failed: {exc}. "
                    "Open the This computer link (127.0.0.1), then try Sign in again."
                )
                return
            self.send_response(302)
            self._set_session(email)
            self.send_header("Location", return_to)
            self.end_headers()
            sys.stderr.write(f"Signed in {email}, returning to agent page.\n")

        def do_POST(self) -> None:
            path = self._path()
            if path == "/auth/logout":
                self.send_response(200)
                self._clear_session()
                body = b'{"ok":true}'
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            length = int(self.headers.get("Content-Length") or "0")
            if length < 0 or length > 8_000_000:
                self._json(400, {"error": "Empty request."})
                return
            raw = self.rfile.read(length) if length else b""
            # Agent PM Chat app HTTP endpoint (no voice token). Reply async via Chat API.
            if path in {"/googlechat", "/google-chat", "/chat"}:
                if not app.chat_door:
                    self._json(503, {"error": "Chat listener is not ready."})
                    return
                try:
                    event = json.loads(raw.decode() or "{}")
                except json.JSONDecodeError:
                    self._json(400, {"error": "Invalid JSON."})
                    return
                threading.Thread(
                    target=app.chat_door.safe_handle,
                    args=(event,),
                    daemon=True,
                    name="chat-http",
                ).start()
                self._json(200, {})
                return
            if self.headers.get("X-Voice-Token", "") != app.token:
                self._json(401, {"error": "This link is missing its access token."})
                return
            email = self._cookie_email()
            if path == "/api/taiga":
                if not email:
                    self._json(401, {"error": "Sign in with Google first."})
                    return
                try:
                    payload = json.loads(raw.decode() or "{}")
                    from pm_agent.clients import taiga_sign_in

                    tokens = taiga_sign_in(str(payload.get("username") or ""), str(payload.get("password") or ""))
                    save_taiga_token(email, tokens)
                    self._json(200, {"username": tokens.get("username") or "", "full_name": tokens.get("full_name") or ""})
                except Exception as exc:
                    self._json(400, {"error": str(exc).splitlines()[0][:300]})
                return
            if path != "/api/turn":
                self._json(404, {"error": "Not found"})
                return
            if not email:
                self._json(401, {"error": "Sign in with Google first so I can work as you."})
                return
            content_type = self.headers.get("Content-Type", "")
            session_id = self.headers.get("X-Voice-Session", "") or "voice"
            try:
                if "application/json" in content_type:
                    payload = json.loads(raw.decode() or "{}")
                    reply = app.turn(str(payload.get("text") or ""), str(payload.get("session") or session_id), email)
                    body = {"reply": reply}
                else:
                    heard = app.transcribe(raw, content_type)
                    reply = app.turn(heard, session_id, email) if heard else "I could not make out any words."
                    body = {"reply": reply, "heard": heard}
            except Exception as exc:
                from pm_agent.users import SignInRequired

                message = str(exc).split("\n")[0][:300]
                status = 401 if isinstance(exc, SignInRequired) else 500
                self._json(status, {"error": message})
                return
            self._json(200, body)

        def log_message(self, fmt: str, *args) -> None:
            path = self._path()
            sys.stderr.write(f"{self.command} {path}\n")

    return ThreadingHTTPServer((host, port), Handler)


def _start_scheduler(stop: threading.Event) -> object:
    """Weekday standup watch in the background. Returns the scheduler."""
    from zoneinfo import ZoneInfo

    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    from pm_agent.config import COLLECT_EVERY_MINUTES, IST_NAME, MEMORY_DIR, STANDUP_WAIT_MINUTES
    from pm_agent.logic import now_ist, reply_still_open
    from pm_agent.skills import _digest_already_sent, _load_json, execute

    zone = ZoneInfo(IST_NAME)
    scheduler = BackgroundScheduler(timezone=zone)

    def run_skill(skill: str) -> None:
        if stop.is_set():
            return
        print(f"\n--- {skill} ---", flush=True)
        try:
            print(execute(skill), flush=True)
        except Exception as exc:
            print(f"{skill} failed: {exc}", file=sys.stderr, flush=True)

    def watch_standups() -> None:
        if stop.is_set():
            return
        moment = now_ist()
        if moment.weekday() >= 5:
            return
        print(f"\n--- collect ({moment.strftime('%H:%M')}) ---", flush=True)
        try:
            print(execute("collect"), flush=True)
        except Exception as exc:
            print(f"collect failed: {exc}", file=sys.stderr, flush=True)
            return
        if _digest_already_sent(MEMORY_DIR, moment.date()):
            return
        sent = _load_json(MEMORY_DIR / "standup-state.json").get(moment.date().isoformat(), {})
        if not sent:
            return
        from datetime import datetime

        waiting = any(reply_still_open(datetime.fromisoformat(raw), moment) for raw in sent.values())
        if waiting:
            print(
                f"Digest waiting: still inside the {STANDUP_WAIT_MINUTES}-minute window.",
                flush=True,
            )
            return
        print("\n--- digest ---", flush=True)
        try:
            print(execute("digest"), flush=True)
        except Exception as exc:
            print(f"digest failed: {exc}", file=sys.stderr, flush=True)

    weekdays = "mon-fri"
    scheduler.add_job(lambda: run_skill("standup"), CronTrigger(day_of_week=weekdays, hour=9, minute=0))
    scheduler.add_job(lambda: run_skill("stale"), CronTrigger(day_of_week=weekdays, hour="9,13,17", minute=0))
    scheduler.add_job(watch_standups, IntervalTrigger(minutes=COLLECT_EVERY_MINUTES), id="standup-watch")
    scheduler.start()
    print(
        f"Schedule on ({IST_NAME}): standup 09:00, collect every {COLLECT_EVERY_MINUTES} min, "
        f"manager mail after {STANDUP_WAIT_MINUTES} min, stale 09:00/13:00/17:00.",
        flush=True,
    )
    return scheduler


def serve_agent(host: str = "0.0.0.0", port: int | None = None) -> None:
    """One process: voice/text page, Google Chat replies, and the weekday standup schedule."""
    from langgraph.checkpoint.memory import MemorySaver

    from pm_agent.chat_app import ChatFrontDoor, listen
    from pm_agent.config import CHAT_PUBSUB_SUBSCRIPTION, COLLECT_EVERY_MINUTES, STANDUP_WAIT_MINUTES
    from pm_agent.graph import build_graph

    chosen = port or int(os.environ.get("PM_VOICE_PORT") or "8765")
    token = (os.environ.get("PM_VOICE_TOKEN") or "").strip() or secrets.token_urlsafe(6)
    graph = build_graph(checkpointer=MemorySaver())
    door = ChatFrontDoor(graph)
    app = AgentApp(graph, token, session_secret(token), chat_door=door)
    server = make_server(app, host, chosen)
    bound = server.server_address[1]
    stop = threading.Event()
    scheduler = _start_scheduler(stop)

    print(
        "Agent PM Chat HTTP endpoint: POST /googlechat "
        "(set the Chat app Connection to this public HTTPS URL, or use Cloud Pub/Sub).",
        flush=True,
    )
    if CHAT_PUBSUB_SUBSCRIPTION:
        threading.Thread(target=listen, args=(door, stop), daemon=True).start()
        print("Google Chat Pub/Sub listener is on.", flush=True)
    else:
        print(
            "GOOGLE_CHAT_PUBSUB_SUBSCRIPTION is empty. "
            "Live Agent PM DMs need either a public HTTPS URL pointing at /googlechat, "
            "or Cloud Pub/Sub on project agent-pm-491405.",
            flush=True,
        )

    local = f"http://localhost:{bound}/?token={token}"
    shared = f"http://{_lan_ip()}:{bound}/?token={token}"
    print("All services are running in this one process.", flush=True)
    print(f"Voice / text page — this computer: {local}", flush=True)
    print("(Use localhost, not 127.0.0.1, so Google sign-in stays signed in.)", flush=True)
    print(f"Voice / text page — office network: {shared}", flush=True)
    if PUBLIC_URL:
        print(f"Public URL: {PUBLIC_URL}/?token={token}", flush=True)
    print(
        f"Standup watch: collect every {COLLECT_EVERY_MINUTES} min, "
        f"manager mail after {STANDUP_WAIT_MINUTES} min.",
        flush=True,
    )
    print("Sign in on the page for mail/Taiga as yourself. Press Ctrl+C to stop everything.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAll services stopped.", flush=True)
    finally:
        stop.set()
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass
        server.server_close()
