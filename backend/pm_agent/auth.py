"""Google sign-in for the web app. Only identity is requested; mail goes out from the PM mailbox."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import urllib.parse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from pm_agent import settings, store

SESSION_COOKIE = "pm_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 30
SIGN_IN_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]

router = APIRouter()
_pending: dict[str, dict] = {}


def seal(email: str, secret: bytes, issued: int | None = None) -> str:
    body = f"{settings.normalize_email(email)}|{issued or int(time.time())}".encode().hex()
    signature = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def unseal(value: str, secret: bytes) -> str:
    if not value or "." not in value:
        return ""
    body, signature = value.rsplit(".", 1)
    expected = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return ""
    try:
        email, issued = bytes.fromhex(body).decode().rsplit("|", 1)
    except (ValueError, UnicodeDecodeError):
        return ""
    if time.time() - int(issued) > SESSION_MAX_AGE:
        return ""
    return email if settings.allowed(email) else ""


def current_user(request: Request) -> dict | None:
    email = unseal(request.cookies.get(SESSION_COOKIE, ""), request.app.state.secret)
    if not email:
        return None
    from pm_agent.access import account, visible_project_ids

    user = account(email)
    if not user["role"]:
        try:
            taiga = request.app.state.pipeline.services.taiga()
            if visible_project_ids(user, taiga):
                user["role"] = "developer"
        except Exception:
            pass
    return user


def require_user(request: Request) -> dict:
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in with Google first.")
    return user


def _base_url(request: Request) -> str:
    if settings.PUBLIC_URL:
        return settings.PUBLIC_URL
    # Google desktop clients accept loopback redirects. localhost keeps the cookie host stable.
    return f"http://localhost:{request.url.port or settings.PORT}"


def _safe_next(candidate: str) -> str:
    if not candidate:
        return "/"
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    parsed = urllib.parse.urlparse(candidate)
    if parsed.hostname in {"localhost", "127.0.0.1"} or (
        settings.PUBLIC_URL and candidate.startswith(settings.PUBLIC_URL)
    ):
        return candidate
    return "/"


def _flow(redirect_uri: str):
    from google_auth_oauthlib.flow import Flow

    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    client = settings.resolve_path(settings.GOOGLE_OAUTH_CLIENT)
    if not client.exists():
        raise RuntimeError(f"Google OAuth client not found at {client}. Set GOOGLE_OAUTH_CLIENT in .env.")
    return Flow.from_client_secrets_file(str(client), scopes=SIGN_IN_SCOPES, redirect_uri=redirect_uri)


def _error_page(message: str) -> HTMLResponse:
    safe = message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return HTMLResponse(
        "<!doctype html><html><body style='font-family:system-ui;padding:3rem;max-width:40rem'>"
        f"<h2>Sign-in did not complete</h2><p>{safe}</p><p><a href='/'>Back to PM Agent</a></p></body></html>",
        status_code=400,
    )


@router.get("/auth/login")
def login(request: Request, next: str = "", login_hint: str = ""):
    hint = settings.normalize_email(login_hint)
    if hint and unseal(request.cookies.get(SESSION_COOKIE, ""), request.app.state.secret) == hint:
        return RedirectResponse(_safe_next(next))
    try:
        redirect_uri = f"{_base_url(request)}/auth/callback"
        flow = _flow(redirect_uri)
        state = secrets.token_urlsafe(16)
        extra = {"login_hint": hint} if hint and settings.allowed(hint) else {}
        url, _ = flow.authorization_url(state=state, prompt="select_account", include_granted_scopes="true", **extra)
    except Exception as exc:
        return _error_page(f"Could not start Google sign-in: {exc}")
    _pending[state] = {
        "redirect_uri": redirect_uri,
        "verifier": getattr(flow, "code_verifier", None) or "",
        "next": _safe_next(next),
        "at": time.time(),
    }
    for key in [k for k, v in _pending.items() if time.time() - v["at"] > 900]:
        _pending.pop(key, None)
    return RedirectResponse(url)


@router.get("/auth/callback")
def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    if error:
        return _error_page(f"Google returned: {error}")
    pending = _pending.pop(state, None)
    if not pending or not code:
        return RedirectResponse("/")
    try:
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2 import id_token

        flow = _flow(pending["redirect_uri"])
        if pending["verifier"]:
            flow.code_verifier = pending["verifier"]
        flow.fetch_token(code=code)
        claims = id_token.verify_oauth2_token(
            flow.credentials.id_token, GoogleRequest(), flow.client_config["client_id"], clock_skew_in_seconds=10
        )
        email = settings.normalize_email(claims.get("email", ""))
    except Exception as exc:
        return _error_page(f"Sign-in failed: {exc}")
    if not settings.allowed(email):
        return _error_page(f"{email} is not part of the {settings.ALLOWED_DOMAIN} workspace.")
    store.log(email, "auth", f"{settings.display_name(email)} signed in")
    response = RedirectResponse(pending["next"])
    response.set_cookie(
        SESSION_COOKIE,
        seal(email, request.app.state.secret),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=settings.PUBLIC_URL.startswith("https://"),
    )
    return response


@router.post("/auth/logout")
def logout():
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
