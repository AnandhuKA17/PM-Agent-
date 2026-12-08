"""PM agent CLI.

Weekday skills (Asia/Kolkata):

  standup    09:00 IST   DM the delivery team
  collect    every 5 min after standup   write Submitted or Missing rows
  digest     11 min after standup   email the account manager
  stale      09:00, 13:00, 17:00 IST   nudge stale Taiga tasks

Examples:
  python pm_agent.py                  # do today's PM pass, then stop
  python pm_agent.py --serve          # one process: voice, Chat, standup schedule (keep running)
  python pm_agent.py --chat           # talk in this terminal
  python pm_agent.py --skill digest
  python pm_agent.py --dry-run
"""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage

load_dotenv(override=True)


def _print_report(result: dict) -> None:
    report = result.get("report") or ""
    if not report:
        for message in reversed(result.get("messages") or []):
            content = getattr(message, "content", "")
            if content and getattr(message, "type", "") == "ai":
                report = content if isinstance(content, str) else str(content)
                break
    print(report)


def run_once(skill: str, *, dry_run: bool, force: bool) -> dict:
    from pm_agent.graph import build_graph

    graph = build_graph()
    return graph.invoke(
        {
            "messages": [HumanMessage(content=skill)],
            "skill": skill,
            "dry_run": dry_run,
            "force": force,
        }
    )


def chat_loop(dry_run: bool) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    from pm_agent.graph import build_graph

    graph = build_graph(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "pm-agent-cli"}}
    print("Agent PM. Skills: standup, collect, reminder, digest, stale.")
    print("Type a request, or 'quit' to stop.\n")
    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return
        if not user_input:
            continue
        if user_input.casefold() in {"quit", "exit"}:
            print("Goodbye.")
            return
        result = graph.invoke(
            {"messages": [HumanMessage(content=user_input)], "skill": "", "dry_run": dry_run, "force": False},
            config,
        )
        print()
        _print_report(result)
        print()


def serve() -> None:
    """One process for everything: voice page, Chat replies, and weekday schedule."""
    from pm_agent.server import serve_agent

    serve_agent()


def authorize() -> None:
    """Local OAuth for Sheets, Gmail, and Chat. Writes secrets/google-workspace-token.json."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    from pm_agent.clients import CHAT_SCOPES, WORKSPACE_SCOPES
    from pm_agent.config import GOOGLE_OAUTH_CLIENT, ROOT

    client_path = GOOGLE_OAUTH_CLIENT
    if not client_path or not os.path.exists(client_path):
        print("Set GOOGLE_OAUTH_CLIENT to your Google OAuth client JSON.", file=sys.stderr)
        sys.exit(1)
    scopes = list(dict.fromkeys(WORKSPACE_SCOPES + CHAT_SCOPES + [
        "https://www.googleapis.com/auth/userinfo.email",
        "openid",
    ]))
    flow = InstalledAppFlow.from_client_secrets_file(client_path, scopes)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    target = ROOT / "secrets" / "google-workspace-token.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(creds.to_json())
    print(f"Saved token to {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LangGraph PM agent")
    parser.add_argument("--skill", choices=["day", "standup", "collect", "reminder", "digest", "stale"], help="Run one skill and exit")
    parser.add_argument("--chat", action="store_true", help="Open a conversation instead of running today's PM pass")
    parser.add_argument("--voice", action="store_true", help="Same as --serve: voice, Chat, and standup schedule together")
    parser.add_argument("--serve", action="store_true", help="Run voice, Google Chat, and the weekday schedule in one process")
    parser.add_argument("--voice-host", default="0.0.0.0", help="Address for the agent page")
    parser.add_argument("--voice-port", type=int, default=0, help="Port for the agent page. 0 uses PM_VOICE_PORT or 8765")
    parser.add_argument("--schedule", action="store_true", help="Same as --serve")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without sending or writing")
    parser.add_argument("--force", action="store_true", help="Run even on a weekend or outside the stale-task window")
    parser.add_argument("--auth", action="store_true", help="Run Google OAuth and save a workspace token")
    args = parser.parse_args()

    if args.auth:
        authorize()
        return
    if args.chat:
        chat_loop(dry_run=args.dry_run)
        return
    if args.voice or args.serve or args.schedule:
        from pm_agent.server import serve_agent

        serve_agent(args.voice_host, args.voice_port or None)
        return
    skill = args.skill or "day"
    try:
        _print_report(run_once(skill, dry_run=args.dry_run, force=args.force))
    except Exception as exc:
        cause = exc
        while cause is not None:
            if "Google login expired" in str(cause) or "invalid_grant" in str(cause):
                print(str(cause).split("invalid_grant")[0].strip() or str(cause), file=sys.stderr)
                if "python pm_agent.py --auth" not in str(cause):
                    print("Run: python pm_agent.py --auth", file=sys.stderr)
                sys.exit(1)
            cause = cause.__cause__ or cause.__context__
        raise


if __name__ == "__main__":
    main()
