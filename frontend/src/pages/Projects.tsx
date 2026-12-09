import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { FolderPlus, RefreshCw } from "lucide-react";
import { api, canReview, type Project } from "../api";
import { useResource, useToast, useUser } from "../hooks";
import { Alert, Badge, Button, Card, Empty, Field, Loading, PageHeader } from "../components/ui";

export default function Projects() {
  const user = useUser();
  const review = canReview(user);
  const toast = useToast();
  const { data, error, loading, reload } = useResource<Project[]>("/api/projects");
  const [open, setOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  async function refresh() {
    setRefreshing(true);
    try {
      await api("/api/projects/sync", { json: {} });
      await reload();
      toast("ok", "Project list updated from Taiga.");
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setRefreshing(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Projects"
        subtitle={user.role === "developer" ? "Only Taiga projects you are a member of." : "Every project the Taiga account can open."}
        actions={review && (
          <>
            <Button icon={<RefreshCw size={16} />} busy={refreshing} onClick={refresh}>Refresh from Taiga</Button>
            <Button variant="primary" icon={<FolderPlus size={16} />} onClick={() => setOpen(true)}>New project</Button>
          </>
        )}
      />
      {open && review && <AddProject onClose={() => setOpen(false)} onAdded={reload} />}
      <Card>
        {loading ? <Loading /> : error ? <Alert>{error}</Alert> : !data?.length ? (
          <Empty icon={<FolderPlus size={22} />} title="No projects yet" />
        ) : (
          <ul className="list">
            {data.map((project) => (
              <li key={project.id}>
                <Link to={`/projects/${project.id}`} className="list-main">
                  <strong>{project.name}</strong>
                  <span className="muted small">{project.slug || `Taiga #${project.id}`}{project.aliases?.length ? ` · also called ${project.aliases.join(", ")}` : ""}</span>
                </Link>
                {!project.active && <Badge value="dismissed" label="Paused" />}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}

function AddProject({ onClose, onAdded }: { onClose: () => void; onAdded: () => Promise<void> }) {
  const toast = useToast();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const saved = await api<Project>("/api/projects", { json: { name, description } });
      toast("ok", `${saved.name} was created in Taiga.`);
      await onAdded();
      onClose();
    } catch (exc) {
      toast("error", (exc as Error).message);
      setBusy(false);
    }
  }

  return (
    <Card title="New project">
      <form className="form" onSubmit={submit}>
        <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} required minLength={2} /></Field>
        <Field label="Description"><textarea rows={3} value={description} onChange={(e) => setDescription(e.target.value)} /></Field>
        <div className="form-actions">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" busy={busy} icon={<FolderPlus size={16} />}>Create in Taiga</Button>
        </div>
      </form>
    </Card>
  );
}
