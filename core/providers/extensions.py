"""Python ``importlib.metadata.entry_points`` discovery for third-party extensions (RT-4.1).

Allows external pip packages to register custom tools (``atlas.tools``) and
providers (``atlas.providers``) without modifying any file inside ``core/``.
Every entry point is loaded fail-closed: broken, misconfigured, or incompatible
packages emit structured warnings and are skipped without blocking platform boot.
"""

from __future__ import annotations

import importlib.metadata
import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from core.tools.base import Tool, parse_tool_requires

PROVIDER_ENTRY_POINT_GROUP = "atlas.providers"
TOOL_ENTRY_POINT_GROUP = "atlas.tools"

ConflictPolicy = Literal["skip", "override", "raise"]
ErrorPolicy = Literal["skip", "raise"]
_VALID_CONFLICT_POLICIES = frozenset({"skip", "override", "raise"})
_VALID_ERROR_POLICIES = frozenset({"skip", "raise"})


class ProviderExtensionConflictError(RuntimeError):
    """Raised when ``on_conflict='raise'`` encounters a colliding provider name."""


def _warn(event: str, **fields: str) -> None:
    # Sandbox Runner 只导入 Provider 契约，不依赖平台日志栈。
    from core.monitoring import get_logger

    get_logger(__name__).warning(event, **fields)


@dataclass(frozen=True)
class ExtensionLoadError:
    """Diagnostic record captured when an entry point fails fail-closed validation."""

    group: str
    name: str
    value: str
    error: str


def iter_entry_points(group: str) -> tuple[importlib.metadata.EntryPoint, ...]:
    """Return discovered entry points for *group* in deterministic name order."""
    try:
        discovered = importlib.metadata.entry_points(group=group)
    except Exception as exc:  # noqa: BLE001 — fail-closed on broken metadata environment
        _warn("extensions.discovery_failed", group=group, error=str(exc))
        return ()
    return tuple(sorted(discovered, key=lambda ep: (str(ep.name), str(ep.value))))


def _invoke_extension_factory(target: Any, *, arg: Any | None, kwarg_name: str) -> Any:
    """Invoke a class or factory callable, binding *kwarg_name* only when explicitly accepted."""
    if not callable(target):
        return target
    try:
        sig = inspect.signature(target)
    except (TypeError, ValueError):
        return target()

    params = list(sig.parameters.values())
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    has_var_pos = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)

    if kwarg_name in sig.parameters:
        param = sig.parameters[kwarg_name]
        if param.kind == inspect.Parameter.POSITIONAL_ONLY:
            return target(arg)
        return target(**{kwarg_name: arg})

    required = [
        p
        for p in params
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        and p.default is inspect.Parameter.empty
    ]
    if not required:
        if arg is not None and has_var_kw:
            return target(**{kwarg_name: arg})
        return target()
    if arg is not None and has_var_pos and len(required) == 0:
        return target(arg)
    return target()


@dataclass(frozen=True)
class ProviderExtensionPolicy:
    """Explicit opt-in assembly policy for ``atlas.providers`` entry points.

    Defaults are fail-closed: third-party provider entry points are never
    instantiated unless ``enabled=True``.
    """

    enabled: bool = False
    allowlist: tuple[str, ...] | None = None
    denylist: tuple[str, ...] = ()
    on_conflict: ConflictPolicy = "skip"
    on_error: ErrorPolicy = "skip"

    def __post_init__(self) -> None:
        if self.on_conflict not in _VALID_CONFLICT_POLICIES:
            raise ValueError(f"invalid provider extension on_conflict: {self.on_conflict!r}")
        if self.on_error not in _VALID_ERROR_POLICIES:
            raise ValueError(f"invalid provider extension on_error: {self.on_error!r}")

    def is_allowed(self, name: str) -> bool:
        if not self.enabled or not name:
            return False
        if name in self.denylist:
            return False
        return self.allowlist is None or name in self.allowlist


@dataclass
class AssembledProviderExtensions:
    """Assembled third-party providers together with ownership-scoped cleanup."""

    providers: dict[str, Any] = field(default_factory=dict)
    errors: tuple[ExtensionLoadError, ...] = ()
    skipped_conflicts: tuple[str, ...] = ()
    _owned: tuple[tuple[str, Any], ...] = field(default=(), repr=False)
    _closed: bool = field(default=False, init=False, repr=False)

    def get(self, name: str, default: Any = None) -> Any:
        return self.providers.get(name, default)

    def names(self) -> tuple[str, ...]:
        return tuple(self.providers.keys())

    def __contains__(self, name: object) -> bool:
        return name in self.providers

    def close_sync(self) -> tuple[ExtensionLoadError, ...]:
        """Best-effort synchronous cleanup of sync-closable owned extensions (idempotent)."""
        if self._closed:
            return ()
        self._closed = True
        close_errors: list[ExtensionLoadError] = []
        seen_ids: set[int] = set()
        for name, instance in reversed(self._owned):
            obj_id = id(instance)
            if obj_id in seen_ids:
                continue
            seen_ids.add(obj_id)
            closer = getattr(instance, "close", None)
            if not callable(closer) or inspect.iscoroutinefunction(closer):
                continue
            try:
                result = closer()
                if inspect.isawaitable(result):
                    result.close()  # type: ignore[union-attr]
            except Exception as exc:  # noqa: BLE001 — isolate cleanup failures per provider
                _warn(
                    "extensions.provider_close_failed",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    name=name,
                    error=str(exc),
                )
                close_errors.append(
                    ExtensionLoadError(
                        group=PROVIDER_ENTRY_POINT_GROUP,
                        name=name,
                        value=type(instance).__name__,
                        error=str(exc),
                    )
                )
        return tuple(close_errors)

    async def aclose(self) -> tuple[ExtensionLoadError, ...]:
        """Close owned extension instances in reverse order, isolating per-provider errors."""
        if self._closed:
            return ()
        self._closed = True
        close_errors: list[ExtensionLoadError] = []
        seen_ids: set[int] = set()
        for name, instance in reversed(self._owned):
            obj_id = id(instance)
            if obj_id in seen_ids:
                continue
            seen_ids.add(obj_id)
            closer = getattr(instance, "aclose", None)
            if not callable(closer):
                closer = getattr(instance, "close", None)
            if not callable(closer):
                closer = getattr(instance, "close_all", None)
            if not callable(closer):
                continue
            try:
                result = closer()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 — isolate cleanup failures per provider
                _warn(
                    "extensions.provider_close_failed",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    name=name,
                    error=str(exc),
                )
                close_errors.append(
                    ExtensionLoadError(
                        group=PROVIDER_ENTRY_POINT_GROUP,
                        name=name,
                        value=type(instance).__name__,
                        error=str(exc),
                    )
                )
        return tuple(close_errors)


def assemble_provider_extensions(
    *,
    policy: ProviderExtensionPolicy,
    config: Any | None = None,
    existing: Mapping[str, Any] | None = None,
    group: str = PROVIDER_ENTRY_POINT_GROUP,
) -> AssembledProviderExtensions:
    """Discover and assemble third-party providers under explicit enable/conflict/error rules."""
    if not policy.enabled:
        return AssembledProviderExtensions()

    existing_names = frozenset(str(k) for k in (existing or ()))
    providers: dict[str, Any] = {}
    errors: list[ExtensionLoadError] = []
    skipped_conflicts: list[str] = []
    owned: list[tuple[str, Any]] = []

    def _close_owned_sync() -> None:
        # 同步装配中止时尽力释放已构造的同步资源（不吞原始异常）。
        seen: set[int] = set()
        for name, inst in reversed(owned):
            if id(inst) in seen:
                continue
            seen.add(id(inst))
            closer = getattr(inst, "close", None)
            if callable(closer) and not inspect.iscoroutinefunction(closer):
                try:
                    res = closer()
                    if inspect.isawaitable(res):
                        res.close()  # type: ignore[union-attr]
                except Exception as close_exc:  # noqa: BLE001
                    _warn(
                        "extensions.provider_close_failed",
                        group=group,
                        name=name,
                        error=str(close_exc),
                    )

    for ep in iter_entry_points(group):
        ep_name = str(ep.name or "").strip()
        if not policy.is_allowed(ep_name):
            continue

        collides = ep_name in existing_names or ep_name in providers
        if collides:
            if policy.on_conflict == "skip":
                _warn(
                    "extensions.provider_conflict_skipped",
                    group=group,
                    name=ep_name,
                    value=str(ep.value),
                )
                skipped_conflicts.append(ep_name)
                continue
            if policy.on_conflict == "raise":
                _close_owned_sync()
                raise ProviderExtensionConflictError(
                    f"provider extension conflict for {ep_name!r} ({ep.value})"
                )

        try:
            loaded = ep.load()
            instance = _invoke_extension_factory(loaded, arg=config, kwarg_name="config")
            if instance is None:
                raise ValueError("provider entry point returned None")
        except Exception as exc:  # noqa: BLE001 — governed by policy.on_error
            _warn(
                "extensions.provider_load_failed",
                group=group,
                name=ep_name,
                value=str(ep.value),
                error=str(exc),
            )
            errors.append(
                ExtensionLoadError(
                    group=group,
                    name=ep_name,
                    value=str(ep.value),
                    error=str(exc),
                )
            )
            if policy.on_error == "raise":
                _close_owned_sync()
                raise
            continue

        if collides and policy.on_conflict == "override":
            _warn(
                "extensions.provider_conflict_overridden",
                group=group,
                name=ep_name,
                value=str(ep.value),
            )
        providers[ep_name] = instance
        owned.append((ep_name, instance))

    return AssembledProviderExtensions(
        providers=providers,
        errors=tuple(errors),
        skipped_conflicts=tuple(skipped_conflicts),
        _owned=tuple(owned),
    )


def load_provider_entry_points(
    group: str = PROVIDER_ENTRY_POINT_GROUP,
    *,
    config: Any | None = None,
    errors: list[ExtensionLoadError] | None = None,
) -> dict[str, Any]:
    """Load third-party providers from ``atlas.providers`` entry points (fail-closed)."""
    providers: dict[str, Any] = {}
    for ep in iter_entry_points(group):
        ep_name = str(ep.name or "").strip()
        if not ep_name:
            continue
        try:
            loaded = ep.load()
            instance = _invoke_extension_factory(loaded, arg=config, kwarg_name="config")
            if instance is None:
                raise ValueError("provider entry point returned None")
            if ep_name in providers:
                _warn(
                    "extensions.provider_name_collision",
                    group=group,
                    name=ep_name,
                    value=str(ep.value),
                )
                continue
            providers[ep_name] = instance
        except Exception as exc:  # noqa: BLE001 — fail-closed isolation per extension
            _warn(
                "extensions.provider_load_failed",
                group=group,
                name=ep_name,
                value=str(ep.value),
                error=str(exc),
            )
            if errors is not None:
                errors.append(
                    ExtensionLoadError(
                        group=group,
                        name=ep_name,
                        value=str(ep.value),
                        error=str(exc),
                    )
                )
    return providers


def _expand_tool_candidates(produced: Any) -> list[Any]:
    if isinstance(produced, Tool):
        return [produced]
    if isinstance(produced, Iterable) and not isinstance(produced, (str, bytes, dict)):
        return list(produced)
    return [produced]


def load_tool_entry_points(
    services: Any | None = None,
    *,
    group: str = TOOL_ENTRY_POINT_GROUP,
    errors: list[ExtensionLoadError] | None = None,
) -> list[Tool]:
    """Load and validate third-party ``Tool`` plugins from ``atlas.tools`` (fail-closed)."""
    tools: list[Tool] = []
    for ep in iter_entry_points(group):
        ep_name = str(ep.name or "").strip()
        try:
            loaded = ep.load()
            if not inspect.isclass(loaded) and isinstance(loaded, Tool):
                produced = loaded
            else:
                produced = _invoke_extension_factory(loaded, arg=services, kwarg_name="services")
            candidates = _expand_tool_candidates(produced)
            if not candidates:
                raise ValueError("tool entry point returned empty tool list")
        except Exception as exc:  # noqa: BLE001 — fail-closed isolation per entry point
            _warn(
                "extensions.tool_load_failed",
                group=group,
                name=ep_name,
                value=str(ep.value),
                error=str(exc),
            )
            if errors is not None:
                errors.append(
                    ExtensionLoadError(
                        group=group,
                        name=ep_name,
                        value=str(ep.value),
                        error=str(exc),
                    )
                )
            continue

        for idx, candidate in enumerate(candidates):
            try:
                if inspect.isclass(candidate) or not isinstance(candidate, Tool):
                    raise TypeError(
                        f"object {type(candidate).__name__!r} does not satisfy Tool Protocol"
                    )
                raw_name = getattr(candidate, "name", None)
                raw_desc = getattr(candidate, "description", None)
                if not isinstance(raw_name, str) or not raw_name.strip():
                    raise ValueError("tool entry point returned a Tool with invalid name")
                if not isinstance(raw_desc, str):
                    raise ValueError("tool entry point returned a Tool with non-string description")
                parse_tool_requires(candidate)
            except Exception as exc:  # noqa: BLE001 — isolate bad item without dropping siblings
                try:
                    raw_cand_name = getattr(candidate, "name", None)
                except Exception:  # noqa: BLE001
                    raw_cand_name = None
                cand_label = (
                    raw_cand_name.strip()
                    if isinstance(raw_cand_name, str) and raw_cand_name.strip()
                    else f"{ep_name}[{idx}]"
                )
                _warn(
                    "extensions.tool_load_failed",
                    group=group,
                    name=ep_name,
                    value=str(ep.value),
                    tool_name=cand_label,
                    error=str(exc),
                )
                if errors is not None:
                    errors.append(
                        ExtensionLoadError(
                            group=group,
                            name=ep_name,
                            value=str(ep.value),
                            error=str(exc),
                        )
                    )
                continue
            tools.append(candidate)
    return tools


__all__ = [
    "PROVIDER_ENTRY_POINT_GROUP",
    "TOOL_ENTRY_POINT_GROUP",
    "AssembledProviderExtensions",
    "ConflictPolicy",
    "ErrorPolicy",
    "ExtensionLoadError",
    "ProviderExtensionConflictError",
    "ProviderExtensionPolicy",
    "assemble_provider_extensions",
    "iter_entry_points",
    "load_provider_entry_points",
    "load_tool_entry_points",
]
