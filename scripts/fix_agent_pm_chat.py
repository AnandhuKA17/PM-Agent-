#!/usr/bin/env python3
"""Print the exact Agent PM Chat wiring checklist and probe local /googlechat."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOPIC = "projects/agent-pm-491405/topics/agent-pm-chat"
SUB = "projects/agent-pm-491405/subscriptions/agent-pm-chat-sub"
SA = "openclaw-chat@agent-pm-491405.iam.gserviceaccount.com"


def main() -> int:
    print("Agent PM Chat wiring (project agent-pm-491405 / app id 217124152938)")
    print()
    print("1) Console → Google Chat API → configure Agent PM")
    print("   - Avatar: any HTTPS PNG you own (remove https://openclaw.ai/logo.png)")
    print("   - Connection: Cloud Pub/Sub  OR  HTTP endpoint")
    print()
    print("   If Cloud Pub/Sub:")
    print(f"     Topic: {TOPIC}")
    print(f"     Then create pull subscription: {SUB}")
    print(f"     Topic publisher: chat-api-push@system.gserviceaccount.com")
    print(f"     Subscription subscriber: {SA}")
    print(f"     .env: GOOGLE_CHAT_PUBSUB_SUBSCRIPTION={SUB}")
    print()
    print("   If HTTP (current Console mode):")
    print("     HTTP endpoint URL: https://YOUR-PUBLIC-HOST/googlechat")
    print("     This process serves POST /googlechat (no voice token).")
    print("     Do not keep the old OpenClaw ngrok URL.")
    print()
    print("2) Restart: python pm_agent.py --serve")
    print("3) DM Agent PM 'hi' in Google Chat")
    print()

    port = 8765
    url = f"http://127.0.0.1:{port}/googlechat"
    body = json.dumps(
        {
            "type": "MESSAGE",
            "user": {"email": "probe@example.com", "type": "BOT"},
            "space": {"name": "spaces/probe", "spaceType": "DIRECT_MESSAGE"},
            "message": {"text": "probe"},
        }
    ).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            print(f"Local probe {url} → HTTP {resp.status}")
    except urllib.error.URLError as exc:
        print(f"Local probe skipped (serve not running on :{port}): {exc}")
    except Exception as exc:
        print(f"Local probe failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
