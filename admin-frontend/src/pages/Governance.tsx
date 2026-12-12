// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Governance.tsx)
//   Purpose   : Feedback review, audit-log browser and runtime settings editor.
//   Data flow : DF-8, DF-9
//   Input     : filters, settings
//   Output    : views, saved settings
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { api, fmt } from "../api";
import { attempt, Badge, Empty, ErrorBox, Json, Modal, Notice, PageHeader, useAsync } from "../ui";

export function FeedbackPage() {
  const [status, setStatus] = useState("new");
  const { data, error, reload } = useAsync(() => api<any[]>(`/api/v1/admin/feedback?limit=200${status ? `&status=${status}` : ""}`), [status]);
  const [err, setErr] = useState<string | null>(null);
  return (
    <>
      <PageHeader title="Feedback" subtitle="User ratings of assistant answers"
        actions={<select className="input w-40" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status"><option value="new">New</option><option value="reviewed">Reviewed</option><option value="">All</option></select>} />
      <ErrorBox error={error || err} />
      <div className="space-y-3">
        {(data ?? []).map((f) => (
          <div key={f.id} className="card">
            <div className="mb-1 flex flex-wrap items-center gap-2 text-sm">
              <span className="text-lg">{f.rating > 0 ? "👍" : "👎"}</span><b>{f.user}</b><span className="text-xs text-slate-500">{fmt.date(f.created_at)}</span>
              {f.intent && <Badge value={f.intent} />}<Badge value={f.status} />
              {f.status === "new" && <button className="ml-auto text-xs text-brand hover:underline" onClick={attempt(async () => { await api(`/api/v1/admin/feedback/${f.id}`, { method: "PATCH", json: { status: "reviewed" } }); void reload(); }, setErr)}>Mark reviewed</button>}
            </div>
            {f.comment && <p className="mb-2 text-sm italic">“{f.comment}”</p>}
            <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs">{f.answer_excerpt}</pre>
          </div>
        ))}
        {data && !data.length && <Empty text="No feedback." />}
      </div>
    </>
  );
}

export function AuditLogs() {
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState("");
  const { data, error } = useAsync(() => api<any[]>(`/api/v1/admin/audit-logs?limit=300${action ? `&action=${encodeURIComponent(action)}` : ""}${outcome ? `&outcome=${outcome}` : ""}`), [action, outcome]);
  const [detail, setDetail] = useState<any | null>(null);
  return (
    <>
      <PageHeader title="Audit logs" subtitle="Security-relevant actions (sensitive values are redacted)" />
      <ErrorBox error={error} />
      <div className="card mb-4 flex flex-wrap gap-3">
        <input className="input max-w-xs" placeholder="Action prefix, e.g. report." value={action} onChange={(e) => setAction(e.target.value)} aria-label="Action filter" />
        <select className="input w-40" value={outcome} onChange={(e) => setOutcome(e.target.value)} aria-label="Outcome"><option value="">All outcomes</option><option>success</option><option>failure</option><option>flagged</option><option>rejected</option><option>denied</option></select>
      </div>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Resource</th><th>Outcome</th><th>IP</th><th /></tr></thead>
          <tbody>{(data ?? []).map((a) => (
            <tr key={a.id}>
              <td className="text-xs">{fmt.date(a.created_at)}</td><td className="text-xs">{a.actor ?? "system"}</td><td className="font-mono text-xs">{a.action}</td>
              <td className="text-xs">{a.resource_type} {a.resource_id?.slice(0, 12)}</td><td><Badge value={a.outcome} /></td><td className="text-xs">{a.ip_address}</td>
              <td><button className="text-xs text-brand hover:underline" onClick={() => setDetail(a)}>Details</button></td>
            </tr>
          ))}</tbody>
        </table>
        {data && !data.length && <Empty text="No audit entries." />}
      </div>
      {detail && <Modal title={detail.action} onClose={() => setDetail(null)}><Json value={detail} /></Modal>}
    </>
  );
}

export function SettingsPage() {
  const { data, error, reload } = useAsync(() => api<any[]>("/api/v1/admin/settings"));
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const save = async (key: string) => {
    setErr(null);
    try {
      await api(`/api/v1/admin/settings/${key}`, { method: "PUT", json: { value: JSON.parse(edits[key]) } });
      setNotice(`Saved ${key}`);
      setEdits((e) => { const c = { ...e }; delete c[key]; return c; });
      void reload();
    } catch (ex) { setErr(`${key}: ${(ex as Error).message}`); }
  };
  return (
    <>
      <PageHeader title="System settings" subtitle="Values are JSON. Secrets and infrastructure settings are managed through environment variables, not here." />
      <ErrorBox error={error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <div className="space-y-3">
        {(data ?? []).map((s) => {
          const current = edits[s.key] ?? JSON.stringify(s.value ?? null, null, 1);
          return (
            <div key={s.key} className="card">
              <div className="mb-1 flex items-center justify-between"><span className="font-mono text-sm font-semibold">{s.key}</span><span className="text-xs text-slate-500">{s.updated_at ? `updated ${fmt.date(s.updated_at)}` : "default"}</span></div>
              <p className="mb-2 text-xs text-slate-500">{s.description}</p>
              <div className="flex gap-2">
                <textarea className="input h-16 font-mono text-xs" value={current} onChange={(e) => setEdits({ ...edits, [s.key]: e.target.value })} aria-label={s.key} />
                <button className="btn-primary self-start" disabled={edits[s.key] === undefined} onClick={() => void save(s.key)}>Save</button>
              </div>
            </div>
          );
        })}
      </div>
    </>
  );
}
