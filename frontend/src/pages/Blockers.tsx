import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { AlertOctagon, Send } from "lucide-react";
import { api, type Blocker, type BoardOptions, type Severity } from "../api";
import { useResource, useToast, useUser } from "../hooks";
import { timeAgo } from "../format";
import { Alert, Badge, Button, Card, Empty, Field, Loading, PageHeader } from "../components/ui";

const SEVERITIES: { value: Severity; label: string; hint: string }[] = [
  { value: "low", label: "Low", hint: "Annoying, work continues" },
  { value: "medium", label: "Medium", hint: "Slowing me down" },
  { value: "high", label: "High", hint: "I can't continue this task" },
  { value: "critical", label: "Critical", hint: "Sprint or release at risk" },
];

export default function Blockers() {
  const user = useUser();
  const [params] = useSearchParams();
  const [openOnly, setOpenOnly] = useState(true);
  const { data, error, loading } = useResource<Blocker[]>(`/api/blockers?open_only=${openOnly}`, (list) =>
    list.some((b) => b.status === "analyzing"),
  );

  return (
    <>
      <PageHeader
        title="Blockers"
        subtitle={user.is_admin
          ? "Blockers raised by the team. The agent proposes Taiga changes and escalation mail for your review."
          : "Stuck on something? Tell us here any time. You don't have to wait for the standup."}
      />
      <div className="grid-2 wide-right">
        <ReportForm autoFocus={params.get("new") === "1"} />
        <Card
          title="Reported blockers"
          actions={
            <div className="tabs small">
              <button className={openOnly ? "active" : ""} onClick={() => setOpenOnly(true)}>Open</button>
              <button className={!openOnly ? "active" : ""} onClick={() => setOpenOnly(false)}>All</button>
            </div>
          }
        >
          {loading ? (
            <Loading />
          ) : error ? (
            <Alert>{error}</Alert>
          ) : !data?.length ? (
            <Empty icon={<AlertOctagon size={22} />} title={openOnly ? "No open blockers" : "No blockers reported yet"} />
          ) : (
            <ul className="list">
              {data.map((b) => (
                <li key={b.id}>
                  <Link to={`/blockers/${b.id}`} className="list-main">
                    <strong>{b.title}</strong>
                    <span className="muted small">
                      {b.reporter_name}{b.task_label ? ` · ${b.task_label}` : ""} · {timeAgo(b.created_at)}
                    </span>
                  </Link>
                  <Badge value={b.severity} />
                  <Badge value={b.status} />
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </>
  );
}

function ReportForm({ autoFocus }: { autoFocus: boolean }) {
  const toast = useToast();
  const navigate = useNavigate();
  const options = useResource<BoardOptions>("/api/board/tasks");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [severity, setSeverity] = useState<Severity>("medium");
  const [projectId, setProjectId] = useState("");
  const [taskId, setTaskId] = useState("");
  const [needs, setNeeds] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const { id } = await api<{ id: number }>("/api/blockers", {
        json: { title, description, severity, project_id: projectId ? Number(projectId) : null, task_id: taskId ? Number(taskId) : null, needs },
      });
      toast("ok", "Blocker reported. The project manager has been notified.");
      navigate(`/blockers/${id}`);
    } catch (exc) {
      toast("error", (exc as Error).message);
      setBusy(false);
    }
  }

  return (
    <Card title="Report a blocker" className="sticky">
      <form className="form" onSubmit={submit}>
        <Field label="What is blocking you?">
          <input autoFocus={autoFocus} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="e.g. Staging database is down" required minLength={4} maxLength={160} />
        </Field>
        <Field label="Details" hint="What happened, what you tried, and since when.">
          <textarea rows={5} value={description} onChange={(e) => setDescription(e.target.value)} required minLength={10} />
        </Field>
        <Field label="How bad is it?" group>
          <div className="segmented">
            {SEVERITIES.map((s) => (
              <button type="button" key={s.value} className={`seg seg-${s.value} ${severity === s.value ? "active" : ""}`} onClick={() => setSeverity(s.value)} title={s.hint}>
                {s.label}
              </button>
            ))}
          </div>
          <span className="field-hint">{SEVERITIES.find((s) => s.value === severity)?.hint}</span>
        </Field>
        <Field label="Project" hint="Optional. Leave it blank if you are not sure and the agent will try to work it out.">
          <select value={projectId} onChange={(e) => { setProjectId(e.target.value); setTaskId(""); }} disabled={!options.data}>
            <option value="">{options.loading ? "Loading projects…" : "Not sure"}</option>
            {options.data?.projects.map((project) => (
              <option key={project.id} value={project.id}>{project.name}</option>
            ))}
          </select>
        </Field>
        <Field label="Related Taiga task" hint={options.data?.error ? "Taiga is unavailable right now, so the task list is empty." : "Optional. Shown after you pick a project. The task is marked blocked only after review."}>
          <select value={taskId} onChange={(e) => setTaskId(e.target.value)} disabled={!projectId}>
            <option value="">{projectId ? "No specific task" : "Pick a project first"}</option>
            {options.data?.tasks.filter((task) => String(task.project_id) === projectId).map((task) => (
              <option key={task.id} value={task.id}>#{task.ref} {task.subject}{task.assignee ? ` (${task.assignee})` : ""}</option>
            ))}
          </select>
        </Field>
        <Field label="What do you need to get unblocked?">
          <input value={needs} onChange={(e) => setNeeds(e.target.value)} placeholder="e.g. Access to the payment sandbox from the client" maxLength={1000} />
        </Field>
        <Button type="submit" variant="primary" busy={busy} icon={<Send size={16} />} className="btn-block">Report blocker</Button>
      </form>
    </Card>
  );
}
