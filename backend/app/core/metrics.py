"""Prometheus metrics."""

from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter("pmij_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram("pmij_http_request_seconds", "HTTP request latency", ["method", "route"])
LLM_TOKENS = Counter("pmij_llm_tokens_total", "LLM tokens", ["provider", "model", "kind"])
LLM_LATENCY = Histogram("pmij_llm_request_seconds", "LLM call latency", ["provider", "model"])
TOOL_CALLS = Counter("pmij_tool_calls_total", "Agent tool calls", ["tool", "status"])
TOOL_LATENCY = Histogram("pmij_tool_call_seconds", "Agent tool latency", ["tool"])
RAG_QUERIES = Counter("pmij_rag_queries_total", "RAG retrievals", ["mode"])
REPORTS = Counter("pmij_reports_total", "Reports generated", ["status"])
