import { useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { AlertOctagon, CalendarCheck, ClipboardCheck, LayoutDashboard, LogOut, Settings as SettingsIcon } from "lucide-react";
import { api, type User } from "./api";
import { ToastContext, UserContext, useToastState } from "./hooks";
import { initials } from "./format";
import { Loading } from "./components/ui";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Meetings from "./pages/Meetings";
import MeetingDetail from "./pages/MeetingDetail";
import Review from "./pages/Review";
import ProposalDetail from "./pages/ProposalDetail";
import Blockers from "./pages/Blockers";
import BlockerDetail from "./pages/BlockerDetail";
import Settings from "./pages/Settings";

type Me = { signed_in: boolean; user: User | null; project: string };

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
  return (
    <UserContext.Provider value={user}>
      <ToastContext.Provider value={push}>
        <div className="shell">
          <Sidebar user={user} project={me.project} />
          <main className="content">
            <Routes>
              <Route path="/" element={<Dashboard />} />
              <Route path="/blockers" element={<Blockers />} />
              <Route path="/blockers/:id" element={<BlockerDetail />} />
              {user.is_admin && (
                <>
                  <Route path="/meetings" element={<Meetings />} />
                  <Route path="/meetings/:id" element={<MeetingDetail />} />
                  <Route path="/review" element={<Review />} />
                  <Route path="/review/:id" element={<ProposalDetail />} />
                  <Route path="/settings" element={<Settings />} />
                </>
              )}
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
  const links = [
    { to: "/", label: "Dashboard", icon: LayoutDashboard, admin: false },
    { to: "/meetings", label: "Standups", icon: CalendarCheck, admin: true },
    { to: "/review", label: "Review queue", icon: ClipboardCheck, admin: true },
    { to: "/blockers", label: "Blockers", icon: AlertOctagon, admin: false },
    { to: "/settings", label: "Settings", icon: SettingsIcon, admin: true },
  ].filter((link) => user.is_admin || !link.admin);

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
          <span>{user.is_admin ? "Project manager" : "Team member"}</span>
        </div>
        <button className="icon-btn" title="Sign out" onClick={logout}>
          <LogOut size={16} />
        </button>
      </div>
    </aside>
  );
}
