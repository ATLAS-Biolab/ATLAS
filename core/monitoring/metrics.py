"""Prometheus metrics registry for Atlas runtime signals."""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "atlas_http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status"],
)
HTTP_LATENCY = Histogram(
    "atlas_http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
TOOL_CALLS = Counter(
    "atlas_tool_calls_total",
    "Tool invocations",
    ["tool", "outcome"],
)
TOOL_LATENCY = Histogram(
    "atlas_tool_call_duration_seconds",
    "Tool call latency",
    ["tool"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1.0, 5.0, 30.0),
)
MCP_TOOL_CALLS = Counter(
    "atlas_mcp_tool_calls_total",
    "External MCP tools/call invocations",
    # outcome: ok | is_error (server-side) | <McpClientError code>
    ["slug", "outcome"],
)
MCP_TOOL_LATENCY = Histogram(
    "atlas_mcp_tool_call_duration_seconds",
    "External MCP tools/call latency",
    ["slug"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
)
COMPRESSION_TRIGGERS = Counter(
    "atlas_compression_triggers_total",
    "Context compression triggers",
)
LLM_TOKENS = Counter(
    "atlas_llm_tokens_total",
    "LLM token usage",
    ["model", "kind"],
)
HPC_JOBS = Counter(
    "atlas_hpc_jobs_total",
    "HPC job state transitions",
    ["status"],
)
LLM_CALL_FAILURES = Counter(
    "atlas_llm_call_failures_total",
    "LLM call failures by normalized error class",
    # error_class 把 429 拆成 rate_limited（限速，退避有用）和 quota_exhausted
    # （配额/余额耗尽，只能换 key/provider）；transient 才是上游故障。
    ["provider", "model", "error_class", "status", "outcome"],
)
LLM_FALLBACKS = Counter(
    "atlas_llm_fallbacks_total",
    "LLM model switches after a failed call",
    ["from_model", "to_model", "error_class"],
)
LLM_CIRCUIT_OPENS = Counter(
    "atlas_llm_circuit_opens_total",
    "LLM circuit breaker transitions into OPEN",
    ["model", "error_class"],
)
WS_CONNECTIONS = Gauge(
    "atlas_ws_connections",
    "Active websocket connections",
)
# Runtime observability metrics. All three are per-instance; cross-instance
# totals are Prometheus' job (`sum by (job)`), not the application's.
ACTIVE_QUERIES = Gauge(
    "atlas_active_queries",
    "Agent runs currently executing on this instance",
)
ACTIVE_USERS = Gauge(
    "atlas_active_users",
    "Distinct users with at least one agent run executing on this instance",
)
QUERY_DURATION = Histogram(
    "atlas_query_duration_seconds",
    "End-to-end agent run duration (query_started to query_done)",
    ["outcome"],
    buckets=(1.0, 5.0, 15.0, 30.0, 60.0, 180.0, 600.0, 1800.0, 3600.0),
)
QUERIES = Counter(
    "atlas_queries_total",
    "Agent runs by terminal outcome",
    ["outcome"],
)
WS_FANOUT_PUBLISH_FAILURES = Counter(
    "atlas_ws_fanout_publish_failures_total",
    "Cross-instance WS fan-out publish failures (best-effort, non-fatal)",
    ["reason"],
)


_SECRET_TOKEN_PREFIXES = frozenset({"snapshot-links", "project-invites"})


def metric_path(path: str) -> str:
    parts = [part for part in path.split("/") if part][:3]
    if len(parts) >= 3 and parts[0] == "api" and parts[1] in _SECRET_TOKEN_PREFIXES:
        parts[2] = "{token}"
    return "/" + "/".join(parts) if parts else "/"


def record_http_request(
    *,
    method: str,
    path: str,
    status: int,
    duration: float,
    is_template: bool = False,
) -> None:
    bucket = path if is_template else metric_path(path)
    HTTP_REQUESTS.labels(method=method, path=bucket, status=str(status)).inc()
    HTTP_LATENCY.labels(method=method, path=bucket).observe(duration)


def observe_tool_call(*, tool: str, outcome: str, duration: float | None = None) -> None:
    TOOL_CALLS.labels(tool=tool, outcome=outcome).inc()
    if duration is not None:
        TOOL_LATENCY.labels(tool=tool).observe(duration)


def observe_compression_trigger() -> None:
    COMPRESSION_TRIGGERS.inc()


def observe_llm_tokens(*, model: str, kind: str, amount: int) -> None:
    if amount > 0:
        LLM_TOKENS.labels(model=model, kind=kind).inc(amount)


def observe_llm_call_failure(
    *,
    provider: str,
    model: str,
    error_class: str,
    status: int | None,
    outcome: str,
) -> None:
    """``outcome``：retried / gave_up，用来算重试命中率。"""
    LLM_CALL_FAILURES.labels(
        provider=provider,
        model=model,
        error_class=error_class,
        status=str(status) if status is not None else "none",
        outcome=outcome,
    ).inc()


def observe_llm_fallback(*, from_model: str, to_model: str, error_class: str) -> None:
    LLM_FALLBACKS.labels(from_model=from_model, to_model=to_model, error_class=error_class).inc()


def observe_llm_circuit_open(*, model: str, error_class: str) -> None:
    LLM_CIRCUIT_OPENS.labels(model=model, error_class=error_class).inc()


def observe_hpc_job(*, status: str) -> None:
    HPC_JOBS.labels(status=status).inc()


def set_ws_connections(count: int) -> None:
    WS_CONNECTIONS.set(count)


def set_active_runs(*, queries: int, users: int) -> None:
    ACTIVE_QUERIES.set(queries)
    ACTIVE_USERS.set(users)


def observe_query_finished(*, outcome: str, duration: float) -> None:
    QUERIES.labels(outcome=outcome).inc()
    QUERY_DURATION.labels(outcome=outcome).observe(max(0.0, duration))


def observe_fanout_publish_failure(*, reason: str) -> None:
    WS_FANOUT_PUBLISH_FAILURES.labels(reason=reason).inc()


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
