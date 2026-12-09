import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CalendarCheck, MailSearch, NotebookPen, X } from "lucide-react";
import { api, type MeetingSummary } from "../api";
import { useResource, useToast } from "../hooks";
import { formatDate, timeAgo } from "../format";
import { Alert, Badge, Button, Card, Empty, Field, Loading, PageHeader } from "../components/ui";

export default function Meetings() {
  const toast = useToast();
  const navigate = useNavigate();
  const { data, error, loading, reload } = useResource<MeetingSummary[]>("/api/meetings", (list) =>
    list.some((m) => m.status === "analyzing"),
  );
  const [checking, setChecking] = useState(false);
  const [adding, setAdding] = useState(false);

  async function checkInbox() {
    setChecking(true);
    try {
      const result = await api<{ checked: number; added: number[]; busy?: boolean }>("/api/meetings/check-inbox", { json: {} });
      if (result.busy) toast("ok", "An inbox check is already running.");
      else if (result.added.length) toast("ok", `Found ${result.added.length} new recap${result.added.length > 1 ? "s" : ""}. The agent is analysing them.`);
      else toast("ok", `No new standup recaps (${result.checked} Read.ai emails checked).`);
      await reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setChecking(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Standups"
        subtitle="Read.ai recaps are picked up from Gmail. Each one is analysed and turned into a proposal for you to review."
        actions={
          <>
            <Button icon={<NotebookPen size={16} />} onClick={() => setAdding(true)}>Add notes manually</Button>
            <Button variant="primary" icon={<MailSearch size={16} />} busy={checking} onClick={checkInbox}>Check inbox now</Button>
          </>
        }
      />

      {adding && <ManualMeeting onClose={() => setAdding(false)} onCreated={(id) => navigate(`/meetings/${id}`)} />}

      <Card>
        {loading ? (
          <Loading />
        ) : error ? (
          <Alert>{error}</Alert>
        ) : !data?.length ? (
          <Empty icon={<CalendarCheck size={22} />} title="No standups yet">
            Once Read.ai emails a recap, it shows up here. You can also paste notes manually.
          </Empty>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Meeting</th>
                <th>Date</th>
                <th>Source</th>
                <th>Status</th>
                <th>Received</th>
              </tr>
            </thead>
            <tbody>
              {data.map((m) => (
                <tr key={m.id} onClick={() => navigate(`/meetings/${m.id}`)} className="clickable">
                  <td><Link to={`/meetings/${m.id}`}><strong>{m.title}</strong></Link></td>
                  <td>{formatDate(m.meeting_date)}</td>
                  <td><Badge value={m.source} /></td>
                  <td><Badge value={m.status} /></td>
                  <td className="muted">{timeAgo(m.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}

function ManualMeeting({ onClose, onCreated }: { onClose: () => void; onCreated: (id: number) => void }) {
  const toast = useToast();
  const [title, setTitle] = useState("Daily standup");
  const [date, setDate] = useState(new Date().toISOString().slice(0, 10));
  const [content, setContent] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const { id } = await api<{ id: number }>("/api/meetings", { json: { title, meeting_date: date, content } });
      toast("ok", "Notes saved. The agent is analysing them.");
      onCreated(id);
    } catch (exc) {
      toast("error", (exc as Error).message);
      setBusy(false);
    }
  }

  return (
    <Card title="Add meeting notes" actions={<button className="icon-btn" onClick={onClose}><X size={16} /></button>}>
      <form className="form" onSubmit={submit}>
        <div className="form-row">
          <Field label="Title"><input value={title} onChange={(e) => setTitle(e.target.value)} required minLength={2} /></Field>
          <Field label="Meeting date"><input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></Field>
        </div>
        <Field label="Summary or transcript" hint="Paste the Read.ai summary or the full transcript.">
          <textarea rows={10} value={content} onChange={(e) => setContent(e.target.value)} required minLength={40} />
        </Field>
        <div className="form-actions">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" busy={busy}>Analyse notes</Button>
        </div>
      </form>
    </Card>
  );
}
