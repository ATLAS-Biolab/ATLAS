"""System routes."""

from __future__ import annotations

import asyncio
import contextlib

import httpx
from core.monitoring import render_metrics
from core.security import run_security_audit
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from apps.web_api.auth_deps import require_admin

router = APIRouter(tags=["system"])

_PROBE_TIMEOUT_SECONDS = 3.0


@router.get("/health")
@router.get("/api/health")
@router.get("/healthz")
async def health() -> dict[str, str]:
    """Liveness: the process is up and the event loop is responsive.

    Deliberately dependency-free — a Redis blip must not get the container
    killed and restarted, which would abandon in-flight agent runs.
    """
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request) -> Response:
    """Readiness: this instance can actually serve traffic.

    Probes the dependencies a query needs. Returns 503 so a rollout stops before
    shifting traffic onto an instance that would fail every request.
    """
    container = getattr(request.app.state, "container", None)
    if container is None:
        return JSONResponse(status_code=503, content={"status": "not_ready", "checks": {}})
    checks = {
        "database": await _probe_database(container),
        "redis": await _probe_redis(container),
        "sandbox": await _probe_sandbox(container),
    }
    ready = all(state != "error" for state in checks.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ready" if ready else "not_ready", "checks": checks},
    )


async def _probe_database(container) -> str:
    try:
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
            await container.db.fetch_one("SELECT 1")
    except Exception:  # noqa: BLE001
        return "error"
    return "ok"


async def _probe_redis(container) -> str:
    """``skipped`` when Redis is off by configuration — that is a valid setup."""
    if not container.settings.redis.enabled:
        return "skipped"
    client = container.distributed.redis_client
    if client is None:
        # Configured on but unavailable: the coordinator already degraded to
        # memory mode, so cross-instance leases/limits are silently weaker.
        return "error"
    try:
        async with asyncio.timeout(_PROBE_TIMEOUT_SECONDS):
            await client.ping()
    except Exception:  # noqa: BLE001
        return "error"
    return "ok"


async def _probe_sandbox(container) -> str:
    base_url = container.settings.container.sandbox_url
    if container.settings.container.runtime != "sandbox" or not base_url:
        return "skipped"
    with contextlib.suppress(Exception):
        async with httpx.AsyncClient(timeout=_PROBE_TIMEOUT_SECONDS, trust_env=False) as client:
            response = await client.get(f"{base_url.rstrip('/')}/health")
        if response.status_code == 200:
            return "ok"
    return "error"


@router.get("/api/system/security-audit")
async def security_audit(request: Request, _admin=Depends(require_admin)) -> dict:
    del _admin
    container = getattr(request.app.state, "container", None)
    if container is None:
        return {"passed": False, "checks": []}
    return run_security_audit(container.settings).to_dict()


@router.get("/metrics")
@router.get("/api/metrics")
async def metrics(request: Request, _admin=Depends(require_admin)) -> Response:
    del _admin
    container = getattr(request.app.state, "container", None)
    if container is None or not container.settings.monitoring.metrics_enabled:
        return Response(status_code=404)
    body, content_type = render_metrics()
    return Response(content=body, media_type=content_type)
