# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/core/config.py)
#   Purpose   : Typed environment configuration (pydantic-settings) and the production safety
#               validator that refuses insecure secrets or mock services.
#   Data flow : DF-0 (affects every flow)
#   Input     : environment variables / .env
#   Output    : Settings object via get_settings()
#   Used by   : every backend module
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Application configuration.

All configuration is environment based. In production the settings object refuses to load
when insecure defaults or mock services are configured.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

INSECURE_SECRET_MARKERS = ("change-me", "changeme", "dev-", "insecure", "example", "secret")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- general -----------------------------------------------------------------------
    environment: Literal["development", "test", "production"] = "development"
    app_name: str = "PMIJ AI Support & Report Generator"
    log_level: str = "INFO"
    log_json: bool = True
    public_base_url: str = "http://localhost:8080"

    # Explicit opt-in switch for any mock service. Production refuses it.
    allow_mock_services: bool = False
    enable_dev_auth: bool = False

    # --- database / cache ----------------------------------------------------------------
    database_url: str = "postgresql+asyncpg://pmij:pmij@postgres:5432/pmij"
    database_pool_size: int = 10
    redis_url: str = "redis://redis:6379/0"
    celery_broker_url: str = "redis://redis:6379/1"
    celery_result_backend: str = "redis://redis:6379/2"

    # --- security ------------------------------------------------------------------------
    jwt_secret: str = "dev-change-me-jwt-secret-please-rotate-000000"
    jwt_issuer: str = "pmij-ai"
    jwt_audience: str = "pmij-ai"
    access_token_ttl_seconds: int = 3600
    # Rails user assertions
    rails_assertion_secret: str = "dev-change-me-rails-assertion-secret-0000000"
    rails_assertion_issuer: str = "pmij-rails-cms"
    rails_assertion_max_ttl_seconds: int = 300
    # Service-to-service (backend <-> mcp-server)
    mcp_service_token: str = "dev-change-me-mcp-service-token-000000000000"
    mcp_user_assertion_secret: str = "dev-change-me-mcp-user-assertion-secret-0000"
    internal_api_token: str = "dev-change-me-internal-api-token-000000000000"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:8080"])
    rate_limit_per_minute: int = 60
    rate_limit_chat_per_minute: int = 20
    max_upload_bytes: int = 5 * 1024 * 1024
    max_upload_files: int = 20
    bootstrap_admin_email: str = "admin@pmij.local"
    bootstrap_admin_password: str = "dev-change-me-Admin123!"

    # --- object storage ------------------------------------------------------------------
    s3_endpoint_url: str | None = "http://minio:9000"
    s3_region: str = "us-east-1"
    s3_access_key: str = "pmij-minio"
    s3_secret_key: str = "dev-change-me-minio-secret"
    s3_bucket_reports: str = "pmij-reports"
    s3_bucket_documents: str = "pmij-documents"

    # --- LLM -----------------------------------------------------------------------------
    llm_provider: Literal["mock", "openai", "anthropic", "gemini", "ollama", "openai_compatible"] = "mock"
    llm_model: str = "mock-deterministic-1"
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1500
    llm_timeout_seconds: float = 60.0
    llm_num_retries: int = 2
    # Cross-provider fallback is disabled by default to protect confidential information.
    llm_fallback_enabled: bool = False
    llm_fallback_provider: str | None = None
    llm_fallback_model: str | None = None

    # --- agent limits --------------------------------------------------------------------
    agent_max_iterations: int = 6
    agent_max_tool_calls: int = 10
    agent_token_budget: int = 24000
    agent_request_timeout_seconds: float = 120.0
    agent_tool_timeout_seconds: float = 20.0
    conversation_history_messages: int = 12

    # --- embeddings / RAG ----------------------------------------------------------------
    embedding_provider: Literal["sentence_transformers", "hash"] = "sentence_transformers"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dimension: int = 1024
    embedding_device: str = "cpu"
    embedding_batch_size: int = 16
    model_cache_dir: str = "/models"
    reranker_enabled: bool = False
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    rag_top_k: int = 6
    rag_candidate_k: int = 30
    rag_rrf_k: int = 60
    rag_min_score: float = 0.0
    # Cosine similarity needed to cite a chunk on embeddings alone (None = per-provider default).
    rag_min_similarity: float | None = None

    # --- MCP -----------------------------------------------------------------------------
    mcp_server_url: str = "http://mcp-server:8001/mcp"
    mcp_timeout_seconds: float = 20.0
    # KNX control MCP service (Pod actions behind confirmation buttons). Disabled by default.
    knx_mcp_enabled: bool = False
    knx_mcp_url: str = "http://knx-mcp:8002/mcp"
    knx_mcp_service_token: str = "dev-change-me-knx-mcp-service-token-00000000"
    pod_action_rate_limit_per_minute: int = 20  # per user; volume buttons are pressed once per step

    # --- tmsupport (LINE/Telegram support tickets, app/tmsupport) ----------------------------
    # Clients open translated (JA<->EN) tickets over Telegram/LINE; staff answer in the bots or in the
    # dashboard's Support desk. Telegram is long-polled and the outbox delivered by the api process;
    # LINE calls POST /webhooks/line. Disabled by default.
    tmsupport_enabled: bool = False
    tmsupport_telegram_bot_token: str | None = None
    # Bot-side admins (comma separated): Telegram numeric ids / LINE U... ids. Always admins, never removable.
    tmsupport_telegram_admin_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    tmsupport_line_channel_access_token: str | None = None
    tmsupport_line_channel_secret: str | None = None
    tmsupport_line_admin_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Public HTTPS base URL LINE fetches attachments from (/webhooks/line/media/...); default PUBLIC_BASE_URL.
    tmsupport_public_base_url: str | None = None
    # Translation and transcription call OpenAI directly with OPENAI_API_KEY (see tmsupport_openai_key).
    openai_api_key: str | None = None
    tmsupport_openai_base_url: str = "https://api.openai.com/v1"
    tmsupport_translation_model: str = "gpt-4o-mini"
    tmsupport_transcription_model: str = "gpt-4o-mini-transcribe"
    tmsupport_transcription_fallback_model: str = "gpt-4o-transcribe"
    # Automatic incident guidance is sent only at or above this confidence.
    tmsupport_min_confidence: float = 0.55
    tmsupport_max_media_bytes: int = 20 * 1024 * 1024
    tmsupport_webhook_rate_limit_per_minute: int = 600

    # --- reports -------------------------------------------------------------------------
    report_retention_days: int = 90
    conversation_retention_days: int = 365
    audit_retention_days: int = 730
    report_default_sla_target: float = 99.0
    report_max_period_days: int = 366
    # ScentXP session reports: days, hours and the report period are in this time zone. The CMS sends
    # session times with a +08:00 offset; set it to the stores' real zone (Japan: Asia/Tokyo).
    scentxp_timezone: str = "Asia/Tokyo"
    # The CMS does not send a location per session yet; all sessions belong to this location (site).
    scentxp_location: str = "PMI-GINZA"

    @field_validator("tmsupport_telegram_admin_ids", "tmsupport_line_admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @property
    def tmsupport_openai_key(self) -> str | None:
        return self.openai_api_key or None

    @property
    def tmsupport_media_base_url(self) -> str:
        return (self.tmsupport_public_base_url or self.public_base_url).rstrip("/")

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("["):
                import json

                return json.loads(value)
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def sync_database_url(self) -> str:
        return self.database_url.replace("+asyncpg", "+psycopg")

    @model_validator(mode="after")
    def _validate_production(self) -> Settings:
        if not self.is_production:
            return self
        problems: list[str] = []
        secrets = {
            "JWT_SECRET": self.jwt_secret,
            "RAILS_ASSERTION_SECRET": self.rails_assertion_secret,
            "MCP_SERVICE_TOKEN": self.mcp_service_token,
            "MCP_USER_ASSERTION_SECRET": self.mcp_user_assertion_secret,
            "INTERNAL_API_TOKEN": self.internal_api_token,
            "S3_SECRET_KEY": self.s3_secret_key,
            "BOOTSTRAP_ADMIN_PASSWORD": self.bootstrap_admin_password,
        }
        for name, value in secrets.items():
            lowered = value.lower()
            if len(value) < 32 and name != "BOOTSTRAP_ADMIN_PASSWORD":
                problems.append(f"{name} must be at least 32 characters")
            if any(marker in lowered for marker in INSECURE_SECRET_MARKERS):
                problems.append(f"{name} contains an insecure default marker")
        if self.allow_mock_services:
            problems.append("ALLOW_MOCK_SERVICES must be false")
        if self.enable_dev_auth:
            problems.append("ENABLE_DEV_AUTH must be false")
        if self.llm_provider == "mock":
            problems.append("LLM_PROVIDER=mock is not allowed")
        if self.embedding_provider == "hash":
            problems.append("EMBEDDING_PROVIDER=hash (mock embeddings) is not allowed")
        if "*" in self.cors_allowed_origins:
            problems.append("CORS_ALLOWED_ORIGINS must not contain '*'")
        if "mock-cms" in self.mcp_server_url:
            problems.append("MCP_SERVER_URL must not point to the mock CMS")
        if self.knx_mcp_enabled:
            token = self.knx_mcp_service_token
            if len(token) < 32:
                problems.append("KNX_MCP_SERVICE_TOKEN must be at least 32 characters")
            if any(marker in token.lower() for marker in INSECURE_SECRET_MARKERS):
                problems.append("KNX_MCP_SERVICE_TOKEN contains an insecure default marker")
        if self.tmsupport_enabled:
            if not self.tmsupport_telegram_bot_token and not self.tmsupport_line_channel_access_token:
                problems.append("TMSUPPORT_ENABLED needs TMSUPPORT_TELEGRAM_BOT_TOKEN and/or TMSUPPORT_LINE_CHANNEL_ACCESS_TOKEN")
            if not self.tmsupport_openai_key:
                problems.append("TMSUPPORT_ENABLED needs OPENAI_API_KEY for translation")
            if self.tmsupport_line_channel_access_token:
                if not self.tmsupport_line_channel_secret:
                    problems.append("TMSUPPORT_LINE_CHANNEL_SECRET is required to verify LINE webhooks")
                if not self.tmsupport_media_base_url.startswith("https://"):
                    problems.append("TMSUPPORT_PUBLIC_BASE_URL (or PUBLIC_BASE_URL) must be https:// for LINE media")
        if problems:
            raise ValueError("Insecure production configuration: " + "; ".join(problems))
        return self

    def mock_allowed(self) -> bool:
        return self.allow_mock_services and not self.is_production


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if not settings.is_production:
        uses_mock = settings.llm_provider == "mock" or settings.embedding_provider == "hash"
        if uses_mock and not settings.allow_mock_services:
            raise ValueError(
                "Mock LLM or hash embeddings are configured but ALLOW_MOCK_SERVICES is not enabled. "
                "Set ALLOW_MOCK_SERVICES=true explicitly for development."
            )
    return settings
