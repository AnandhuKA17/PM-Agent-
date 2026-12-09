import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { api, type Meeting } from "../api";
import { useResource, useToast } from "../hooks";
import { formatDate } from "../format";
import { Alert, Badge, Button, Card, Empty, Loading, PageHeader } from "../components/ui";
import ProposalPanel from "../components/ProposalPanel";

export default function MeetingDetail() {
  const { id } = useParams();
  const toast = useToast();
  const { data, error, loading, reload } = useResource<Meeting>(`/api/meetings/${id}`, (m) => m.status === "analyzing");
  const [showNotes, setShowNotes] = useState(false);
  const [busy, setBusy] = useState(false);

  if (loading) return <Loading />;
  if (error || !data) return <Alert>{error || "Meeting not found."}</Alert>;

  async function reanalyze() {
    setBusy(true);
    try {
      await api(`/api/meetings/${id}/analyze`, { json: {} });
      await reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const analysis = data.analysis;
  return (
    <>
      <Link to="/meetings" className="back"><ArrowLeft size={15} /> Standups</Link>
      <PageHeader
        title={data.title}
        subtitle={<>{formatDate(data.meeting_date)} · <Badge value={data.source} /> <Badge value={data.status} /></>}
        actions={
          data.status !== "analyzing" && (
            <Button icon={<RefreshCw size={15} />} busy={busy} onClick={reanalyze}>Analyse again</Button>
          )
        }
      />

      {data.status === "analyzing" && (
        <Card>
          <Loading label="The agent is reading the standup and checking Taiga" />
        </Card>
      )}
      {data.status === "failed" && <Alert title="Analysis failed">{data.error}</Alert>}

      {analysis && (
        <div className="grid-2 wide-left">
          <Card title="What happened">
            <p className="lead">{analysis.overview}</p>
            {analysis.risks?.length > 0 && (
              <>
                <h3 className="subhead">Risks</h3>
                <ul className="bullets">
                  {analysis.risks.map((risk, i) => <li key={i}>{risk}</li>)}
                </ul>
              </>
            )}
            {analysis.notes?.length > 0 && (
              <>
                <h3 className="subhead">Agent notes</h3>
                <ul className="bullets muted">
                  {analysis.notes.map((note, i) => <li key={i}>{note}</li>)}
                </ul>
              </>
            )}
          </Card>
          <Card title="By person">
            {analysis.people?.length ? (
              <div className="people">
                {analysis.people.map((p) => (
                  <div key={p.name} className="person">
                    <strong>{p.name}</strong>
                    {p.yesterday && <p><span className="tag">Done</span>{p.yesterday}</p>}
                    {p.today && <p><span className="tag">Next</span>{p.today}</p>}
                    {p.blockers && <p className="danger-text"><span className="tag tag-bad">Blocker</span>{p.blockers}</p>}
                  </div>
                ))}
              </div>
            ) : (
              <Empty title="No individual updates found" />
            )}
          </Card>
        </div>
      )}

      {data.proposal && data.proposal.status !== "superseded" && <ProposalPanel proposal={data.proposal} onChanged={reload} />}

      <Card>
        <button className="disclosure" onClick={() => setShowNotes(!showNotes)}>
          {showNotes ? <ChevronDown size={16} /> : <ChevronRight size={16} />} Original recap
        </button>
        {showNotes && <pre className="transcript">{data.content}</pre>}
      </Card>
    </>
  );
}
