// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Knowledge.tsx)
//   Purpose   : Knowledge document upload/status/versions/reindex/delete and retrieval testing
//               with relevance signals.
//   Data flow : DF-4, DF-5
//   Input     : files, queries
//   Output    : upload/search results
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useEffect, useState, type FormEvent } from "react";
import { can, useMe } from "../App";
import { api, fmt } from "../api";
import { attempt, Badge, Empty, ErrorBox, Modal, Notice, PageHeader, useAsync } from "../ui";

export default function Knowledge() {
  const me = useMe();
  const manage = can(me, "knowledge:manage");
  const [tab, setTab] = useState<"documents" | "search">("documents");
  return (
    <>
      <PageHeader title="Knowledge base" subtitle="Support TXT documents, issue-aware indexing and hybrid retrieval testing" />
      <div className="mb-4 flex gap-2" role="tablist">
        {(["documents", "search"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "btn-primary" : "btn-secondary"} onClick={() => setTab(t)}>
            {t === "documents" ? "Documents" : "Retrieval testing"}
          </button>
        ))}
      </div>
      {tab === "documents" ? <Documents manage={manage} /> : <SearchTest />}
    </>
  );
}

function Documents({ manage }: { manage: boolean }) {
  const { data, error, reload } = useAsync(() => api<any[]>("/api/v1/knowledge/documents"));
  const [files, setFiles] = useState<FileList | null>(null);
  const [category, setCategory] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [detail, setDetail] = useState<any | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!data?.some((d) => ["pending", "indexing"].includes(d.status))) return;
    const id = setTimeout(() => void reload(), 2500);
    return () => clearTimeout(id);
  }, [data, reload]);

  const upload = async (e: FormEvent) => {
    e.preventDefault();
    if (!files?.length) return;
    setBusy(true);
    setErr(null);
    const form = new FormData();
    Array.from(files).forEach((f) => form.append("files", f));
    if (category) form.append("category", category);
    try {
      const r = await api("/api/v1/knowledge/documents", { method: "POST", body: form });
      setNotice(r.results.map((x: any) => `${x.filename}: ${x.status}${x.message ? ` (${x.message})` : ""}`).join(" · "));
      (e.target as HTMLFormElement).reset();
      setFiles(null);
      void reload();
    } catch (ex) {
      setErr((ex as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const action = async (path: string, method: string, msg: string) => {
    try {
      await api(path, { method });
      setNotice(msg);
      void reload();
    } catch (ex) {
      setErr((ex as Error).message);
    }
  };

  return (
    <>
      <ErrorBox error={error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      {manage && (
        <form onSubmit={upload} className="card mb-4 flex flex-wrap items-end gap-3">
          <div className="min-w-64 flex-1">
            <label className="label" htmlFor="kb-files">Upload .txt files (multiple allowed, max 5 MB each)</label>
            <input id="kb-files" type="file" accept=".txt,text/plain" multiple className="input" onChange={(e) => setFiles(e.target.files)} />
          </div>
          <div>
            <label className="label" htmlFor="kb-cat">Default category (optional)</label>
            <input id="kb-cat" className="input" value={category} onChange={(e) => setCategory(e.target.value)} />
          </div>
          <button className="btn-primary" disabled={busy || !files?.length}>{busy ? "Uploading…" : "Upload & index"}</button>
          <button type="button" className="btn-secondary" onClick={() => confirm("Re-embed and re-index all documents?") && void action("/api/v1/knowledge/reindex-all", "POST", "Reindex queued for all documents")}>Reindex all</button>
        </form>
      )}
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Document</th><th>Status</th><th>Version</th><th>Issues</th><th>Chunks</th><th>Updated</th>{manage && <th />}</tr></thead>
          <tbody>
            {(data ?? []).map((d) => (
              <tr key={d.id}>
                <td>
                  <button className="text-left font-medium text-brand hover:underline" onClick={attempt(async () => setDetail(await api(`/api/v1/knowledge/documents/${d.id}`)), setErr)}>{d.filename}</button>
                  <div className="text-xs text-slate-500">{d.title}</div>
                </td>
                <td><Badge value={d.status} />{d.error && <div className="text-xs text-red-600">{d.error}</div>}</td>
                <td>v{d.current_version ?? "—"}</td>
                <td>{d.issues}</td>
                <td>{d.chunks}</td>
                <td className="text-xs">{fmt.date(d.updated_at)}</td>
                {manage && (
                  <td className="whitespace-nowrap text-xs">
                    <button className="mr-3 text-brand hover:underline" onClick={() => void action(`/api/v1/knowledge/documents/${d.id}/reindex`, "POST", `Reindex queued: ${d.filename}`)}>Reindex</button>
                    <button className="text-red-600 hover:underline" onClick={() => confirm(`Delete ${d.filename}?`) && void action(`/api/v1/knowledge/documents/${d.id}`, "DELETE", `Deleted ${d.filename}`)}>Delete</button>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.length && <Empty text="No documents uploaded yet." />}
      </div>
      {detail && (
        <Modal title={detail.filename} onClose={() => setDetail(null)}>
          <h3 className="mb-2 font-semibold text-navy">Versions</h3>
          <table className="table mb-4">
            <thead><tr><th>Version</th><th>Format</th><th>Size</th><th>SHA-256</th><th>Uploaded</th></tr></thead>
            <tbody>{detail.versions.map((v: any) => (
              <tr key={v.id}><td>v{v.version} {v.is_current && <Badge value="current" />}</td><td>{v.parse_format}</td><td>{fmt.bytes(v.size_bytes)}</td>
                <td className="font-mono text-xs">{v.content_hash.slice(0, 12)}…</td><td className="text-xs">{fmt.date(v.created_at)}</td></tr>
            ))}</tbody>
          </table>
          {detail.versions[0]?.meta?.injection_flags?.length > 0 && (
            <div className="mb-4 rounded bg-amber-50 p-2 text-xs text-amber-800">Instruction-like text detected and neutralised at query time: {detail.versions[0].meta.injection_flags.join("; ")}</div>
          )}
          <h3 className="mb-2 font-semibold text-navy">Issues ({detail.issues.length})</h3>
          <ul className="mb-4 text-sm">{detail.issues.map((i: any) => <li key={i.issue_key}><b>{i.issue_key}</b> {i.title} <span className="text-xs text-slate-500">{i.error_codes.join(", ")}</span></li>)}</ul>
          <h3 className="mb-2 font-semibold text-navy">Chunks ({detail.chunks.length})</h3>
          {detail.chunks.map((c: any) => (
            <div key={c.id} className="mb-2 rounded border border-slate-200 p-2 text-xs">
              <div className="mb-1 text-slate-500">#{c.index} · {c.section} · ~{c.tokens} tokens · {c.error_codes.join(", ")}</div>
              <pre className="whitespace-pre-wrap font-sans">{c.preview}…</pre>
            </div>
          ))}
        </Modal>
      )}
    </>
  );
}

function SearchTest() {
  const [query, setQuery] = useState("How do I fix error E-1042?");
  const [category, setCategory] = useState("");
  const [result, setResult] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      setResult(await api("/api/v1/knowledge/search", { method: "POST", json: { query, top_k: 8, categories: category ? [category] : undefined } }));
    } catch (ex) {
      setError((ex as Error).message);
    }
  };
  return (
    <>
      <ErrorBox error={error} />
      <form onSubmit={run} className="card mb-4 flex flex-wrap items-end gap-3">
        <div className="min-w-72 flex-1">
          <label className="label" htmlFor="q">Query</label>
          <input id="q" className="input" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        <div>
          <label className="label" htmlFor="cat">Category filter</label>
          <input id="cat" className="input" value={category} onChange={(e) => setCategory(e.target.value)} placeholder="e.g. network" />
        </div>
        <button className="btn-primary">Search</button>
      </form>
      {result && (
        <div className="space-y-3">
          <p className="text-xs text-slate-500">Signals show the rank in each retriever (vector, full-text, exact error code) fused with reciprocal rank fusion. Only <b>relevant</b> results can be cited by the assistant.</p>
          {result.results.map((r: any, i: number) => (
            <div key={r.chunk_id} className={`card ${r.relevant ? "" : "opacity-60"}`}>
              <div className="mb-1 flex flex-wrap items-center gap-2 text-sm">
                <b>#{i + 1} {r.issue_key ?? r.document_title}</b> <span className="text-slate-600">{r.issue_title}</span>
                <Badge value={r.relevant ? `relevant: ${r.relevance_reason}` : "not relevant"} />
                <span className="text-xs text-slate-500">score {r.score} · similarity {r.similarity?.toFixed(3) ?? "—"} · coverage {r.coverage}</span>
                <span className="text-xs text-slate-500">{Object.entries(r.signals).map(([k, v]) => `${k}#${v}`).join(" ")}</span>
              </div>
              <div className="mb-1 text-xs text-slate-500">{r.filename} v{r.version} · {r.section} · {r.category ?? "no category"}</div>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs">{r.content}</pre>
            </div>
          ))}
          {!result.results.length && <Empty text="No results." />}
        </div>
      )}
    </>
  );
}
