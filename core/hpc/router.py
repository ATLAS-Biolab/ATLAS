"""Multi-backend ``HpcClientRouter`` routing jobs and app catalogs by backend ownership."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

from core.hpc.apps import (
    HpcApp,
    HpcAppCatalogPort,
    HpcAppFailed,
    HpcJobAccepted,
    HpcJobOutcome,
    hpc_canonical_app_id,
    hpc_submit_description,
    hpc_submit_schema_properties,
    resolve_hpc_app_catalog,
)
from core.hpc.jobs import client_owns_service
from core.providers.hpc import (
    HpcClient,
    HpcError,
    JobHandle,
    JobSpec,
    JobStatus,
    ResourceUsage,
)
from core.tools.base import ToolExecutionContext

logger = logging.getLogger(__name__)


class CompositeHpcAppCatalog:
    """Aggregates ``HpcAppCatalogPort`` across multiple configured HPC backends."""

    def __init__(self, backends: Sequence[HpcClient]) -> None:
        self._backends = tuple(backends)
        self._app_owner: dict[str, HpcClient] = {}

    def _catalog_pairs(self) -> list[tuple[HpcClient, HpcAppCatalogPort]]:
        pairs: list[tuple[HpcClient, HpcAppCatalogPort]] = []
        for client in self._backends:
            catalog = resolve_hpc_app_catalog(client)
            if catalog is not None:
                pairs.append((client, catalog))
        return pairs

    def submit_schema_properties(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for client in self._backends:
            merged.update(hpc_submit_schema_properties(client))
        return merged

    def submit_description(self) -> str:
        for client in self._backends:
            desc = hpc_submit_description(client)
            if desc:
                return desc
        return ""

    def canonical_app_id(self, app_id: str) -> str:
        ident = str(app_id or "").strip()
        for client in self._backends:
            resolved = hpc_canonical_app_id(client, ident)
            if resolved != ident:
                return resolved
        return ident

    def register_tools(self, registry: Any) -> None:
        for _, catalog in self._catalog_pairs():
            hook = getattr(catalog, "register_tools", None)
            if callable(hook):
                hook(registry)

    async def list_apps(self) -> Sequence[HpcApp]:
        seen: set[str] = set()
        combined: list[HpcApp] = []
        pairs = self._catalog_pairs()
        last_exc: Exception | None = None
        succeeded = 0
        for client, catalog in pairs:
            try:
                apps = await catalog.list_apps()
            except Exception as exc:  # noqa: BLE001 — isolate unhealthy backend
                last_exc = exc
                logger.warning(
                    "HPC backend %r list_apps failed (skipping): %s",
                    getattr(client, "name", "?"),
                    exc,
                )
                continue
            succeeded += 1
            for app in apps:
                if app.id in seen:
                    continue
                seen.add(app.id)
                self._app_owner[app.id] = client
                combined.append(app)
        if pairs and succeeded == 0 and last_exc is not None:
            raise last_exc
        return combined

    async def get_app(self, app_id: str) -> HpcApp | None:
        ident = str(app_id or "").strip()
        if not ident:
            return None
        cached_owner = self._app_owner.get(ident)
        if cached_owner is not None:
            cat = resolve_hpc_app_catalog(cached_owner)
            if cat is not None:
                try:
                    found = await cat.get_app(ident)
                    if found is not None:
                        return found
                except Exception as exc:  # noqa: BLE001 — try remaining healthy backends
                    logger.warning(
                        "HPC backend %r get_app(%r) failed: %s",
                        getattr(cached_owner, "name", "?"),
                        ident,
                        exc,
                    )
        for client, catalog in self._catalog_pairs():
            if client is cached_owner:
                continue
            try:
                found = await catalog.get_app(ident)
            except Exception as exc:  # noqa: BLE001 — isolate unhealthy backend
                logger.warning(
                    "HPC backend %r get_app(%r) failed (skipping): %s",
                    getattr(client, "name", "?"),
                    ident,
                    exc,
                )
                continue
            if found is not None:
                self._app_owner[found.id] = client
                self._app_owner[ident] = client
                return found
        return None

    async def submit_app(
        self, app: HpcApp, payload: dict[str, Any], ctx: ToolExecutionContext
    ) -> HpcJobAccepted:
        owner = self._app_owner.get(app.id)
        if owner is not None:
            cat = resolve_hpc_app_catalog(owner)
            if cat is not None:
                return await cat.submit_app(app, payload, ctx)
        for client, catalog in self._catalog_pairs():
            try:
                exists = await catalog.get_app(app.id) is not None
            except Exception as exc:  # noqa: BLE001 — skip unhealthy backend
                logger.warning(
                    "HPC backend %r probe for submit_app(%r) failed: %s",
                    getattr(client, "name", "?"),
                    app.id,
                    exc,
                )
                continue
            if exists:
                self._app_owner[app.id] = client
                return await catalog.submit_app(app, payload, ctx)
        raise HpcAppFailed(f"no HPC backend owns app {app.id!r}")

    async def collect_app(self, pointer: dict[str, Any]) -> HpcJobOutcome:
        service = str(pointer.get("service") or "").strip()
        if service:
            for client, catalog in self._catalog_pairs():
                if client_owns_service(client, service):
                    return await catalog.collect_app(pointer)
            raise HpcAppFailed(f"no configured HPC backend owns service {service!r}")
        app_id = str(pointer.get("app") or "").strip()
        owner = self._app_owner.get(app_id)
        if owner is not None:
            cat = resolve_hpc_app_catalog(owner)
            if cat is not None:
                return await cat.collect_app(pointer)
        pairs = self._catalog_pairs()
        if pairs:
            return await pairs[0][1].collect_app(pointer)
        raise HpcAppFailed("no HPC app catalog available for collection")


class HpcClientRouter:
    """Routes ``HpcClient`` calls across multiple configured compute backends."""

    def __init__(self, backends: Sequence[HpcClient]) -> None:
        if not backends:
            raise ValueError("HpcClientRouter requires at least one HpcClient backend")
        seen_names: set[str] = set()
        for backend in backends:
            bname = str(getattr(backend, "name", "") or "").strip()
            if bname and bname in seen_names:
                raise ValueError(f"duplicate HPC backend name in HpcClientRouter: {bname!r}")
            if bname:
                seen_names.add(bname)
        self._backends = tuple(backends)
        self.name = self._backends[0].name
        has_catalog = any(resolve_hpc_app_catalog(b) is not None for b in self._backends)
        self.app_catalog: CompositeHpcAppCatalog | None = (
            CompositeHpcAppCatalog(self._backends) if has_catalog else None
        )

    @property
    def backends(self) -> tuple[HpcClient, ...]:
        return self._backends

    def owns_service(self, service: str) -> bool:
        token = (service or "").strip()
        if not token:
            return True
        return any(client_owns_service(backend, token) for backend in self._backends)

    def resolve_backend(self, service: str | None) -> HpcClient:
        token = str(service or "").strip()
        if not token:
            return self._backends[0]
        for backend in self._backends:
            if client_owns_service(backend, token):
                return backend
        raise HpcError(
            "not_found",
            f"no configured HPC backend owns service {token!r}",
            retryable=False,
        )

    def canonical_service(self, service: str | None) -> str:
        """Resolve *service* (backend id or URL alias) to its owning backend ``name``."""
        owner = self.resolve_backend(service)
        return str(getattr(owner, "name", "") or service or self.name)

    async def submit(self, spec: JobSpec) -> JobHandle:
        target_service = str(spec.meta.get("service") or "").strip() if spec.meta else ""
        backend = self.resolve_backend(target_service)
        return await backend.submit(spec)

    async def poll(self, handle: JobHandle) -> JobStatus:
        return await self.resolve_backend(handle.service).poll(handle)

    async def poll_batch(
        self,
        handles: Sequence[JobHandle],
        *,
        include_artifacts: str = "terminal_only",
    ) -> dict[str, JobStatus]:
        """Group handles by owning backend and delegate to each backend's ``poll_batch``."""
        grouped: dict[int, tuple[HpcClient, list[JobHandle]]] = {}
        for handle in handles:
            backend = self.resolve_backend(handle.service)
            bucket = grouped.setdefault(id(backend), (backend, []))
            bucket[1].append(handle)
        if not grouped:
            return {}

        async def _poll_group(backend: HpcClient, items: list[JobHandle]) -> dict[str, JobStatus]:
            batch_fn = getattr(backend, "poll_batch", None)
            if callable(batch_fn):
                return await batch_fn(items, include_artifacts=include_artifacts)
            sem = asyncio.Semaphore(8)

            async def _one(h: JobHandle) -> tuple[str, JobStatus]:
                async with sem:
                    return h.job_id, await backend.poll(h)

            return dict(await asyncio.gather(*(_one(h) for h in items)))

        parts = await asyncio.gather(*(_poll_group(b, hs) for b, hs in grouped.values()))
        merged: dict[str, JobStatus] = {}
        for part in parts:
            merged.update(part)
        return merged

    async def cancel(self, handle: JobHandle) -> None:
        await self.resolve_backend(handle.service).cancel(handle)

    async def fetch_log(self, handle: JobHandle, *, tail_kb: int = 64) -> str:
        return await self.resolve_backend(handle.service).fetch_log(handle, tail_kb=tail_kb)

    async def get_usage(self, handle: JobHandle) -> ResourceUsage | None:
        return await self.resolve_backend(handle.service).get_usage(handle)

    async def close(self) -> None:
        for backend in self._backends:
            try:
                await backend.close()
            except Exception as exc:  # noqa: BLE001 — close remaining backends
                logger.warning(
                    "failed to close HPC backend %r: %s",
                    getattr(backend, "name", "?"),
                    exc,
                )
