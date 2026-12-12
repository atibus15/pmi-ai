# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/pmij_mcp/adapter.py)
#   Purpose   : Read-only CMS HTTP adapter: mapped operations only, host allowlist, safe path
#               params, no redirects, retries, pagination and field normalisation.
#   Data flow : DF-3 (CMS access step)
#   Input     : operation + canonical params
#   Output    : normalised CmsResult
#   Used by   : pmij_mcp/server.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Configurable, read-only CMS HTTP adapter.

* Only operations declared in the mapping can be called (no arbitrary URLs).
* The host must be on the allowlist (env ``CMS_ALLOWED_HOSTS`` is authoritative).
* Path parameters are validated and URL-encoded; redirects are not followed.
* Transient failures are retried with exponential backoff.
* Responses are normalized into the PMIJ canonical schema via field mappings.
"""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from pmij_mcp.cms_config import CmsConfig, EndpointConfig, effective_allowed_hosts

_PARAM_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")


class CmsError(Exception):
    code = "cms_error"


class CmsNotFoundError(CmsError):
    code = "not_found"


class CmsAuthError(CmsError):
    code = "cms_auth_error"


class CmsForbiddenHostError(CmsError):
    code = "host_not_allowed"


@dataclass
class CmsResult:
    data: Any
    pages_fetched: int = 1
    truncated: bool = False
    is_mock: bool = False


def get_path(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def map_entity(raw: Any, mapping: dict[str, str] | None) -> Any:
    if not mapping or not isinstance(raw, dict):
        return raw
    return {canonical: get_path(raw, source) for canonical, source in mapping.items()}


class CmsAdapter:
    def __init__(self, config: CmsConfig, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client
        self._validate_host()

    def _validate_host(self) -> None:
        host = (urlparse(self.config.connection.base_url).hostname or "").lower()
        allowed = effective_allowed_hosts(self.config)
        if host not in allowed:
            raise CmsForbiddenHostError(f"CMS host '{host}' is not in the approved host list")

    def _headers(self) -> dict[str, str]:
        auth = self.config.connection.auth
        headers = {"Accept": "application/json", "User-Agent": "pmij-mcp-server/1.0"}
        secret = os.environ.get(auth.secret_env, "") if auth.secret_env else ""
        if auth.type == "api_key":
            headers[auth.header] = secret
        elif auth.type == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif auth.type == "basic":
            import base64

            user = os.environ.get(auth.username_env, "") if auth.username_env else ""
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode()
        return headers

    def _auth_params(self) -> dict[str, str]:
        """Query-string credential (``auth.type: query``), added only at request time.

        The key is never part of a URL we store, return or put in an error message, and the httpx
        request logger is silenced in server.py so it does not reach the logs either.
        """
        auth = self.config.connection.auth
        if auth.type != "query":
            return {}
        return {auth.param: os.environ.get(auth.secret_env, "") if auth.secret_env else ""}

    def _endpoint(self, operation: str) -> EndpointConfig:
        ep = self.config.endpoints.get(operation)
        if ep is None:
            raise CmsError(f"Operation '{operation}' is not mapped for this CMS")
        return ep

    def supports_param(self, operation: str, canonical: str) -> bool:
        ep = self.config.endpoints.get(operation)
        return bool(ep and canonical in ep.query)

    def _url(self, ep: EndpointConfig, path_params: dict[str, str]) -> str:
        values = {}
        for key, value in path_params.items():
            sval = str(value)
            if not _PARAM_VALUE_RE.match(sval):
                raise CmsError(f"Invalid identifier for {key}")
            values[key] = quote(sval, safe="")
        try:
            path = ep.path.format(**values)
        except KeyError as exc:
            raise CmsError(f"Missing path parameter {exc}") from exc
        return self.config.connection.base_url + path

    def _query(self, ep: EndpointConfig, params: dict[str, Any]) -> dict[str, Any]:
        query: dict[str, Any] = {}
        for canonical, value in params.items():
            if value is None:
                continue
            target = ep.query.get(canonical)
            if target is None:
                continue  # unmapped parameters are dropped rather than forwarded blindly
            if isinstance(value, (list, tuple, set)):
                value = ",".join(str(v) for v in value)
            query[target] = value
        return query

    async def _request(self, url: str, query: dict[str, Any]) -> dict[str, Any]:
        conn = self.config.connection
        client = self._client or httpx.AsyncClient(timeout=conn.timeout_seconds, follow_redirects=False)
        attempt = 0
        try:
            while True:
                attempt += 1
                try:
                    resp = await client.get(url, params={**query, **self._auth_params()}, headers=self._headers())
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt > conn.max_retries:
                        raise CmsError(f"CMS unreachable: {type(exc).__name__}") from exc
                    await asyncio.sleep(min(0.25 * 2**attempt, 4))
                    continue
                if resp.status_code in (502, 503, 504, 429) and attempt <= conn.max_retries:
                    await asyncio.sleep(min(0.25 * 2**attempt, 4))
                    continue
                if resp.status_code == 404:
                    raise CmsNotFoundError("Resource not found in CMS")
                if resp.status_code in (401, 403):
                    raise CmsAuthError("CMS rejected the service credentials")
                if 300 <= resp.status_code < 400:
                    raise CmsError("CMS redirects are not followed")
                if resp.status_code >= 400:
                    raise CmsError(f"CMS error HTTP {resp.status_code}")
                try:
                    body = resp.json()
                except ValueError as exc:
                    raise CmsError("CMS returned invalid JSON") from exc
                if resp.headers.get("X-PMIJ-Mock-Data") == "true" and isinstance(body, dict):
                    body.setdefault("_mock", True)
                return body if isinstance(body, dict) else {"data": body}
        finally:
            if self._client is None:
                await client.aclose()

    async def call(
        self,
        operation: str,
        *,
        path_params: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        fetch_all: bool = False,
        limit: int | None = None,
    ) -> CmsResult:
        ep = self._endpoint(operation)
        url = self._url(ep, path_params or {})
        query = self._query(ep, params or {})
        mapping = self.config.fields.get(ep.entity or "")
        pag = self.config.pagination
        conn = self.config.connection

        if not ep.paginated:
            body = await self._request(url, query)
            raw = get_path(body, ep.items_path)
            is_mock = bool(body.get("_mock")) or conn.is_mock
            if isinstance(raw, list):
                data: Any = [map_entity(r, mapping) for r in raw]
                if limit is not None:
                    data = data[:limit]
            else:
                data = map_entity(raw, mapping)
            return CmsResult(data=data, is_mock=is_mock)

        items: list[Any] = []
        page, pages, truncated, is_mock = 1, 0, False, conn.is_mock
        per_page = conn.page_size
        while True:
            q = {**query, pag.page_param: page, pag.per_page_param: per_page}
            body = await self._request(url, q)
            pages += 1
            is_mock = is_mock or bool(body.get("_mock"))
            raw = get_path(body, ep.items_path) or []
            items.extend(map_entity(r, mapping) for r in raw)
            total_pages = get_path(body, pag.total_pages_path) if pag.total_pages_path else None
            if limit is not None and len(items) >= limit:
                truncated = bool(total_pages and page < int(total_pages)) or len(items) > limit
                items = items[:limit]
                break
            if not fetch_all or not raw or (total_pages is not None and page >= int(total_pages)):
                break
            if pages >= conn.max_pages:
                truncated = True
                break
            page += 1
        return CmsResult(data=items, pages_fetched=pages, truncated=truncated, is_mock=is_mock)
