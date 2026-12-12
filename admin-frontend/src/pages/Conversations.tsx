// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Conversations.tsx)
//   Purpose   : Conversation browser (own or all users, audited) with message details.
//   Data flow : DF-2
//   Input     : /conversations
//   Output    : views
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { can, useMe } from "../App";
import { api, fmt } from "../api";
import { attempt, Badge, Empty, ErrorBox, Modal, PageHeader, renderMarkdown, useAsync } from "../ui";

export default function Conversations() {
  const me = useMe();
  const [all, setAll] = useState(false);
  const [q, setQ] = useState("");
  const { data, error, reload } = useAsync(
    () => api<any[]>(`/api/v1/conversations?limit=200${all ? "&all=true" : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}`), [all, q]);
  const [open, setOpen] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const view = async (id: string) => setOpen(await api(`/api/v1/conversations/${id}`));
  const remove = async (id: string) => {
    if (!confirm("Delete this conversation?")) return;
    await api(`/api/v1/conversations/${id}`, { method: "DELETE" });
    void reload();
  };

  return (
    <>
      <PageHeader title="Conversations" subtitle="Persistent chat history with sources, tool activity and feedback" />
      <ErrorBox error={error || err} />
      <div className="card mb-4 flex flex-wrap items-center gap-3">
        <input className="input max-w-xs" placeholder="Search titles…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search conversations" />
        {can(me, "conversations:read_all") && (
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> All users (audited)
          </label>
        )}
      </div>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Title</th>{all && <th>Owner</th>}<th>Messages</th><th>Context</th><th>Updated</th><th /></tr></thead>
          <tbody>
            {(data ?? []).map((c) => (
              <tr key={c.id}>
                <td><button className="text-left font-medium text-brand hover:underline" onClick={attempt(() => view(c.id), setErr)}>{c.title}</button></td>
                {all && <td>{c.owner_email}</td>}
                <td>{c.message_count}</td>
                <td className="text-xs text-slate-500">{Object.entries(c.context || {}).filter(([k]) => k !== "page").map(([k, v]) => `${k}=${v}`).join(", ")}</td>
                <td className="text-xs">{fmt.date(c.updated_at)}</td>
                <td>{!all && <button className="text-xs text-red-600 hover:underline" onClick={attempt(() => remove(c.id), setErr)}>Delete</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.length && <Empty text="No conversations yet." />}
      </div>
      {open && (
        <Modal title={open.title} onClose={() => setOpen(null)}>
          <div className="space-y-3">
            {(open.messages ?? []).map((m: any) => (
              <div key={m.id} className={`rounded-lg p-3 text-sm ${m.role === "user" ? "bg-teal-50" : "border border-slate-200"}`}>
                <div className="mb-1 flex items-center gap-2 text-xs text-slate-500">
                  <b className="uppercase">{m.role}</b> {fmt.date(m.created_at)} {m.intent && <Badge value={m.intent} />} {m.status !== "complete" && <Badge value={m.status} />}
                  {m.feedback === 1 && "👍"} {m.feedback === -1 && "👎"}
                </div>
                {m.role === "user" ? <div className="whitespace-pre-wrap">{m.content}</div>
                  : <div className="md" dangerouslySetInnerHTML={{ __html: renderMarkdown(m.content) }} />}
                {m.tool_activity?.length > 0 && <div className="mt-1 text-xs text-slate-500">Tools: {m.tool_activity.map((t: any) => `${t.tool} (${t.status})`).join(", ")}</div>}
                {m.sources?.length > 0 && <div className="mt-1 text-xs text-slate-500">Sources: {m.sources.map((s: any) => `[S${s.ref}] ${s.issue_key ?? s.document_title}`).join("; ")}</div>}
              </div>
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}
