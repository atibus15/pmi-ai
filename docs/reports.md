# Reports

## Types

Daily / weekly / monthly operations, device health, availability, incident analysis, recurring
issues, SLA compliance, site performance, root cause analysis and custom. All types share the same
validated `ReportSpec` and analytics; the type sets the title, default period and emphasis.

**ScentXP session report** (`scentxp_sessions`): customer sessions on the Pods. It has its own collector, Pandas analytics, PDF/HTML template and Excel workbook (`app/reporting/sessions.py`, `session_render.py`). It covers:
* sessions and scent releases, fire rate and completion rate;
* the journey funnel and drop-off;
* a per-Pod table, days and hours in `SCENTXP_TIMEZONE`;
* flavours, categories, intensity, Pod types, languages and products shown;
* a comparison with the previous period.

Excel: both report families open on a **Dashboard** sheet:
* a title banner;
* KPI tiles with the change against the previous period;
* native charts: combo charts with a secondary axis, column and bar charts with data labels, doughnuts.

The data sheets are real Excel tables with banded rows, filters and number formats (`app/reporting/xlsx_style.py`).

The optional `pods` filter takes 1A–3B and defaults to all Pods. Sessions on unknown Pods and sessions never closed are listed in the data-quality notes. The definitions are in the report.

Requests come from the **report form** (admin dashboard / Rails `POST /ai/reports`), **natural
language** in chat ("SLA report for SITE-02 last month as Excel with 99.5% SLA") or **schedules**
(cron, UTC, run with the owner's permissions).

## Pipeline

1. Spec validation (period ≤ 366 days, not in the future, safe identifiers, formats).
2. Authorization: `reports:create` + every requested site must be permitted.
3. Celery job (`reports` queue) with progress updates (`progress`, `progress_message`) and
   cooperative cancellation; retries create a new `report_run`.
4. Data collection **via MCP as the report owner** for the period and the previous period.
5. Data validation → data-quality notes (truncation, missing availability rows, open incidents, mock data).
6. Snapshot: collected data + spec + KPIs stored as JSON in object storage with SHA-256, and a
   `report_snapshots` row → reproducible.
7. Pandas analytics (below). 8. Documented resolutions for the top fault codes from the knowledge base.
9. Narrative from computed metrics (LLM, or deterministic template). 10. Render PDF / XLSX / HTML.
11. Store in object storage; downloads are authorized (owner or `reports:read_all`) and streamed.
12. Retention: reports expire after `REPORT_RETENTION_DAYS` (default 90; editable in Settings).

## Metric formulas

| Metric | Formula |
|---|---|
| Availability % | Σ uptime_minutes / Σ (uptime_minutes + downtime_minutes) × 100 over device-days |
| Uptime / downtime (h) | Σ minutes / 60 |
| Incident count | incidents opened within the period |
| Resolution rate % | resolved incidents / incident count × 100 |
| MTTR (h) | mean(resolved_at − opened_at) for resolved incidents opened in the period |
| MTBF (h) | Σ uptime hours / number of service-affecting failures (critical + high incidents) |
| SLA compliance % | devices with period availability ≥ target / devices with availability data × 100 |
| Recurring issue | same error code on the same device ≥ 3 times in the period |
| Period comparison | current − previous (equal-length preceding period), also as % |

Missing data never becomes zero: KPIs are `n/a` when inputs are absent, and the reason is listed in
**Data quality notes**. The formulas are printed in every report (Formulas sheet / section).

## Contents

Executive summary, KPI cards with deltas, charts (daily availability vs SLA, incidents per day,
availability by site, incidents by fault code; Plotly in HTML, SVG in PDF, native charts in Excel),
key findings (rule-based from metrics), site performance, SLA breaches, recurring issues, fault-code
table, incident list, **documented resolutions** (from the knowledge base, with source file/version),
recommendations (documented vs. general suggestions clearly labelled), data-quality notes, metric
definitions and references (snapshot hash, record counts, knowledge sources).

Excel sheets: Summary, Devices, Sites, Incidents, Fault codes, Recurring issues, Daily trend (with
charts), Documented resolutions, Data quality, Formulas. **Every text cell passes through the
formula-injection guard** (`=`, `+`, `-`, `@`, tab/CR prefixes are neutralised).
