import type { ButtonHTMLAttributes, ReactNode } from "react";
import { AlertTriangle, Inbox, Loader2 } from "lucide-react";

const TONES: Record<string, string> = {
  new: "neutral",
  analyzing: "info",
  review: "warn",
  awaiting_review: "warn",
  pending: "warn",
  done: "ok",
  applied: "ok",
  actioned: "info",
  resolved: "ok",
  partial: "warn",
  failed: "bad",
  rejected: "neutral",
  dismissed: "neutral",
  superseded: "neutral",
  skipped: "neutral",
  open: "bad",
  low: "neutral",
  medium: "warn",
  high: "bad",
  critical: "critical",
  readai: "info",
  manual: "neutral",
  meeting: "info",
  blocker: "bad",
};

const LABELS: Record<string, string> = {
  review: "Needs review",
  awaiting_review: "Awaiting review",
  readai: "Read.ai",
  analyzing: "Analysing",
};

export function Badge({ value, label }: { value: string; label?: string }) {
  const raw = label ?? LABELS[value] ?? value.replace(/_/g, " ");
  const text = raw.charAt(0).toUpperCase() + raw.slice(1);
  return (
    <span className={`badge badge-${TONES[value] ?? "neutral"}`}>
      {value === "analyzing" && <Loader2 size={12} className="spin" />}
      {text}
    </span>
  );
}

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <header className="card-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: ReactNode; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {subtitle && <p className="muted">{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

export function Empty({ icon, title, children }: { icon?: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-icon">{icon ?? <Inbox size={22} />}</div>
      <strong>{title}</strong>
      {children && <p className="muted">{children}</p>}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="loading">
      <Loader2 size={18} className="spin" /> {label}…
    </div>
  );
}

export function Alert({ tone = "bad", title, children }: { tone?: "bad" | "warn" | "info"; title?: string; children: ReactNode }) {
  return (
    <div className={`alert alert-${tone}`}>
      <AlertTriangle size={16} />
      <div>
        {title && <strong>{title}</strong>}
        <div>{children}</div>
      </div>
    </div>
  );
}

export function Progress({ value, marker, tone = "accent" }: { value: number | null; marker?: number | null; tone?: "accent" | "ok" | "warn" }) {
  const pct = Math.max(0, Math.min(100, value ?? 0));
  return (
    <div className="progress">
      <div className={`progress-fill progress-${tone}`} style={{ width: `${pct}%` }} />
      {marker != null && <div className="progress-marker" style={{ left: `${Math.min(100, marker)}%` }} title={`Expected ${marker}%`} />}
    </div>
  );
}

export function Button({
  children,
  variant = "secondary",
  busy = false,
  icon,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger"; busy?: boolean; icon?: ReactNode }) {
  return (
    <button {...rest} className={`btn btn-${variant} ${rest.className ?? ""}`} disabled={busy || rest.disabled}>
      {busy ? <Loader2 size={15} className="spin" /> : icon}
      {children}
    </button>
  );
}

export function Field({ label, hint, group = false, children }: { label: string; hint?: string; group?: boolean; children: ReactNode }) {
  const Tag = group ? "div" : "label";
  return (
    <Tag className="field" role={group ? "group" : undefined} aria-label={group ? label : undefined}>
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </Tag>
  );
}

export function Switch({ checked, onChange, label }: { checked: boolean; onChange: (value: boolean) => void; label?: string }) {
  return (
    <button type="button" role="switch" aria-checked={checked} className={`switch ${checked ? "on" : ""}`} onClick={() => onChange(!checked)}>
      <span className="switch-knob" />
      {label && <span className="switch-label">{label}</span>}
    </button>
  );
}
