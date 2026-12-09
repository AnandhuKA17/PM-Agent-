import { useState } from "react";
import { Link } from "react-router-dom";
import { ChevronRight, ClipboardCheck } from "lucide-react";
import type { Proposal } from "../api";
import { useResource } from "../hooks";
import { timeAgo } from "../format";
import { Alert, Badge, Card, Empty, Loading, PageHeader } from "../components/ui";

export default function Review() {
  const [tab, setTab] = useState<"pending" | "all">("pending");
  const { data, error, loading } = useResource<Proposal[]>(tab === "pending" ? "/api/proposals?status=pending" : "/api/proposals");

  return (
    <>
      <PageHeader title="Review queue" subtitle="Changes the agent wants to make. Nothing touches Taiga or email until you approve it." />
      <div className="tabs">
        <button className={tab === "pending" ? "active" : ""} onClick={() => setTab("pending")}>Waiting</button>
        <button className={tab === "all" ? "active" : ""} onClick={() => setTab("all")}>History</button>
      </div>
      <Card>
        {loading ? (
          <Loading />
        ) : error ? (
          <Alert>{error}</Alert>
        ) : !data?.length ? (
          <Empty icon={<ClipboardCheck size={22} />} title={tab === "pending" ? "You're all caught up" : "No proposals yet"}>
            {tab === "pending" ? "New proposals appear after each standup or blocker report." : undefined}
          </Empty>
        ) : (
          <ul className="list proposals">
            {data.map((p) => {
              const counts = countTypes(p);
              return (
                <li key={p.id}>
                  <Link to={`/review/${p.id}`} className="list-main">
                    <div className="row-gap">
                      <Badge value={p.kind} />
                      <strong>{p.source?.title ?? `Proposal ${p.id}`}</strong>
                      {p.source?.severity && <Badge value={p.source.severity} />}
                    </div>
                    {p.summary && <span className="muted clamp">{p.summary}</span>}
                    <span className="muted small">{counts} · {timeAgo(p.created_at)}</span>
                  </Link>
                  <Badge value={p.status} />
                  <ChevronRight size={18} className="muted" />
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </>
  );
}

function countTypes(p: Proposal): string {
  const taiga = p.actions.filter((a) => a.type !== "send_email").length;
  const mail = p.actions.length - taiga;
  const parts = [];
  if (taiga) parts.push(`${taiga} Taiga change${taiga > 1 ? "s" : ""}`);
  if (mail) parts.push(`${mail} email${mail > 1 ? "s" : ""}`);
  return parts.join(", ") || "No actions";
}
