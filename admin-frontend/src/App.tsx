// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/App.tsx)
//   Purpose   : Dashboard shell: session check, permission-filtered navigation and routes.
//   Data flow : DF-1, DF-8
//   Input     : /auth/me
//   Output    : page routing
//   Used by   : main.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { createContext, useContext, useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { api, ApiError, auth, watchSession } from "./api";
import Assistant from "./pages/Assistant";
import Conversations from "./pages/Conversations";
import { AuditLogs, FeedbackPage, SettingsPage } from "./pages/Governance";
import { CmsPage, McpPage } from "./pages/Integrations";
import Knowledge from "./pages/Knowledge";
import Login from "./pages/Login";
import Overview from "./pages/Overview";
import { ProvidersPage, UsagePage } from "./pages/Providers";
import { ReportsPage, SchedulesPage } from "./pages/Reports";
import SupportDesk from "./pages/SupportDesk";
import { UsersPage } from "./pages/Users";
import { PageErrorBoundary } from "./ui";

export interface Me {
  id: string;
  email: string;
  display_name: string;
  roles: string[];
  permissions: string[];
  site_ids: string[] | null;
}

const MeContext = createContext<Me | null>(null);
export const useMe = () => useContext(MeContext)!;
export const can = (me: Me, perm: string) => me.permissions.includes(perm);

const NAV: { to: string; label: string; perm?: string; section: string }[] = [
  { to: "/", label: "Overview", perm: "admin:usage", section: "Operations" },
  { to: "/assistant", label: "AI Assistant", perm: "chat:use", section: "Operations" },
  { to: "/conversations", label: "Conversations", perm: "chat:use", section: "Operations" },
  { to: "/reports", label: "Reports", perm: "reports:create", section: "Operations" },
  { to: "/schedules", label: "Report schedules", perm: "reports:schedule", section: "Operations" },
  { to: "/support-desk", label: "Support desk", perm: "tmsupport:view", section: "Operations" },
  { to: "/knowledge", label: "Knowledge base", perm: "knowledge:read", section: "Knowledge" },
  { to: "/cms", label: "CMS connection", perm: "admin:config", section: "Integrations" },
  { to: "/mcp", label: "MCP tools", perm: "mcp:test", section: "Integrations" },
  { to: "/providers", label: "AI providers", perm: "admin:config", section: "AI" },
  { to: "/usage", label: "Usage & latency", perm: "admin:usage", section: "AI" },
  { to: "/users", label: "Users & roles", perm: "admin:users", section: "Administration" },
  { to: "/feedback", label: "Feedback", perm: "feedback:manage", section: "Administration" },
  { to: "/audit", label: "Audit logs", perm: "admin:audit", section: "Administration" },
  { to: "/settings", label: "Settings", perm: "admin:config", section: "Administration" },
];

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [checking, setChecking] = useState(true);
  const [sessionError, setSessionError] = useState<string | null>(null);
  const { pathname } = useLocation();
  const navigate = useNavigate();

  const loadMe = async () => {
    if (!auth.token) {
      setMe(null);
      setChecking(false);
      return;
    }
    setChecking(true);
    setSessionError(null);
    try {
      setMe(await api<Me>("/api/v1/auth/me"));
    } catch (e) {
      // Only an invalid/expired session (401) means "signed out". A rate limit or a backend hiccup
      // must not drop a valid session onto the login page.
      if (e instanceof ApiError && e.status === 401) setMe(null);
      else setSessionError((e as Error).message);
    } finally {
      setChecking(false);
    }
  };

  useEffect(() => {
    void loadMe();
    const onLogout = () => setMe(null);
    window.addEventListener("pmij:logout", onLogout);
    return () => window.removeEventListener("pmij:logout", onLogout);
  }, []);

  useEffect(() => watchSession(), []);

  if (checking) return <div className="p-10 text-slate-500">Loading…</div>;
  if (sessionError && auth.token) {
    return (
      <div className="grid min-h-screen place-items-center p-6">
        <div className="max-w-md rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700" role="alert">
          <p className="font-semibold">Could not load your session.</p>
          <p className="mt-1 font-mono text-xs">{sessionError}</p>
          <button className="btn-secondary mt-3" onClick={() => void loadMe()}>Retry</button>
        </div>
      </div>
    );
  }
  if (!me) return <Login onLogin={loadMe} />;

  const items = NAV.filter((n) => !n.perm || can(me, n.perm));
  const sections = [...new Set(items.map((i) => i.section))];
  const home = items[0]?.to ?? "/assistant";

  return (
    <MeContext.Provider value={me}>
      <div className="flex min-h-screen">
        <aside className="hidden w-60 shrink-0 flex-col bg-navy text-slate-300 md:flex">
          <div className="flex items-center gap-2 px-5 py-5">
            <div className="grid h-9 w-9 place-items-center rounded-lg bg-brand font-bold text-white">AI</div>
            <div>
              <div className="text-sm font-semibold text-white">PMIJ AI</div>
              <div className="text-xs text-slate-400">Administration</div>
            </div>
          </div>
          <nav className="flex-1 overflow-y-auto px-3 pb-6" aria-label="Main">
            {sections.map((s) => (
              <div key={s} className="mb-4">
                <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-500">{s}</div>
                {items.filter((i) => i.section === s).map((i) => (
                  <NavLink key={i.to} to={i.to} end={i.to === "/"}
                    className={({ isActive }) => `block rounded-md px-3 py-1.5 text-sm ${isActive ? "bg-brand text-white" : "hover:bg-navy-light hover:text-white"}`}>
                    {i.label}
                  </NavLink>
                ))}
              </div>
            ))}
          </nav>
          <div className="border-t border-white/10 px-5 py-4 text-xs">
            <div className="truncate text-slate-200">{me.display_name}</div>
            <div className="truncate text-slate-500">{me.roles.join(", ")}</div>
            <button className="mt-2 text-brand-light hover:underline" onClick={() => { auth.set(null); setMe(null); }}>Sign out</button>
          </div>
        </aside>
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="flex items-center justify-between bg-navy px-4 py-3 text-white md:hidden">
            <span className="font-semibold">PMIJ AI</span>
            <select className="rounded bg-navy-light px-2 py-1 text-sm" aria-label="Navigate" value={pathname} onChange={(e) => navigate(e.target.value)}>
              {items.map((i) => <option key={i.to} value={i.to}>{i.label}</option>)}
            </select>
          </div>
          <main className="mx-auto w-full max-w-7xl flex-1 p-4 md:p-8">
            <PageErrorBoundary resetKey={pathname}>
            <Routes>
              <Route path="/" element={can(me, "admin:usage") ? <Overview /> : <Navigate to={home} replace />} />
              <Route path="/assistant" element={<Assistant />} />
              <Route path="/conversations" element={<Conversations />} />
              <Route path="/reports" element={<ReportsPage />} />
              <Route path="/schedules" element={<SchedulesPage />} />
              <Route path="/support-desk" element={<SupportDesk />} />
              <Route path="/knowledge" element={<Knowledge />} />
              <Route path="/cms" element={<CmsPage />} />
              <Route path="/mcp" element={<McpPage />} />
              <Route path="/providers" element={<ProvidersPage />} />
              <Route path="/usage" element={<UsagePage />} />
              <Route path="/users" element={<UsersPage />} />
              <Route path="/feedback" element={<FeedbackPage />} />
              <Route path="/audit" element={<AuditLogs />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="*" element={<Navigate to={home} replace />} />
            </Routes>
            </PageErrorBoundary>
          </main>
        </div>
      </div>
    </MeContext.Provider>
  );
}
