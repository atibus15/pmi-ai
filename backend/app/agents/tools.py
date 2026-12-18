# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/agents/tools.py)
#   Purpose   : Unified tool registry (MCP CMS tools + internal tools) and the secure
#               ToolExecutor: allowlist, permission, schema validation, timeout, audit.
#   Data flow : DF-2 -> DF-3, DF-5, DF-6
#   Input     : ToolCall from the LLM
#   Output    : ToolOutcome, tool_executions rows, sources
#   Used by   : agents/orchestrator.py, api/v1/admin.py (tool tester)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Unified tool registry (MCP CMS tools + internal tools) and secure executor.

The LLM only ever sees tools that are (a) allowed for the active agent capability and (b) permitted
for the current user. Every call is re-checked here regardless of what the model asks for:
allowlist, permission, JSON-schema argument validation, timeout and audit logging.
There is no tool for SQL, shell, file system or arbitrary HTTP access.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import jsonschema
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.types import ToolCall, ToolSpec
from app.core.config import get_settings
from app.core.errors import AppError, PermissionDeniedError
from app.core.logging import get_logger, request_id_var
from app.core.metrics import TOOL_CALLS, TOOL_LATENCY
from app.mcp.client import CMS_TOOL_NAMES, McpClientProtocol, McpToolError
from app.models import KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIssue, ToolExecution
from app.security.permissions import P, Principal
from app.security.redaction import redact_mapping

log = get_logger(__name__)
EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]

MCP_TOOL_PERMISSIONS = {name: P.CMS_READ for name in CMS_TOOL_NAMES} | {
    "get_device_logs": P.CMS_DIAGNOSE,
    "get_device_metrics": P.CMS_DIAGNOSE,
}

# Raw ScentXP session records are only for the report engine and calculate_session_metrics: the LLM gets
# computed figures, never records to count itself.
REPORT_ENGINE_ONLY_TOOLS = {"list_table_sessions"}
_LLM_CMS_TOOLS = set(CMS_TOOL_NAMES) - REPORT_ENGINE_ONLY_TOOLS

CAPABILITY_TOOLS: dict[str, set[str]] = {
    "technical_support": {"search_support_knowledge", "get_known_issue", "get_support_document"},
    "operations": _LLM_CMS_TOOLS - {"get_device_logs", "get_device_metrics"}
    | {"get_report_templates", "get_report_status", "calculate_report_metrics", "calculate_session_metrics"},
    "diagnostics": _LLM_CMS_TOOLS | {"search_support_knowledge", "get_known_issue"},
    "reporting": {
        "get_report_templates",
        "calculate_report_metrics",
        "calculate_session_metrics",
        "generate_report",
        "get_report_status",
        "get_report_download",
    },
}


@dataclass
class ToolContext:
    db: AsyncSession
    principal: Principal
    mcp: McpClientProtocol
    emit: EmitFn
    conversation_id: uuid.UUID | None = None
    agent_execution_id: uuid.UUID | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    reports: list[dict[str, Any]] = field(default_factory=list)
    # Trusted application note for the answer prompt, built from the final sources (e.g. which Pod
    # action buttons will be shown). Set by the chat service; never derived from user input alone.
    answer_note: Callable[[list[dict[str, Any]]], str] | None = None

    def add_source(self, src: dict[str, Any]) -> int:
        for existing in self.sources:
            if existing["chunk_id"] == src["chunk_id"]:
                return int(existing["ref"])
        src = {**src, "ref": len(self.sources) + 1}
        self.sources.append(src)
        return int(src["ref"])


@dataclass
class ToolOutcome:
    call: ToolCall
    status: str  # success | error | denied | timeout | invalid
    result: dict[str, Any]
    latency_ms: float
    source: str

    def summary(self) -> str:
        if self.status != "success":
            return str(self.result.get("error", self.status))[:300]
        data = self.result.get("data")
        if isinstance(data, list):
            return f"{len(data)} record(s)"
        if isinstance(data, dict):
            return f"{len(data)} field(s)"
        return "ok"


# ---------------------------------------------------------------------------------- internal tool args
class SearchKnowledgeArgs(BaseModel):
    query: str = Field(min_length=2, max_length=500, description="Natural-language search query or symptoms")
    error_code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{2,32}$")
    category: str | None = Field(default=None, max_length=128)
    product: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=10)


class KnownIssueArgs(BaseModel):
    issue_id: str = Field(pattern=r"^[A-Za-z0-9_.#\-]{2,64}$", description="Known issue id, e.g. KB-1042")


class DocumentArgs(BaseModel):
    document_id: uuid.UUID


class NoArgs(BaseModel):
    pass


class MetricsArgs(BaseModel):
    start: date | None = Field(default=None, description="Period start (YYYY-MM-DD); default 7 days ago")
    end: date | None = Field(default=None, description="Period end inclusive (YYYY-MM-DD); default yesterday")
    site_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    sla_target: float = Field(default=99.0, ge=50, le=100)


_POD_PATTERN = r"^(1A|1B|2A|2B|3A|3B)$"


class SessionMetricsArgs(BaseModel):
    start: date | None = Field(default=None, description="Period start (YYYY-MM-DD, store time); default 7 days ago")
    end: date | None = Field(default=None, description="Period end inclusive (YYYY-MM-DD); default yesterday")
    pods: list[Annotated[str, Field(pattern=_POD_PATTERN)]] = Field(
        default_factory=list, max_length=6, description="Pods to include (1A-3B); empty = all Pods")
    compare_previous: bool = Field(default=True, description="Also compute the previous period of the same length")


class GenerateReportArgs(BaseModel):
    report_type: str = Field(description="One of the report types from get_report_templates")
    start: date | None = None
    end: date | None = None
    site_ids: list[str] = Field(default_factory=list, max_length=20)
    pods: list[Annotated[str, Field(pattern=_POD_PATTERN)]] = Field(
        default_factory=list, max_length=6, description="ScentXP session reports: Pods (1A-3B); empty = all")
    formats: list[str] = Field(default_factory=lambda: ["pdf", "xlsx"])
    title: str | None = Field(default=None, max_length=200)
    charts: list[dict[str, Any]] = Field(
        default_factory=list, max_length=12,
        description="Charts the user asked for: [{type, data}], type e.g. pie, line, heatmap, gauge; data a dataset "
                    "key from get_report_templates or null for the chart's default")


class ReportIdArgs(BaseModel):
    report_id: uuid.UUID


InternalHandler = Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass
class InternalTool:
    name: str
    description: str
    args_model: type[BaseModel]
    permission: str
    handler: InternalHandler


async def _search_knowledge(ctx: ToolContext, args: SearchKnowledgeArgs) -> dict[str, Any]:
    from app.rag.retrieval import HybridRetriever, RetrievalFilters

    filters = RetrievalFilters(
        error_codes=[args.error_code.upper()] if args.error_code else None,
        categories=[args.category] if args.category else None,
        products=[args.product] if args.product else None,
    )
    hits = await HybridRetriever(ctx.db).search(args.query, filters=filters, top_k=args.top_k, user_id=ctx.principal.user_id,
                                                relevant_only=True)
    if not hits and args.error_code:
        hits = await HybridRetriever(ctx.db).search(args.query, top_k=args.top_k, user_id=ctx.principal.user_id,
                                                    relevant_only=True)
    items = []
    for h in hits:
        ref = ctx.add_source({**h.citation(), "content": h.content, "error_codes": h.error_codes})
        items.append({"source_ref": f"S{ref}", **h.citation(), "content": h.content[:2500]})
    return {"data": items, "meta": {"source": "knowledge_base", "count": len(items)}}


async def _known_issue(ctx: ToolContext, args: KnownIssueArgs) -> dict[str, Any]:
    row = (
        await ctx.db.execute(
            select(KnowledgeIssue, KnowledgeDocument)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeIssue.document_id)
            .where(KnowledgeIssue.issue_key == args.issue_id, KnowledgeIssue.is_current.is_(True),
                   KnowledgeDocument.deleted_at.is_(None))
        )
    ).first()
    if not row:
        return {"error": f"Known issue {args.issue_id} not found in documentation"}
    issue, doc = row
    from app.models import KnowledgeChunk

    chunk = (
        await ctx.db.execute(select(KnowledgeChunk).where(KnowledgeChunk.issue_id == issue.id).order_by(KnowledgeChunk.chunk_index))
    ).scalars().first()
    if chunk is not None:
        version = await ctx.db.get(KnowledgeDocumentVersion, chunk.version_id)
        ref = ctx.add_source({
            "chunk_id": str(chunk.id), "document_id": str(doc.id), "document_title": doc.title, "filename": doc.filename,
            "version": version.version if version else 1, "issue_key": issue.issue_key, "issue_title": issue.title,
            "section": chunk.section, "score": 1.0, "content": chunk.content, "error_codes": issue.error_codes,
        })
    else:
        ref = 0
    return {
        "data": {
            "source_ref": f"S{ref}", "issue_id": issue.issue_key, "title": issue.title, "category": issue.category,
            "product": issue.product, "error_codes": issue.error_codes, "symptoms": issue.symptoms,
            "possible_causes": issue.possible_causes, "resolution": issue.resolution,
            "verification": issue.verification, "last_updated": issue.last_updated, "document": doc.filename,
        },
        "meta": {"source": "knowledge_base"},
    }


async def _support_document(ctx: ToolContext, args: DocumentArgs) -> dict[str, Any]:
    doc = await ctx.db.get(KnowledgeDocument, args.document_id)
    if doc is None or doc.deleted_at is not None or doc.current_version_id is None:
        return {"error": "Document not found"}
    version = await ctx.db.get(KnowledgeDocumentVersion, doc.current_version_id)
    content = version.content if version else ""
    return {
        "data": {"document_id": str(doc.id), "title": doc.title, "filename": doc.filename,
                 "version": version.version if version else None, "content": content[:8000],
                 "truncated": len(content) > 8000},
        "meta": {"source": "knowledge_base"},
    }


async def _report_templates(ctx: ToolContext, _: NoArgs) -> dict[str, Any]:
    from app.reporting.chart_catalog import CHART_TYPES, DATASETS
    from app.reporting.spec import REPORT_TITLES


    return {"data": [{"report_type": k.value, "title": v} for k, v in REPORT_TITLES.items()],
            "meta": {"formats": ["pdf", "xlsx", "html"], "chart_types": list(CHART_TYPES),
                     "chart_data": {k: {"report": "scentxp_sessions" if d.family == "sessions" else "operations",
                                        "shows": d.description} for k, d in DATASETS.items()}}}


async def _calculate_metrics(ctx: ToolContext, args: MetricsArgs) -> dict[str, Any]:
    from app.reporting.analytics import compute_kpis
    from app.reporting.collector import collect_report_data
    from app.reporting.spec import ReportSpec, ReportType

    today = datetime.now(UTC).date()
    spec = ReportSpec(
        report_type=ReportType.CUSTOM,
        period_start=args.start or today - timedelta(days=7),
        period_end=args.end or today - timedelta(days=1),
        site_ids=[args.site_id] if args.site_id else [],
        sla_target=args.sla_target,
        formats=["html"],
    )
    ctx.principal.filter_sites(spec.site_ids or None)
    data = await collect_report_data(spec, ctx.principal, ctx.mcp, include_previous=False)
    kpis = compute_kpis(data.current, spec)
    return {"data": kpis.to_dict(), "meta": {"source": "computed", "formulas": kpis.formulas,
                                            "data_quality": data.quality_notes, "mock_data": data.is_mock}}


async def _calculate_session_metrics(ctx: ToolContext, args: SessionMetricsArgs) -> dict[str, Any]:
    """ScentXP session figures computed by the analytics engine (app.reporting.sessions)."""
    from app.reporting.sessions import SessionDataError, analyze_sessions, collect_sessions, session_findings
    from app.reporting.spec import ReportSpec, ReportType

    today = datetime.now(UTC).date()
    try:
        spec = ReportSpec(report_type=ReportType.SCENTXP_SESSIONS, period_start=args.start or today - timedelta(days=7),
                          period_end=args.end or today - timedelta(days=1), pods=args.pods,
                          compare_previous=args.compare_previous, formats=["html"])
    except (ValueError, ValidationError) as exc:
        return {"error": f"Invalid period or Pods: {exc}"}
    try:
        data = await collect_sessions(spec, ctx.principal, ctx.mcp, include_previous=args.compare_previous)
    except SessionDataError as exc:
        return {"error": str(exc)}
    a = analyze_sessions(data, spec)
    return {
        "data": {"location": data.location, "period": f"{spec.period_start} to {spec.period_end}", "timezone": a["timezone"],
                 "pods": spec.pods or "all", "kpis": a["kpis"], "previous_period": a["previous"],
                 "comparison": a["comparison"], "by_pod": a["pods"], "funnel": a["funnel"],
                 "top_flavors": a["flavors"][:10], "top_categories": a["categories"][:8], "by_pod_type": a["pod_types"],
                 "busiest_hours": sorted(a["hourly"], key=lambda h: -h["sessions"])[:5],
                 "findings": session_findings(a)},
        "meta": {"source": "computed", "definitions": a["formulas"], "data_quality": [*data.quality_notes, *a["notes"]],
                 "mock_data": data.is_mock, "data_as_of": data.data_as_of},
    }


async def _generate_report(ctx: ToolContext, args: GenerateReportArgs) -> dict[str, Any]:
    from app.reporting.service import create_report
    from app.reporting.spec import ReportSpec, ReportType

    today = datetime.now(UTC).date()
    try:
        spec = ReportSpec(
            report_type=ReportType(args.report_type),
            period_start=args.start or today - timedelta(days=7),
            period_end=args.end or today - timedelta(days=1),
            site_ids=args.site_ids,
            pods=args.pods,
            formats=args.formats,  # type: ignore[arg-type]
            title=args.title,
            charts=args.charts,  # type: ignore[arg-type]
        )
    except (ValueError, ValidationError) as exc:
        return {"error": f"Invalid report specification: {exc}"}
    report = await create_report(ctx.db, ctx.principal, spec, source="chat", conversation_id=ctx.conversation_id)
    info = {"report_id": str(report.id), "title": report.title, "status": report.status,
            "formats": spec.formats, "period": f"{spec.period_start} to {spec.period_end}"}
    ctx.reports.append(info)
    await ctx.emit("report_queued", info)
    return {"data": info, "meta": {"source": "report_engine"}}


async def _report_status(ctx: ToolContext, args: ReportIdArgs) -> dict[str, Any]:
    from app.reporting.service import get_report_for_user

    report = await get_report_for_user(ctx.db, ctx.principal, args.report_id)
    return {"data": {"report_id": str(report.id), "title": report.title, "status": report.status,
                     "progress": report.progress, "message": report.progress_message, "error": report.error}}


async def _report_download(ctx: ToolContext, args: ReportIdArgs) -> dict[str, Any]:
    from app.reporting.service import get_report_for_user

    report = await get_report_for_user(ctx.db, ctx.principal, args.report_id)
    files = [{"file_id": str(f.id), "format": f.format, "filename": f.filename, "size_bytes": f.size_bytes,
              "download_url": f"/api/v1/reports/{report.id}/files/{f.id}/download"} for f in report.files]
    return {"data": {"report_id": str(report.id), "status": report.status, "files": files}}


INTERNAL_TOOLS: dict[str, InternalTool] = {
    t.name: t
    for t in [
        InternalTool("search_support_knowledge", "Search the documented support knowledge base (hybrid search). "
                     "Returns documented issues/resolutions with source references.", SearchKnowledgeArgs,
                     P.KNOWLEDGE_READ, _search_knowledge),
        InternalTool("get_known_issue", "Get a documented known issue (symptoms, causes, resolution) by its id.",
                     KnownIssueArgs, P.KNOWLEDGE_READ, _known_issue),
        InternalTool("get_support_document", "Get a support document by id.", DocumentArgs, P.KNOWLEDGE_READ,
                     _support_document),
        InternalTool("get_report_templates", "List available report types and formats.", NoArgs, P.CHAT_USE,
                     _report_templates),
        InternalTool("calculate_report_metrics", "Calculate authoritative KPIs (availability, MTTR, MTBF, SLA) for a "
                     "period using the analytics engine.", MetricsArgs, P.REPORTS_CREATE, _calculate_metrics),
        InternalTool("calculate_session_metrics", "ScentXP customer session figures for a period and Pods, computed "
                     "by the analytics engine: sessions, scent releases and fire rate, journey funnel, per-Pod table, "
                     "top flavours and categories, busiest hours, comparison with the previous period.",
                     SessionMetricsArgs, P.CMS_READ, _calculate_session_metrics),
        InternalTool("generate_report", "Queue generation of a PDF/Excel/HTML report (report_type scentxp_sessions "
                     "for ScentXP customer sessions, with optional pods).", GenerateReportArgs,
                     P.REPORTS_CREATE, _generate_report),
        InternalTool("get_report_status", "Get the status/progress of a report.", ReportIdArgs, P.CHAT_USE,
                     _report_status),
        InternalTool("get_report_download", "Get download links for a completed report.", ReportIdArgs, P.CHAT_USE,
                     _report_download),
    ]
}


class ToolRegistry:
    def __init__(self, mcp: McpClientProtocol) -> None:
        self.mcp = mcp
        self._mcp_schemas: dict[str, ToolSpec] = {}

    async def load_mcp(self, principal: Principal) -> None:
        if self._mcp_schemas:
            return
        try:
            tools = await self.mcp.list_tools(principal)
        except Exception as exc:
            log.warning("mcp_discovery_failed", error=str(exc)[:200])
            return
        for t in tools:
            if t.name in _LLM_CMS_TOOLS:
                self._mcp_schemas[t.name] = ToolSpec(t.name, t.description[:1000], t.input_schema)

    def permission_for(self, name: str) -> str | None:
        if name in INTERNAL_TOOLS:
            return INTERNAL_TOOLS[name].permission
        return MCP_TOOL_PERMISSIONS.get(name)

    def specs_for(self, capability: str, principal: Principal) -> list[ToolSpec]:
        specs = []
        for name in sorted(CAPABILITY_TOOLS.get(capability, set())):
            perm = self.permission_for(name)
            if perm is None or not principal.has(perm):
                continue
            if name in INTERNAL_TOOLS:
                t = INTERNAL_TOOLS[name]
                schema = t.args_model.model_json_schema()
                schema.pop("title", None)
                specs.append(ToolSpec(name, t.description, schema))
            elif name in self._mcp_schemas:
                specs.append(self._mcp_schemas[name])
        return specs


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, ctx: ToolContext, allowed: set[str]) -> None:
        self.registry = registry
        self.ctx = ctx
        self.allowed = allowed
        self.timeout = get_settings().agent_tool_timeout_seconds

    async def execute(self, call: ToolCall) -> ToolOutcome:
        started = time.perf_counter()
        source = "internal" if call.name in INTERNAL_TOOLS else "mcp"
        status, result = "success", {}
        try:
            if call.name not in self.allowed:
                raise PermissionDeniedError(f"Tool '{call.name}' is not available in this context")
            perm = self.registry.permission_for(call.name)
            if perm is None:
                raise PermissionDeniedError(f"Unknown tool '{call.name}'")
            self.ctx.principal.require(perm)
            if source == "internal":
                tool = INTERNAL_TOOLS[call.name]
                args = tool.args_model.model_validate(call.arguments)
                result = await asyncio.wait_for(tool.handler(self.ctx, args), timeout=self.timeout * 3)
            else:
                spec = self.registry._mcp_schemas.get(call.name)
                if spec is not None:
                    jsonschema.validate(call.arguments, spec.parameters)
                result = await asyncio.wait_for(
                    self.ctx.mcp.call_tool(call.name, call.arguments, self.ctx.principal), timeout=self.timeout
                )
            if "error" in result:
                status = "error"
        except PermissionDeniedError as exc:
            status, result = "denied", {"error": exc.message}
        except (ValidationError, jsonschema.ValidationError) as exc:
            status, result = "invalid", {"error": f"Invalid arguments: {str(exc)[:300]}"}
        except TimeoutError:
            status, result = "timeout", {"error": "Tool timed out"}
        except McpToolError as exc:
            status = "denied" if exc.code == "forbidden" else "error"
            result = {"error": str(exc)[:500], "code": exc.code}
        except AppError as exc:
            status, result = "error", {"error": exc.message}
        except Exception as exc:
            log.exception("tool_failed", tool=call.name)
            status, result = "error", {"error": f"Tool failed: {type(exc).__name__}"}
        latency = (time.perf_counter() - started) * 1000
        outcome = ToolOutcome(call=call, status=status, result=result, latency_ms=latency, source=source)
        TOOL_CALLS.labels(call.name, status).inc()
        TOOL_LATENCY.labels(call.name).observe(latency / 1000)
        self.ctx.db.add(
            ToolExecution(
                request_id=request_id_var.get(),
                agent_execution_id=self.ctx.agent_execution_id,
                user_id=self.ctx.principal.user_id,
                tool_name=call.name[:128],
                tool_source=source,
                arguments=redact_mapping(json.loads(json.dumps(call.arguments, default=str))),
                status=status,
                result_summary=outcome.summary(),
                error=result.get("error") if status != "success" else None,
                latency_ms=latency,
            )
        )
        return outcome
