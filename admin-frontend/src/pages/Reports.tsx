// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Reports.tsx)
//   Purpose   : Report form, list with progress/cancel/retry/download/details, and schedule
//               management.
//   Data flow : DF-6, DF-7
//   Input     : report spec, schedules
//   Output    : queued reports, files
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useEffect, useState, type FormEvent } from "react";
import { can, useMe } from "../App";
import { api, download, fmt } from "../api";
import { attempt, Badge, Empty, ErrorBox, Json, Modal, Notice, PageHeader, useAsync } from "../ui";

const iso = (d: Date) => d.toISOString().slice(0, 10);

interface ChartReq { type: string; data: string }
interface ChartOptions {
  types: { type: string; label: string }[];
  datasets: Record<string, { key: string; title: string; kind: string }[]>;
  defaults: Record<string, Record<string, string>>;
  families: Record<string, string>;
}

const chartBody = (charts: ChartReq[]) => charts.map((c) => ({ type: c.type, data: c.data || null }));

/** Charts to draw first in the report: a chart type and the computed figures it shows. */
function ChartPicker({ options, reportType, value, onChange }: {
  options: ChartOptions | null | undefined; reportType: string; value: ChartReq[]; onChange: (v: ChartReq[]) => void;
}) {
  if (!options) return null;
  const family = options.families[reportType] ?? "operations";
  const datasets = options.datasets[family] ?? [];
  const title = (key: string) => datasets.find((d) => d.key === key)?.title ?? key;
  const set = (i: number, patch: Partial<ChartReq>) => onChange(value.map((c, j) => (j === i ? { ...c, ...patch } : c)));
  return (
    <fieldset className="md:col-span-4">
      <legend className="label">Charts (drawn first in the report; figures come from the analytics engine)</legend>
      <div className="space-y-2">
        {value.map((c, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <select aria-label={`Chart ${i + 1} type`} className="input w-56" value={c.type} onChange={(e) => set(i, { type: e.target.value })}>
              {options.types.map((t) => <option key={t.type} value={t.type}>{t.label}</option>)}
            </select>
            <span className="text-sm text-slate-500">of</span>
            <select aria-label={`Chart ${i + 1} data`} className="input w-80" value={c.data} onChange={(e) => set(i, { data: e.target.value })}>
              <option value="">Default: {title(options.defaults[family]?.[c.type] ?? "")}</option>
              {datasets.map((d) => <option key={d.key} value={d.key}>{d.title}</option>)}
            </select>
            <button type="button" className="btn-secondary px-2 py-1 text-xs" onClick={() => onChange(value.filter((_, j) => j !== i))}>Remove</button>
          </div>
        ))}
        {value.length < 12 && (
          <button type="button" className="btn-secondary px-2 py-1 text-xs" onClick={() => onChange([...value, { type: "pie", data: "" }])}>Add chart</button>
        )}
      </div>
    </fieldset>
  );
}

/** Keep only chart data that exists for the newly chosen report type. */
const forType = (charts: ChartReq[], options: ChartOptions | null | undefined, reportType: string) => {
  const keys = new Set((options?.datasets[options.families[reportType] ?? "operations"] ?? []).map((d) => d.key));
  return charts.map((c) => (c.data && !keys.has(c.data) ? { ...c, data: "" } : c));
};
const daysAgo = (n: number) => iso(new Date(Date.now() - n * 86400000));

export function ReportsPage() {
  const me = useMe();
  const [all, setAll] = useState(false);
  const templates = useAsync(() => api<any[]>("/api/v1/report-templates"));
  const chartOptions = useAsync(() => api<ChartOptions>("/api/v1/report-chart-options"));
  const { data, error, reload } = useAsync(() => api<any[]>(`/api/v1/reports?limit=100${all ? "&all=true" : ""}`), [all]);
  const [form, setForm] = useState({ report_type: "operations_weekly", period_start: daysAgo(7), period_end: daysAgo(1), site_ids: "",
    formats: ["pdf", "xlsx"] as string[], sla_target: 99, title: "", compare_previous: true, charts: [] as ChartReq[] });
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [detail, setDetail] = useState<any | null>(null);

  useEffect(() => {
    if (!data?.some((r) => ["queued", "running"].includes(r.status))) return;
    const id = setTimeout(() => void reload(), 2000);
    return () => clearTimeout(id);
  }, [data, reload]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      const body = { ...form, title: form.title || undefined, site_ids: form.site_ids.split(",").map((s) => s.trim()).filter(Boolean),
        charts: chartBody(form.charts) };
      const r = await api("/api/v1/reports", { method: "POST", json: body });
      setNotice(`Queued: ${r.title}`);
      void reload();
    } catch (ex) {
      setErr((ex as Error).message);
    }
  };

  const act = async (path: string) => {
    try { await api(path, { method: "POST" }); void reload(); } catch (ex) { setErr((ex as Error).message); }
  };

  return (
    <>
      <PageHeader title="Reports" subtitle="Metrics are calculated by the analytics engine (Pandas) from CMS data; the AI only writes the narrative." />
      <ErrorBox error={error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <form onSubmit={submit} className="card mb-6 grid gap-3 md:grid-cols-4">
        <div className="md:col-span-2">
          <label className="label" htmlFor="rtype">Report type</label>
          <select id="rtype" className="input" value={form.report_type}
            onChange={(e) => setForm({ ...form, report_type: e.target.value, charts: forType(form.charts, chartOptions.data, e.target.value) })}>
            {(templates.data ?? []).map((t) => <option key={t.report_type} value={t.report_type}>{t.title}</option>)}
          </select>
        </div>
        <div><label className="label" htmlFor="start">From</label><input id="start" type="date" className="input" value={form.period_start} onChange={(e) => setForm({ ...form, period_start: e.target.value })} /></div>
        <div><label className="label" htmlFor="end">To (inclusive)</label><input id="end" type="date" className="input" value={form.period_end} onChange={(e) => setForm({ ...form, period_end: e.target.value })} /></div>
        <div><label className="label" htmlFor="sites">Sites (comma separated, empty = all permitted)</label><input id="sites" className="input" value={form.site_ids} placeholder="PMI-GINZA" onChange={(e) => setForm({ ...form, site_ids: e.target.value })} /></div>
        <div><label className="label" htmlFor="sla">SLA target %</label><input id="sla" type="number" step="0.1" min={50} max={100} className="input" value={form.sla_target} onChange={(e) => setForm({ ...form, sla_target: Number(e.target.value) })} /></div>
        <div><label className="label" htmlFor="rtitle">Custom title</label><input id="rtitle" className="input" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} /></div>
        <fieldset>
          <legend className="label">Formats</legend>
          <div className="flex gap-3 text-sm">
            {["pdf", "xlsx", "html"].map((f) => (
              <label key={f} className="flex items-center gap-1">
                <input type="checkbox" checked={form.formats.includes(f)} onChange={(e) => setForm({ ...form, formats: e.target.checked ? [...form.formats, f] : form.formats.filter((x) => x !== f) })} />{f.toUpperCase()}
              </label>
            ))}
          </div>
        </fieldset>
        <ChartPicker options={chartOptions.data} reportType={form.report_type} value={form.charts}
          onChange={(charts) => setForm({ ...form, charts })} />
        <div className="flex items-end md:col-span-4">
          <label className="mr-auto flex items-center gap-2 text-sm"><input type="checkbox" checked={form.compare_previous} onChange={(e) => setForm({ ...form, compare_previous: e.target.checked })} /> Compare with previous period</label>
          <button className="btn-primary" disabled={!form.formats.length}>Generate report</button>
        </div>
      </form>
      {can(me, "reports:read_all") && <label className="mb-2 flex items-center gap-2 text-sm"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Show all users&apos; reports</label>}
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Report</th><th>Status</th><th>Period</th><th>Source</th><th>Created</th><th>Files</th><th /></tr></thead>
          <tbody>
            {(data ?? []).map((r) => (
              <tr key={r.id}>
                <td><button className="text-left font-medium text-brand hover:underline" onClick={attempt(async () => setDetail(await api(`/api/v1/reports/${r.id}`)), setErr)}>{r.title}</button></td>
                <td>
                  <Badge value={r.status} />
                  {["queued", "running"].includes(r.status) && (
                    <div className="mt-1 w-40"><div className="h-1.5 rounded bg-slate-200"><div className="h-full rounded bg-brand" style={{ width: `${r.progress}%` }} /></div><div className="text-xs text-slate-500">{r.progress_message}</div></div>
                  )}
                  {r.error && <div className="max-w-xs text-xs text-red-600">{r.error}</div>}
                </td>
                <td className="text-xs">{r.spec.period_start} → {r.spec.period_end}</td>
                <td className="text-xs">{r.source}</td>
                <td className="text-xs">{fmt.date(r.created_at)}</td>
                <td className="whitespace-nowrap">{r.files.map((f: any) => (
                  <button key={f.file_id} className="btn-secondary mr-1 px-2 py-0.5 text-xs" onClick={attempt(() => download(f.download_url, f.filename), setErr)}>{f.format.toUpperCase()}</button>
                ))}</td>
                <td className="whitespace-nowrap text-xs">
                  {["queued", "running"].includes(r.status) && <button className="mr-2 text-amber-700 hover:underline" onClick={() => void act(`/api/v1/reports/${r.id}/cancel`)}>Cancel</button>}
                  {["failed", "cancelled"].includes(r.status) && <button className="mr-2 text-brand hover:underline" onClick={() => void act(`/api/v1/reports/${r.id}/retry`)}>Retry</button>}
                  <button className="text-red-600 hover:underline" onClick={attempt(async () => { if (confirm("Delete report and files?")) { await api(`/api/v1/reports/${r.id}`, { method: "DELETE" }); void reload(); } }, setErr)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data && !data.length && <Empty text="No reports yet." />}
      </div>
      {detail && (
        <Modal title={detail.title} onClose={() => setDetail(null)}>
          <h3 className="mb-1 font-semibold text-navy">Specification</h3><Json value={detail.spec} />
          <h3 className="mt-4 mb-1 font-semibold text-navy">Runs</h3>
          <table className="table"><thead><tr><th>Attempt</th><th>Status</th><th>Started</th><th>Duration</th><th>Error</th></tr></thead>
            <tbody>{detail.runs.map((r: any) => <tr key={r.id}><td>{r.attempt}</td><td><Badge value={r.status} /></td><td className="text-xs">{fmt.date(r.started_at)}</td><td>{r.duration_ms ? `${(r.duration_ms / 1000).toFixed(1)} s` : "—"}</td><td className="text-xs">{r.error}</td></tr>)}</tbody></table>
          {detail.snapshots.map((s: any) => (
            <div key={s.id} className="mt-4">
              <h3 className="mb-1 font-semibold text-navy">Data snapshot <span className="font-mono text-xs text-slate-500">{s.content_hash.slice(0, 16)}</span></h3>
              <p className="text-xs text-slate-500">Records: {Object.entries(s.record_counts).map(([k, v]) => `${k} ${v}`).join(", ")}</p>
              {s.data_quality.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-amber-800">{s.data_quality.map((n: string) => <li key={n}>{n}</li>)}</ul>}
              <Json value={s.metrics} />
            </div>
          ))}
        </Modal>
      )}
    </>
  );
}

export function SchedulesPage() {
  const templates = useAsync(() => api<any[]>("/api/v1/report-templates"));
  const chartOptions = useAsync(() => api<ChartOptions>("/api/v1/report-chart-options"));
  const { data, error, reload } = useAsync(() => api<any[]>("/api/v1/report-schedules"));
  const [form, setForm] = useState({ name: "Weekly operations", cron: "0 6 * * 1", report_type: "operations_weekly", period_days: 7, site_ids: "", formats: ["pdf", "xlsx"], sla_target: 99, is_active: true, charts: [] as ChartReq[] });
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      await api("/api/v1/report-schedules", { method: "POST", json: { ...form, site_ids: form.site_ids.split(",").map((s) => s.trim()).filter(Boolean), charts: chartBody(form.charts) } });
      setNotice("Schedule created.");
      void reload();
    } catch (ex) { setErr((ex as Error).message); }
  };

  return (
    <>
      <PageHeader title="Report schedules" subtitle="Cron expressions are evaluated in UTC by Celery Beat; reports run with the schedule owner's permissions." />
      <ErrorBox error={error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <form onSubmit={submit} className="card mb-6 grid gap-3 md:grid-cols-4">
        <div><label className="label" htmlFor="sname">Name</label><input id="sname" className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
        <div><label className="label" htmlFor="cron">Cron (UTC)</label><input id="cron" className="input font-mono" value={form.cron} onChange={(e) => setForm({ ...form, cron: e.target.value })} /></div>
        <div><label className="label" htmlFor="stype">Report type</label>
          <select id="stype" className="input" value={form.report_type}
            onChange={(e) => setForm({ ...form, report_type: e.target.value, charts: forType(form.charts, chartOptions.data, e.target.value) })}>
            {(templates.data ?? []).map((t) => <option key={t.report_type} value={t.report_type}>{t.title}</option>)}
          </select></div>
        <div><label className="label" htmlFor="pdays">Period (days back)</label><input id="pdays" type="number" min={1} max={366} className="input" value={form.period_days} onChange={(e) => setForm({ ...form, period_days: Number(e.target.value) })} /></div>
        <div className="md:col-span-2"><label className="label" htmlFor="ssites">Sites (comma separated)</label><input id="ssites" className="input" value={form.site_ids} onChange={(e) => setForm({ ...form, site_ids: e.target.value })} /></div>
        <div className="flex items-end md:col-span-2"><button className="btn-primary ml-auto">Create schedule</button></div>
        <ChartPicker options={chartOptions.data} reportType={form.report_type} value={form.charts}
          onChange={(charts) => setForm({ ...form, charts })} />
      </form>
      <div className="card overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>Name</th><th>Cron</th><th>Report</th><th>Next run</th><th>Last run</th><th>Status</th><th /></tr></thead>
          <tbody>{(data ?? []).map((s) => (
            <tr key={s.id}>
              <td className="font-medium">{s.name}</td><td className="font-mono text-xs">{s.cron}</td><td className="text-xs">{s.spec_template.report_type} · {s.spec_template.period_days}d</td>
              <td className="text-xs">{fmt.date(s.next_run_at)}</td><td className="text-xs">{fmt.date(s.last_run_at)}</td><td><Badge value={s.is_active ? "active" : "paused"} /></td>
              <td className="whitespace-nowrap text-xs">
                <button className="mr-2 text-brand hover:underline" onClick={attempt(async () => { await api(`/api/v1/report-schedules/${s.id}/run`, { method: "POST" }); setNotice("Report queued from schedule."); }, setErr)}>Run now</button>
                <button className="text-red-600 hover:underline" onClick={attempt(async () => { if (confirm("Delete schedule?")) { await api(`/api/v1/report-schedules/${s.id}`, { method: "DELETE" }); void reload(); } }, setErr)}>Delete</button>
              </td>
            </tr>
          ))}</tbody>
        </table>
        {data && !data.length && <Empty text="No schedules." />}
      </div>
    </>
  );
}
