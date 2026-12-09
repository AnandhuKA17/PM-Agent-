import { useEffect, useRef, useState, type FormEvent } from "react";
import { Mic, Send } from "lucide-react";
import { api, type ChatMessage } from "../api";
import { useResource, useToast } from "../hooks";
import { Button } from "../components/ui";

type Transcript = { transcript: string };
type SpeechEvent = { results: ArrayLike<ArrayLike<Transcript>> };
type SpeechRecognitionLike = {
  lang: string;
  start: () => void;
  onresult: ((event: SpeechEvent) => void) | null;
  onerror: (() => void) | null;
};

export default function Chat() {
  const toast = useToast();
  const thread = useResource<{ messages: ChatMessage[] }>("/api/chat");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [listening, setListening] = useState(false);
  const end = useRef<HTMLDivElement>(null);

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

  function listen() {
    const win = window as unknown as { SpeechRecognition?: new () => SpeechRecognitionLike; webkitSpeechRecognition?: new () => SpeechRecognitionLike };
    const Recognition = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!Recognition) {
      toast("error", "This browser cannot hear you. Type instead.");
      return;
    }
    const recognition = new Recognition();
    recognition.lang = "en-IN";
    recognition.onresult = (event) => {
      setListening(false);
      void send(event.results[0][0].transcript);
    };
    recognition.onerror = () => setListening(false);
    setListening(true);
    recognition.start();
  }

  return (
    <div className="chat">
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
          placeholder={listening ? "Listening…" : "Ask what is blocked, or say what changed"}
          disabled={busy}
        />
        <Button type="button" variant={listening ? "primary" : "secondary"} icon={<Mic size={16} />} onClick={listen} disabled={busy}>
          {listening ? "Listening" : "Speak"}
        </Button>
        <Button type="submit" variant="primary" icon={<Send size={16} />} busy={busy} disabled={!text.trim()}>
          Send
        </Button>
      </form>
    </div>
  );
}
