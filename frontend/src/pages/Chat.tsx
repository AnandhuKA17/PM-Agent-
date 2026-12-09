import { useEffect, useRef, useState, type FormEvent } from "react";
import { Mic, Send, Trash2 } from "lucide-react";
import { api, type ChatMessage } from "../api";
import { useResource, useToast } from "../hooks";
import { Button } from "../components/ui";

type Recorder = {
  state: string;
  stop: () => void;
  start: () => void;
  onstop: (() => void) | null;
  ondataavailable: ((event: { data: Blob }) => void) | null;
};

export default function Chat() {
  const toast = useToast();
  const thread = useResource<{ messages: ChatMessage[] }>("/api/chat");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  const recorder = useRef<Recorder | null>(null);
  const clips = useRef<Blob[]>([]);
  const mic = useRef<MediaStream | null>(null);

  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [thread.data]);

  async function send(value: string) {
    const message = value.trim();
    if (!message || busy) return;
    setBusy(true);
    setText("");
    try {
      await api("/api/chat", { json: { text: message } });
      await thread.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void send(text);
  }

  async function listen() {
    if (recorder.current) {
      const session = recorder.current;
      recorder.current = null;
      session.onstop = () => {
        const clip = new Blob(clips.current, { type: clips.current[0]?.type || "audio/webm" });
        mic.current?.getTracks().forEach((track) => track.stop());
        mic.current = null;
        clips.current = [];
        setListening(false);
        void transcribe(clip);
      };
      session.stop();
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      toast("error", "This browser cannot use the microphone. Type instead.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const Ctor = (window as unknown as { MediaRecorder: new (stream: MediaStream) => Recorder }).MediaRecorder;
      const session = new Ctor(stream);
      clips.current = [];
      session.ondataavailable = (event) => {
        if (event.data.size) clips.current.push(event.data);
      };
      recorder.current = session;
      mic.current = stream;
      setListening(true);
      session.start();
    } catch (exc) {
      const name = (exc as DOMException).name;
      toast("error", name === "NotAllowedError" ? "Allow the microphone for this site, then press Speak again." : "The microphone could not be opened.");
    }
  }

  async function transcribe(clip: Blob) {
    setBusy(true);
    try {
      const heard = await api<{ text: string }>("/api/chat/voice", { method: "POST", body: clip, type: clip.type || "audio/webm" });
      setText(heard.text);
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function clear() {
    setBusy(true);
    try {
      await api("/api/chat/clear", { json: {} });
      setText("");
      await thread.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="chat">
      <div className="chat-tools">
        <Button type="button" variant="ghost" icon={<Trash2 size={15} />} onClick={clear} disabled={busy}>
          Clear chat
        </Button>
      </div>
      <div className="chat-log">
        {(thread.data?.messages || []).map((message) => (
          <div key={message.id} className={`bubble bubble-${message.speaker}`}>
            <p>{message.body}</p>
          </div>
        ))}
        {thread.error && <p className="muted">{thread.error}</p>}
        <div ref={end} />
      </div>
      <form className="chat-bar" onSubmit={submit}>
        <input
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder={listening ? "Listening… press Stop to see the words" : "Check the words, then press Send"}
          disabled={busy}
        />
        <Button type="button" variant={listening ? "primary" : "secondary"} icon={<Mic size={16} />} onClick={listen} disabled={busy}>
          {listening ? "Stop" : "Speak"}
        </Button>
        <Button type="submit" variant="primary" icon={<Send size={16} />} busy={busy} disabled={!text.trim()}>
          Send
        </Button>
      </form>
    </div>
  );
}
