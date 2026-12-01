"""CMS connection configuration: typed model, YAML loading and backend override."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

OPERATIONS = (
    "list_devices",
    "get_device",
    "get_device_status",
    "get_device_logs",
    "get_device_metrics",
    "get_offline_devices",
    "list_sites",
    "get_site",
    "list_incidents",
    "get_incident",
    "get_incident_statistics",
    "get_system_health",
    "get_availability_metrics",
    "get_historical_metrics",
)

_PATH_RE = re.compile(r"^/[A-Za-z0-9_\-./{}]*$")


class AuthConfig(BaseModel):
    type: Literal["none", "api_key", "bearer", "basic"] = "none"
    header: str = "X-API-Key"
    secret_env: str | None = None
    username_env: str | None = None

    @field_validator("secret_env", "username_env")
    @classmethod
    def _env_prefix(cls, v: str | None) -> str | None:
        # Only CMS_* variables may be referenced so a config override cannot exfiltrate other secrets.
        if v is not None and not re.fullmatch(r"CMS_[A-Z0-9_]{1,60}", v):
            raise ValueError("secret env var names must match CMS_[A-Z0-9_]+")
        return v

    @field_validator("header")
    @classmethod
    def _header(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9\-]{1,64}", v):
            raise ValueError("invalid header name")
        return v


class ConnectionConfig(BaseModel):
    name: str = "cms"
    base_url: str
    is_mock: bool = False
    auth: AuthConfig = Field(default_factory=AuthConfig)
    timeout_seconds: float = Field(15.0, gt=0, le=120)
    max_retries: int = Field(2, ge=0, le=5)
    page_size: int = Field(100, ge=1, le=1000)
    max_pages: int = Field(20, ge=1, le=200)
    allowed_hosts: list[str] = Field(default_factory=list)

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        parsed = urlparse(v)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be an absolute http(s) URL")
        if parsed.username or parsed.password:
            raise ValueError("credentials must not be embedded in base_url")
        return v.rstrip("/")


class PaginationConfig(BaseModel):
    page_param: str = "page"
    per_page_param: str = "per_page"
    total_pages_path: str | None = "meta.total_pages"


class EndpointConfig(BaseModel):
    method: Literal["GET"] = "GET"  # read-only by design
    path: str
    items_path: str | None = None
    entity: str | None = None
    paginated: bool = False
    query: dict[str, str] = Field(default_factory=dict)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not _PATH_RE.match(v) or ".." in v or "//" in v:
            raise ValueError(f"invalid endpoint path: {v}")
        return v


class CmsConfig(BaseModel):
    connection: ConnectionConfig
    pagination: PaginationConfig = Field(default_factory=PaginationConfig)
    endpoints: dict[str, EndpointConfig]
    fields: dict[str, dict[str, str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _ops(self) -> CmsConfig:
        unknown = set(self.endpoints) - set(OPERATIONS)
        if unknown:
            raise ValueError(f"unknown operations: {sorted(unknown)}")
        return self


def env_allowed_hosts() -> set[str]:
    raw = os.environ.get("CMS_ALLOWED_HOSTS", "")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def effective_allowed_hosts(cfg: CmsConfig) -> set[str]:
    """The env allowlist is authoritative; the config may only narrow it."""
    env_hosts = env_allowed_hosts()
    cfg_hosts = {h.lower() for h in cfg.connection.allowed_hosts}
    if not env_hosts:
        return set()
    return env_hosts & cfg_hosts if cfg_hosts else env_hosts


def load_yaml_config(path: str | Path) -> CmsConfig:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    base = os.environ.get("CMS_BASE_URL")
    if base:
        data.setdefault("connection", {})["base_url"] = base
    return CmsConfig.model_validate(data)


class ConfigProvider:
    """Loads the YAML default and, when configured, an override managed in the admin dashboard."""

    def __init__(self, yaml_path: str, backend_url: str | None, internal_token: str | None, ttl: float = 60.0):
        self._yaml_path = yaml_path
        self._backend_url = backend_url
        self._internal_token = internal_token
        self._ttl = ttl
        self._cached: CmsConfig | None = None
        self._cached_at = 0.0
        self.source = "yaml"

    async def get(self) -> CmsConfig:
        if self._cached and time.monotonic() - self._cached_at < self._ttl:
            return self._cached
        cfg = load_yaml_config(self._yaml_path)
        self.source = "yaml"
        if self._backend_url and self._internal_token:
            override = await self._fetch_override()
            if override is not None:
                cfg, self.source = override, "admin"
        self._cached, self._cached_at = cfg, time.monotonic()
        return cfg

    def invalidate(self) -> None:
        self._cached = None

    async def _fetch_override(self) -> CmsConfig | None:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"{self._backend_url.rstrip('/')}/internal/v1/cms-config",
                    headers={"X-Internal-Token": self._internal_token or ""},
                )
            if resp.status_code != 200:
                return None
            payload: dict[str, Any] | None = resp.json().get("config")
            return CmsConfig.model_validate(payload) if payload else None
        except Exception:
            return None
