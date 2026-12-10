import json
import socket
import time
import urllib.error
import urllib.request

from .config import env

RETRYABLE = {408, 409, 429, 500, 502, 503, 504}


def chat(messages, json_mode=False, model=None, retries=5):
    key = env("OPENAI_API_KEY", required=True)
    base = env("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    body = {"model": model or env("OPENAI_MODEL", "gpt-4o-mini"), "messages": messages}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = json.dumps(body).encode("utf-8")

    for attempt in range(retries):
        request = urllib.request.Request(
            base + "/chat/completions",
            data=data,
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                payload = json.loads(response.read().decode("utf-8"))
            content = payload["choices"][0]["message"]["content"] or ""
            return json.loads(content) if json_mode else content
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")
            if e.code in RETRYABLE and attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise RuntimeError("OpenAI API error %s: %s" % (e.code, detail[:600]))
        except (urllib.error.URLError, socket.timeout, ValueError):
            if attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise
