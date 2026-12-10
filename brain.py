#!/usr/bin/env python3
"""PM Second Brain — Karpathy-style LLM Wiki over Read AI meeting transcripts.

  python3 brain.py fetch          pull Read AI emails from Gmail into raw/meetings/
  python3 brain.py readai-setup   one-time: register with the Read AI API (for full transcripts)
  python3 brain.py readai-login   one-time: paste the command copied from the Read AI OAuth page
  python3 brain.py readai-fetch   download full transcripts via the Read AI API
  python3 brain.py ingest         compile new/changed raw files into wiki/
  python3 brain.py sync           fetch (+ readai-fetch if connected) + ingest
  python3 brain.py serve          chat + graph UI at http://127.0.0.1:8765
  python3 brain.py lint           structural health check of the wiki
"""
import argparse
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")
    p_fetch = sub.add_parser("fetch", help="pull Read AI emails from Gmail")
    p_fetch.add_argument("--limit", type=int, help="max new emails to save")
    p_fetch.add_argument("--query", help="Gmail search query (default: from:read.ai)")
    p_ingest = sub.add_parser("ingest", help="compile raw sources into the wiki")
    p_ingest.add_argument("--limit", type=int, help="max sources to ingest this run")
    p_sync = sub.add_parser("sync", help="fetch + ingest")
    p_sync.add_argument("--limit", type=int)
    p_serve = sub.add_parser("serve", help="run the chat + graph UI")
    p_serve.add_argument("--port", type=int, default=8765)
    sub.add_parser("lint", help="structural health check")
    sub.add_parser("readai-setup", help="register an OAuth client with the Read AI API")
    p_login = sub.add_parser("readai-login", help="finish Read AI OAuth with the copied command")
    p_login.add_argument("pasted", help="the command (or token JSON) copied from the Read AI OAuth page")
    p_rfetch = sub.add_parser("readai-fetch", help="download full transcripts via the Read AI API")
    p_rfetch.add_argument("--no-discover", action="store_true", help="only upgrade meetings already in raw/")
    args = parser.parse_args()

    try:
        if args.command == "fetch":
            from brain.fetch_gmail import fetch
            fetch(query=args.query, limit=args.limit)
        elif args.command == "ingest":
            from brain.ingest import ingest_all
            ingest_all(limit=args.limit)
        elif args.command == "sync":
            from brain import readai
            from brain.fetch_gmail import fetch
            from brain.ingest import ingest_all
            fetch(limit=args.limit)
            if readai.configured():
                readai.fetch_transcripts()
            ingest_all()
        elif args.command == "readai-setup":
            from brain import readai
            readai.register()
        elif args.command == "readai-login":
            from brain import readai
            readai.login(args.pasted)
        elif args.command == "readai-fetch":
            from brain import readai
            readai.fetch_transcripts(discover=not args.no_discover)
        elif args.command == "serve":
            from brain.server import serve
            serve(args.port)
        elif args.command == "lint":
            from brain.lint import lint
            lint()
        else:
            parser.print_help()
    except RuntimeError as e:
        sys.exit("Error: %s" % e)


if __name__ == "__main__":
    main()
