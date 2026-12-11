export type Role = "admin" | "pm" | "am" | "developer" | "";

export type User = { email: string; name: string; role: Role; is_admin: boolean };

export function canReview(user: User): boolean {
  return user.role === "admin" || user.role === "pm";
}

export function canWrite(user: User): boolean {
  return user.role === "admin" || user.role === "pm" || user.role === "developer";
}

export function canEdit(user: User): boolean {
  return user.role === "admin" || user.role === "pm";
}

export type ChatMessage = { id: number; email: string; speaker: "user" | "agent"; body: string; kind: string; proposal_id: number | null; created_at: string };

export type ActionType = "create_task" | "update_task" | "comment_task" | "create_user_story" | "send_email";

export type Action = {
  id: number;
  proposal_id: number;
  position: number;
  type: ActionType;
  payload: Record<string, any>;
  rationale: string;
  decision: "approve" | "reject";
  status: "pending" | "applied" | "failed" | "skipped";
  result: Record<string, any> | null;
  error: string | null;
};

export type Proposal = {
  id: number;
  kind: "meeting" | "blocker";
  meeting_id: number | null;
  blocker_id: number | null;
  summary: string;
  status: "pending" | "applied" | "partial" | "rejected" | "superseded";
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
  actions: Action[];
  source: { type: "meeting" | "blocker"; id: number; title: string; date?: string; reporter?: string; severity?: string };
};

export type PersonUpdate = { name: string; yesterday: string; today: string; blockers: string };

export type MeetingSummary = {
  id: number;
  source: "readai" | "manual";
  title: string;
  meeting_date: string | null;
  status: string;
  error: string | null;
  created_at: string;
};

export type Meeting = MeetingSummary & {
  content: string;
  created_by: string;
  analysis: { overview: string; people: PersonUpdate[]; risks: string[]; notes: string[] } | null;
  proposal: Proposal | null;
};

export type Severity = "low" | "medium" | "high" | "critical";

export type Project = {
  id: number;
  name: string;
  slug: string;
  aliases: string[];
  active: boolean;
  sprint?: Sprint | null;
  board_error?: string;
  blocked_count?: number;
  open_tasks?: number;
  open_blockers?: number;
};

export type AppUser = { email: string; name: string; role: Exclude<Role, "">; active: boolean };

export type Member = { id: number; user_id: number | null; name: string; email: string; role: string; role_id: number | null };

export type Blocker = {
  id: number;
  reporter_email: string;
  reporter_name: string;
  title: string;
  description: string;
  task_id: number | null;
  task_label: string | null;
  project_id: number | null;
  severity: Severity;
  needs: string | null;
  status: string;
  analysis: { summary: string; severity: Severity; notes: string[] } | null;
  error: string | null;
  resolution: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
  proposal?: Proposal | { id: number; status: string } | null;
};

export type Sprint = {
  name: string;
  start: string | null;
  end: string | null;
  day: number | null;
  total_days: number | null;
  expected_pct: number | null;
  points_done: number;
  points_total: number;
  points_pct: number | null;
  tasks_total: number;
  tasks_done: number;
  tasks_blocked: number;
  tasks_open: number;
  tasks_pct: number | null;
};

export type BoardTask = {
  id: number;
  ref: number;
  subject: string;
  status: string;
  assignee: string;
  blocked_note?: string;
  is_blocked?: boolean;
  project_id?: number;
  project_name?: string;
};

export type Activity = { id: number; at: string; actor: string; kind: string; message: string; link: string | null };

export type Dashboard = {
  view: "portfolio" | "mine";
  projects: Project[];
  sprint: Sprint | null;
  blocked_tasks: BoardTask[];
  board_error: string;
  pending_reviews: number;
  open_blockers: Blocker[];
  meetings: MeetingSummary[];
  my_tasks: BoardTask[];
  activity: Activity[];
  mailbox_connected: boolean;
};

export type Contact = { name: string; email: string; role: string };

export type TaigaLogin = { connected: boolean; taiga_url: string; username?: string; full_name?: string; connected_at?: string };

export type MailSchedule = {
  enabled: boolean;
  days: string;
  developer_time: string;
  manager_time: string;
  developer_from: string;
  manager_from: string;
  timezone: string;
};

export type Settings = {
  am_name: string;
  am_email: string;
  escalation_contacts: Contact[];
  readai_query: string;
  readai_keyword: string;
  auto_poll: boolean;
  environment?: {
    taiga_url: string;
    taiga_user: string;
    mailbox_connected: boolean;
    model: string;
    poll_minutes: number;
    admins: string[];
    projects: number;
  };
};

export type BoardOptions = {
  tasks: BoardTask[];
  statuses: Record<string, string[]>;
  members: { project_id: number; name: string; email: string }[];
  projects: { id: number; name: string; active: boolean }[];
  error?: string;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { loc?: string[]; msg?: string };
    const field = first.loc?.slice(-1)[0];
    return field ? `${field}: ${first.msg}` : first.msg ?? "Invalid input";
  }
  return "";
}

export async function api<T>(path: string, options: { method?: string; json?: unknown; body?: Blob; type?: string } = {}): Promise<T> {
  const response = await fetch(path, {
    method: options.method ?? (options.json === undefined && options.body === undefined ? "GET" : "POST"),
    credentials: "include",
    headers: options.json !== undefined ? { "Content-Type": "application/json" } : options.type ? { "Content-Type": options.type } : undefined,
    body: options.json !== undefined ? JSON.stringify(options.json) : options.body,
  });
  if (!response.ok) {
    let message = response.statusText;
    try {
      message = detailText((await response.json()).detail) || message;
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(response.status, message);
  }
  return response.json() as Promise<T>;
}
