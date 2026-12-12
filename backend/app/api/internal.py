# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/internal.py)
#   Purpose   : Internal endpoint serving the dashboard-managed CMS mapping to the MCP server
#               (internal token; not routed by NGINX).
#   Data flow : DF-8 -> DF-3
#   Input     : X-Internal-Token
#   Output    : CMS config in MCP mapping format
#   Used by   : mcp-server ConfigProvider
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Internal service-to-service endpoints (not routed by NGINX)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import DB, require_internal_token
from app.models import CmsConnection

router = APIRouter(prefix="/internal/v1", tags=["internal"], dependencies=[Depends(require_internal_token)], include_in_schema=False)


@router.get("/cms-config")
async def cms_config(db: DB) -> dict[str, Any]:
    """Active CMS connection managed in the admin dashboard, in the MCP server's mapping format."""
    conn = (await db.execute(select(CmsConnection).where(CmsConnection.is_active.is_(True)))).scalars().first()
    if conn is None or not conn.endpoints:
        return {"config": None}
    return {
        "config": {
            "connection": {
                "name": conn.name, "base_url": conn.base_url, "is_mock": conn.is_mock,
                "auth": {"type": conn.auth_type, "header": conn.auth_header, "secret_env": conn.secret_env_var},
                "timeout_seconds": conn.timeout_seconds, "max_retries": conn.max_retries, "page_size": conn.page_size,
                "max_pages": conn.max_pages, "allowed_hosts": conn.allowed_hosts,
            },
            "endpoints": {
                e.operation: {"path": e.path, "items_path": e.items_path, "entity": e.entity, "paginated": e.paginated,
                              "query": e.query_params}
                for e in conn.endpoints
            },
            "fields": conn.field_mappings,
        }
    }
