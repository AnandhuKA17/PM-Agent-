import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { AlertOctagon, CalendarCheck, ClipboardCheck, Gauge, Lock } from "lucide-react";
import { canReview, type Dashboard as DashboardData } from "../api";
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

  const review = canReview(user);
  const latest = data.meetings[0];
  const blockedTotal = data.projects.reduce((sum, project) => sum + (project.blocked_count || 0), 0);

  return (
    <>
      <PageHeader
        title={`${greeting()}, ${firstName(user.name)}`}
        subtitle={new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}
        actions={
          <Link className="btn btn-primary" to="/">
            <AlertOctagon size={16} /> Ask in chat
          </Link>
        }
      />

      {data.board_error && <Alert tone="warn" title="Taiga is unavailable">{data.board_error}</Alert>}
      {review && !data.mailbox_connected && (
        <Alert tone="warn" title="Gmail is not connected">
          Run <code>python -m pm_agent auth</code> on the server so Read.ai recaps can be read and status mail sent.
        </Alert>
      )}

      <div className="stats">
        <Stat icon={<Gauge size={18} />} label="Projects" value={String(data.projects.length)} note={review ? "Every active project" : "Projects you belong to"} to="/projects" />
        {review && (
          <Stat icon={<ClipboardCheck size={18} />} label="Waiting for review" value={String(data.pending_reviews)}
            note={data.pending_reviews ? "Confirm it in the chat" : "Nothing waiting"} to="/" tone={data.pending_reviews ? "accent" : undefined} />
        )}
        <Stat icon={<AlertOctagon size={18} />} label="Open blockers" value={String(data.open_blockers.length)}
          note={data.open_blockers.length ? "Raised in the chat" : "All clear"} to="/" tone={data.open_blockers.length ? "bad" : undefined} />
        <Stat icon={<Lock size={18} />} label="Blocked in Taiga" value={String(blockedTotal)} note="Tasks flagged as blocked" />
      </div>

      <Card title={review ? "Projects" : "Your projects"} actions={<Link to="/projects" className="link">Open</Link>}>
        {data.projects.length ? (
          <div className="project-grid">
            {data.projects.map((project) => {
              const behind = project.sprint?.tasks_pct != null && project.sprint.expected_pct != null && project.sprint.tasks_pct + 10 < project.sprint.expected_pct;
              return (
                <Link key={project.id} to={`/projects/${project.id}`} className="project-card">
                  <div className="row-between">
                    <strong>{project.name}</strong>
                    {!project.active && <Badge value="dismissed" label="Paused" />}
                  </div>
                  {project.board_error ? (
                    <p className="muted small">{project.board_error}</p>
                  ) : project.sprint ? (
                    <>
                      <div className="muted small">{project.sprint.name} · day {project.sprint.day} of {project.sprint.total_days}</div>
                      <Progress value={project.sprint.tasks_pct} marker={project.sprint.expected_pct} tone={behind ? "warn" : "ok"} />
                      <div className="muted small">{project.sprint.tasks_pct ?? 0}% of tasks · {project.open_blockers || 0} open blockers · {project.blocked_count || 0} blocked</div>
                    </>
                  ) : (
                    <p className="muted small">No sprint covering today.</p>
                  )}
                </Link>
              );
            })}
          </div>
        ) : (
          <Empty title="No projects yet">{review ? "Add a Taiga project from the Projects page." : "You are not a member of a managed project."}</Empty>
        )}
      </Card>

      {!review && (
        <Card title="Your tasks">
          {data.my_tasks.length ? (
            <ul className="list">
              {data.my_tasks.map((task) => (
                <li key={`${task.project_id}-${task.id}`}>
                  <Link to={`/projects/${task.project_id}`} className="list-main">
                    <strong>#{task.ref} {task.subject}</strong>
                    <span className="muted small">{task.project_name} · {task.status}</span>
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="Nothing assigned to you" />
          )}
        </Card>
      )}

      <div className="grid-2">
        {review && (

        <Card title="Latest standup" actions={<Link to="/" className="link">Ask in chat</Link>}>
          {latest ? (
            <div className="latest">
              <div className="row-between">
                <div>
                  <strong>{latest.title}</strong>
                  <div className="muted small">{formatDate(latest.meeting_date)}</div>
                </div>
                <Badge value={latest.status} />
              </div>
              {latest.status === "review" && (
                <Link to="/" className="btn btn-primary btn-block">Continue in chat</Link>
              )}
              <ul className="list compact">
                {data.meetings.slice(1).map((m) => (
                  <li key={m.id}>
                    <span>{m.title}</span>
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
        )}

        <Card title="Open blockers" actions={<Link to="/" className="link">Ask in chat</Link>}>
          {data.open_blockers.length ? (
            <ul className="list">
              {data.open_blockers.map((b) => (
                <li key={b.id}>
                  <Link to="/" className="list-main">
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
                  {a.link && (review || a.link.startsWith("/blockers") || a.link.startsWith("/projects")) ? <Link to={a.link}>{a.message}</Link> : a.message}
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

