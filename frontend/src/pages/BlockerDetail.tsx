import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, CheckCircle2, RefreshCw } from "lucide-react";
import { api, type Blocker, type Proposal } from "../api";
import { useResource, useToast, useUser } from "../hooks";
import { formatDate, timeAgo } from "../format";
import { Alert, Badge, Button, Card, Field, Loading, PageHeader } from "../components/ui";
import ProposalPanel from "../components/ProposalPanel";

const MEMBER_STATUS: Record<string, string> = {
  analyzing: "The agent is looking at it.",
  awaiting_review: "The project manager is reviewing the suggested actions.",
  actioned: "Action has been taken. Mark it resolved once you're unblocked.",
  open: "The project manager has seen this. No automatic action was taken.",
  failed: "The agent could not process this. The project manager can still act on it.",
  resolved: "Resolved.",
};

export default function BlockerDetail() {
  const { id } = useParams();
  const user = useUser();
  const toast = useToast();
  const { data, error, loading, reload } = useResource<Blocker>(`/api/blockers/${id}`, (b) => b.status === "analyzing");
  const [busy, setBusy] = useState(false);

  if (loading) return <Loading />;
  if (error || !data) return <Alert>{error || "Blocker not found."}</Alert>;

  const canResolve = data.status !== "resolved" && (user.is_admin || data.reporter_email === user.email);
  const fullProposal = data.proposal && "actions" in data.proposal ? (data.proposal as Proposal) : null;

  async function reanalyze() {
    setBusy(true);
    try {
      await api(`/api/blockers/${id}/analyze`, { json: {} });
      await reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Link to="/blockers" className="back"><ArrowLeft size={15} /> Blockers</Link>
      <PageHeader
        title={data.title}
        subtitle={<>Reported by {data.reporter_name} · {timeAgo(data.created_at)} · <Badge value={data.severity} /> <Badge value={data.status} /></>}
        actions={user.is_admin && data.status !== "analyzing" && data.status !== "resolved" && (
          <Button icon={<RefreshCw size={15} />} busy={busy} onClick={reanalyze}>Analyse again</Button>
        )}
      />

      <div className="grid-2 wide-left">
        <Card title="Details">
          <p className="prewrap">{data.description}</p>
          <dl className="facts">
            {data.task_label && (<><dt>Task</dt><dd>{data.task_label}</dd></>)}
            {data.needs && (<><dt>Needs</dt><dd>{data.needs}</dd></>)}
            <dt>Reported</dt><dd>{formatDate(data.created_at)}</dd>
            {data.resolved_at && (<><dt>Resolved</dt><dd>{formatDate(data.resolved_at)} by {data.resolved_by}</dd></>)}
            {data.resolution && (<><dt>Resolution</dt><dd>{data.resolution}</dd></>)}
          </dl>
        </Card>
        <Card title="Status">
          {data.status === "analyzing" ? <Loading label="The agent is looking at it" /> : <p>{MEMBER_STATUS[data.status] ?? data.status}</p>}
          {data.analysis?.summary && user.is_admin && <p className="lead">{data.analysis.summary}</p>}
          {user.is_admin && data.analysis?.notes?.map((note, i) => <p key={i} className="muted small">{note}</p>)}
          {data.error && user.is_admin && <Alert>{data.error}</Alert>}
          {canResolve && <ResolveForm blocker={data} onDone={reload} />}
        </Card>
      </div>

      {fullProposal && <ProposalPanel proposal={fullProposal} onChanged={reload} />}
    </>
  );
}

function ResolveForm({ blocker, onDone }: { blocker: Blocker; onDone: () => Promise<void> }) {
  const toast = useToast();
  const [resolution, setResolution] = useState("");
  const [unblock, setUnblock] = useState(true);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api(`/api/blockers/${blocker.id}/resolve`, { json: { resolution, unblock_task: unblock } });
      toast("ok", "Blocker marked as resolved.");
      await onDone();
    } catch (exc) {
      toast("error", (exc as Error).message);
      setBusy(false);
    }
  }

  return (
    <form className="form resolve" onSubmit={submit}>
      <Field label="How was it resolved?">
        <textarea rows={3} value={resolution} onChange={(e) => setResolution(e.target.value)} placeholder="e.g. Client shared sandbox credentials" />
      </Field>
      {blocker.task_id && (
        <label className="check">
          <input type="checkbox" checked={unblock} onChange={(e) => setUnblock(e.target.checked)} />
          Unblock {blocker.task_label || "the task"} in Taiga and add a comment
        </label>
      )}
      <Button type="submit" variant="primary" busy={busy} icon={<CheckCircle2 size={16} />}>Mark resolved</Button>
    </form>
  );
}
