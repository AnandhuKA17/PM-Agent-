import { useState, type FormEvent } from "react";
import { api, type AppUser, type Role } from "../api";
import { useResource, useToast } from "../hooks";
import { Alert, Badge, Button, Card, Field, Loading, PageHeader } from "../components/ui";

const ROLES: { value: Exclude<Role, "">; label: string }[] = [
  { value: "admin", label: "PM admin" },
  { value: "pm", label: "Project manager" },
  { value: "am", label: "Account manager" },
  { value: "developer", label: "Developer" },
];

export default function People() {
  const toast = useToast();
  const people = useResource<AppUser[]>("/api/users");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<Exclude<Role, "">>("developer");
  const [busy, setBusy] = useState(false);

  async function save(person: { email: string; name: string; role: Exclude<Role, "">; active: boolean }) {
    try {
      await api(`/api/users/${encodeURIComponent(person.email)}`, { method: "PUT", json: person });
      toast("ok", `${person.email} is now ${ROLES.find((item) => item.value === person.role)?.label}.`);
      await people.reload();
    } catch (exc) {
      toast("error", (exc as Error).message);
    }
  }

  async function add(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      await save({ email, name, role, active: true });
      setEmail("");
      setName("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="People"
        subtitle="Administrators and project managers see every project. Account managers can view them. Developers only see projects they belong to in Taiga."
      />
      <Card title="Add a person" className="form">
        <form className="form" onSubmit={add}>
          <div className="form-row three">
            <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} /></Field>
            <Field label="Email"><input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></Field>
            <Field label="Role">
              <select value={role} onChange={(e) => setRole(e.target.value as Exclude<Role, "">)}>
                {ROLES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
              </select>
            </Field>
          </div>
          <Button type="submit" variant="primary" busy={busy}>Save person</Button>
        </form>
      </Card>
      <Card title="Access">
        {people.loading ? <Loading /> : people.error ? <Alert>{people.error}</Alert> : (
          <table className="table">
            <thead>
              <tr><th>Person</th><th>Role</th><th>Active</th></tr>
            </thead>
            <tbody>
              {people.data?.map((person) => (
                <tr key={person.email}>
                  <td>
                    <strong>{person.name}</strong>
                    <div className="muted small">{person.email}</div>
                  </td>
                  <td>
                    <select value={person.role} onChange={(e) => save({ ...person, role: e.target.value as Exclude<Role, ""> })}>
                      {ROLES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                    </select>
                  </td>
                  <td>
                    <button className="btn btn-ghost" onClick={() => save({ ...person, active: !person.active })}>
                      {person.active ? <Badge value="applied" label="Active" /> : <Badge value="dismissed" label="Disabled" />}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}
