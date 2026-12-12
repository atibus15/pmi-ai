// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Overview.tsx)
//   Purpose   : System health and 24-hour activity overview.
//   Data flow : DF-9
//   Input     : /admin/overview
//   Output    : dashboard view
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { api, fmt } from "../api";
import { Badge, ErrorBox, PageHeader, Stat, useAsync } from "../ui";

export default function Overview() {
  const { data, error, reload, loading } = useAsync(() => api("/api/v1/admin/overview"));
  const c = data?.counts ?? {};
  const h = data?.health;
  return (
    <>
      <PageHeader title="System overview" subtitle="Health of the AI platform and activity in the last 24 hours"
        actions={<button className="btn-secondary" onClick={reload} disabled={loading}>Refresh</button>} />
      <ErrorBox error={error} />
      {h && (
        <div className="card mb-6">
          <div className="mb-3 flex items-center gap-3">
            <h2 className="font-semibold text-navy">Service health</h2>
            <Badge value={h.status} />
            {h.mock_services && <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-800">Mock services enabled (development)</span>}
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {Object.entries<any>(h.checks).map(([name, check]) => (
              <div key={name} className="rounded-lg border border-slate-200 p-3">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium capitalize">{name.replace(/_/g, " ")}</span>
                  <Badge value={check.status} />
                </div>
                <div className="mt-1 text-xs text-slate-500">
                  {check.latency_ms !== undefined && `${check.latency_ms} ms`}
                  {check.pgvector && ` · pgvector ${check.pgvector}`}
                  {check.migration && ` · rev ${check.migration}`}
                  {check.tools !== undefined && ` · ${check.tools} tools`}
                  {check.error && <span className="text-red-600">{check.error}</span>}
                </div>
              </div>
            ))}
          </div>
          <div className="mt-3 text-xs text-slate-500">
            LLM: <b>{h.llm.provider}</b> / {h.llm.model} · Embeddings: <b>{h.embeddings.provider}</b> / {h.embeddings.model} ({h.embeddings.dimension}d)
          </div>
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="Messages (24h)" value={fmt.num(c.messages_24h)} />
        <Stat label="Tool calls (24h)" value={fmt.num(c.tool_calls_24h)} hint={`${fmt.num(c.tool_errors_24h)} failed or denied`} />
        <Stat label="Tokens (24h)" value={fmt.num(data?.tokens_24h)} hint={`avg LLM latency ${fmt.num(data?.avg_llm_latency_ms_24h)} ms`} />
        <Stat label="Reports in progress" value={fmt.num(c.reports_running)} hint={`${fmt.num(c.reports)} total`} />
        <Stat label="Knowledge documents" value={fmt.num(c.documents)} hint={`${fmt.num(c.chunks)} indexed chunks`} />
        <Stat label="Conversations" value={fmt.num(c.conversations)} />
        <Stat label="Users" value={fmt.num(c.users)} />
        <Stat label="New negative feedback" value={fmt.num(c.negative_feedback)} />
      </div>
    </>
  );
}
