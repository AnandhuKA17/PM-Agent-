import { useEffect, useRef, useState } from "react";
import { CheckCircle2, ExternalLink, FilePlus2, ListPlus, Mail, MessageSquare, PencilLine, XCircle } from "lucide-react";
import { api, type Action, type BoardOptions, type Proposal } from "../api";
import { useResource, useToast } from "../hooks";
import { timeAgo } from "../format";
import { Alert, Badge, Button, Card, Empty, Field, Switch } from "./ui";

const KINDS = {
  create_task: { label: "Create task", icon: ListPlus },
  update_task: { label: "Update task", icon: PencilLine },
  comment_task: { label: "Comment on task", icon: MessageSquare },
  create_user_story: { label: "Create user story", icon: FilePlus2 },
  send_email: { label: "Send email", icon: Mail },
} as const;

export default function ProposalPanel({ proposal, onChanged }: { proposal: Proposal; onChanged: () => void | Promise<void> }) {
  const toast = useToast();
  const options = useResource<BoardOptions>("/api/board/tasks");
  const [actions, setActions] = useState(proposal.actions);
  const [busy, setBusy] = useState<"" | "apply" | "reject">("");
  const saves = useRef(new Set<Promise<void>>());

  useEffect(() => setActions(proposal.actions), [proposal]);

  const editable = proposal.status === "pending" || proposal.status === "partial";
  const remaining = actions.filter((a) => a.decision === "approve" && a.status !== "applied");

  function patch(action: Action, body: { decision?: string; changes?: Record<string, unknown> }) {
    const saving = api<Action>(`/api/actions/${action.id}`, { method: "PATCH", json: body }).then(
      (updated) => setActions((list) => list.map((a) => (a.id === updated.id ? updated : a))),
      (exc: Error) => toast("error", exc.message),
    );
    saves.current.add(saving);
    void saving.finally(() => saves.current.delete(saving));
  }

  async function apply() {
    setBusy("apply");
    try {
      await Promise.all(saves.current);
      const result = await api<Proposal>(`/api/proposals/${proposal.id}/apply`, { json: {} });
      const failed = result.actions.filter((a) => a.status === "failed").length;
      toast(failed ? "error" : "ok", failed ? `${failed} action${failed > 1 ? "s" : ""} failed. See the details below.` : "All approved actions were applied.");
      await onChanged();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function dismiss() {
    if (!window.confirm("Dismiss this proposal? Nothing will be changed in Taiga and no email will be sent.")) return;
    setBusy("reject");
    try {
      await api(`/api/proposals/${proposal.id}/reject`, { json: {} });
      toast("ok", "Proposal dismissed.");
      await onChanged();
    } catch (exc) {
      toast("error", (exc as Error).message);
    } finally {
      setBusy("");
    }
  }

  return (
    <Card
      className="proposal"
      title={<>Proposed actions <Badge value={proposal.status} /></>}
      actions={proposal.reviewed_by && <span className="muted small">Reviewed by {proposal.reviewed_by} {timeAgo(proposal.reviewed_at)}</span>}
    >
      {editable && (
        <p className="muted">
          Check each change, edit anything that is off, and switch off what you don't want. Nothing is applied until you press Apply.
          Emails go out last and list the Taiga changes that were actually made.
        </p>
      )}
      {options.error && editable && <Alert tone="warn">Taiga options could not be loaded ({options.error}). Status and assignee fields are free text.</Alert>}

      {actions.length ? (
        <div className="actions">
          {actions.map((action) => (
            <ActionCard key={action.id} action={action} editable={editable && action.status !== "applied"} options={options.data} onPatch={(body) => patch(action, body)} />
          ))}
        </div>
      ) : (
        <Empty title="The agent found nothing to change" />
      )}

      {editable && actions.length > 0 && (
        <div className="proposal-footer">
          <Button variant="ghost" busy={busy === "reject"} disabled={Boolean(busy)} onClick={dismiss}>Dismiss all</Button>
          <Button variant="primary" busy={busy === "apply"} disabled={Boolean(busy) || !remaining.length} onClick={apply} icon={<CheckCircle2 size={16} />}>
            {proposal.status === "partial" ? "Retry" : "Apply"} {remaining.length} approved action{remaining.length === 1 ? "" : "s"}
          </Button>
        </div>
      )}
    </Card>
  );
}

function ActionCard({ action, editable, options, onPatch }: {
  action: Action;
  editable: boolean;
  options: BoardOptions | null;
  onPatch: (body: { decision?: string; changes?: Record<string, unknown> }) => void;
}) {
  const kind = KINDS[action.type];
  const Icon = kind.icon;
  const p = action.payload;
  const on = action.decision === "approve";
  const target = action.type === "send_email" ? (p.to || []).join(", ") : p.task_label || p.subject || "";

  return (
    <article className={`action ${on ? "" : "action-off"} action-${action.status}`}>
      <header className="action-head">
        <div className={`action-icon action-icon-${action.type}`}><Icon size={16} /></div>
        <div className="action-title">
          <strong>{kind.label}</strong>
          {target && <span className="muted">{target}</span>}
        </div>
        {action.status !== "pending" && <Badge value={action.status} />}
        {editable && <Switch checked={on} onChange={(value) => onPatch({ decision: value ? "approve" : "reject" })} label={on ? "Approved" : "Skipped"} />}
      </header>
      {action.rationale && <p className="action-why">{action.rationale}</p>}

      <ActionFields action={action} editable={editable && on} options={options} onChange={(changes) => onPatch({ changes })} />

      {action.error && <Alert>{action.error}</Alert>}
      {action.status === "applied" && action.result && (
        <div className="action-result">
          <CheckCircle2 size={15} /> {action.result.line ?? "Done"}
          {action.result.url && (
            <a href={action.result.url} target="_blank" rel="noreferrer" className="link">
              Open in Taiga <ExternalLink size={13} />
            </a>
          )}
        </div>
      )}
      {action.status === "skipped" && (
        <div className="action-result muted"><XCircle size={15} /> Not applied</div>
      )}
    </article>
  );
}

function ActionFields({ action, editable, options, onChange }: {
  action: Action;
  editable: boolean;
  options: BoardOptions | null;
  onChange: (changes: Record<string, unknown>) => void;
}) {
  const p = action.payload;
  const text = (key: string, label: string, multiline = false, rows = 3) => (
    <Field label={label}>
      <EditText value={p[key] ?? ""} disabled={!editable} multiline={multiline} rows={rows} onCommit={(value) => onChange({ [key]: value })} />
    </Field>
  );

  const status = (
    <Field label="Status">
      {options ? (
        <select value={p.status ?? ""} disabled={!editable} onChange={(e) => onChange({ status: e.target.value || null })}>
          <option value="">{action.type === "create_task" ? "Default" : "No change"}</option>
          {options.statuses.map((s) => <option key={s}>{s}</option>)}
        </select>
      ) : (
        <EditText value={p.status ?? ""} disabled={!editable} onCommit={(value) => onChange({ status: value || null })} />
      )}
    </Field>
  );

  const assignee = (
    <Field label="Assignee">
      {options ? (
        <select value={p.assignee_email ?? ""} disabled={!editable} onChange={(e) => onChange({ assignee_email: e.target.value || null })}>
          <option value="">{action.type === "create_task" ? "Unassigned" : "No change"}</option>
          {options.team.map((m) => <option key={m.email} value={m.email}>{m.name}</option>)}
        </select>
      ) : (
        <EditText value={p.assignee_email ?? ""} disabled={!editable} onCommit={(value) => onChange({ assignee_email: value || null })} />
      )}
    </Field>
  );

  const blocked = (
    <Field label="Blocked">
      <select
        value={p.is_blocked == null ? "" : p.is_blocked ? "yes" : "no"}
        disabled={!editable}
        onChange={(e) => onChange({ is_blocked: e.target.value === "" ? null : e.target.value === "yes" })}
      >
        <option value="">{action.type === "create_task" ? "Not blocked" : "No change"}</option>
        <option value="yes">Mark blocked</option>
        {action.type === "update_task" && <option value="no">Unblock</option>}
      </select>
    </Field>
  );

  switch (action.type) {
    case "create_task":
      return (
        <div className="action-fields">
          {text("subject", "Subject")}
          {text("description", "Description", true)}
          <div className="form-row three">{assignee}{status}{blocked}</div>
          {p.is_blocked && text("blocked_note", "Blocked because")}
        </div>
      );
    case "update_task":
      return (
        <div className="action-fields">
          <div className="form-row three">{status}{assignee}{blocked}</div>
          {p.is_blocked && text("blocked_note", "Blocked because")}
          {text("comment", "Comment", true, 2)}
        </div>
      );
    case "comment_task":
      return <div className="action-fields">{text("comment", "Comment", true)}</div>;
    case "create_user_story":
      return (
        <div className="action-fields">
          {text("subject", "Subject")}
          {text("description", "Description", true)}
        </div>
      );
    case "send_email":
      return (
        <div className="action-fields">
          <div className="form-row">
            <Field label="To">
              <EditText value={(p.to || []).join(", ")} disabled={!editable} onCommit={(value) => onChange({ to: splitEmails(value) })} />
            </Field>
            <Field label="Cc">
              <EditText value={(p.cc || []).join(", ")} disabled={!editable} onCommit={(value) => onChange({ cc: splitEmails(value) })} />
            </Field>
          </div>
          {text("subject", "Subject")}
          {text("body", "Body", true, 12)}
          {p.append_changes && <p className="muted small">The Taiga changes applied from this review are added above the sign-off when the email is sent.</p>}
        </div>
      );
  }
}

function splitEmails(value: string): string[] {
  return value.split(/[,;\s]+/).map((v) => v.trim()).filter(Boolean);
}

function EditText({ value, onCommit, disabled, multiline, rows = 3 }: {
  value: string;
  onCommit: (value: string) => void;
  disabled?: boolean;
  multiline?: boolean;
  rows?: number;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => {
    if (draft !== value) onCommit(draft);
  };
  return multiline ? (
    <textarea rows={rows} value={draft} disabled={disabled} onChange={(e) => setDraft(e.target.value)} onBlur={commit} />
  ) : (
    <input value={draft} disabled={disabled} onChange={(e) => setDraft(e.target.value)} onBlur={commit} />
  );
}
