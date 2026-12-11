"""FastAPI application: API, Google sign-in, the built React app, and the inbox schedule."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from pm_agent import api, auth, db, settings, store
from pm_agent.services import Pipeline, Services

NOT_BUILT = """<!doctype html><html><body style="font-family:system-ui;padding:3rem">
<h2>PM Agent API is running</h2>
<p>The web app has not been built yet. Run <code>npm install && npm run build</code> in <code>frontend/</code>,
or run <code>npm run dev</code> there and open <a href="http://localhost:5173">http://localhost:5173</a>.</p>
</body></html>"""


def scheduled_inbox_check(pipeline: Pipeline) -> None:
    moment = datetime.now(settings.TIMEZONE)
    if moment.weekday() >= 5 or not 8 <= moment.hour < 21:
        return
    if not store.get_settings().get("auto_poll", True):
        return
    try:
        result = pipeline.ingest_inbox(actor="scheduler")
        if result.get("added"):
            print(f"Inbox check: {len(result['added'])} new Read.ai recap(s).", flush=True)
    except Exception as exc:
        sys.stderr.write(f"Inbox check failed: {exc}\n")


def _checkin(pipeline: Pipeline, moment: str) -> None:
    from pm_agent import chat

    try:
        sent = chat.run_checkins(pipeline, moment)
        if sent:
            print(f"{moment} check-in sent to {sent} people.", flush=True)
    except Exception as exc:
        sys.stderr.write(f"{moment} check-in failed: {exc}\n")


def _morning_mail(pipeline: Pipeline, kind: str) -> None:
    from pm_agent import digest

    try:
        sent = digest.send_developer_mails(pipeline) if kind == "developer" else digest.send_manager_mail(pipeline)
        if sent:
            print(f"{kind} mail sent to {len(sent)} people.", flush=True)
    except Exception as exc:
        sys.stderr.write(f"{kind} mail failed: {exc}\n")


def _start_scheduler(pipeline: Pipeline):
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler = BackgroundScheduler(timezone=settings.TIMEZONE)
    scheduler.add_job(
        _checkin,
        CronTrigger(day_of_week="mon-fri", hour=9, minute=15, timezone=settings.TIMEZONE),
        args=[pipeline, "morning"],
        id="morning",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _checkin,
        CronTrigger(day_of_week="mon-fri", hour=18, minute=0, timezone=settings.TIMEZONE),
        args=[pipeline, "evening"],
        id="evening",
        max_instances=1,
        coalesce=True,
    )
    if settings.SCHEDULED_MAIL:
        for kind, (hour, minute) in (("developer", settings.DEVELOPER_MAIL_TIME), ("manager", settings.MANAGER_MAIL_TIME)):
            scheduler.add_job(
                _morning_mail,
                CronTrigger(day_of_week=settings.MAIL_DAYS, hour=hour, minute=minute, timezone=settings.TIMEZONE),
                args=[pipeline, kind],
                id=f"{kind}-mail",
                max_instances=1,
                coalesce=True,
                misfire_grace_time=3600,
            )
    scheduler.add_job(
        scheduled_inbox_check,
        IntervalTrigger(minutes=max(settings.INBOX_POLL_MINUTES, 1)),
        args=[pipeline],
        id="inbox",
        next_run_time=datetime.now(settings.TIMEZONE),
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    return scheduler


def create_app(services: Services | None = None, *, schedule: bool = False, inline_jobs: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init()
        try:
            app.state.pipeline.sync_projects()
        except Exception as exc:
            sys.stderr.write(f"Could not load projects from Taiga: {exc}\n")
        scheduler = _start_scheduler(app.state.pipeline) if schedule else None
        yield
        if scheduler:
            scheduler.shutdown(wait=False)

    app = FastAPI(title="PM Agent", lifespan=lifespan)
    app.state.secret = settings.session_secret()
    app.state.pipeline = Pipeline(services, inline=inline_jobs)
    app.include_router(auth.router)
    app.include_router(api.router)

    assets = settings.FRONTEND_DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith(("api/", "auth/")):
            return HTMLResponse("Not found", status_code=404)
        target = settings.FRONTEND_DIST / path
        if path and target.is_file() and settings.FRONTEND_DIST in target.resolve().parents:
            return FileResponse(target)
        index = settings.FRONTEND_DIST / "index.html"
        return FileResponse(index) if index.exists() else HTMLResponse(NOT_BUILT)

    return app
