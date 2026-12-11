import { useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { FolderKanban, LayoutDashboard, Link2, LogOut, MessageSquare, Settings as SettingsIcon, Users } from "lucide-react";
import { api, canReview, type User } from "./api";
import { ToastContext, UserContext, useToastState } from "./hooks";
import { initials } from "./format";
import { Loading } from "./components/ui";
import Chat from "./pages/Chat";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Settings from "./pages/Settings";
import Projects from "./pages/Projects";
import ProjectDetail from "./pages/ProjectDetail";
import People from "./pages/People";
import MyTaiga from "./pages/MyTaiga";

type Me = { signed_in: boolean; user: User | null; project: string };

const ROLE_LABEL: Record<string, string> = {
  admin: "PM admin",
  pm: "Project manager",
  am: "Account manager",
  developer: "Developer",
};

function NoAccess({ project, name }: { project: string; name: string }) {
  async function logout() {
    await fetch("/auth/logout", { method: "POST", credentials: "include" });
    window.location.href = "/";
  }
  return (
    <div className="login">
      <div className="login-panel">
        <div className="brand brand-large">
          <div className="brand-mark">PM</div>
          <div>
            <strong>PM Agent</strong>
            <span>{project}</span>
          </div>
        </div>
        <h1>No access yet</h1>
        <p className="muted">
          {name}, you are signed in, but you are not a member of a project this tool manages. Ask a project manager to add you in Taiga.
        </p>
        <button className="btn btn-secondary" onClick={logout}>Sign out</button>
      </div>
    </div>
  );
}

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [failed, setFailed] = useState("");
  const { toasts, push } = useToastState();

  useEffect(() => {
    api<Me>("/api/me").then(setMe, (exc: Error) => setFailed(exc.message));
  }, []);

  if (failed) return <Login project="PM Agent" error={`The server is not reachable (${failed}).`} />;
  if (!me) return <div className="boot"><Loading /></div>;
  if (!me.signed_in || !me.user) return <Login project={me.project} />;

  const user = me.user;
  if (!user.role) return <NoAccess project={me.project} name={user.name} />;
  return (
    <UserContext.Provider value={user}>
      <ToastContext.Provider value={push}>
        <div className="shell">
          <Sidebar user={user} project={me.project} />
          <main className="content">
            <Routes>
              <Route path="/" element={<Chat />} />
              <Route path="/dashboard" element={<Dashboard />} />
              <Route path="/projects" element={<Projects />} />
              <Route path="/projects/:id" element={<ProjectDetail />} />
              <Route path="/my-taiga" element={<MyTaiga />} />
              {canReview(user) && <Route path="/settings" element={<Settings />} />}
              {user.role === "admin" && <Route path="/people" element={<People />} />}
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </main>
        </div>
        <div className="toasts">
          {toasts.map((toast) => (
            <div key={toast.id} className={`toast toast-${toast.tone}`}>{toast.text}</div>
          ))}
        </div>
      </ToastContext.Provider>
    </UserContext.Provider>
  );
}

function Sidebar({ user, project }: { user: User; project: string }) {
  const review = canReview(user);
  const links = [
    { to: "/", label: "Chat", icon: MessageSquare, show: true },
    { to: "/dashboard", label: "Dashboard", icon: LayoutDashboard, show: true },
    { to: "/projects", label: "Projects", icon: FolderKanban, show: true },
    { to: "/my-taiga", label: "My Taiga", icon: Link2, show: true },
    { to: "/people", label: "People", icon: Users, show: user.role === "admin" },
    { to: "/settings", label: "Settings", icon: SettingsIcon, show: review },
  ].filter((link) => link.show);

  async function logout() {
    await fetch("/auth/logout", { method: "POST", credentials: "include" });
    window.location.href = "/";
  }

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">PM</div>
        <div>
          <strong>PM Agent</strong>
          <span>{project}</span>
        </div>
      </div>
      <nav>
        {links.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`}>
            <Icon size={18} />
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="sidebar-user">
        <div className="avatar">{initials(user.name)}</div>
        <div className="sidebar-user-text">
          <strong>{user.name}</strong>
          <span>{ROLE_LABEL[user.role] || "Signed in"}</span>
        </div>
        <button className="icon-btn" title="Sign out" onClick={logout}>
          <LogOut size={16} />
        </button>
      </div>
    </aside>
  );
}
