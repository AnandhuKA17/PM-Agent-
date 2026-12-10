"""Local web app: chat + knowledge graph + page preview."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import chat, fetch_gmail, ingest, readai, wiki
from .config import WEB, env

STATE = {"running": False, "task": "", "log": [], "error": ""}


def _run_task(name, steps):
    if STATE["running"] or ingest.is_running():
        STATE.update(error="", log=["%s skipped: another ingest is already running." % name])
        return False

    def log(message):
        print(message)
        STATE["log"] = (STATE["log"] + [str(message)])[-200:]

    def target():
        STATE.update(running=True, task=name, error="", log=[])
        try:
            for step in steps:
                step(log)
        except Exception as e:
            STATE["error"] = str(e)
            log("ERROR: %s" % e)
        finally:
            STATE["running"] = False

    threading.Thread(target=target, daemon=True).start()
    return True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, content_type):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/", "/index.html"):
            self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/graph":
            self._json(wiki.build_graph())
        elif url.path == "/api/page":
            path = wiki.resolve(query.get("id", [""])[0])
            if not path:
                return self._json({"error": "page not found"}, 404)
            meta, body = wiki.read_page(path)
            self._json({"id": wiki.rel(path), "meta": meta, "body": body})
        elif url.path == "/api/status":
            pending, _ = ingest.pending_sources()
            self._json(dict(STATE, pages=len(wiki.iter_pages()), pending=len(pending),
                            gmail=bool(env("GMAIL_USER") and env("GMAIL_PASS")),
                            openai=bool(env("OPENAI_API_KEY"))))
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "invalid JSON"}, 400)
        try:
            if url.path == "/api/chat":
                question = (payload.get("question") or "").strip()
                if not question:
                    return self._json({"error": "empty question"}, 400)
                self._json(chat.answer(question, payload.get("history")))
            elif url.path == "/api/save":
                self._json({"id": chat.save_synthesis(payload.get("question", ""), payload.get("answer", ""))})
            elif url.path == "/api/ingest":
                started = _run_task("ingest", [lambda log: ingest.ingest_all(log=log)])
                self._json({"started": started})
            elif url.path == "/api/sync":
                started = _run_task("sync", [
                    lambda log: fetch_gmail.fetch(log=log),
                    lambda log: readai.fetch_transcripts(log=log) if readai.configured() else None,
                    lambda log: ingest.ingest_all(log=log),
                ])
                self._json({"started": started})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)


def serve(port=8765):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("Second brain running at http://127.0.0.1:%d" % port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
