// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Assistant.tsx)
//   Purpose   : Inline streaming assistant with tool activity, sources, report attachments (with an
//               in-page PDF/HTML preview) and page-context simulation.
//   Data flow : DF-2
//   Input     : user input, SSE events
//   Output    : rendered conversation
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, ApiError, download, newRequestId, streamChat } from "../api";
import { attempt, Badge, ErrorBox, PageHeader, renderMarkdown } from "../ui";

/** Formats shown in the preview panel (XLSX is download only); the first one present opens by default. */
const PREVIEW_FORMATS = ["pdf", "html"];
const previewable = (a: any): any[] => (a.status === "completed" ? (a.files || []) : [])
  .filter((f: any) => f.file_id && PREVIEW_FORMATS.includes(f.format))
  .sort((x: any, y: any) => PREVIEW_FORMATS.indexOf(x.format) - PREVIEW_FORMATS.indexOf(y.format));

interface Preview { reportId: string; title: string; files: any[]; fileId: string }

interface Turn {
  role: "user" | "assistant";
  content: string;
  activity: { tool: string; status: string; summary?: string; id?: string }[];
  sources: any[];
  attachments: any[];
  status?: string;
  intent?: string;
}

export default function Assistant() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [ctx, setCtx] = useState({ device_id: "", site_id: "", incident_id: "" });
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [preview, setPreview] = useState<Preview | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const requestRef = useRef<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const timersRef = useRef(new Set<ReturnType<typeof setTimeout>>());
  const polledRef = useRef(new Set<string>());

  useEffect(() => {
    api("/api/v1/assistant/config").then((c) => setSuggestions(c.suggested_questions || [])).catch(() => undefined);
    const timers = timersRef.current;
    return () => {
      // Leaving the page: close the stream and stop report polling.
      abortRef.current?.abort();
      timers.forEach(clearTimeout);
      timers.clear();
    };
  }, []);
  // Block body on purpose: an effect's return value is its cleanup. Newer browsers return a Promise
  // from scrollIntoView(), and React would later call it ("x is not a function" → blank page).
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [turns]);

  const later = (fn: () => void, ms: number) => {
    const id = setTimeout(() => { timersRef.current.delete(id); fn(); }, ms);
    timersRef.current.add(id);
  };

  // Updaters must stay pure (React may call them twice): copy every object that gets mutated.
  const update = (fn: (t: Turn) => void) =>
    setTurns((prev) => {
      if (!prev.length) return prev; // conversation was reset while a stream/poll was in flight
      const copy = prev.map((t) => ({ ...t, activity: t.activity.map((a) => ({ ...a })), attachments: t.attachments.map((a) => ({ ...a })) }));
      fn(copy[copy.length - 1]);
      return copy;
    });

  const updateAttachment = (reportId: string, patch: Record<string, unknown>) =>
    setTurns((prev) => prev.map((t) => t.attachments.some((a) => a.report_id === reportId)
      ? { ...t, attachments: t.attachments.map((a) => (a.report_id === reportId ? { ...a, ...patch } : a)) }
      : t));

  const updateAction = (id: string, patch: Record<string, unknown>) =>
    setTurns((prev) => prev.map((t) => t.attachments.some((a) => a.kind === "pod_action" && a.id === id)
      ? { ...t, attachments: t.attachments.map((a) => (a.kind === "pod_action" && a.id === id ? { ...a, ...patch } : a)) }
      : t));

  const poll = (reportId: string) => {
    if (polledRef.current.has(reportId)) return;
    polledRef.current.add(reportId);
    let failures = 0;
    const tick = async () => {
      try {
        const r = await api(`/api/v1/reports/${reportId}`);
        failures = 0;
        updateAttachment(reportId, { status: r.status, progress: r.progress, progress_message: r.progress_message, files: r.files });
        if (!["completed", "failed", "cancelled"].includes(r.status)) later(tick, 2000);
      } catch {
        if (++failures < 10) later(tick, 4000);
      }
    };
    later(tick, 1500);
  };

  const reset = () => {
    abortRef.current?.abort();
    timersRef.current.forEach(clearTimeout);
    timersRef.current.clear();
    polledRef.current.clear();
    setTurns([]);
    setConversationId(null);
  };

  const send = async (text: string) => {
    const message = text.trim();
    if (!message || busy) return;
    setError(null);
    setInput("");
    setTurns((t) => [...t, { role: "user", content: message, activity: [], sources: [], attachments: [] },
      { role: "assistant", content: "", activity: [], sources: [], attachments: [], status: "pending" }]);
    setBusy(true);
    const requestId = newRequestId();
    requestRef.current = requestId;
    abortRef.current = new AbortController();
    const context = Object.fromEntries(Object.entries({ ...ctx, page: "/admin/assistant" }).filter(([, v]) => v));
    try {
      await streamChat({ message, conversation_id: conversationId ?? undefined, request_id: requestId, context }, {
        signal: abortRef.current.signal,
        onEvent: (ev, data) => {
          if (ev === "status") {
            if (data.conversation_id) setConversationId(data.conversation_id);
            setStatus(data.message || "");
          } else if (ev === "tool_start") {
            setStatus(`Running ${data.tool}…`);
            update((t) => t.activity.push({ tool: data.tool, status: "running", id: data.id }));
          } else if (ev === "tool_complete") {
            update((t) => {
              const a = t.activity.find((x) => x.id === data.id);
              if (a) Object.assign(a, { status: data.status, summary: data.summary });
            });
          } else if (ev === "message_delta") {
            setStatus("");
            update((t) => { t.content += data.delta; t.status = "streaming"; });
          } else if (ev === "sources") {
            update((t) => { t.sources = data.sources; });
          } else if (data?.kind === "pod_action" && ev === "attachment") {
            // Pod action buttons (Reload app / Restart PC): rendered as a button, never polled as a report.
            update((t) => {
              if (data.id && !t.attachments.some((a) => a.kind === "pod_action" && a.id === data.id)) t.attachments.push({ ...data });
            });
          } else if (ev === "attachment" || ev === "report_queued") {
            if (!data?.report_id) return;
            update((t) => {
              if (!t.attachments.some((a) => a.report_id === data.report_id)) t.attachments.push({ ...data });
            });
            poll(data.report_id);
          } else if (ev === "error") {
            setError(data.message || "Request failed");
          } else if (ev === "done") {
            update((t) => {
              t.status = data.status;
              if (data.message) {
                t.content = data.message.content;
                t.sources = data.message.sources;
                t.intent = data.message.intent;
              }
            });
          }
        },
      });
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
      update((t) => { t.status = "cancelled"; });
    } finally {
      setBusy(false);
      setStatus("");
    }
  };

  const stop = async () => {
    if (requestRef.current) await api(`/api/v1/chat/${requestRef.current}/cancel`, { method: "POST" }).catch(() => undefined);
    setTimeout(() => abortRef.current?.abort(), 1500);
  };

  const submit = (e: FormEvent) => { e.preventDefault(); void send(input); };

  return (
    <>
      <PageHeader title="AI assistant" subtitle="Streaming chat with tool activity, citations and report attachments"
        actions={<button className="btn-secondary" onClick={reset}>New conversation</button>} />
      <ErrorBox error={error} />
      <div className={`grid gap-4 ${preview ? "lg:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]" : "lg:grid-cols-[1fr_260px]"}`}>
        <div className="card flex h-[70vh] flex-col p-0">
          <div className="flex-1 space-y-4 overflow-y-auto p-5" aria-live="polite">
            {!turns.length && (
              <div className="text-sm text-slate-600">
                <p className="mb-3">Ask about devices, incidents, documented issues, or request a report.</p>
                <div className="flex flex-wrap gap-2">
                  {suggestions.map((q) => (
                    <button key={q} className="rounded-full border border-brand px-3 py-1 text-brand hover:bg-brand hover:text-white" onClick={() => void send(q)}>{q}</button>
                  ))}
                </div>
              </div>
            )}
            {turns.map((t, i) => t.role === "user" ? (
              <div key={i} className="ml-auto max-w-[80%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-brand px-4 py-2 text-sm text-white">{t.content}</div>
            ) : (
              <div key={i} className="max-w-[92%] rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-4 py-3 text-sm">
                {t.intent && <div className="mb-1"><Badge value={t.intent} /></div>}
                {t.activity.length > 0 && (
                  <ul className="mb-2 space-y-0.5 text-xs text-slate-500">
                    {t.activity.map((a, j) => <li key={j}>⚙ {a.tool} — {a.status === "running" ? "running…" : a.summary || a.status}</li>)}
                  </ul>
                )}
                {t.content ? <div className="md" dangerouslySetInnerHTML={{ __html: renderMarkdown(t.content) }} />
                  : <span className="text-slate-400">Thinking…</span>}
                {t.sources?.length > 0 && (
                  <details className="mt-2 border-t border-dashed border-slate-200 pt-2 text-xs">
                    <summary className="cursor-pointer font-semibold text-navy">Sources ({t.sources.length})</summary>
                    {t.sources.map((s: any) => (
                      <div key={s.ref} className="mt-2 rounded border-l-4 border-brand bg-teal-50 px-2 py-1">
                        <b>[S{s.ref}] {s.issue_key} {s.issue_title || s.document_title}</b>
                        <div className="text-slate-500">{s.filename} v{s.version} · {s.section}</div>
                      </div>
                    ))}
                  </details>
                )}
                {t.attachments.map((a) => a.kind === "pod_action" ? (
                  <PodActionCard key={a.id} action={a} onChange={(patch) => updateAction(a.id, patch)} />
                ) : (
                  <div key={a.report_id} className="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-2 text-xs">
                    <b>📄 {a.title}</b> — <Badge value={a.status} /> {a.progress_message}
                    {a.status !== "completed" && a.status !== "failed" && (
                      <div className="mt-1 h-1.5 rounded bg-slate-200"><div className="h-full rounded bg-brand" style={{ width: `${a.progress ?? 5}%` }} /></div>
                    )}
                    <div className="mt-1 flex gap-2">
                      {previewable(a).length > 0 && (
                        <button className="btn-secondary px-2 py-0.5 text-xs" aria-label={`Preview ${a.title || "report"}`}
                          onClick={() => setPreview({ reportId: a.report_id, title: a.title || "Report", files: previewable(a),
                            fileId: previewable(a)[0].file_id })}>Preview</button>
                      )}
                      {(a.files || []).map((f: any) => (
                        <button key={f.file_id} className="btn-primary px-2 py-0.5 text-xs" onClick={attempt(() => download(f.download_url, f.filename), setError)}>{f.format.toUpperCase()}</button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            ))}
            <div ref={endRef} />
          </div>
          <div className="px-5 text-xs text-slate-500" role="status">{status}</div>
          <form onSubmit={submit} className="flex gap-2 border-t border-slate-200 p-3">
            <label htmlFor="assistant-input" className="sr-only">Message</label>
            <textarea id="assistant-input" className="input min-h-10 flex-1 resize-none" rows={1} value={input} placeholder="Ask a question…"
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(input); } }} />
            {busy ? <button type="button" className="btn-danger" onClick={() => void stop()}>Stop</button>
              : <button className="btn-primary" disabled={!input.trim()}>Send</button>}
          </form>
        </div>
        {preview ? (
          <ReportPreview preview={preview} onSelect={(fileId) => setPreview({ ...preview, fileId })} onClose={() => setPreview(null)} />
        ) : (
        <div className="card h-fit">
          <h2 className="mb-1 font-semibold text-navy">Page context</h2>
          <p className="mb-3 text-xs text-slate-500">Simulates the CMS page the user is on. Identifiers are verified against your permissions.</p>
          {(["device_id", "site_id", "incident_id"] as const).map((k) => (
            <div key={k} className="mb-3">
              <label className="label" htmlFor={k}>{k.replace("_id", "")}</label>
              <input id={k} className="input" value={ctx[k]} placeholder={k === "device_id" ? "DEV-0006" : k === "site_id" ? "PMI-GINZA" : "INC-00001"}
                onChange={(e) => setCtx({ ...ctx, [k]: e.target.value.trim() })} />
            </div>
          ))}
          {conversationId && <p className="text-xs text-slate-400">Conversation {conversationId.slice(0, 8)}…</p>}
        </div>
        )}
      </div>
    </>
  );
}

// Pod action ("Reload app" / "Restart PC") offered by the backend under an answer. The Pod and function
// are fixed server-side on the stored attachment; the click only confirms it (POST {confirm: true}).
// Volume buttons (meta.confirm false) are sent on click, without the confirmation step.
const ALL_PODS = ["1A", "1B", "2A", "2B", "3A", "3B"];
const podsLabel = (pods: string[]) =>
  pods.length === 1 ? `Pod ${pods[0]}` : pods.join() === ALL_PODS.join() ? "all 6 Pods" : `Pods ${pods.join(", ")}`;

function PodActionCard({ action: a, onChange }: { action: any; onChange: (patch: Record<string, unknown>) => void }) {
  const [confirming, setConfirming] = useState(false);
  const [running, setRunning] = useState(false);
  const label = a.label || "Run action";
  // Several Pods share one button: a tick box per Pod (Pods already done are single-use unless repeatable).
  const allPods: string[] = a.pods?.length > 1 ? a.pods : [];
  const multi = allPods.length > 1;
  const isDone = (s?: string) => s === "sent" || s === "dry_run";
  const pending = allPods.filter((p) => a.repeatable || !isDone(a.results?.[p]?.status));
  const [unticked, setUnticked] = useState<string[]>([]);
  const targets = pending.filter((p) => !unticked.includes(p));
  const where = multi ? podsLabel(allPods) : `Pod ${a.pod}`;
  const targetText = multi ? (targets.length === allPods.length ? podsLabel(targets) : `Pod${targets.length === 1 ? "" : "s"} ${targets.join(", ")}`) : where;
  const run = async () => {
    setRunning(true);
    try {
      const json = multi ? { confirm: true, pods: targets } : { confirm: true };
      const r = await api(`/api/v1/pod-actions/${a.id}/execute`, { method: "POST", json });
      onChange({ status: r.status, message: r.message, error: r.error, executed_at: r.executed_at, results: r.results });
      setUnticked([]);
    } catch (e) {
      const err = e as ApiError;
      onChange({ status: err.status === 409 ? a.status : "failed", error: null, message: err.message });
    } finally {
      setRunning(false);
      setConfirming(false);
    }
  };
  // Volume buttons change one step per press and stay usable; other actions are single-use.
  const done = multi ? pending.length === 0 : isDone(a.status) && !a.repeatable;
  return (
    <div className="mt-2 rounded-lg border border-amber-300 bg-amber-50 p-2 text-xs" data-testid="pod-action">
      <div className="mb-1"><b>⚡ {label} on {where}</b> <Badge value={a.status} /></div>
      {a.status === "sent" && <p className="text-emerald-700">{a.message || `${label} was sent to ${where}.`}{a.wait ? ` Allow ${a.wait}, then retest.` : ""}</p>}
      {a.status === "dry_run" && <p className="text-slate-600">{a.message || "Dry run: nothing was sent to the Pod."}</p>}
      {a.status === "partial" && <p className="text-amber-800">Sent to some Pods.{a.error ? ` ${a.error}` : ""}</p>}
      {a.status === "available" && a.message && <p className="text-slate-600">{a.message}</p>}
      {a.status === "failed" &&<p className="text-red-700">{a.error || a.message || "The action failed."} Use the manual store procedure if needed.</p>}
      {multi && (
        <div className="my-1 flex flex-wrap gap-x-3 gap-y-1">
          {allPods.map((p) => {
            const r = a.results?.[p];
            return (
              <label key={p} className="inline-flex items-center gap-1" title={r?.error || undefined}>
                <input type="checkbox" checked={targets.includes(p)} disabled={!pending.includes(p) || running}
                  onChange={(e) => setUnticked((u) => (e.target.checked ? u.filter((x) => x !== p) : [...u, p]))} />
                <span className={r ? (isDone(r.status) ? "text-emerald-700" : r.status === "failed" ? "text-red-700" : "") : ""}>
                  {p}{r ? (isDone(r.status) ? " ✓" : r.status === "failed" ? " ✗" : "") : ""}
                </span>
              </label>
            );
          })}
        </div>
      )}
      {!done && !confirming && (
        // Volume buttons (confirm: false) send one step on click; every other action asks first.
        <button className="btn-primary px-2 py-0.5 text-xs" disabled={(multi && targets.length === 0) || running}
          onClick={() => (a.confirm === false ? void run() : setConfirming(true))}>
          {running ? "Sending…" : (a.status === "failed" || a.status === "partial") && !a.repeatable ? "Try again" : label}
        </button>
      )}
      {!done && confirming && (
        <div className="flex flex-wrap items-center gap-2">
          <span>{label} on {targetText}? This affects the live station{multi ? "s" : ""}{a.wait ? ` (${a.wait})` : ""}.{a.warning ? <b className="text-red-700"> {a.warning}</b> : null}</span>
          <button className="btn-danger px-2 py-0.5 text-xs" disabled={running} onClick={() => void run()}>{running ? "Sending…" : "Confirm"}</button>
          <button className="btn-secondary px-2 py-0.5 text-xs" disabled={running} onClick={() => setConfirming(false)}>Cancel</button>
        </div>
      )}
    </div>
  );
}

// Report preview panel. The dashboard authenticates with a bearer header, which an iframe cannot send, so
// it asks for a short-lived preview link (bound to this user and file) and frames that URL. HTML reports are
// sandboxed (scripts for the charts, no same-origin access); the browser's PDF viewer needs an unsandboxed
// frame, and the PDF response carries no script.
function ReportPreview({ preview, onSelect, onClose }: { preview: Preview; onSelect: (fileId: string) => void; onClose: () => void }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const file = preview.files.find((f) => f.file_id === preview.fileId) || preview.files[0];

  useEffect(() => {
    let live = true;
    setSrc(null);
    setFailed(null);
    api<{ url: string }>(`/api/v1/reports/${preview.reportId}/files/${file.file_id}/preview-link`, { method: "POST" })
      .then((r) => { if (live && r.url?.startsWith("/api/v1/")) setSrc(r.url); })
      .catch((e) => { if (live) setFailed(e instanceof ApiError ? e.message : "Preview unavailable"); });
    return () => { live = false; };
  }, [preview.reportId, file.file_id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <section className="card flex h-[70vh] flex-col p-0" aria-label="Report preview">
      <div className="flex items-center gap-2 border-b border-slate-200 px-4 py-2">
        <h2 className="flex-1 truncate font-semibold text-navy" title={preview.title}>{preview.title}</h2>
        {preview.files.length > 1 && preview.files.map((f) => (
          <button key={f.file_id} aria-pressed={f.file_id === file.file_id}
            className={`${f.file_id === file.file_id ? "btn-primary" : "btn-secondary"} px-2 py-0.5 text-xs`}
            onClick={() => onSelect(f.file_id)}>{f.format.toUpperCase()}</button>
        ))}
        <button className="btn-secondary px-2 py-0.5 text-xs" aria-label="Close preview" onClick={onClose}>Close</button>
      </div>
      {failed ? <p className="p-4 text-sm text-red-700">Preview unavailable: {failed}</p>
        : !src ? <p className="p-4 text-sm text-slate-500" role="status">Loading preview…</p>
        : (
          <iframe key={src} src={src} title={`${preview.title} (${file.format.toUpperCase()} preview)`} className="w-full flex-1 rounded-b-xl"
            referrerPolicy="no-referrer" {...(file.format === "html" ? { sandbox: "allow-scripts" } : {})} />
        )}
    </section>
  );
}
