import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Plus, Trash2 } from "lucide-react";
import { api, canEdit, canReview, type Member, type Project, type Sprint } from "../api";
import { useResource, useToast, useUser } from "../hooks";
import { formatDate } from "../format";
import { Alert, Badge, Button, Card, Empty, Field, Loading, PageHeader, Progress } from "../components/ui";

type Detail = Project & { sprint: Sprint | null; board_error: string };
type TaskBoard = {
  tasks: { id: number; ref: number; subject: string; status: string; assignee: string; is_blocked: boolean; blocked_note: string }[];
  statuses: string[];
  stories: { id: number; ref: number; subject: string }[];
  members: { name: string; email: string }[];
};
type Role = { id: number; name: string };

export default function ProjectDetail() {
  const { id } = useParams();
  const user = useUser();
  const review = canReview(user);
  const [tab, setTab] = useState<"overview" | "tasks" | "members">("overview");
  const project = useResource<Detail>(`/api/projects/${id}`);

  if (project.loading) return <Loading />;
  if (project.error || !project.data) return <Alert>{project.error || "Project not found."}</Alert>;

  return (
    <>
      <Link to="/projects" className="back"><ArrowLeft size={15} /> Projects</Link>
      <PageHeader
        title={project.data.name}
        subtitle={<>{project.data.slug || `Taiga #${project.data.id}`} {!project.data.active && <Badge value="dismissed" label="Paused" />}</>}
      />
      <div className="tabs">
        <button className={tab === "overview" ? "active" : ""} onClick={() => setTab("overview")}>Overview</button>
        <button className={tab === "tasks" ? "active" : ""} onClick={() => setTab("tasks")}>Tasks</button>
        <button className={tab === "members" ? "active" : ""} onClick={() => setTab("members")}>Members</button>
      </div>
      {tab === "overview" && <Overview project={project.data} review={review} onSaved={project.reload} />}
      {tab === "tasks" && <Tasks projectId={project.data.id} canCreate={canEdit(user)} />}
      {tab === "members" && <Members projectId={project.data.id} manage={review} />}
    </>
  );
}

function Overview({ project, review, onSaved }: { project: Detail; review: boolean; onSaved: () => Promise<void> }) {
  const toast = useToast();
  const sprint = project.sprint;
  const [aliases, setAliases] = useState((project.aliases || []).join(", "));
  const [busy, setBusy] = useState(false);
  const behind = sprint?.tasks_pct != null && sprint.expected_pct != null && sprint.tasks_pct + 10 < sprint.expected_pct;

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api(`/api/projects/${project.id}`, { method: "PATCH", json: { aliases: aliases.split(",").map((item) => item.trim()).filter(Boolean) } });
      toast("ok", "Names saved. The agent uses them to recognise this project in standups.");
      await onSaved();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="grid-2">
      <Card title="Sprint">
        {project.board_error && <Alert tone="warn">{project.board_error}</Alert>}
        {sprint ? (
          <div className="sprint">
            <div className="sprint-dates">{formatDate(sprint.start)} – {formatDate(sprint.end)} · {sprint.name}</div>
            <div className="meter">
              <div className="row-between small"><span>Tasks done</span><span className="muted">{sprint.tasks_done} of {sprint.tasks_total}</span></div>
              <Progress value={sprint.tasks_pct} marker={sprint.expected_pct} tone={behind ? "warn" : "ok"} />
            </div>
            <div className="meter">
              <div className="row-between small"><span>Time elapsed</span><span className="muted">Day {sprint.day} of {sprint.total_days}</span></div>
              <Progress value={sprint.expected_pct} tone="accent" />
            </div>
          </div>
        ) : (
          <Empty title="No sprint covering today" />
        )}
      </Card>
      {review && (
        <Card title="Other names">
          <form className="form" onSubmit={save}>
            <Field label="Aliases" hint="Comma-separated. Used when a standup mentions this project by another name.">
              <input value={aliases} onChange={(e) => setAliases(e.target.value)} placeholder="Checkout, Payments" />
            </Field>
            <Button type="submit" variant="primary" busy={busy}>Save</Button>
          </form>
        </Card>
      )}
    </div>
  );
}

function Tasks({ projectId, canCreate }: { projectId: number; canCreate: boolean }) {
  const toast = useToast();
  const board = useResource<TaskBoard>(`/api/projects/${projectId}/tasks`);
  const [subject, setSubject] = useState("");
  const [description, setDescription] = useState("");
  const [assignee, setAssignee] = useState("");
  const [status, setStatus] = useState("");
  const [story, setStory] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api(`/api/projects/${projectId}/tasks`, {
        json: { subject, description, assignee_email: assignee, status, user_story_id: story ? Number(story) : null },
      });
      toast("ok", "Task created in Taiga.");
      setSubject("");
      setDescription("");
      await board.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (board.loading) return <Loading />;
  if (board.error || !board.data) return <Alert>{board.error}</Alert>;

  return (
    <div className="grid-2 wide-right">
      {canCreate && (
        <Card title="New task" className="form">
          <form className="form" onSubmit={submit}>
            <Field label="Subject"><input value={subject} onChange={(e) => setSubject(e.target.value)} required minLength={2} /></Field>
            <Field label="Description"><textarea rows={4} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
            <Field label="Assignee">
              <select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                <option value="">Unassigned</option>
                {board.data.members.filter((member) => member.email).map((member) => (
                  <option key={member.email} value={member.email}>{member.name || member.email}</option>
                ))}
              </select>
            </Field>
            <div className="form-row">
              <Field label="Status">
                <select value={status} onChange={(e) => setStatus(e.target.value)}>
                  <option value="">Default</option>
                  {board.data.statuses.map((item) => <option key={item}>{item}</option>)}
                </select>
              </Field>
              <Field label="Story">
                <select value={story} onChange={(e) => setStory(e.target.value)}>
                  <option value="">None</option>
                  {board.data.stories.map((item) => <option key={item.id} value={item.id}>#{item.ref} {item.subject}</option>)}
                </select>
              </Field>
            </div>
            <Button type="submit" variant="primary" busy={busy} icon={<Plus size={16} />}>Create task</Button>
          </form>
        </Card>
      )}
      <Card title="Open tasks">
        {board.data.tasks.length ? (
          <ul className="list">
            {board.data.tasks.map((task) => (
              <li key={task.id}>
                <div className="list-main">
                  <strong>#{task.ref} {task.subject}</strong>
                  <span className="muted small">{task.assignee || "Unassigned"}{task.blocked_note ? ` · ${task.blocked_note}` : ""}</span>
                </div>
                <Badge value={task.is_blocked ? "high" : "neutral"} label={task.status || "No status"} />
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="No open tasks" />
        )}
      </Card>
    </div>
  );
}

function Members({ projectId, manage }: { projectId: number; manage: boolean }) {
  const toast = useToast();
  const members = useResource<Member[]>(`/api/projects/${projectId}/members`);
  const roles = useResource<Role[]>(manage ? `/api/projects/${projectId}/roles` : null);
  const [email, setEmail] = useState("");
  const [roleId, setRoleId] = useState("");
  const [busy, setBusy] = useState(false);

  async function add(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api(`/api/projects/${projectId}/members`, { json: { email, role_id: Number(roleId) } });
      toast("ok", `${email} was invited in Taiga.`);
      setEmail("");
      await members.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function changeRole(member: Member, next: string) {
    try {
      await api(`/api/members/${member.id}`, { method: "PATCH", json: { role_id: Number(next) } });
      await members.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    }
  }

  async function remove(member: Member) {
    if (!window.confirm(`Remove ${member.name || member.email} from this project in Taiga?`)) return;
    try {
      await api(`/api/members/${member.id}`, { method: "DELETE" });
      toast("ok", "Member removed.");
      await members.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    }
  }

  if (members.loading) return <Loading />;
  if (members.error) return <Alert>{members.error}</Alert>;

  return (
    <Card title="Members">
      {manage && (
        <form className="form" onSubmit={add}>
          <div className="form-row">
            <Field label="Email"><input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></Field>
            <Field label="Taiga role">
              <select value={roleId} onChange={(e) => setRoleId(e.target.value)} required>
                <option value="">{roles.loading ? "Loading roles…" : "Choose a role"}</option>
                {roles.data?.map((role) => <option key={role.id} value={role.id}>{role.name}</option>)}
              </select>
            </Field>
          </div>
          <Button type="submit" variant="primary" busy={busy} icon={<Plus size={16} />}>Add member</Button>
        </form>
      )}
      {members.data?.length ? (
        <ul className="list">
          {members.data.map((member) => (
            <li key={member.id}>
              <div className="list-main">
                <strong>{member.name || member.email || "Pending invite"}</strong>
                <span className="muted small">{member.email}</span>
              </div>
              {manage ? (
                <select value={member.role_id ?? ""} onChange={(e) => changeRole(member, e.target.value)}>
                  {roles.data?.map((role) => <option key={role.id} value={role.id}>{role.name}</option>)}
                  {!roles.data?.some((role) => role.id === member.role_id) && member.role_id && <option value={member.role_id}>{member.role || "Current"}</option>}
                </select>
              ) : (
                <span className="muted small">{member.role}</span>
              )}
              {manage && <button className="icon-btn" title="Remove" onClick={() => remove(member)}><Trash2 size={16} /></button>}
            </li>
          ))}
        </ul>
      ) : (
        <Empty title="No members" />
      )}
    </Card>
  );
}
