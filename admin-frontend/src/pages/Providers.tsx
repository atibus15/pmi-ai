// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Providers.tsx)
//   Purpose   : AI provider configuration/test and AI usage, latency and agent-execution
//               statistics.
//   Data flow : DF-8, DF-9
//   Input     : provider settings
//   Output    : saved providers, statistics
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { api, fmt } from "../api";
import { attempt, Badge, Bar, Empty, ErrorBox, Json, Modal, Notice, PageHeader, Stat, useAsync } from "../ui";

const BLANK = { name: "", provider: "openai", model: "", base_url: "", api_key_env_var: "OPENAI_API_KEY", temperature: 0.1, max_tokens: 1500, is_default: false, is_enabled: true };

export function ProvidersPage() {
  const { data, error, reload } = useAsync(() => api("/api/v1/admin/providers"));
  const [form, setForm] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [test, setTest] = useState<any | null>(null);

  const save = async () => {
    setErr(null);
    const body = { ...form, base_url: form.base_url || null, api_key_env_var: form.api_key_env_var || null };
    delete body.id;
    try {
      if (form.id) await api(`/api/v1/admin/providers/${form.id}`, { method: "PUT", json: body });
      else await api("/api/v1/admin/providers", { method: "POST", json: body });
      setForm(null);
      setNotice("Provider saved.");
      void reload();
    } catch (ex) {
      setErr((ex as Error).message);
    }
  };

  const env = data?.environment_default;
  return (
    <>
      <PageHeader title="AI providers" subtitle="LiteLLM providers and models. API keys are referenced by environment variable name only."
        actions={<>
          <button className="btn-secondary" onClick={attempt(async () => setTest(await api("/api/v1/admin/providers/test", { method: "POST" })), setErr)}>Test active provider</button>
          <button className="btn-primary" onClick={() => { setErr(null); setForm({ ...BLANK }); }}>Add provider</button>
        </>} />
      <ErrorBox error={error || (form ? null : err)} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      {env && (
        <div className="card mb-4 text-sm">
          Environment default: <b>{env.provider}</b> / {env.model} {env.base_url && `· ${env.base_url}`} · key {env.api_key_configured ? "configured" : "not set"} ·
          cross-provider fallback <b>{env.fallback_enabled ? "enabled" : "disabled"}</b>. A provider marked <i>default</i> below overrides it.
        </div>
      )}
      {test && <div className="card mb-4"><div className="mb-2"><Badge value={test.ok ? "ok" : "failed"} /></div><Json value={test} /></div>}
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Name</th><th>Provider</th><th>Model</th><th>Base URL</th><th>API key</th><th>Temp / max tokens</th><th>Status</th><th /></tr></thead>
          <tbody>
            {(data?.providers ?? []).map((p: any) => (
              <tr key={p.id}>
                <td className="font-medium">{p.name} {p.is_default && <Badge value="default" />}</td>
                <td>{p.provider}</td>
                <td className="font-mono text-xs">{p.model}</td>
                <td className="text-xs">{p.base_url ?? "—"}</td>
                <td className="text-xs">{p.api_key_env_var ?? "—"} {p.api_key_env_var && <Badge value={p.api_key_configured ? "ok" : "missing"} />}</td>
                <td className="text-xs">{p.temperature} / {p.max_tokens}</td>
                <td><Badge value={p.is_enabled ? "enabled" : "disabled"} /></td>
                <td className="whitespace-nowrap text-xs">
                  <button className="mr-3 text-brand hover:underline" onClick={() => setForm({ ...p, base_url: p.base_url ?? "", api_key_env_var: p.api_key_env_var ?? "" })}>Edit</button>
                  <button className="text-red-600 hover:underline" onClick={attempt(async () => { if (confirm("Delete provider?")) { await api(`/api/v1/admin/providers/${p.id}`, { method: "DELETE" }); void reload(); } }, setErr)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.providers?.length && <Empty text="No providers configured; the environment default is used." />}
      </div>
      {form && (
        <Modal title={form.id ? "Edit provider" : "Add provider"} onClose={() => setForm(null)}>
          <ErrorBox error={err} />
          <div className="grid gap-3 sm:grid-cols-2">
            {[["name", "Name"], ["model", "Model (e.g. gpt-4.1-mini, claude-sonnet-5-5, llama3.1:8b)"], ["base_url", "Base URL (Ollama / OpenAI-compatible)"], ["api_key_env_var", "API key env var (e.g. OPENAI_API_KEY)"]].map(([k, l]) => (
              <div key={k}><label className="label" htmlFor={k}>{l}</label><input id={k} className="input" value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} /></div>
            ))}
            <div>
              <label className="label" htmlFor="provider">Provider</label>
              <select id="provider" className="input" value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })}>
                {(data?.supported ?? []).map((s: string) => <option key={s}>{s}</option>)}
              </select>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div><label className="label" htmlFor="temp">Temperature</label><input id="temp" type="number" step="0.05" className="input" value={form.temperature} onChange={(e) => setForm({ ...form, temperature: Number(e.target.value) })} /></div>
              <div><label className="label" htmlFor="maxtok">Max tokens</label><input id="maxtok" type="number" className="input" value={form.max_tokens} onChange={(e) => setForm({ ...form, max_tokens: Number(e.target.value) })} /></div>
            </div>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.is_default} onChange={(e) => setForm({ ...form, is_default: e.target.checked })} /> Default provider</label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.is_enabled} onChange={(e) => setForm({ ...form, is_enabled: e.target.checked })} /> Enabled</label>
          </div>
          <div className="mt-4 flex justify-end gap-2"><button className="btn-secondary" onClick={() => setForm(null)}>Cancel</button><button className="btn-primary" onClick={() => void save()}>Save</button></div>
        </Modal>
      )}
    </>
  );
}

export function UsagePage() {
  const [days, setDays] = useState(14);
  const { data, error } = useAsync(() => api(`/api/v1/admin/usage?days=${days}`), [days]);
  const execs = useAsync(() => api<any[]>("/api/v1/admin/agent-executions?limit=30"));
  const [trace, setTrace] = useState<any | null>(null);
  const maxTokens = Math.max(1, ...(data?.daily ?? []).map((d: any) => d.prompt_tokens + d.completion_tokens));
  return (
    <>
      <PageHeader title="AI usage & latency" subtitle="Token usage, latency and agent execution statistics"
        actions={<select className="input w-36" value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Period">{[1, 7, 14, 30, 90].map((d) => <option key={d} value={d}>{d} days</option>)}</select>} />
      <ErrorBox error={error} />
      {data && (
        <>
          <div className="mb-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Agent requests" value={fmt.num(data.agent.requests)} />
            <Stat label="Avg / p95 latency" value={`${fmt.num(data.agent.avg_latency_ms)} ms`} hint={`p95 ${fmt.num(data.agent.p95_latency_ms)} ms`} />
            <Stat label="Avg tool calls" value={data.agent.avg_tool_calls} />
            <Stat label="LLM errors" value={fmt.num(data.errors)} />
          </div>
          <div className="mb-6 grid gap-4 lg:grid-cols-2">
            <div className="card">
              <h2 className="mb-3 font-semibold text-navy">Tokens per day</h2>
              {data.daily.map((d: any) => (
                <div key={d.date} className="mb-1 grid grid-cols-[90px_1fr] items-center gap-2 text-xs">
                  <span className="text-slate-500">{d.date}</span><Bar value={d.prompt_tokens + d.completion_tokens} max={maxTokens} label={`${d.calls} calls`} />
                </div>
              ))}
              {!data.daily.length && <Empty text="No usage in this period." />}
            </div>
            <div className="card">
              <h2 className="mb-3 font-semibold text-navy">Intents</h2>
              {Object.entries<number>(data.intents).map(([k, v]) => (
                <div key={k} className="mb-1 grid grid-cols-[100px_1fr] items-center gap-2 text-xs"><span>{k}</span><Bar value={v} max={Math.max(...Object.values<number>(data.intents))} /></div>
              ))}
            </div>
          </div>
          <div className="card mb-6 overflow-x-auto p-0">
            <table className="table">
              <thead><tr><th>Provider</th><th>Model</th><th>Purpose</th><th>Calls</th><th>Tokens</th><th>Avg latency</th><th>p95 latency</th></tr></thead>
              <tbody>{data.by_model.map((r: any, i: number) => (
                <tr key={i}><td>{r.provider}</td><td className="font-mono text-xs">{r.model}</td><td>{r.purpose}</td><td>{r.calls}</td><td>{fmt.num(r.tokens)}</td><td>{fmt.num(r.avg_latency_ms)} ms</td><td>{fmt.num(r.p95_latency_ms)} ms</td></tr>
              ))}</tbody>
            </table>
          </div>
        </>
      )}
      <h2 className="mb-2 font-semibold text-navy">Recent agent executions</h2>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Time</th><th>User</th><th>Intent / mode</th><th>Status</th><th>Tools</th><th>Tokens</th><th>Latency</th><th /></tr></thead>
          <tbody>{(execs.data ?? []).map((e) => (
            <tr key={e.id}>
              <td className="text-xs">{fmt.date(e.created_at)}</td><td className="text-xs">{e.user}</td>
              <td className="text-xs">{e.intent} / {e.mode}</td><td><Badge value={e.status} /></td><td>{e.tool_calls}</td><td>{e.total_tokens}</td>
              <td className="text-xs">{Math.round(e.latency_ms)} ms</td>
              <td><button className="text-xs text-brand hover:underline" onClick={() => setTrace(e)}>Trace</button></td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      {trace && <Modal title={`Execution ${trace.request_id}`} onClose={() => setTrace(null)}><p className="mb-2 text-xs text-slate-500">Processing stages only; model reasoning is never stored or shown.</p><Json value={trace.trace} /></Modal>}
    </>
  );
}
