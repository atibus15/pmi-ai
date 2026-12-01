import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, download, newRequestId, streamChat } from "../api";
import { Badge, ErrorBox, PageHeader, renderMarkdown } from "../ui";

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
  const abortRef = useRef<AbortController | null>(null);
  const requestRef = useRef<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api("/api/v1/assistant/config").then((c) => setSuggestions(c.suggested_questions || [])).catch(() => undefined);
  }, []);
  useEffect(() => endRef.current?.scrollIntoView({ block: "end" }), [turns]);

  const update = (fn: (t: Turn) => void) =>
    setTurns((prev) => {
      const copy = prev.map((t) => ({ ...t, activity: [...t.activity], attachments: [...t.attachments] }));
      fn(copy[copy.length - 1]);
      return copy;
    });

  const poll = (reportId: string) => {
    const tick = async () => {
      try {
        const r = await api(`/api/v1/reports/${reportId}`);
        update((t) => {
          const a = t.attachments.find((x) => x.report_id === reportId);
          if (a) Object.assign(a, { status: r.status, progress: r.progress, progress_message: r.progress_message, files: r.files });
        });
        if (!["completed", "failed", "cancelled"].includes(r.status)) setTimeout(tick, 2000);
      } catch {
        setTimeout(tick, 4000);
      }
    };
    setTimeout(tick, 1500);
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
          } else if (ev === "attachment" || ev === "report_queued") {
            update((t) => {
              if (!t.attachments.some((a) => a.report_id === data.report_id)) {
                t.attachments.push({ ...data });
                poll(data.report_id);
              }
            });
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
        actions={<button className="btn-secondary" onClick={() => { setTurns([]); setConversationId(null); }}>New conversation</button>} />
      <ErrorBox error={error} />
      <div className="grid gap-4 lg:grid-cols-[1fr_260px]">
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
                {t.attachments.map((a) => (
                  <div key={a.report_id} className="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-2 text-xs">
                    <b>📄 {a.title}</b> — <Badge value={a.status} /> {a.progress_message}
                    {a.status !== "completed" && a.status !== "failed" && (
                      <div className="mt-1 h-1.5 rounded bg-slate-200"><div className="h-full rounded bg-brand" style={{ width: `${a.progress ?? 5}%` }} /></div>
                    )}
                    <div className="mt-1 flex gap-2">
                      {(a.files || []).map((f: any) => (
                        <button key={f.file_id} className="btn-primary px-2 py-0.5 text-xs" onClick={() => void download(f.download_url, f.filename)}>{f.format.toUpperCase()}</button>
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
        <div className="card h-fit">
          <h2 className="mb-1 font-semibold text-navy">Page context</h2>
          <p className="mb-3 text-xs text-slate-500">Simulates the CMS page the user is on. Identifiers are verified against your permissions.</p>
          {(["device_id", "site_id", "incident_id"] as const).map((k) => (
            <div key={k} className="mb-3">
              <label className="label" htmlFor={k}>{k.replace("_id", "")}</label>
              <input id={k} className="input" value={ctx[k]} placeholder={k === "device_id" ? "DEV-0006" : k === "site_id" ? "SITE-01" : "INC-00001"}
                onChange={(e) => setCtx({ ...ctx, [k]: e.target.value.trim() })} />
            </div>
          ))}
          {conversationId && <p className="text-xs text-slate-400">Conversation {conversationId.slice(0, 8)}…</p>}
        </div>
      </div>
    </>
  );
}
