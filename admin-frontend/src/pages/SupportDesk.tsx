// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/SupportDesk.tsx)
//   Purpose   : Support desk for LINE/Telegram tickets: filtered queue, conversation with
//               translations, automatic guidance, attachments, reply/close/reopen/assign, bot
//               accounts and access requests (replaces tmsupport's separate web desk).
//   Data flow : DF-10
//   Input     : /api/v1/tmsupport/*
//   Output    : staff actions (sent to clients through the bots)
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { can, useMe } from "../App";
import { api, download, fmt } from "../api";
import { Badge, Empty, ErrorBox, Notice, PageHeader, attempt, useAsync } from "../ui";

interface Ticket {
  id: number; platform: string; client_id: string; client_name: string; status: string;
  assigned_to: string | null; assignee_name: string | null; created_at: string; updated_at: string;
}
interface Account {
  platform: string; user_id: string; name: string; role: string; effective_role: string | null; configured_admin: boolean;
  linked_user: { id: string; email: string; display_name: string; is_active: boolean } | null;
}
type Tab = "tickets" | "link" | "accounts";

const BASE = "/api/v1/tmsupport";
const ROLE_LABEL: Record<string, string> = { operator: "Operator", operator_admin: "Operator admin", specialist: "Specialist" };
const SENDER: Record<string, string> = { client: "Client", staff: "Support", assistant: "Support assistant" };

export default function SupportDesk() {
  const me = useMe();
  const manage = can(me, "tmsupport:manage");
  const [tab, setTab] = useState<Tab>("tickets");
  const status = useAsync(() => api(`${BASE}/status`));
  const s = status.data;
  const tabs: Tab[] = manage ? ["tickets", "link", "accounts"] : ["tickets", "link"];
  const label: Record<Tab, string> = { tickets: "Tickets", link: "Link my bot account", accounts: "Accounts & requests" };
  return (
    <>
      <PageHeader title="Support desk" subtitle="LINE and Telegram support tickets, translated between Japanese and English."
        actions={
          <div className="flex rounded-lg border border-slate-200 bg-white p-0.5 text-sm">
            {tabs.map((t) => (
              <button key={t} className={`rounded-md px-3 py-1 ${tab === t ? "bg-brand text-white" : "text-slate-600"}`} onClick={() => setTab(t)}>
                {label[t]}
              </button>
            ))}
          </div>} />
      {s && !s.enabled && (
        <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-800">
          The bots are off (TMSUPPORT_ENABLED=false in .env). Existing tickets are shown; replies cannot reach clients.
        </div>
      )}
      {s && s.enabled && (
        <div className="mb-4 flex flex-wrap gap-3 text-xs text-slate-500">
          <span>Telegram: <Badge value={s.telegram ? "online" : "off"} /></span>
          <span>LINE: <Badge value={s.line ? "online" : "off"} /></span>
          <span>Translation: <Badge value={s.translation ? "ok" : "error"} /></span>
          {s.line && <span>LINE webhook: <code className="font-mono">{s.line_webhook_url}</code></span>}
        </div>
      )}
      {tab === "tickets" && <Tickets />}
      {tab === "link" && <LinkMyAccount />}
      {tab === "accounts" && manage && <Accounts />}
    </>
  );
}

function LinkMyAccount() {
  const me = useAsync(() => api(`${BASE}/me`));
  const [code, setCode] = useState<{ platform: string; code: string; command: string; expires_at: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const links: any[] = me.data?.links ?? [];
  const platforms: [string, string][] = [["telegram", "Telegram"], ["line", "LINE"]];
  return (
    <>
      <ErrorBox error={me.error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <p className="mb-4 max-w-3xl text-sm text-slate-600">
        Link your Telegram or LINE account to this dashboard account. In the bot you then act with your dashboard
        permissions (reply permission = specialist, manage permission = admin), ticket notifications reach you there, and
        your bot access ends automatically if this account is deactivated.
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        {platforms.map(([key, name]) => {
          const link = links.find((l) => l.platform === key);
          return (
            <div key={key} className="card space-y-2">
              <div className="flex items-center justify-between"><b className="text-navy">{name}</b>
                <Badge value={link ? "linked" : me.data?.platforms?.[key] ? "not linked" : "off"} /></div>
              {link ? (
                <>
                  <p className="text-sm">{link.name} · <span className="font-mono text-xs">{link.user_id}</span> · bot role <b>{link.effective_role ?? "none"}</b></p>
                  <button className="text-xs text-red-600 hover:underline" onClick={attempt(async () => {
                    await api(`${BASE}/me/links/${key}`, { method: "DELETE" });
                    setNotice(`${name} account unlinked.`);
                    await me.reload();
                  }, setErr)}>Unlink</button>
                </>
              ) : (
                <>
                  <button className="btn-primary" onClick={attempt(async () => {
                    setCode(await api(`${BASE}/me/link-code`, { method: "POST", json: { platform: key } }));
                  }, setErr)}>Create link code</button>
                  {code?.platform === key && (
                    <div className="rounded-lg bg-slate-50 p-3 text-sm">
                      Send this message to the {name} support bot before {fmt.date(code.expires_at)}:
                      <div className="mt-1 select-all font-mono text-lg font-semibold text-navy">{code.command}</div>
                      <button className="mt-2 text-xs text-brand hover:underline" onClick={() => void me.reload()}>I sent it — refresh</button>
                    </div>
                  )}
                </>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}

function Tickets() {
  const me = useMe();
  const [filters, setFilters] = useState({ status: "open", platform: "all", assigned: "all", q: "" });
  const query = new URLSearchParams(filters).toString();
  const tickets = useAsync(() => api<Ticket[]>(`${BASE}/tickets?${query}`), [query]);
  const [selected, setSelected] = useState<number | null>(null);
  const set = (k: keyof typeof filters) => (e: { target: { value: string } }) => setFilters({ ...filters, [k]: e.target.value });
  return (
    <div className={`grid gap-4 ${selected ? "lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]" : ""}`}>
      <div>
        <div className="mb-3 flex flex-wrap items-end gap-2">
          <input className="input max-w-[14rem]" placeholder="Ticket, client or ID" value={filters.q} onChange={set("q")} aria-label="Search tickets" />
          <select className="input w-auto" value={filters.status} onChange={set("status")} aria-label="Status">
            <option value="open">Open</option><option value="closed">Closed</option><option value="all">All</option>
          </select>
          <select className="input w-auto" value={filters.platform} onChange={set("platform")} aria-label="Platform">
            <option value="all">All platforms</option><option value="telegram">Telegram</option><option value="line">LINE</option>
          </select>
          <select className="input w-auto" value={filters.assigned} onChange={set("assigned")} aria-label="Assignment">
            <option value="all">Any assignment</option><option value="unassigned">Unassigned</option>
          </select>
          <button className="btn-secondary" onClick={() => void tickets.reload()}>Refresh</button>
        </div>
        <ErrorBox error={tickets.error} />
        <div className="card overflow-x-auto p-0">
          {(tickets.data ?? []).length === 0 && !tickets.loading ? <Empty text="No tickets match these filters." /> : (
            <table className="table">
              <thead><tr><th>Ticket</th><th>Client</th><th>Status</th><th>Assigned</th><th>Updated</th></tr></thead>
              <tbody>{(tickets.data ?? []).map((t) => (
                <tr key={t.id} className={`cursor-pointer ${selected === t.id ? "bg-teal-50" : "hover:bg-slate-50"}`} onClick={() => setSelected(t.id)}>
                  <td className="font-medium text-brand">#{t.id}</td>
                  <td><div>{t.client_name}</div><div className="text-xs text-slate-500">{t.platform === "line" ? "LINE" : "Telegram"}</div></td>
                  <td><Badge value={t.status} /></td>
                  <td className="text-xs">{t.assignee_name ?? (t.assigned_to ? t.assigned_to : "—")}</td>
                  <td className="text-xs">{fmt.date(t.updated_at)}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </div>
      {selected && <TicketDetail key={selected} id={selected} canReply={can(me, "tmsupport:reply")} canManage={can(me, "tmsupport:manage")}
        onClose={() => setSelected(null)} onChanged={() => void tickets.reload()} />}
    </div>
  );
}

function TicketDetail({ id, canReply, canManage, onClose, onChanged }: {
  id: number; canReply: boolean; canManage: boolean; onClose: () => void; onChanged: () => void;
}) {
  const detail = useAsync(() => api(`${BASE}/tickets/${id}`), [id]);
  const staff = useAsync(() => (canManage ? api<{ accounts: Account[] }>(`${BASE}/accounts`) : Promise.resolve({ accounts: [] as Account[] })), [canManage]);
  const [reply, setReply] = useState("");
  const [resolution, setResolution] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const d = detail.data;

  const act = (path: string, json: unknown, done: string, after?: () => void) => attempt(async () => {
    setBusy(true);
    setErr(null);
    try {
      await api(`${BASE}/tickets/${id}/${path}`, { method: "POST", json });
      setNotice(done);
      after?.();
      await detail.reload();
      onChanged();
    } finally { setBusy(false); }
  }, setErr);

  if (!d) return <div className="card"><ErrorBox error={detail.error} />{!detail.error && "Loading…"}</div>;
  const t: Ticket = d.ticket;
  const open = t.status === "open";
  const specialists = (staff.data?.accounts ?? []).filter((a) => a.effective_role === "admin" || a.effective_role === "specialist");
  return (
    <section className="card space-y-4" aria-label={`Ticket ${t.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-navy">Ticket #{t.id} <Badge value={t.status} /></h2>
          <p className="text-xs text-slate-500">{t.client_name} · {t.platform === "line" ? "LINE" : "Telegram"} · <span className="font-mono">{t.client_id}</span> · opened {fmt.date(t.created_at)}</p>
        </div>
        <button className="text-xl text-slate-400 hover:text-slate-700" onClick={onClose} aria-label="Close ticket panel">×</button>
      </div>
      <ErrorBox error={err} />
      <Notice text={notice} onClose={() => setNotice(null)} />

      <div className="max-h-[28rem] space-y-2 overflow-y-auto pr-1">
        {d.messages.map((m: any) => (
          <article key={m.id} className={`rounded-lg border-l-4 bg-slate-50 px-3 py-2 text-sm ${m.sender_role === "client" ? "border-amber-400" : m.sender_role === "staff" ? "border-brand" : "border-sky-400"}`}>
            <div className="mb-1 text-xs text-slate-500">{SENDER[m.sender_role] ?? m.sender_role}{m.sender_name ? ` · ${m.sender_name}` : ""} · {fmt.date(m.created_at)}</div>
            <p className="whitespace-pre-wrap">{m.original_text}</p>
            {m.translated_text && m.translated_text !== m.original_text && (
              <p className="mt-1 whitespace-pre-wrap border-t border-slate-200 pt-1 text-slate-600"><span className="text-xs font-semibold uppercase text-slate-400">Translation </span>{m.translated_text}</p>
            )}
          </article>
        ))}
      </div>

      {d.assessments.length > 0 && (
        <div>
          <h3 className="mb-1 text-sm font-semibold text-navy">Automatic guidance</h3>
          {d.assessments.map((a: any) => (
            <div key={a.id} className="mb-2 rounded-lg border border-slate-200 p-2 text-xs">
              <div className="flex flex-wrap gap-2"><Badge value={a.classification} />{a.priority && <Badge value={a.priority} />}<span>{a.category}</span>
                <span className="text-slate-500">confidence {fmt.num(a.confidence * 100)}%</span><span className="text-slate-500">{a.workflow_status}</span></div>
              <div className="mt-1 text-slate-600">Matched: {a.matched_issue ?? "—"} <span className="font-mono">({a.matrix_reference})</span></div>
              {a.actions.length > 0 && <div className="mt-1 text-slate-600">Steps: {a.actions.map((s: string, i: number) => `${i + 1}. ${s}`).join("  ")}</div>}
            </div>
          ))}
        </div>
      )}

      {d.attachments.length > 0 && (
        <div>
          <h3 className="mb-1 text-sm font-semibold text-navy">Attachments</h3>
          <ul className="space-y-1 text-sm">{d.attachments.map((a: any) => (
            <li key={a.id} className="flex flex-wrap items-center gap-2">
              <Badge value={a.media_type} /><span className="text-xs text-slate-500">{fmt.date(a.created_at)}{a.size_bytes ? ` · ${fmt.bytes(a.size_bytes)}` : ""}</span>
              {a.caption && <span className="text-xs">“{a.caption}”</span>}
              {a.downloadable && <button className="text-xs text-brand hover:underline" onClick={attempt(() => download(`${BASE}/attachments/${a.id}/content`, `ticket-${t.id}-attachment-${a.id}`), setErr)}>Download</button>}
              {a.original_transcript && <p className="w-full whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs">{a.original_transcript}{a.translated_transcript ? `\n— ${a.translated_transcript}` : ""}</p>}
            </li>
          ))}</ul>
        </div>
      )}

      {d.resolution && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-2 text-sm">
          <div className="text-xs font-semibold text-emerald-800">Verified resolution (used as a precedent for future guidance)</div>
          <p className="whitespace-pre-wrap">{d.resolution.resolution}</p>
        </div>
      )}

      {canManage && (
        <div className="flex flex-wrap items-end gap-2">
          <label className="label mb-0" htmlFor="assignee">Assigned to</label>
          <select id="assignee" className="input w-auto" value={t.assigned_to ?? ""} disabled={busy}
            onChange={(e) => act("assign", { assignee_id: e.target.value || null }, e.target.value ? "Ticket assigned." : "Assignment removed.")()}>
            <option value="">Unassigned (all staff are notified)</option>
            {specialists.map((a) => <option key={`${a.platform}:${a.user_id}`} value={a.user_id}>{a.name} · {a.effective_role} · {a.platform}{a.linked_user ? ` · ${a.linked_user.email}` : ""}</option>)}
          </select>
        </div>
      )}

      {canReply && open && (
        <div className="space-y-2">
          <label className="label" htmlFor="reply">Reply to the client (sent with a Japanese translation)</label>
          <textarea id="reply" className="input min-h-[5rem]" value={reply} onChange={(e) => setReply(e.target.value)} maxLength={4000} />
          <div className="flex justify-end"><button className="btn-primary" disabled={busy || !reply.trim()}
            onClick={act("reply", { message: reply.trim() }, "Reply sent.", () => setReply(""))}>Send reply</button></div>
          <details className="rounded-lg border border-slate-200 p-2">
            <summary className="cursor-pointer text-sm font-medium text-navy">Close ticket…</summary>
            <label className="label mt-2" htmlFor="resolution">Verified resolution (the client is told; future guidance learns from it)</label>
            <textarea id="resolution" className="input min-h-[4rem]" value={resolution} onChange={(e) => setResolution(e.target.value)} maxLength={4000} />
            <div className="mt-2 flex justify-end"><button className="btn-secondary" disabled={busy || resolution.trim().length < 3}
              onClick={act("close", { resolution: resolution.trim() }, "Ticket closed.", () => setResolution(""))}>Close with resolution</button></div>
          </details>
        </div>
      )}
      {canReply && !open && <button className="btn-secondary" disabled={busy} onClick={act("reopen", {}, "Ticket reopened.")}>Reopen ticket</button>}
    </section>
  );
}

function Accounts() {
  const data = useAsync(() => api(`${BASE}/accounts`));
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState({ platform: "telegram", user_id: "", name: "", role: "specialist" });
  const [approveRole, setApproveRole] = useState<Record<number, string>>({});
  const roles: string[] = data.data?.roles ?? ["operator", "operator_admin", "specialist"];

  const run = (fn: () => Promise<unknown>, done: string) => attempt(async () => {
    setErr(null);
    await fn();
    setNotice(done);
    await data.reload();
  }, setErr);

  return (
    <>
      <ErrorBox error={data.error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <h2 className="mb-2 font-semibold text-navy">Access requests</h2>
      <div className="card mb-6 overflow-x-auto p-0">
        {(data.data?.registrations ?? []).length === 0 ? <Empty text="No pending access requests." /> : (
          <table className="table">
            <thead><tr><th>Name</th><th>Platform</th><th>User ID</th><th>Requested</th><th /></tr></thead>
            <tbody>{data.data.registrations.map((r: any) => (
              <tr key={r.id}>
                <td className="font-medium">{r.name}</td><td>{r.platform}</td><td className="font-mono text-xs">{r.user_id}</td><td className="text-xs">{fmt.date(r.requested_at)}</td>
                <td className="flex flex-wrap gap-2">
                  <select className="input w-auto" value={approveRole[r.id] ?? "operator"} onChange={(e) => setApproveRole({ ...approveRole, [r.id]: e.target.value })} aria-label="Role to assign">
                    {roles.map((x) => <option key={x} value={x}>{ROLE_LABEL[x] ?? x}</option>)}
                  </select>
                  <button className="btn-primary" onClick={run(() => api(`${BASE}/registrations/${r.id}/approve`, { method: "POST", json: { role: approveRole[r.id] ?? "operator" } }), "Request approved.")}>Approve</button>
                  <button className="btn-secondary" onClick={run(() => api(`${BASE}/registrations/${r.id}/reject`, { method: "POST" }), "Request rejected.")}>Reject</button>
                </td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>

      <h2 className="mb-2 font-semibold text-navy">Bot accounts</h2>
      <div className="card mb-3 grid gap-2 sm:grid-cols-5">
        <select className="input" value={form.platform} onChange={(e) => setForm({ ...form, platform: e.target.value })} aria-label="Platform">
          <option value="telegram">Telegram</option><option value="line">LINE</option>
        </select>
        <input className="input" placeholder={form.platform === "line" ? "U… user ID" : "Numeric user ID"} value={form.user_id} onChange={(e) => setForm({ ...form, user_id: e.target.value })} aria-label="User ID" />
        <input className="input" placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} aria-label="Name" />
        <select className="input" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })} aria-label="Role">
          {roles.map((x) => <option key={x} value={x}>{ROLE_LABEL[x] ?? x}</option>)}
        </select>
        <button className="btn-primary" disabled={!form.user_id.trim() || !form.name.trim()}
          onClick={run(() => api(`${BASE}/accounts`, { method: "POST", json: { ...form, user_id: form.user_id.trim(), name: form.name.trim() } }), "Account saved.")}>Add account</button>
      </div>
      <p className="mb-2 text-xs text-slate-500">Users get their ID by sending /id to the bot. Admins are set in .env (TMSUPPORT_TELEGRAM_ADMIN_IDS / TMSUPPORT_LINE_ADMIN_IDS).</p>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Name</th><th>Platform</th><th>User ID</th><th>Dashboard account</th><th>Role</th><th /></tr></thead>
          <tbody>{(data.data?.accounts ?? []).map((a: Account) => (
            <tr key={`${a.platform}:${a.user_id}`}>
              <td className="font-medium">{a.name}</td><td>{a.platform}</td><td className="font-mono text-xs">{a.user_id}</td>
              <td className="text-xs">{a.linked_user ? (
                <span>{a.linked_user.email}{!a.linked_user.is_active && <span className="text-red-600"> (deactivated)</span>}
                  {a.effective_role !== a.role && <span className="text-slate-500"> → acts as {a.effective_role ?? "no access"}</span>}{" "}
                  <button className="text-brand hover:underline" onClick={run(() => api(`${BASE}/accounts/${a.platform}/${encodeURIComponent(a.user_id)}/link`, { method: "DELETE" }), "Link removed.")}>Unlink</button>
                </span>) : "—"}</td>
              <td>{a.role === "admin" || a.configured_admin ? <Badge value={a.configured_admin ? "admin (.env)" : "admin"} /> : (
                <select className="input w-auto" value={a.role} aria-label={`Role of ${a.name}`}
                  onChange={(e) => run(() => api(`${BASE}/accounts/${a.platform}/${encodeURIComponent(a.user_id)}`, { method: "PATCH", json: { role: e.target.value } }), "Role updated.")()}>
                  {[...new Set([a.role, ...roles])].map((x) => <option key={x} value={x}>{ROLE_LABEL[x] ?? x}</option>)}
                </select>
              )}</td>
              <td>{!a.configured_admin && a.role !== "admin" && (
                <button className="text-xs text-red-600 hover:underline"
                  onClick={run(() => api(`${BASE}/accounts/${a.platform}/${encodeURIComponent(a.user_id)}`, { method: "DELETE" }), "Account removed.")}>Remove</button>
              )}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </>
  );
}
