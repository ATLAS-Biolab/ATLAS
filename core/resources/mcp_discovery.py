"""Discovery cache + call forwarding for ``mcp_server`` resources.

Resolution order for a server's tool catalog:

1. fresh cache row (``discovery_cache_ttl_seconds``) → no network;
2. live ``tools/list`` through the ``McpClientPort`` → cache rewritten;
3. on failure: stale cache if present, else the binding's static ``config.tools``;
4. otherwise an empty catalog carrying the structured error (MCP-7).

Calls always re-read the binding so ``enabled=false`` takes effect immediately
(MCP-2) and never trust names baked into an older prompt.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from core.config.models import McpConfig
from core.monitoring.metrics import MCP_TOOL_CALLS, MCP_TOOL_LATENCY
from core.providers.mcp import (
    McpCallResult,
    McpClientError,
    McpClientPort,
    McpToolDescriptor,
)
from core.providers.oauth import OAuthError
from core.resources.mcp_secrets import lookup_for_binding
from core.resources.mcp_spec import (
    build_server_spec,
    descriptor_to_tool_binding,
    resolve_mcp_binding,
    select_tools,
)
from core.resources.mcp_tool_cache import McpToolCacheEntry, McpToolCacheRepository
from core.resources.models import ResolvedToolBinding, ResourceBinding
from core.resources.official_catalog import OfficialResourceCatalog, official_template_to_binding
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore

log = logging.getLogger(__name__)
# Dedicated logger so operators can route MCP call audit to its own sink.
audit_log = logging.getLogger("atlas.audit.mcp")

SnapshotSource = Literal["live", "cache", "stale", "static", "unavailable"]


@dataclass(frozen=True)
class McpToolSnapshot:
    resource_id: str
    slug: str
    tools: tuple[McpToolDescriptor, ...]
    source: SnapshotSource
    error: str | None = None
    server_name: str | None = None
    discovered_at: datetime | None = None


@dataclass(frozen=True)
class McpCallActor:
    """Who triggered a call — platform credentials are shared, so audit must
    still attribute to a person. Carried explicitly via context."""

    user_id: str
    session_id: str


class McpToolInvoker(Protocol):
    """What a ``mcp.*`` registry tool needs at call time (injected into QuerySession)."""

    async def call(
        self,
        tool_binding: ResolvedToolBinding,
        arguments: dict[str, Any],
        *,
        actor: McpCallActor | None = None,
    ) -> McpCallResult: ...


def static_descriptors(binding: ResourceBinding) -> list[McpToolDescriptor]:
    """Operator-declared fallback catalog (``config.tools``); no placeholder is invented."""
    raw = (binding.config or {}).get("tools")
    if not isinstance(raw, list):
        return []
    out: list[McpToolDescriptor] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(McpToolDescriptor(remote_name=item.strip()))
            continue
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        schema = item.get("parameters") or item.get("input_schema")
        read_only = item.get("read_only")
        out.append(
            McpToolDescriptor(
                remote_name=name,
                description=str(item.get("description") or ""),
                input_schema=dict(schema) if isinstance(schema, dict) else {"type": "object"},
                read_only=read_only if isinstance(read_only, bool) else None,
            )
        )
    return out


def config_digest(binding: ResourceBinding) -> str:
    payload = json.dumps(binding.config or {}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def discovery_cache_key(resource_id: str, credentials_ref: str | None = None) -> str:
    """Isolate per-user MCP tool catalogs by credentials_ref."""
    if not credentials_ref:
        return resource_id
    suffix = hashlib.sha256(credentials_ref.encode("utf-8")).hexdigest()[:16]
    return f"{resource_id}@cred:{suffix}"


def snapshot_to_bindings(
    snapshot: McpToolSnapshot,
    binding: ResourceBinding,
    *,
    max_tools: int | None,
    credentials_ref: str | None = None,
) -> list[ResolvedToolBinding]:
    tool_filter = tuple(
        str(item).strip()
        for item in ((binding.config or {}).get("tool_filter") or [])
        if str(item).strip()
    )
    picked = select_tools(snapshot.tools, tool_filter=tool_filter, max_tools=max_tools)
    out: list[ResolvedToolBinding] = []
    for descriptor in picked:
        resolved = descriptor_to_tool_binding(
            descriptor, slug=binding.slug, resource_name=binding.name
        )
        metadata = dict(resolved.metadata)
        metadata["resource_id"] = binding.id
        if credentials_ref:
            metadata["credentials_ref"] = credentials_ref
        out.append(resolved.model_copy(update={"metadata": metadata}))
    return out


OAuthTokenRefresher = Callable[[str, str], Awaitable[dict[str, Any] | None]]


class McpDiscoveryService:
    def __init__(
        self,
        *,
        client: McpClientPort | None,
        config: McpConfig,
        secret_lookup: Callable[[str], str | None],
        cache: McpToolCacheRepository | None = None,
        repository: ResourceRepository | None = None,
        secret_store: ResourceSecretStore | None = None,
        oauth_refresher: OAuthTokenRefresher | None = None,
        clock: Callable[[], datetime] | None = None,
        official_catalog: OfficialResourceCatalog | None = None,
    ) -> None:
        self._client = client
        self._config = config
        self._secret_lookup = secret_lookup
        self._cache = cache
        self._repository = repository
        self._secret_store = secret_store
        self._oauth_refresher = oauth_refresher
        self._clock = clock or (lambda: datetime.now(UTC))
        self._official_catalog = official_catalog
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def available(self) -> bool:
        return self._client is not None

    @property
    def config(self) -> McpConfig:
        return self._config

    def update_config(self, config: McpConfig) -> None:
        """Hot-reload tuning knobs (TTL / caps / timeout) from platform config."""
        self._config = config

    # --- catalog -------------------------------------------------------------

    async def snapshot(
        self,
        binding: ResourceBinding,
        *,
        force: bool = False,
        credentials_ref: str | None = None,
        session_id: str | None = None,
    ) -> McpToolSnapshot:
        binding = resolve_mcp_binding(binding) or binding
        digest = config_digest(binding)
        cache_key = discovery_cache_key(binding.id, credentials_ref)
        cached = await self._cache.get(cache_key) if self._cache is not None else None
        if cached is not None and cached.config_digest != digest:
            cached = None  # config changed → old catalog is meaningless
        if (
            cached is not None
            and not force
            and cached.error is None
            and cached.age_seconds(self._clock()) <= self._config.discovery_cache_ttl_seconds
        ):
            return self._from_cache(binding, cached, "cache")

        lock = self._locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            # Another waiter may have refreshed while we queued.
            if not force and self._cache is not None:
                again = await self._cache.get(cache_key)
                if (
                    again is not None
                    and again.config_digest == digest
                    and again.error is None
                    and again.age_seconds(self._clock()) <= self._config.discovery_cache_ttl_seconds
                ):
                    return self._from_cache(binding, again, "cache")
            return await self._discover_live(
                binding,
                digest,
                cache_key=cache_key,
                stale=cached,
                credentials_ref=credentials_ref,
                session_id=session_id,
            )

    async def tool_bindings(
        self,
        binding: ResourceBinding,
        *,
        force: bool = False,
        credentials_ref: str | None = None,
        session_id: str | None = None,
    ) -> tuple[list[ResolvedToolBinding], McpToolSnapshot]:
        binding = resolve_mcp_binding(binding) or binding
        snap = await self.snapshot(
            binding, force=force, credentials_ref=credentials_ref, session_id=session_id
        )
        return (
            snapshot_to_bindings(
                snap,
                binding,
                max_tools=self._config.max_tools_per_server,
                credentials_ref=credentials_ref,
            ),
            snap,
        )

    async def invalidate(self, resource_id: str, *, credentials_ref: str | None = None) -> None:
        if self._cache is None:
            return
        if credentials_ref:
            await self._cache.delete(discovery_cache_key(resource_id, credentials_ref))
            return
        delete_prefix = getattr(self._cache, "delete_with_prefix", None)
        if delete_prefix is not None:
            await delete_prefix(resource_id)
        else:
            await self._cache.delete(resource_id)

    # --- call ----------------------------------------------------------------

    async def call(
        self,
        tool_binding: ResolvedToolBinding,
        arguments: dict[str, Any],
        *,
        actor: McpCallActor | None = None,
    ) -> McpCallResult:
        meta = tool_binding.metadata or {}
        slug = str(meta.get("slug") or "")
        remote = str(meta.get("remote_tool") or "")
        resource_id = str(meta.get("resource_id") or "")
        started = time.monotonic()
        try:
            cred_ref = str(meta.get("credentials_ref") or "") or None
            result = await self._call_unchecked(
                slug,
                remote,
                resource_id,
                arguments,
                credentials_ref=cred_ref,
                session_id=actor.session_id if actor else None,
            )
        except McpClientError as exc:
            self._audit(
                slug, remote, resource_id, started, actor, outcome=exc.code, error=exc.args[0]
            )
            raise
        self._audit(
            slug,
            remote,
            resource_id,
            started,
            actor,
            outcome="is_error" if result.is_error else "ok",
            result_bytes=sum(len(block.text or "") for block in result.content),
        )
        return result

    async def _call_unchecked(
        self,
        slug: str,
        remote: str,
        resource_id: str,
        arguments: dict[str, Any],
        *,
        credentials_ref: str | None = None,
        session_id: str | None = None,
    ) -> McpCallResult:
        if self._client is None:
            raise McpClientError("client_unavailable", "MCP client not configured", slug=slug)
        binding = await self._lookup(resource_id)
        mcp_binding = resolve_mcp_binding(binding) if binding is not None else None
        if mcp_binding is None or not mcp_binding.enabled:
            raise McpClientError("invalid_spec", "MCP resource disabled or removed", slug=slug)
        if not remote:
            raise McpClientError("tool_not_found", "remote tool name missing", slug=slug)
        spec = await self._server_spec(mcp_binding, credentials_ref=credentials_ref)
        if spec.tool_filter and remote not in spec.tool_filter:
            raise McpClientError(
                "tool_not_found",
                f"tool '{remote}' is blocked by tool_filter",
                slug=mcp_binding.slug,
            )
        return await self._client.call_tool(
            spec, remote, arguments, timeout_ms=spec.timeout_ms, session_id=session_id
        )

    async def release_session(self, session_id: str) -> None:
        if self._client is not None:
            await self._client.release_session(session_id)

    async def _server_spec(self, binding: ResourceBinding, *, credentials_ref: str | None = None):
        if binding.pack_ref and credentials_ref and self._oauth_refresher is not None:
            try:
                await self._oauth_refresher(binding.pack_ref, credentials_ref)
            except OAuthError as exc:
                raise McpClientError("invalid_spec", str(exc), slug=binding.slug) from exc
        lookup = await lookup_for_binding(
            binding,
            secret_store=self._secret_store,
            env_lookup=self._secret_lookup,
            credentials_ref=credentials_ref,
        )
        return build_server_spec(binding, self._config, secret_lookup=lookup)

    @staticmethod
    def _audit(
        slug: str,
        remote: str,
        resource_id: str,
        started: float,
        actor: McpCallActor | None,
        *,
        outcome: str,
        error: str | None = None,
        result_bytes: int = 0,
    ) -> None:
        """Audit event ``mcp_tool_call``: who/what/how long — never argument values."""
        duration = time.monotonic() - started
        MCP_TOOL_CALLS.labels(slug=slug or "unknown", outcome=outcome).inc()
        MCP_TOOL_LATENCY.labels(slug=slug or "unknown").observe(duration)
        audit_log.info(
            "mcp_tool_call",
            extra={
                "event": "mcp_tool_call",
                "user_id": actor.user_id if actor else None,
                "session_id": actor.session_id if actor else None,
                "slug": slug,
                "remote_tool": remote,
                "resource_id": resource_id,
                "outcome": outcome,
                "duration_ms": round(duration * 1000, 1),
                "result_bytes": result_bytes,
                "error": error,
            },
        )

    # --- internals -----------------------------------------------------------

    async def _lookup(self, resource_id: str) -> ResourceBinding | None:
        if not resource_id:
            return None
        catalog = (
            self._official_catalog
            if self._official_catalog is not None
            else OfficialResourceCatalog()
        )
        template = catalog.get_by_resource_id(resource_id)
        if template is not None:
            return official_template_to_binding(template)
        if self._repository is None:
            return None
        return await self._repository.find_by_id(resource_id)

    def _from_cache(
        self, binding: ResourceBinding, entry: McpToolCacheEntry, source: SnapshotSource
    ) -> McpToolSnapshot:
        return McpToolSnapshot(
            resource_id=binding.id,
            slug=binding.slug,
            tools=entry.tools,
            source=source,
            error=entry.error,
            server_name=entry.server_name,
            discovered_at=entry.discovered_at,
        )

    async def _discover_live(
        self,
        binding: ResourceBinding,
        digest: str,
        *,
        cache_key: str,
        stale: McpToolCacheEntry | None,
        credentials_ref: str | None = None,
        session_id: str | None = None,
    ) -> McpToolSnapshot:
        if self._client is None:
            return self._fallback(binding, stale, "client_unavailable: MCP client not configured")
        try:
            spec = await self._server_spec(binding, credentials_ref=credentials_ref)
            result = await self._client.discover(spec, session_id=session_id)
        except McpClientError as exc:
            message = f"{exc.code}: {exc.args[0]}"
            log.warning("mcp discover %s failed: %s", binding.slug, message)
            return await self._record_failure(
                binding, stale, message, digest=digest, cache_key=cache_key
            )
        except Exception as exc:  # noqa: BLE001 - adapter bug must not break the turn
            log.warning("mcp discover %s crashed", binding.slug, exc_info=True)
            return await self._record_failure(
                binding,
                stale,
                f"protocol_error: {type(exc).__name__}",
                digest=digest,
                cache_key=cache_key,
            )
        now = self._clock()
        entry = McpToolCacheEntry(
            resource_id=cache_key,
            config_digest=digest,
            tools=tuple(result.tools),
            discovered_at=now,
            server_name=result.server_name,
            server_version=result.server_version,
            protocol_version=result.protocol_version,
        )
        if self._cache is not None:
            await self._cache.put(entry)
        return self._from_cache(binding, entry, "live")

    async def _record_failure(
        self,
        binding: ResourceBinding,
        stale: McpToolCacheEntry | None,
        error: str,
        *,
        digest: str = "",
        cache_key: str | None = None,
    ) -> McpToolSnapshot:
        target_key = cache_key or binding.id
        # First failure has no row to update; persist it so admin health and the
        # next prompt can see the error instead of an empty catalog.
        if self._cache is not None and stale is not None:
            await self._cache.set_error(target_key, error)
        elif self._cache is not None:
            await self._cache.put(
                McpToolCacheEntry(
                    resource_id=target_key,
                    config_digest=digest,
                    tools=(),
                    discovered_at=self._clock(),
                    error=error,
                )
            )
        return self._fallback(binding, stale, error)

    def _fallback(
        self, binding: ResourceBinding, stale: McpToolCacheEntry | None, error: str
    ) -> McpToolSnapshot:
        if stale is not None and stale.tools:
            return McpToolSnapshot(
                resource_id=binding.id,
                slug=binding.slug,
                tools=stale.tools,
                source="stale",
                error=error,
                server_name=stale.server_name,
                discovered_at=stale.discovered_at,
            )
        static = static_descriptors(binding)
        if static:
            return McpToolSnapshot(
                resource_id=binding.id,
                slug=binding.slug,
                tools=tuple(static),
                source="static",
                error=error,
            )
        return McpToolSnapshot(
            resource_id=binding.id, slug=binding.slug, tools=(), source="unavailable", error=error
        )
