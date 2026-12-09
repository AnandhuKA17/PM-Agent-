import { useContext, useEffect, useState, type FormEvent } from "react";
import { Mail, Plus, Save, Trash2 } from "lucide-react";
import { api, type Activity, type Contact, type MailSchedule, type Settings as SettingsData } from "../api";
import { UserContext, useResource, useToast } from "../hooks";
import { timeAgo } from "../format";
import { Alert, Badge, Button, Card, Field, Loading, PageHeader, Switch } from "../components/ui";

export default function Settings() {
  const toast = useToast();
  const { data, error, loading } = useResource<SettingsData>("/api/settings");
  const activity = useResource<Activity[]>("/api/activity");
  const schedule = useResource<MailSchedule>("/api/mail/schedule");
  const user = useContext(UserContext);
  const [form, setForm] = useState<SettingsData | null>(null);
  const [busy, setBusy] = useState(false);
  const [sending, setSending] = useState("");

  async function sendNow(kind: "developer" | "manager") {
    if (!window.confirm(kind === "developer" ? "Send the task mail to every developer now?" : "Send the project status mail to the PM and AM now?")) return;
    setSending(kind);
    try {
      const result = await api<{ sent: string[] }>(`/api/mail/send/${kind}`, { method: "POST" });
      toast("ok", result.sent.length ? `Sent to ${result.sent.join(", ")}.` : "Nobody to send to.");
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setSending("");
    }
  }

  useEffect(() => setForm(data), [data]);

  if (loading) return <Loading />;
  if (error || !form) return <Alert>{error || "Could not load settings."}</Alert>;

  const env = data?.environment;
  const set = <K extends keyof SettingsData>(key: K, value: SettingsData[K]) => setForm({ ...form, [key]: value });
  const setContact = (index: number, changes: Partial<Contact>) =>
    set("escalation_contacts", form.escalation_contacts.map((c, i) => (i === index ? { ...c, ...changes } : c)));

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    try {
      const { environment: _env, ...values } = form!;
      const saved = await api<SettingsData>("/api/settings", { method: "PUT", json: values });
      setForm({ ...saved, environment: env });
      toast("ok", "Settings saved.");
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Settings" subtitle="Who gets the status mail, who blockers escalate to, and how standups are found." />
      <form onSubmit={save} className="settings">
        <div className="grid-2">
          <Card title="Account manager" className="form">
            <p className="muted small">Receives the daily status email after each standup review.</p>
            <div className="form-row">
              <Field label="Name"><input value={form.am_name} onChange={(e) => set("am_name", e.target.value)} required /></Field>
              <Field label="Email"><input type="email" value={form.am_email} onChange={(e) => set("am_email", e.target.value)} required /></Field>
            </div>
          </Card>

          <Card title="Read.ai recaps" className="form">
            <Field label="Gmail search" hint="Gmail search syntax, as you would type it into Gmail.">
              <input value={form.readai_query} onChange={(e) => set("readai_query", e.target.value)} required minLength={3} />
            </Field>
            <Field label="Meeting title contains" hint="Only recaps whose subject or body contains this are treated as standups. Leave empty to accept all.">
              <input value={form.readai_keyword} onChange={(e) => set("readai_keyword", e.target.value)} />
            </Field>
            <Switch checked={form.auto_poll} onChange={(value) => set("auto_poll", value)}
              label={`Check the inbox automatically${env ? ` every ${env.poll_minutes} minutes on weekdays` : ""}`} />
          </Card>
        </div>

        <Card
          title="Escalation contacts"
          className="form"
          actions={
            <Button type="button" icon={<Plus size={15} />} onClick={() => set("escalation_contacts", [...form.escalation_contacts, { name: "", email: "", role: "" }])}>
              Add contact
            </Button>
          }
        >
          <p className="muted small">The agent may suggest emailing these people about high or critical blockers. You still approve every email.</p>
          {form.escalation_contacts.map((c, i) => (
            <div key={i} className="form-row contact-row">
              <Field label="Name"><input value={c.name} onChange={(e) => setContact(i, { name: e.target.value })} required /></Field>
              <Field label="Email"><input type="email" value={c.email} onChange={(e) => setContact(i, { email: e.target.value })} required /></Field>
              <Field label="Role"><input value={c.role} onChange={(e) => setContact(i, { role: e.target.value })} placeholder="e.g. Delivery head" /></Field>
              <button type="button" className="icon-btn" title="Remove" onClick={() => set("escalation_contacts", form.escalation_contacts.filter((_, j) => j !== i))}>
                <Trash2 size={16} />
              </button>
            </div>
          ))}
        </Card>

        <div className="form-actions">
          <Button type="submit" variant="primary" busy={busy} icon={<Save size={16} />}>Save settings</Button>
        </div>
      </form>

      {schedule.data && (
        <Card title="Morning mail">
          <dl className="facts">
            <dt>Status</dt><dd>{schedule.data.enabled ? <Badge value="applied" label="On" /> : <Badge value="failed" label="Off" />}</dd>
            <dt>Developers</dt><dd>{schedule.data.developer_time} on {schedule.data.days}, from {schedule.data.developer_from}</dd>
            <dt>PM and AM</dt><dd>{schedule.data.manager_time} on {schedule.data.days}, from {schedule.data.manager_from}</dd>
            <dt>Time zone</dt><dd>{schedule.data.timezone}</dd>
          </dl>
          <p className="muted small">
            Times come from <code>PM_DEVELOPER_MAIL_TIME</code> and <code>PM_MANAGER_MAIL_TIME</code> in <code>.env</code>.{" "}
            <a href="/api/mail/preview/developer" target="_blank" rel="noreferrer">Preview developer mail</a> ·{" "}
            <a href="/api/mail/preview/manager" target="_blank" rel="noreferrer">Preview PM and AM mail</a>
          </p>
          {user?.role === "admin" && (
            <div className="form-actions">
              <Button icon={<Mail size={15} />} busy={sending === "developer"} onClick={() => sendNow("developer")}>Send developer mail now</Button>
              <Button icon={<Mail size={15} />} busy={sending === "manager"} onClick={() => sendNow("manager")}>Send PM and AM mail now</Button>
            </div>
          )}
        </Card>
      )}

      <div className="grid-2">
        {env && (
          <Card title="Connections">
            <dl className="facts">
              <dt>Taiga</dt><dd>{env.taiga_url} · {env.taiga_user} · {env.projects} projects from the account</dd>
              <dt>Gmail</dt><dd>{env.mailbox_connected ? <Badge value="applied" label="Connected" /> : <Badge value="failed" label="Not connected" />}</dd>
              <dt>Model</dt><dd>{env.model}</dd>
              <dt>Admins</dt><dd>{env.admins.join(", ")}</dd>
            </dl>
            <p className="muted small">These come from the server's <code>.env</code> file.</p>
          </Card>
        )}
        <Card title="Audit log">
          {activity.data?.length ? (
            <ul className="list compact audit">
              {activity.data.map((a) => (
                <li key={a.id}>
                  <span>{a.message}</span>
                  <span className="muted small nowrap">{a.actor} · {timeAgo(a.at)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">No activity yet.</p>
          )}
        </Card>
      </div>
    </>
  );
}
