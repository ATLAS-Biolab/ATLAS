"""OpenTelemetry tracing helpers (placeholder — no exporter wired yet).

``init_tracing`` registers an in-process ``TracerProvider`` without attaching a
``SpanProcessor`` or exporter, and ``span()`` currently has no active call sites.
In-app execution tracing uses ``agent_runs`` and ``messages``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_tracing_enabled = False


def init_tracing(*, service_name: str, enabled: bool) -> None:
    global _tracing_enabled
    _tracing_enabled = enabled
    if not enabled:
        return
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    trace.set_tracer_provider(provider)


def tracing_enabled() -> bool:
    return _tracing_enabled


@contextmanager
def span(name: str, *, attributes: dict[str, Any] | None = None) -> Iterator[None]:
    from opentelemetry import trace

    tracer = trace.get_tracer("atlas")
    with tracer.start_as_current_span(name) as current:
        if attributes:
            for key, value in attributes.items():
                current.set_attribute(key, value)
        yield
