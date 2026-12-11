import { Link, useParams } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import type { Proposal } from "../api";
import { useResource } from "../hooks";
import { formatDate } from "../format";
import { Alert, Badge, Card, Loading, PageHeader } from "../components/ui";
import ProposalPanel from "../components/ProposalPanel";

export default function ProposalDetail() {
  const { id } = useParams();
  const { data, error, loading, reload } = useResource<Proposal>(`/api/proposals/${id}`);

  if (loading) return <Loading />;
  if (error || !data) return <Alert>{error || "Proposal not found."}</Alert>;

  const source = data.source;
  const sourceLink = source.type === "meeting" ? `/meetings/${source.id}` : `/blockers/${source.id}`;
  return (
    <>
      <Link to="/review" className="back"><ArrowLeft size={15} /> Review queue</Link>
      <PageHeader
        title={source.title}
        subtitle={
          <>
            <Badge value={data.kind} />{" "}
            {source.type === "meeting" ? formatDate(source.date) : `Reported by ${source.reporter}`}
            {source.severity && <> <Badge value={source.severity} /></>} · <Link to={sourceLink} className="link">Open {source.type}</Link>
          </>
        }
      />
      {data.summary && (
        <Card title="Summary">
          <p className="lead">{data.summary}</p>
        </Card>
      )}
      <ProposalPanel proposal={data} onChanged={reload} />
    </>
  );
}
