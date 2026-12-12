# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/ai/gateway.py)
#   Purpose   : LiteLLM-based LLM gateway (OpenAI, Anthropic, Gemini, Ollama, OpenAI-compatible):
#               streaming, tool calling, structured output, usage/cost, optional fallback;
#               provider resolution from DB or env.
#   Data flow : DF-2, DF-6
#   Input     : LLMMessages, tools, schema
#   Output    : LLMResponse (+ streamed deltas)
#   Used by   : agents/orchestrator.py, reporting/service.py, api/v1/admin.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""LLM gateway built on LiteLLM.

Supports OpenAI, Anthropic, Google Gemini, Ollama and OpenAI-compatible local inference servers with
streaming, tool calling, structured output and usage tracking. A deterministic mock implementation
(``app.ai.mock``) is used when ``LLM_PROVIDER=mock`` (development / tests only).

Cross-provider fallback is disabled by default so confidential prompts never silently move to
another vendor.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.types import (
    LLMMessage,
    LLMResponse,
    StreamCallback,
    ToolCall,
    ToolSpec,
    Usage,
    UsageRecord,
    UsageRecorder,
)
from app.core.config import get_settings
from app.core.errors import UpstreamError
from app.core.logging import get_logger
from app.core.metrics import LLM_LATENCY, LLM_TOKENS

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)

API_KEY_ENV_RE = re.compile(r"^(LLM_|OPENAI_|ANTHROPIC_|GEMINI_|GOOGLE_|OLLAMA_)[A-Z0-9_]{0,60}$")
LITELLM_PREFIX = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "gemini",
    "ollama": "ollama_chat",
    "openai_compatible": "openai",
}


@dataclass
class ProviderConfig:
    provider: str
    model: str
    api_key: str | None = None
    base_url: str | None = None
    temperature: float = 0.1
    max_tokens: int = 1500
    timeout: float = 60.0
    num_retries: int = 2

    @property
    def litellm_model(self) -> str:
        prefix = LITELLM_PREFIX.get(self.provider)
        if not prefix:
            raise ValueError(f"Unsupported provider {self.provider}")
        return self.model if self.model.startswith(prefix + "/") else f"{prefix}/{self.model}"


class LLMClient(Protocol):
    provider: str
    model: str

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        purpose: str,
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        stream_cb: StreamCallback | None = None,
        max_tokens: int | None = None,
        hints: dict[str, Any] | None = None,
    ) -> LLMResponse: ...


def resolve_api_key(env_var: str | None) -> str | None:
    if not env_var:
        return None
    if not API_KEY_ENV_RE.match(env_var):
        raise ValueError("API key env var name is not on the allowlist (LLM_*, OPENAI_*, ANTHROPIC_*, GEMINI_*, ...)")
    return os.environ.get(env_var)


def extract_json(text: str) -> Any:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        raise ValueError("no JSON found")
    return json.loads(text[start : max(text.rfind("}"), text.rfind("]")) + 1])


class LiteLLMClient:
    def __init__(self, config: ProviderConfig, fallback: ProviderConfig | None = None, recorder: UsageRecorder | None = None):
        self.config = config
        self.fallback = fallback
        self.recorder = recorder or UsageRecorder()
        self.provider = config.provider
        self.model = config.model

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        purpose: str,
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        stream_cb: StreamCallback | None = None,
        max_tokens: int | None = None,
        hints: dict[str, Any] | None = None,
    ) -> LLMResponse:
        try:
            return await self._complete(self.config, messages, purpose, tools, response_schema, stream_cb, max_tokens)
        except UpstreamError:
            if self.fallback is None:
                raise
            log.warning("llm_fallback", primary=self.config.provider, fallback=self.fallback.provider)
            return await self._complete(self.fallback, messages, purpose, tools, response_schema, stream_cb, max_tokens)

    async def _complete(
        self,
        cfg: ProviderConfig,
        messages: list[LLMMessage],
        purpose: str,
        tools: list[ToolSpec] | None,
        response_schema: type[BaseModel] | None,
        stream_cb: StreamCallback | None,
        max_tokens: int | None,
    ) -> LLMResponse:
        import litellm

        litellm.drop_params = True
        litellm.telemetry = False
        payload_messages = [m.to_openai() for m in messages]
        kwargs: dict[str, Any] = {
            "model": cfg.litellm_model,
            "messages": payload_messages,
            "temperature": cfg.temperature,
            "max_tokens": max_tokens or cfg.max_tokens,
            "timeout": cfg.timeout,
            "num_retries": cfg.num_retries,
        }
        if cfg.api_key:
            kwargs["api_key"] = cfg.api_key
        if cfg.base_url:
            kwargs["api_base"] = cfg.base_url
        if tools:
            kwargs["tools"] = [t.to_openai() for t in tools]
            kwargs["tool_choice"] = "auto"
        if response_schema is not None:
            schema = response_schema.model_json_schema()
            try:
                supports = litellm.supports_response_schema(model=cfg.litellm_model)
            except Exception:
                supports = False
            if supports:
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": response_schema.__name__, "schema": schema, "strict": False},
                }
            else:
                payload_messages.append(
                    {
                        "role": "system",
                        "content": "Respond ONLY with a JSON object matching this JSON schema:\n" + json.dumps(schema),
                    }
                )

        started = time.perf_counter()
        try:
            if stream_cb is not None:
                kwargs["stream"] = True
                kwargs["stream_options"] = {"include_usage": True}
                chunks = []
                stream = await litellm.acompletion(**kwargs)
                async for chunk in stream:
                    chunks.append(chunk)
                    delta = chunk.choices[0].delta if chunk.choices else None
                    if delta is not None and getattr(delta, "content", None):
                        await stream_cb(delta.content)
                response: Any = litellm.stream_chunk_builder(chunks, messages=payload_messages)
            else:
                response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            latency = (time.perf_counter() - started) * 1000
            self.recorder.add(
                UsageRecord(cfg.provider, cfg.model, purpose, Usage(), latency, status="error", error=type(exc).__name__)
            )
            log.error("llm_error", provider=cfg.provider, model=cfg.model, error=str(exc)[:500])
            raise UpstreamError(f"LLM provider error ({cfg.provider}): {type(exc).__name__}") from exc

        latency = (time.perf_counter() - started) * 1000
        choice = response.choices[0]
        msg = choice.message
        usage_obj = getattr(response, "usage", None)
        usage = Usage(
            prompt_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage_obj, "completion_tokens", 0) or 0),
        )
        tool_calls = []
        for tc in getattr(msg, "tool_calls", None) or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_invalid_json": tc.function.arguments}
            tool_calls.append(ToolCall(id=tc.id or ToolCall.new(tc.function.name, {}).id, name=tc.function.name, arguments=args))
        cost = None
        try:
            cost = float(litellm.completion_cost(completion_response=response))
        except Exception:
            cost = None
        self.recorder.add(UsageRecord(cfg.provider, cfg.model, purpose, usage, latency, cost_usd=cost))
        LLM_TOKENS.labels(cfg.provider, cfg.model, "prompt").inc(usage.prompt_tokens)
        LLM_TOKENS.labels(cfg.provider, cfg.model, "completion").inc(usage.completion_tokens)
        LLM_LATENCY.labels(cfg.provider, cfg.model).observe(latency / 1000)
        content = msg.content or ""
        parsed = None
        if response_schema is not None:
            try:
                parsed = response_schema.model_validate(extract_json(content))
            except (ValueError, ValidationError) as exc:
                log.warning("structured_output_invalid", purpose=purpose, error=str(exc)[:200])
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            provider=cfg.provider,
            model=cfg.model,
            finish_reason=getattr(choice, "finish_reason", None),
            latency_ms=latency,
            parsed=parsed,
        )


def provider_from_settings() -> ProviderConfig:
    s = get_settings()
    return ProviderConfig(
        provider=s.llm_provider,
        model=s.llm_model,
        api_key=s.llm_api_key,
        base_url=s.llm_base_url,
        temperature=s.llm_temperature,
        max_tokens=s.llm_max_tokens,
        timeout=s.llm_timeout_seconds,
        num_retries=s.llm_num_retries,
    )


async def build_llm_client(db: Any = None, recorder: UsageRecorder | None = None) -> LLMClient:
    """Resolve the active provider: the default enabled provider row in the DB, else environment settings."""
    s = get_settings()
    cfg = provider_from_settings()
    if db is not None:
        from sqlalchemy import select

        from app.models import AiProvider

        row = (
            await db.execute(select(AiProvider).where(AiProvider.is_default.is_(True), AiProvider.is_enabled.is_(True)))
        ).scalars().first()
        if row is not None:
            cfg = ProviderConfig(
                provider=row.provider,
                model=row.model,
                api_key=resolve_api_key(row.api_key_env_var) if row.api_key_env_var else s.llm_api_key,
                base_url=row.base_url,
                temperature=row.temperature,
                max_tokens=row.max_tokens,
                timeout=s.llm_timeout_seconds,
                num_retries=s.llm_num_retries,
            )
    recorder = recorder or UsageRecorder()
    if cfg.provider == "mock":
        if not s.mock_allowed():
            raise UpstreamError("Mock LLM is disabled (ALLOW_MOCK_SERVICES=false or production)")
        from app.ai.mock import MockLLM

        return MockLLM(recorder=recorder)
    fallback = None
    if s.llm_fallback_enabled and s.llm_fallback_provider and s.llm_fallback_model:
        fallback = ProviderConfig(provider=s.llm_fallback_provider, model=s.llm_fallback_model, timeout=s.llm_timeout_seconds)
    return LiteLLMClient(cfg, fallback=fallback, recorder=recorder)


async def structured(
    client: LLMClient, messages: list[LLMMessage], schema: type[T], *, purpose: str, hints: dict[str, Any] | None = None
) -> T | None:
    resp = await client.complete(messages, purpose=purpose, response_schema=schema, hints=hints)
    if isinstance(resp.parsed, schema):
        return resp.parsed
    try:
        return schema.model_validate(extract_json(resp.content))
    except (ValueError, ValidationError):
        return None
