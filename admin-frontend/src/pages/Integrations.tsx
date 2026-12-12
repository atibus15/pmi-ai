// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Integrations.tsx)
//   Purpose   : CMS connection mapping editor/test and MCP tool discovery, testing and execution
//               log.
//   Data flow : DF-3, DF-8
//   Input     : mapping JSON, tool args
//   Output    : saved config, tool results
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { api, fmt } from "../api";
import { attempt, Badge, Empty, ErrorBox, Json, Modal, Notice, PageHeader, useAsync } from "../ui";

const EMPTY_CONN = {
  name: "rails-cms", base_url: "https://cms.example.com", auth_type: "api_key", auth_header: "X-API-Key",
  secret_env_var: "CMS_API_KEY", allowed_hosts: ["cms.example.com"], timeout_seconds: 15, max_retries: 2,
  page_size: 100, max_pages: 20, is_active: true, field_mappings: {}, endpoints: [],
};

export function CmsPage() {
  const { data, error, reload } = useAsync(() => api("/api/v1/admin/cms/connections"));
  const [editing, setEditing] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<any | null>(null);

  const save = async () => {
    setErr(null);
    try {
      const body = JSON.parse(editing!);
      await api(`/api/v1/admin/cms/connections/${encodeURIComponent(body.name)}`, { method: "PUT", json: body });
      setNotice("Connection saved. The MCP server picks up changes within 60 seconds.");
      setEditing(null);
      void reload();
    } catch (ex) {
      setErr((ex as Error).message);
    }
  };

  return (
    <>
      <PageHeader title="CMS connection" subtitle="Endpoint and response-field mappings used by the MCP server (read-only operations only)"
        actions={<>
          <button className="btn-secondary" onClick={attempt(async () => setTest(await api("/api/v1/admin/cms/test", { method: "POST" })), setErr)}>Test connection</button>
          <button className="btn-primary" onClick={() => setEditing(JSON.stringify(EMPTY_CONN, null, 2))}>New connection</button>
        </>} />
      <ErrorBox error={error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <div className="card mb-4 text-sm text-slate-600">
        <p>{data?.note}</p>
        <p className="mt-2">Secrets are never stored: the connection references an environment variable on the MCP server (must match <code>CMS_*</code>). The host must also be listed in the MCP server&apos;s <code>CMS_ALLOWED_HOSTS</code> environment variable; the dashboard can only narrow that allowlist.</p>
      </div>
      {test && (
        <div className="card mb-4">
          <div className="mb-2 flex items-center gap-2"><b>Connection test</b> <Badge value={test.ok ? "ok" : "failed"} /> {test.latency_ms && <span className="text-xs text-slate-500">{Math.round(test.latency_ms)} ms</span>}</div>
          <Json value={test.ok ? { meta: test.meta, data: test.data } : test} />
        </div>
      )}
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Name</th><th>Base URL</th><th>Auth</th><th>Endpoints</th><th>Status</th><th>Updated</th><th /></tr></thead>
          <tbody>
            {(data?.connections ?? []).map((c: any) => (
              <tr key={c.id}>
                <td className="font-medium">{c.name} {c.is_mock && <Badge value="mock" />}</td>
                <td className="font-mono text-xs">{c.base_url}</td>
                <td className="text-xs">{c.auth_type} · {c.secret_env_var ?? "—"}</td>
                <td>{c.endpoints.length}</td>
                <td><Badge value={c.is_active ? "active" : "inactive"} /></td>
                <td className="text-xs">{fmt.date(c.updated_at)}</td>
                <td className="whitespace-nowrap text-xs">
                  <button className="mr-3 text-brand hover:underline" onClick={() => { const { id: _id, secret_configured: _s, updated_at: _u, is_mock: _m, ...rest } = c; setEditing(JSON.stringify(rest, null, 2)); }}>Edit</button>
                  <button className="text-red-600 hover:underline" onClick={attempt(async () => { if (confirm(`Delete ${c.name}?`)) { await api(`/api/v1/admin/cms/connections/${encodeURIComponent(c.name)}`, { method: "DELETE" }); void reload(); } }, setErr)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.connections?.length && <Empty text="No dashboard-managed connection. The MCP server is using its YAML mapping." />}
      </div>
      {editing !== null && (
        <Modal title="CMS connection (JSON)" onClose={() => setEditing(null)}>
          <p className="mb-2 text-xs text-slate-500">
            endpoints: list of {"{operation, path, query_params, items_path, entity, paginated}"}; field_mappings: {"{entity: {canonical_field: \"dot.path\"}}"}.
            Operations: list_devices, get_device, get_device_status, get_device_logs, get_device_metrics, get_offline_devices, list_sites, get_site,
            list_incidents, get_incident, get_incident_statistics, get_system_health, get_availability_metrics, get_historical_metrics.
          </p>
          <textarea className="input h-96 font-mono text-xs" value={editing} onChange={(e) => setEditing(e.target.value)} aria-label="Connection JSON" spellCheck={false} />
          <div className="mt-3 flex justify-end gap-2">
            <button className="btn-secondary" onClick={() => setEditing(null)}>Cancel</button>
            <button className="btn-primary" onClick={() => void save()}>Save</button>
          </div>
        </Modal>
      )}
    </>
  );
}

export function McpPage() {
  const [refresh, setRefresh] = useState(0);
  const { data, error } = useAsync(() => api(`/api/v1/admin/mcp/tools${refresh ? "?refresh=true" : ""}`), [refresh]);
  const execs = useAsync(() => api<any[]>("/api/v1/admin/mcp/executions?limit=50"));
  const [tool, setTool] = useState<any | null>(null);
  const [args, setArgs] = useState("{}");
  const [result, setResult] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const run = async () => {
    setErr(null);
    setResult(null);
    try {
      setResult(await api(`/api/v1/admin/mcp/tools/${tool.name}/test`, { method: "POST", json: { arguments: JSON.parse(args) } }));
      void execs.reload();
    } catch (ex) {
      setErr((ex as Error).message);
    }
  };

  const tools = [...(data?.mcp_tools ?? []).map((t: any) => ({ ...t, source: "mcp" })), ...(data?.internal_tools ?? []).map((t: any) => ({ ...t, source: "internal" }))];

  return (
    <>
      <PageHeader title="MCP tools" subtitle={`Server: ${data?.server_url ?? "…"}`}
        actions={<button className="btn-secondary" onClick={() => setRefresh((r) => r + 1)}>Re-discover</button>} />
      <ErrorBox error={error || data?.error} />
      <div className="card mb-6 overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Tool</th><th>Source</th><th>Permission</th><th>Agent capabilities</th><th>Description</th><th /></tr></thead>
          <tbody>
            {tools.map((t) => (
              <tr key={t.name}>
                <td className="font-mono text-xs font-semibold">{t.name}</td>
                <td><Badge value={t.source} /></td>
                <td className="text-xs">{t.permission}</td>
                <td className="text-xs">{(t.capabilities || []).join(", ")}</td>
                <td className="max-w-md text-xs text-slate-600">{t.description}</td>
                <td>{t.name !== "generate_report" && <button className="text-xs text-brand hover:underline" onClick={() => { setTool(t); setArgs("{}"); setResult(null); }}>Test</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h2 className="mb-2 font-semibold text-navy">Recent tool executions</h2>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Time</th><th>Tool</th><th>Status</th><th>User</th><th>Result</th><th>Latency</th></tr></thead>
          <tbody>
            {(execs.data ?? []).map((e) => (
              <tr key={e.id}>
                <td className="text-xs">{fmt.date(e.created_at)}</td>
                <td className="font-mono text-xs">{e.tool}</td>
                <td><Badge value={e.status} /></td>
                <td className="text-xs">{e.user}</td>
                <td className="max-w-sm text-xs">{e.error ?? e.summary}</td>
                <td className="text-xs">{Math.round(e.latency_ms)} ms</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {tool && (
        <Modal title={`Test ${tool.name}`} onClose={() => setTool(null)}>
          <p className="mb-2 text-sm text-slate-600">{tool.description}</p>
          <details className="mb-3 text-xs"><summary className="cursor-pointer">Input schema</summary><Json value={tool.input_schema} /></details>
          <label className="label" htmlFor="tool-args">Arguments (JSON)</label>
          <textarea id="tool-args" className="input h-28 font-mono text-xs" value={args} onChange={(e) => setArgs(e.target.value)} />
          <ErrorBox error={err} />
          <div className="my-3 flex justify-end"><button className="btn-primary" onClick={() => void run()}>Run as me</button></div>
          {result && <><div className="mb-2 text-sm"><Badge value={result.status} /> {result.latency_ms} ms</div><Json value={result.result} /></>}
        </Modal>
      )}
    </>
  );
}
