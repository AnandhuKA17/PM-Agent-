import { useState, type FormEvent } from "react";
import { Link2, Unlink } from "lucide-react";
import { api, type TaigaLogin } from "../api";
import { useResource, useToast } from "../hooks";
import { timeAgo } from "../format";
import { Alert, Badge, Button, Card, Field, Loading, PageHeader } from "../components/ui";

export default function MyTaiga() {
  const toast = useToast();
  const status = useResource<TaigaLogin>("/api/me/taiga");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  if (status.loading) return <Loading />;
  if (status.error || !status.data) return <Alert>{status.error || "Could not load your Taiga connection."}</Alert>;
  const login = status.data;

  async function connect(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await api<TaigaLogin>("/api/me/taiga", { json: { username, password } });
      setPassword("");
      toast("ok", "Taiga connected. Your comments and changes now carry your name.");
      status.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setBusy(true);
    try {
      await api<TaigaLogin>("/api/me/taiga", { method: "DELETE" });
      toast("ok", "Taiga disconnected.");
      status.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="My Taiga" subtitle="Connect your own Taiga account so what you do through PM Agent shows your name in Taiga." />
      <div className="grid-2">
        <Card title="Connection">
          {login.connected ? (
            <>
              <dl className="facts">
                <dt>Status</dt><dd><Badge value="applied" label="Connected" /></dd>
                <dt>Taiga user</dt><dd>{login.full_name} ({login.username})</dd>
                <dt>Since</dt><dd>{login.connected_at ? timeAgo(login.connected_at) : ""}</dd>
              </dl>
              <p className="muted small">Comments, status changes, and new tasks you make in the chat are written to Taiga as you.</p>
              <Button icon={<Unlink size={15} />} busy={busy} onClick={disconnect}>Disconnect</Button>
            </>
          ) : (
            <form className="form" onSubmit={connect}>
              <p className="muted small">
                Until you connect, changes go through the shared PM Agent login and are signed with your name in the comment.
              </p>
              <Field label="Taiga username or email">
                <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
              </Field>
              <Field label="Taiga password" hint="Used once to sign in. Only the Taiga session is kept, encrypted.">
                <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
              </Field>
              <Button type="submit" variant="primary" busy={busy} icon={<Link2 size={15} />}>Connect Taiga</Button>
            </form>
          )}
        </Card>
        <Card title="Where">
          <p className="muted small">Taiga server: <a href={login.taiga_url} target="_blank" rel="noreferrer">{login.taiga_url}</a></p>
        </Card>
      </div>
    </>
  );
}
