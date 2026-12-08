"""Browser voice page for the PM agent.

Anyone with the printed link can speak. The browser turns speech into text,
this process runs the same LangGraph agent, and the browser reads the reply aloud.
Speech stays on the speaker's computer. This machine's Gmail and Taiga login do the work.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from langchain_core.messages import HumanMessage

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PM Agent</title>
<style>
  :root {
    --ink: #1b1916;
    --muted: #6d675f;
    --line: #e3ddd4;
    --paper: #f4f1eb;
    --card: #fffcf8;
    --accent: #9a4d2a;
    --you: #1b1916;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font-family: "Segoe UI", "Helvetica Neue", sans-serif;
  }
  main {
    height: 100%;
    max-width: 46rem;
    margin: 0 auto;
    padding: 1rem 1rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
  }
  header { display: flex; justify-content: space-between; align-items: flex-end; gap: 1rem; }
  .mark { margin: 0; font-size: 0.72rem; letter-spacing: 0.14em; text-transform: uppercase; color: var(--accent); }
  h1 { margin: 0.15rem 0 0; font-size: 1.45rem; font-weight: 600; letter-spacing: -0.03em; }
  .when { margin: 0; color: var(--muted); font-size: 0.88rem; }
  .skills h2 { margin: 0 0 0.4rem; font-size: 0.72rem; letter-spacing: 0.14em; text-transform: uppercase; color: var(--muted); font-weight: 600; }
  .grid { display: flex; gap: 0.45rem; overflow-x: auto; }
  .skill { flex: 1 0 7.2rem; background: var(--card); border: 1px solid var(--line); border-radius: 0.8rem; padding: 0.45rem 0.6rem 0.55rem; }
  .skill time { display: block; color: var(--accent); font-size: 0.7rem; }
  .skill strong { display: block; margin-top: 0.12rem; font-size: 0.92rem; }
  .skill span { display: block; color: var(--muted); font-size: 0.75rem; line-height: 1.3; }
  #log {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 0.65rem;
    padding: 0.35rem 0.15rem 0.8rem;
  }
  #empty { margin: auto; max-width: 24rem; text-align: center; color: var(--muted); line-height: 1.45; }
  article { max-width: 82%; padding: 0.7rem 0.9rem 0.8rem; line-height: 1.45; }
  article .who { margin: 0 0 0.2rem; font-size: 0.68rem; letter-spacing: 0.08em; text-transform: uppercase; font-weight: 600; }
  article p { margin: 0; white-space: pre-wrap; }
  article.user { align-self: flex-end; background: var(--you); color: #f6f4f0; border-radius: 1rem 1rem 0.3rem 1rem; }
  article.user .who { color: #d9cfc4; }
  article.agent { align-self: flex-start; background: var(--card); border: 1px solid var(--line); border-radius: 1rem 1rem 1rem 0.3rem; }
  article.agent .who { color: var(--accent); }
  .stage { display: flex; flex-direction: column; gap: 0.45rem; }
  #status { min-height: 1.3rem; margin: 0; color: var(--muted); font-size: 0.95rem; }
  #status[data-state="listening"] { color: var(--accent); font-weight: 600; }
  .composer { display: flex; align-items: center; gap: 0.65rem; }
  .mic { position: relative; width: 4.4rem; height: 4.4rem; flex: 0 0 auto; }
  .mic::before, .mic::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 3px solid var(--accent);
    opacity: 0;
    pointer-events: none;
  }
  .stage[data-state="listening"] .mic::before { animation: ring 1.35s ease-out infinite; }
  .stage[data-state="listening"] .mic::after { animation: ring 1.35s ease-out 0.45s infinite; }
  @keyframes ring {
    0% { transform: scale(1); opacity: 0.65; }
    100% { transform: scale(1.45); opacity: 0; }
  }
  #talk {
    position: relative;
    z-index: 1;
    width: 4.4rem; height: 4.4rem; border-radius: 50%; border: 0;
    background: var(--ink); color: #f6f4f0; font: inherit; font-size: 0.92rem; cursor: pointer;
  }
  #talk[data-state="listening"] { background: var(--accent); }
  .dot {
    display: none;
    width: 0.55rem; height: 0.55rem; margin-right: 0.4rem;
    border-radius: 50%; background: #b42318; vertical-align: 0.05rem;
  }
  .stage[data-state="listening"] .dot { display: inline-block; animation: blink 0.9s steps(1) infinite; }
  @keyframes blink { 50% { opacity: 0.25; } }
  form { display: flex; flex: 1; gap: 0.45rem; }
  input {
    flex: 1; font: inherit; padding: 0.75rem 0.9rem;
    border: 1px solid var(--line); border-radius: 999px; background: var(--card); color: var(--ink);
  }
  form button {
    font: inherit; border: 0; border-radius: 999px; padding: 0.75rem 1rem;
    background: var(--ink); color: #f6f4f0; cursor: pointer;
  }
  @media (max-width: 720px) {
    header { flex-direction: column; align-items: flex-start; }
    .skill span { display: none; }
  }
</style>
</head>
<body>
<main>
  <header>
    <div>
      <p class="mark">Project Management Tool</p>
      <h1>PM Agent</h1>
    </div>
    <p class="when">Voice chat · Asia/Kolkata</p>
  </header>
  <section class="skills">
    <h2>Skills</h2>
    <div class="grid">
      <div class="skill"><time>09:00</time><strong>Standup</strong><span>Asks the delivery team.</span></div>
      <div class="skill"><time>10:00</time><strong>Collect</strong><span>Logs the replies.</span></div>
      <div class="skill"><time>10:30</time><strong>Reminder</strong><span>One reminder if someone is missing.</span></div>
      <div class="skill"><time>11:00</time><strong>Digest</strong><span>Writes the account manager.</span></div>
      <div class="skill"><time>09:00 · 13:00 · 17:00</time><strong>Stale</strong><span>Nudges tasks that have sat too long.</span></div>
    </div>
  </section>
  <section id="log" aria-live="polite">
    <p id="empty">Press Speak, talk, then press Stop. I answer out loud. If I need more, I ask, and you press Speak again.</p>
  </section>
  <section class="stage" data-state="ready">
    <p id="status" data-state="ready" aria-live="assertive"><span class="dot"></span>Ready. Press Speak.</p>
    <div class="composer">
      <div class="mic">
        <button id="talk" type="button" data-state="ready">Speak</button>
      </div>
      <form id="typed" onsubmit="return false">
        <input id="text" name="text" autocomplete="off" placeholder="Or type. Typed replies stay on screen.">
        <button type="submit">Send</button>
      </form>
    </div>
  </section>
</main>
<script>
const params = new URLSearchParams(location.search);
const token = params.get("token") || "";
const statusEl = document.getElementById("status");
const talk = document.getElementById("talk");
const stage = document.querySelector(".stage");
const session = sessionStorage.getItem("pm-voice") || (window.crypto && crypto.randomUUID ? crypto.randomUUID() : "voice-" + Date.now());
sessionStorage.setItem("pm-voice", session);
let speakToken = 0;

function setState(state, label) {
  talk.dataset.state = state;
  stage.dataset.state = state;
  statusEl.dataset.state = state;
  const buttonLabel = { ready: "Speak", starting: "Starting", listening: "Stop", working: "Working", speaking: "Speaking" };
  talk.textContent = buttonLabel[state] || "Speak";
  talk.disabled = false;
  statusEl.innerHTML = (state === "listening" ? '<span class="dot"></span>' : "") + label;
}

function pushMessage(role, text) {
  const empty = document.getElementById("empty");
  if (empty) empty.remove();
  const item = document.createElement("article");
  item.className = role;
  const who = document.createElement("p");
  who.className = "who";
  who.textContent = role === "user" ? "You" : "Agent";
  const body = document.createElement("p");
  body.className = "body";
  body.textContent = text;
  item.appendChild(who);
  item.appendChild(body);
  document.getElementById("log").appendChild(item);
  item.scrollIntoView({ block: "end" });
  return body;
}

function wantsMore(text) {
  const trimmed = (text || "").trim();
  return trimmed.length > 0 && trimmed.charAt(trimmed.length - 1) === "?";
}

function afterVoice(reply) {
  if (wantsMore(reply)) return "Press Speak and answer.";
  return "Press Speak to continue.";
}

function stopSpeaking() {
  speakToken += 1;
  if (window.speechSynthesis) window.speechSynthesis.cancel();
}

function speak(text, afterLabel) {
  if (!window.speechSynthesis) {
    setState("ready", afterLabel);
    return;
  }
  const mine = ++speakToken;
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "en-IN";
  const done = () => {
    if (mine !== speakToken) return;
    setState("ready", afterLabel);
  };
  utterance.onend = done;
  utterance.onerror = done;
  setState("speaking", wantsMore(text) ? "Asking for more." : "Speaking.");
  window.speechSynthesis.speak(utterance);
}

function chime() {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return;
  const ctx = new AudioCtx();
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.frequency.value = 880;
  gain.gain.value = 0.05;
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start();
  gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.12);
  osc.stop(ctx.currentTime + 0.13);
}

async function ask(text) {
  stopSpeaking();
  pushMessage("user", text);
  const theirs = pushMessage("agent", "Working on it.");
  setState("working", "Working.");
  const response = await fetch("/api/turn", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Voice-Token": token },
    body: JSON.stringify({ text, session })
  });
  const payload = await response.json();
  if (!response.ok) {
    theirs.textContent = payload.error || "The agent could not answer.";
    setState("ready", "Press Speak, or type again.");
    return;
  }
  theirs.textContent = payload.reply;
  setState("ready", "Typed reply is on screen. Press Speak for a spoken chat.");
}

let recorder = null;
let micStream = null;
let chunks = [];
let clock = null;

function releaseMic() {
  clearInterval(clock);
  if (micStream) micStream.getTracks().forEach((track) => track.stop());
  micStream = null;
  recorder = null;
}

async function askAudio(blob) {
  const mine = pushMessage("user", "…");
  const theirs = pushMessage("agent", "Working on it.");
  setState("working", "Working.");
  const response = await fetch("/api/turn", {
    method: "POST",
    headers: { "Content-Type": blob.type || "audio/webm", "X-Voice-Token": token, "X-Voice-Session": session },
    body: blob
  });
  const payload = await response.json();
  if (!response.ok) {
    mine.textContent = "Voice message";
    const message = payload.error || "The agent could not answer.";
    theirs.textContent = message;
    speak(message, "Press Speak to try again.");
    return;
  }
  mine.textContent = payload.heard || "Voice message";
  theirs.textContent = payload.reply;
  speak(payload.reply, afterVoice(payload.reply));
}

async function startListening() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    statusEl.textContent = "This browser cannot use the microphone. Type the request instead.";
    return;
  }
  if (!window.isSecureContext) {
    statusEl.textContent = "Open the 127.0.0.1 link from the terminal. A network address cannot use the microphone.";
    return;
  }
  if (!token) {
    statusEl.textContent = "Open the link from the terminal. It includes the access token.";
    return;
  }
  stopSpeaking();
  setState("starting", "Starting the microphone…");
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    setState("ready", "Allow the microphone in the browser, then press Speak again.");
    return;
  }
  chunks = [];
  const mime = MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "";
  recorder = mime ? new MediaRecorder(micStream, { mimeType: mime }) : new MediaRecorder(micStream);
  recorder.ondataavailable = (event) => { if (event.data && event.data.size) chunks.push(event.data); };
  recorder.onstop = () => {
    const type = (recorder && recorder.mimeType) || "audio/webm";
    const blob = new Blob(chunks, { type });
    releaseMic();
    if (blob.size < 800) {
      setState("ready", "That was too short. Press Speak, talk, then press Stop.");
      return;
    }
    askAudio(blob);
  };
  recorder.start(250);
  const begun = Date.now();
  clock = setInterval(() => {
    const seconds = Math.floor((Date.now() - begun) / 1000);
    statusEl.innerHTML = '<span class="dot"></span>Recording. ' + seconds + "s. Press Stop when you are done.";
  }, 500);
  setState("listening", "Recording. Press Stop when you are done.");
  chime();
}

talk.addEventListener("click", () => {
  if (talk.dataset.state === "listening") {
    if (recorder && recorder.state !== "inactive") recorder.stop();
    return;
  }
  if (talk.dataset.state === "working" || talk.dataset.state === "starting") return;
  startListening();
});

document.getElementById("typed").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = document.getElementById("text");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  ask(text);
});
</script>
</body>
</html>
"""


class VoiceApp:
    def __init__(self, graph, token: str):
        self.graph = graph
        self.token = token

    def turn(self, text: str, session: str) -> str:
        spoken = text.strip()
        if not spoken:
            return "I did not hear a request."
        result = self.graph.invoke(
            {
                "messages": [HumanMessage(content=f"[voice] {spoken}")],
                "skill": "",
                "dry_run": False,
                "force": False,
            },
            {"configurable": {"thread_id": session or "voice"}},
        )
        report = (result.get("report") or "").strip()
        return report or "I finished, but there was nothing to read aloud."

    def transcribe(self, audio: bytes, mime: str) -> str:
        import requests

        key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not key:
            raise RuntimeError("OPENAI_API_KEY is not set, so the recording cannot be transcribed.")
        kind = "audio/webm" if "webm" in (mime or "") else "audio/mp4"
        suffix = "webm" if kind == "audio/webm" else "mp4"
        response = requests.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            files={"file": (f"speech.{suffix}", audio, kind)},
            data={"model": "whisper-1"},
            timeout=60,
        )
        if not response.ok:
            detail = (response.text or "").strip().replace("\n", " ")[:180]
            raise RuntimeError(f"Transcription failed ({response.status_code}). {detail}")
        return (response.json().get("text") or "").strip()


def _lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def make_server(app: VoiceApp, host: str, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path not in {"/", "/index.html"}:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path != "/api/turn":
                self._send(404, b'{"error":"Not found"}', "application/json")
                return
            if self.headers.get("X-Voice-Token", "") != app.token:
                self._send(401, b'{"error":"This link is missing its access token."}', "application/json")
                return
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 8_000_000:
                self._send(400, b'{"error":"Empty request."}', "application/json")
                return
            raw = self.rfile.read(length)
            content_type = self.headers.get("Content-Type", "")
            session_id = self.headers.get("X-Voice-Session", "") or "voice"
            try:
                if "application/json" in content_type:
                    payload = json.loads(raw.decode())
                    reply = app.turn(str(payload.get("text") or ""), str(payload.get("session") or session_id))
                    body = json.dumps({"reply": reply})
                else:
                    heard = app.transcribe(raw, content_type)
                    reply = app.turn(heard, session_id) if heard else "I could not make out any words."
                    body = json.dumps({"reply": reply, "heard": heard})
            except Exception as exc:
                message = str(exc).split("\n")[0][:300]
                self._send(500, json.dumps({"error": message}).encode(), "application/json")
                return
            self._send(200, body.encode(), "application/json")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            path = self.path.split("?", 1)[0]
            sys.stderr.write(f"{self.command} {path}\n")

    return ThreadingHTTPServer((host, port), Handler)


def serve_voice(host: str = "0.0.0.0", port: int | None = None) -> None:
    """Serve the shared agent page. People sign in, then speak or type as themselves."""
    from pm_agent.server import serve_agent

    serve_agent(host, port)
