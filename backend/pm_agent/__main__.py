"""Command line.

  python -m pm_agent serve         run the web app and the Read.ai inbox schedule
  python -m pm_agent auth          connect the PM mailbox (Gmail read + send)
  python -m pm_agent check-inbox   look for new Read.ai recaps once and analyse them
"""

from __future__ import annotations

import argparse
import sys


def serve(host: str, port: int) -> None:
    import uvicorn

    from pm_agent import settings
    from pm_agent.main import create_app

    print(f"PM Agent: http://localhost:{port}", flush=True)
    print(f"Read.ai inbox check every {settings.INBOX_POLL_MINUTES} min on weekdays.", flush=True)
    uvicorn.run(create_app(schedule=True), host=host, port=port, log_level="info")


def auth() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    from pm_agent import settings
    from pm_agent.gmail import MAILBOX_SCOPES

    client = settings.resolve_path(settings.GOOGLE_OAUTH_CLIENT)
    if not client.exists():
        sys.exit(f"Google OAuth client not found at {client}. Set GOOGLE_OAUTH_CLIENT in .env.")
    flow = InstalledAppFlow.from_client_secrets_file(str(client), MAILBOX_SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    target = settings.resolve_path(settings.GOOGLE_WORKSPACE_TOKEN)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(creds.to_json())
    target.chmod(0o600)
    print(f"Mailbox connected. Token saved to {target}")


def check_inbox() -> None:
    from pm_agent import db
    from pm_agent.services import Pipeline

    db.init()
    result = Pipeline(inline=True).ingest_inbox(actor="cli")
    print(f"Checked {result['checked']} message(s). New meetings: {result['added'] or 'none'}")


def main() -> None:
    from pm_agent import settings

    parser = argparse.ArgumentParser(prog="pm_agent", description="PM Agent")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("serve", help="Run the web app and inbox schedule")
    run.add_argument("--host", default=settings.HOST)
    run.add_argument("--port", type=int, default=settings.PORT)
    commands.add_parser("auth", help="Connect the PM mailbox")
    commands.add_parser("check-inbox", help="Check for Read.ai recaps once")
    args = parser.parse_args()

    if args.command == "serve":
        serve(args.host, args.port)
    elif args.command == "auth":
        auth()
    elif args.command == "check-inbox":
        check_inbox()


if __name__ == "__main__":
    main()
