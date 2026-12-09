import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { AlertOctagon, CalendarCheck, ClipboardCheck, Gauge, Lock } from "lucide-react";
import type { Dashboard as DashboardData } from "../api";
import { useResource, useUser } from "../hooks";
import { firstName, formatDate, greeting, timeAgo } from "../format";
import { Alert, Badge, Card, Empty, Loading, PageHeader, Progress } from "../components/ui";

export default function Dashboard() {
  const user = useUser();
  const { data, error, loading } = useResource<DashboardData>("/api/dashboard", (d) =>
    d.meetings.some((m) => m.status === "analyzing"),
  );

  if (loading) return <Loading />;
  if (error || !data) return <Alert title="Could not load the dashboard">{error}</Alert>;

  const sprint = data.sprint;
  const latest = data.meetings[0];
  const behind = sprint?.tasks_pct != null && sprint.expected_pct != null && sprint.tasks_pct + 10 < sprint.expected_pct;

  return (
    <>
      <PageHeader
        title={`${greeting()}, ${firstName(user.name)}`}
        subtitle={new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}
        actions={
          <Link className="btn btn-primary" to="/blockers?new=1">
            <AlertOctagon size={16} /> Report a blocker
          </Link>
        }
      />

      {data.board_error && <Alert tone="warn" title="Taiga is unavailable">{data.board_error}</Alert>}
      {user.is_admin && !data.mailbox_connected && (
        <Alert tone="warn" title="Gmail is not connected">
          Run <code>python -m pm_agent auth</code> on the server so Read.ai recaps can be read and status mail sent.
        </Alert>
      )}

      <div className="stats">
        <Stat icon={<Gauge size={18} />} label={sprint?.name ?? "Sprint"} value={sprint?.tasks_pct != null ? `${sprint.tasks_pct}%` : "—"}
          note={sprint?.day ? `Day ${sprint.day} of ${sprint.total_days}` : "No active sprint"} tone={behind ? "warn" : undefined} />
        {user.is_admin && (
          <Stat icon={<ClipboardCheck size={18} />} label="Waiting for review" value={String(data.pending_reviews)}
            note={data.pending_reviews ? "Open the review queue" : "Nothing to approve"} to="/review" tone={data.pending_reviews ? "accent" : undefined} />
        )}
        <Stat icon={<AlertOctagon size={18} />} label="Open blockers" value={String(data.open_blockers.length)}
          note={data.open_blockers.length ? "Raised by the team" : "All clear"} to="/blockers" tone={data.open_blockers.length ? "bad" : undefined} />
        <Stat icon={<Lock size={18} />} label="Blocked in Taiga" value={String(data.blocked_tasks.length)} note="Tasks flagged as blocked" />
      </div>

      <div className="grid-2">
        <Card title="Sprint progress">
          {sprint ? (
            <div className="sprint">
              <div className="sprint-dates">
                {formatDate(sprint.start)} – {formatDate(sprint.end)}
              </div>
              <Meter label="Tasks done" value={sprint.tasks_pct} detail={`${sprint.tasks_done} of ${sprint.tasks_total}`} marker={sprint.expected_pct} tone={behind ? "warn" : "ok"} />
              {sprint.points_total > 0 && (
                <Meter label="Story points" value={sprint.points_pct} detail={`${sprint.points_done} of ${sprint.points_total}`} marker={sprint.expected_pct} />
              )}
              <Meter label="Time elapsed" value={sprint.expected_pct} detail={`Day ${sprint.day} of ${sprint.total_days}`} tone="accent" />
              {behind && <p className="note-warn">Task completion is more than 10 points behind the calendar.</p>}
            </div>
          ) : (
            <Empty title="No active sprint">Create a sprint in Taiga covering today's date.</Empty>
          )}
        </Card>

        <Card title="Latest standup" actions={user.is_admin && <Link to="/meetings" className="link">All standups</Link>}>
          {latest ? (
            <div className="latest">
              <div className="row-between">
                <div>
                  <strong>{latest.title}</strong>
                  <div className="muted small">{formatDate(latest.meeting_date)}</div>
                </div>
                <Badge value={latest.status} />
              </div>
              {latest.status === "review" && user.is_admin && (
                <Link to={`/meetings/${latest.id}`} className="btn btn-primary btn-block">Review proposed changes</Link>
              )}
              <ul className="list compact">
                {data.meetings.slice(1).map((m) => (
                  <li key={m.id}>
                    {user.is_admin ? <Link to={`/meetings/${m.id}`}>{m.title}</Link> : <span>{m.title}</span>}
                    <span className="muted small">{formatDate(m.meeting_date)}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <Empty icon={<CalendarCheck size={22} />} title="No standups yet">
              Recaps from Read.ai appear here once they reach the inbox.
            </Empty>
          )}
        </Card>

        <Card title="Open blockers" actions={<Link to="/blockers" className="link">View all</Link>}>
          {data.open_blockers.length ? (
            <ul className="list">
              {data.open_blockers.map((b) => (
                <li key={b.id}>
                  <Link to={`/blockers/${b.id}`} className="list-main">
                    <strong>{b.title}</strong>
                    <span className="muted small">{b.reporter_name} · {timeAgo(b.created_at)}</span>
                  </Link>
                  <Badge value={b.severity} />
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="No open blockers" />
          )}
        </Card>

        <Card title="Blocked tasks in Taiga">
          {data.blocked_tasks.length ? (
            <ul className="list">
              {data.blocked_tasks.map((t) => (
                <li key={t.id}>
                  <div className="list-main">
                    <strong>#{t.ref} {t.subject}</strong>
                    <span className="muted small">{t.assignee || "Unassigned"}{t.blocked_note ? ` · ${t.blocked_note}` : ""}</span>
                  </div>
                  <span className="muted small">{t.status}</span>
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="Nothing is blocked" />
          )}
        </Card>
      </div>

      <Card title="Recent activity">
        {data.activity.length ? (
          <ol className="timeline">
            {data.activity.map((a) => (
              <li key={a.id} className={`timeline-${a.kind}`}>
                <span className="timeline-dot" />
                <div>
                  {a.link && (user.is_admin || a.link.startsWith("/blockers")) ? <Link to={a.link}>{a.message}</Link> : a.message}
                  <div className="muted small">{timeAgo(a.at)}</div>
                </div>
              </li>
            ))}
          </ol>
        ) : (
          <Empty title="No activity yet" />
        )}
      </Card>
    </>
  );
}

function Stat({ icon, label, value, note, to, tone }: { icon: ReactNode; label: string; value: string; note: string; to?: string; tone?: string }) {
  const body = (
    <>
      <div className="stat-icon">{icon}</div>
      <div>
        <div className="stat-label">{label}</div>
        <div className="stat-value">{value}</div>
        <div className="stat-note">{note}</div>
      </div>
    </>
  );
  const className = `stat ${tone ? `stat-${tone}` : ""}`;
  return to ? <Link to={to} className={className}>{body}</Link> : <div className={className}>{body}</div>;
}

function Meter({ label, value, detail, marker, tone }: { label: string; value: number | null; detail: string; marker?: number | null; tone?: "accent" | "ok" | "warn" }) {
  return (
    <div className="meter">
      <div className="row-between small">
        <span>{label}</span>
        <span className="muted">{detail}{value != null ? ` · ${value}%` : ""}</span>
      </div>
      <Progress value={value} marker={marker} tone={tone} />
    </div>
  );
}
