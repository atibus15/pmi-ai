# AI orchestration (LangGraph) & LLM gateway

## Graph

```
START → classify ─┬─ retrieve ─────────────────────────────┐            (RAG mode: support/general)
                  ├─ agent ⇄ tools ─┬─────────────────────── answer → validate → END   (agentic: operations)
                  │                 └─ diagnostics_knowledge ┘                          (agentic: diagnostics)
                  └─ report_workflow ──────────────────────────┘                        (workflow: report)
```

| Node | Capability | What it does |
|---|---|---|
| `classify` (supervisor) | — | Rule-based fast path; LLM structured classification (`IntentClassification`) only when confidence < 0.75 and a real model is configured. Applies page context (e.g. "this device" → diagnostics) and **downgrades** the capability if the user lacks `cms:diagnose`/`cms:read`. Flags prompt-injection attempts (audited). |
| `retrieve` | Technical support | Hybrid retrieval, relevant chunks only → `sources` event. |
| `agent` | Operations / diagnostics | LLM with the tools allowed for the capability **and** the user's permissions. |
| `tools` | — | `ToolExecutor`: allowlist, permission, JSON-schema validation, timeout, audit row, SSE `tool_start`/`tool_complete`; results returned to the model inside `<untrusted_data>`. |
| `diagnostics_knowledge` | Diagnostics | Extracts error codes from user text and tool results, retrieves the matching documented issues. |
| `report_workflow` | Reporting | Spec extraction (LLM structured output or heuristics) → validation → site authorization → `generate_report` → `report_queued` + `attachment`. |
| `answer` | — | Streams the final answer (`message_delta`) from sources + tool results. Falls back to a deterministic grounded answer if the provider fails. |
| `validate` | — | Strips delimiters, removes invalid `[S#]`, appends sources if uncited, adds disclaimers for unsupported "documented" claims. |

## Limits & resilience

| Setting | Default | Effect |
|---|---|---|
| `AGENT_MAX_ITERATIONS` | 6 | agent↔tools loop bound (+ LangGraph recursion limit) |
| `AGENT_MAX_TOOL_CALLS` | 10 | total tool calls per request |
| `AGENT_TOKEN_BUDGET` | 24000 | stops tool use / switches to fallback answer when exceeded |
| `AGENT_REQUEST_TIMEOUT_SECONDS` | 120 | whole request |
| `AGENT_TOOL_TIMEOUT_SECONDS` | 20 | per tool (internal tools ×3) |
| `LLM_NUM_RETRIES` / `LLM_TIMEOUT_SECONDS` | 2 / 60 | LiteLLM retries/timeouts |

**Cancellation**: `POST /chat/{request_id}/cancel` sets a Redis key (works with several API
workers) and cancels the in-process task; client disconnects also cancel. The partial answer is
stored with status `cancelled`.

**Audit**: every request writes an `agent_executions` row (intent, mode, capability, iterations,
tool calls, tokens, latency, stage trace — no model reasoning), `tool_executions` rows and
`ai_usage_logs` rows (tokens, latency, cost when known).

## LLM gateway

`app/ai/gateway.py` wraps **LiteLLM** (`acompletion`) with streaming (`stream_chunk_builder` to
rebuild tool calls), tool calling, structured output (JSON schema when the model supports it,
otherwise schema-in-prompt + validation), usage/cost tracking and Prometheus metrics.

| Provider | `LLM_PROVIDER` | Model example | Notes |
|---|---|---|---|
| OpenAI | `openai` | `gpt-4.1-mini` | `LLM_API_KEY` or `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `claude-sonnet-5-5` | |
| Google Gemini | `gemini` | `gemini-2.5-flash` | |
| Ollama | `ollama` | `llama3.1:8b` | `LLM_BASE_URL=http://ollama:11434` (`--profile ollama`) |
| OpenAI-compatible (vLLM, LM Studio, TGI) | `openai_compatible` | served model name | `LLM_BASE_URL=http://host:port/v1` |
| Mock | `mock` | `mock-deterministic-1` | dev/test only |

Providers can also be managed in **Admin → AI providers**; the enabled default row overrides the
environment. API keys are referenced by env var name (allowed prefixes `LLM_`, `OPENAI_`,
`ANTHROPIC_`, `GEMINI_`, `GOOGLE_`, `OLLAMA_`). **Cross-provider fallback is off by default**
(`LLM_FALLBACK_ENABLED=false`).

## Mock LLM

`app/ai/mock.py` implements the same interface deterministically: rule-based classification and
report-spec extraction, keyword tool planning restricted to the tools offered, grounded answers
composed **only** from retrieved sources and tool results (never invented procedures), streaming in
word chunks and synthetic token usage. It is what the dev stack and the tests use.
