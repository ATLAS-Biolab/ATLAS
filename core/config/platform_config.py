"""Platform config service — built-in defaults ⊕ app_config DB overrides (23 writable keys)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from core.config.app_config import CORRUPT, AppConfigRepository
from core.config.models import AtlasSettings, StorageConfig
from core.config.platform_keys import (
    COMPRESSION_RATIO_KEYS,
    CONFIG_GROUP_KEYS,
    EMAIL_INTEGRATION_KEYS,
    PLATFORM_KEY_SPECS,
    PLATFORM_KEYS_BY_NAME,
    SECRET_MASK,
    PlatformKeySpec,
    baselines_from_settings,
    schema_payload,
    validate_platform_bundle,
    validate_platform_value,
)
from core.llm.encryption import EncryptionError, decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)
_SECRET_CIPHER_PREFIX = "enc:v1:"

ReloadHook = Callable[[str, Any], Awaitable[None]]
BundleValidator = Callable[[Mapping[str, Any], frozenset[str]], Awaitable[None] | None]

# 安全降级默认值（fail-closed），与 models.py / platform_keys.py 的出厂默认值有意区分：
# 仅当 DB 行存在但值损坏/非法（含显式 null）时触发，不得静默放宽为开放/允许/自动/不限。
_FAIL_CLOSED_DEFAULTS: dict[str, Any] = {
    "auth.registration_mode": "closed",
    "llm.allow_user_keys": False,
    "orchestration.default_permission_level": "confirm",
    "storage.default_quota_bytes": 0,
}


def _masked_value(spec: PlatformKeySpec, value: Any) -> Any:
    if spec.secret and spec.value_type == "string":
        return SECRET_MASK if isinstance(value, str) and value else ""
    return value


def effective_storage_config(base: StorageConfig, pc: PlatformConfigService) -> StorageConfig:
    """Baseline ``StorageConfig`` ⊕ hot-reloadable ``storage.default_quota_bytes``."""
    return replace(
        base,
        default_quota_bytes=pc.get("storage.default_quota_bytes", base.default_quota_bytes),
    )


def ops_readonly_from_settings(
    settings: AtlasSettings,
    *,
    effective_search_provider: str | None = None,
    web_search_overridden_by_extension: bool = False,
) -> dict[str, Any]:
    """Ops-layer values & 7 deploy-only security boundaries for read-only diagnostics."""
    return {
        "app.name": settings.app_name,
        "app.debug": settings.debug,
        "database.url": _redact_url(settings.database.url),
        "storage.root": settings.storage.root,
        "redis.enabled": settings.redis.enabled,
        "redis.url": _redact_url(settings.redis.url),
        "container.runtime": settings.container.runtime,
        "container.default_image": settings.container.default_image,
        "hpc.enabled": settings.hpc.enabled,
        "hpc.client_type": settings.hpc.client_type,
        "monitoring.log_level": settings.monitoring.log_level,
        "monitoring.metrics_enabled": settings.monitoring.metrics_enabled,
        "monitoring.tracing_enabled": settings.monitoring.tracing_enabled,
        "monitoring.otel_service_name": settings.monitoring.otel_service_name,
        "llm.catalog_path": settings.llm.catalog_path,
        "auth.csrf_secret": "***",
        "orchestration.tool_calling_mode": settings.orchestration.tool_calling_mode,
        "search.provider": (
            effective_search_provider
            if effective_search_provider is not None
            else settings.search.provider
        ),
        "search.provider_overridden_by_extension": bool(web_search_overridden_by_extension),
        "search.tavily_api_key_configured": bool(settings.search.tavily_api_key),
        "search.anysearch_api_key_configured": bool(settings.search.anysearch_api_key),
        "search.doubao_api_key_configured": bool(settings.search.doubao_api_key),
        # 7 deploy-only host security boundaries (YAML/env only; never writable via DB).
        "mcp.enabled": settings.mcp.enabled,
        "mcp.allow_stdio": settings.mcp.allow_stdio,
        "mcp.allow_private_urls": settings.mcp.allow_private_urls,
        "mcp.oauth_public_base_url": _redact_url(settings.mcp.oauth_public_base_url),
        "mcp.stdio_allowlist": list(settings.mcp.stdio_allowlist),
        "mcp.idle_ttl_seconds": settings.mcp.idle_ttl_seconds,
        "remote_compute.enabled": settings.remote_compute.enabled,
        "remote_compute.allow_private_hosts": settings.remote_compute.allow_private_hosts,
        "remote_compute.allowed_cidrs": list(settings.remote_compute.allowed_cidrs),
    }


def _redact_url(url: str) -> str:
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return url


def _encrypt_platform_secret(spec: PlatformKeySpec, value: Any, *, key: str | None) -> Any:
    if spec.secret and spec.value_type == "string" and isinstance(value, str) and value:
        return f"{_SECRET_CIPHER_PREFIX}{encrypt_secret(value, secret=key)}"
    return value


def _safe_load_db_value(
    spec: PlatformKeySpec,
    value: Any,
    *,
    encryption_key: str | None = None,
) -> tuple[bool, Any]:
    """Validate a persisted DB row; flag malformed/corrupt rows without logging raw payloads."""
    if value is CORRUPT:
        return False, None
    decoded = value
    if (
        spec.secret
        and spec.value_type == "string"
        and isinstance(value, str)
        and value.startswith(_SECRET_CIPHER_PREFIX)
    ):
        token = value[len(_SECRET_CIPHER_PREFIX) :]
        try:
            decoded = decrypt_secret(token, secret=encryption_key)
        except EncryptionError:
            logger.warning("platform_config.secret_decrypt_failed key=%s", spec.key)
            return False, None
    try:
        # Allow empty/non-empty persisted secret strings; reject SECRET_MASK placeholders.
        return True, validate_platform_value(spec, decoded)
    except ValueError:
        logger.warning("ignoring invalid app_config row for key %s", spec.key)
        return False, None


class PlatformConfigService:
    def __init__(
        self,
        *,
        settings: AtlasSettings,
        app_config: AppConfigRepository,
        web_search_overridden_by_extension: bool = False,
        bundle_validator: BundleValidator | None = None,
    ) -> None:
        self._settings = settings
        self._app_config = app_config
        self._baseline = baselines_from_settings(settings)
        self._overrides: dict[str, Any] = {}
        self._invalid_keys: set[str] = set()
        self._hooks: dict[str, ReloadHook] = {}
        self._lock = asyncio.Lock()
        self._web_search_overridden_by_extension = bool(web_search_overridden_by_extension)
        self._bundle_validator = bundle_validator

    @asynccontextmanager
    async def write_lock(self) -> AsyncIterator[None]:
        """Serialize single-instance config writes and coupled catalog mutations."""
        async with self._lock:
            yield

    def set_bundle_validator(self, validator: BundleValidator | None) -> None:
        self._bundle_validator = validator

    def set_web_search_overridden_by_extension(self, overridden: bool) -> None:
        self._web_search_overridden_by_extension = bool(overridden)

    @property
    def web_search_overridden_by_extension(self) -> bool:
        return self._web_search_overridden_by_extension

    def set_hook(self, key: str, hook: ReloadHook) -> None:
        if key not in PLATFORM_KEYS_BY_NAME:
            raise KeyError(f"unknown platform key: {key}")
        self._hooks[key] = hook

    def _baseline_value(self, key: str) -> Any:
        if key in self._baseline:
            return self._baseline[key]
        return PLATFORM_KEYS_BY_NAME[key].default

    def _invalid_value(self, key: str) -> Any:
        if key in _FAIL_CLOSED_DEFAULTS:
            return _FAIL_CLOSED_DEFAULTS[key]
        return self._baseline_value(key)

    def _raw_effective_from(
        self, overrides: Mapping[str, Any], invalid_keys: set[str] | frozenset[str] = frozenset()
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for spec in PLATFORM_KEY_SPECS:
            if spec.key in overrides:
                result[spec.key] = overrides[spec.key]
            elif spec.key in invalid_keys:
                result[spec.key] = self._invalid_value(spec.key)
            else:
                result[spec.key] = self._baseline_value(spec.key)
        return result

    def _drop_inconsistent_ratios(self, overrides: dict[str, Any], invalid_keys: set[str]) -> None:
        candidate = self._raw_effective_from(overrides, invalid_keys)
        try:
            validate_platform_bundle(candidate, touched=COMPRESSION_RATIO_KEYS)
        except ValueError:
            logger.warning(
                "ignoring inconsistent compression/compaction ratios in app_config; "
                "falling back to defaults"
            )
            for key in COMPRESSION_RATIO_KEYS:
                overrides.pop(key, None)

    def _encryption_key(self) -> str | None:
        return self._settings.llm.encryption_key or None

    async def _load_overrides_from_db(
        self, *, drop_inconsistent_ratios: bool = True
    ) -> tuple[dict[str, Any], set[str]]:
        raw = await self._app_config.list_entries()
        enc_key = self._encryption_key()
        overrides: dict[str, Any] = {}
        invalid_keys: set[str] = set()
        for key, value in raw.items():
            name = str(key)
            spec = PLATFORM_KEYS_BY_NAME.get(name)
            if spec is None or not spec.writable:
                continue
            ok, validated = _safe_load_db_value(spec, value, encryption_key=enc_key)
            if ok:
                overrides[name] = validated
            else:
                invalid_keys.add(name)
        if drop_inconsistent_ratios:
            self._drop_inconsistent_ratios(overrides, invalid_keys)
        return overrides, invalid_keys

    async def reload(self) -> None:
        """Load overrides from DB and fire hooks for all hooked keys."""
        async with self._lock:
            overrides, invalid_keys = await self._load_overrides_from_db()
            self._overrides = overrides
            self._invalid_keys = invalid_keys
            keys_to_notify = set(self._overrides) | set(self._invalid_keys) | set(self._hooks)
            for key in sorted(keys_to_notify):
                await self._fire_hook(key, self.get(key))

    async def refresh(self) -> bool:
        """Refresh overrides from DB; fire hooks only for keys whose effective value changed."""
        async with self._lock:
            previous = dict(self._overrides)
            previous_invalid = set(self._invalid_keys)
            previous_effective = self._raw_effective_from(previous, previous_invalid)
            overrides, invalid_keys = await self._load_overrides_from_db()
            if overrides == previous and invalid_keys == previous_invalid:
                return False
            self._overrides = overrides
            self._invalid_keys = invalid_keys
            new_effective = self._raw_effective_from(overrides, invalid_keys)
            changed = [
                key
                for key in PLATFORM_KEYS_BY_NAME
                if previous_effective.get(key) != new_effective.get(key)
            ]
            for key in changed:
                await self._fire_hook(key, new_effective[key])
            return True

    def get(self, key: str, default: Any = None) -> Any:
        spec = PLATFORM_KEYS_BY_NAME.get(key)
        if spec is None:
            return default
        if key in self._overrides:
            return self._overrides[key]
        if key in self._invalid_keys:
            return self._invalid_value(key)
        return self._baseline_value(key)

    async def get_current_unlocked(self, key: str, default: Any = None) -> Any:
        """Fresh DB-backed value without acquiring ``write_lock``."""
        spec = PLATFORM_KEYS_BY_NAME.get(key)
        if spec is None:
            return default
        if spec.writable:
            exists, override = await self._app_config.get_entry(key)
            if exists:
                ok, validated = _safe_load_db_value(
                    spec, override, encryption_key=self._encryption_key()
                )
                return validated if ok else self._invalid_value(key)
        return self._baseline_value(key)

    async def get_current(self, key: str, default: Any = None) -> Any:
        """Fresh DB-backed value for a managed key; unknown/retired keys NEVER query DB."""
        return await self.get_current_unlocked(key, default)

    async def get_group_current(self, keys: Sequence[str]) -> dict[str, Any]:
        """Read a group of managed keys in one DB query so callers never mix versions."""
        unique = list(dict.fromkeys(keys))
        managed = [
            key
            for key in unique
            if (spec := PLATFORM_KEYS_BY_NAME.get(key)) is not None and spec.writable
        ]
        entries = await self._app_config.get_entries(managed) if managed else {}
        enc_key = self._encryption_key()
        result: dict[str, Any] = {}
        for key in unique:
            spec = PLATFORM_KEYS_BY_NAME.get(key)
            if spec is None:
                result[key] = None
                continue
            if key in entries:
                ok, validated = _safe_load_db_value(spec, entries[key], encryption_key=enc_key)
                result[key] = validated if ok else self._invalid_value(key)
            else:
                result[key] = self._baseline_value(key)
        return result

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self.get(key, default)
        return bool(value) if value is not None else default

    def get_int(self, key: str, default: int = 0) -> int:
        value = self.get(key, default)
        return int(value) if value is not None else default

    def get_float(self, key: str, default: float = 0.0) -> float:
        value = self.get(key, default)
        return float(value) if value is not None else default

    def effective_map(self) -> dict[str, Any]:
        return {spec.key: _masked_value(spec, self.get(spec.key)) for spec in PLATFORM_KEY_SPECS}

    def overrides_map(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in self._overrides.items():
            spec = PLATFORM_KEYS_BY_NAME.get(key)
            if spec is not None:
                result[key] = _masked_value(spec, value)
        return result

    def snapshot(self) -> dict[str, Any]:
        return {
            "effective": self.effective_map(),
            "overrides": self.overrides_map(),
            "ops_readonly": ops_readonly_from_settings(
                self._settings,
                effective_search_provider=str(self.get("search.provider") or ""),
                web_search_overridden_by_extension=self._web_search_overridden_by_extension,
            ),
            "schema": schema_payload(),
        }

    async def set_value(self, key: str, value: Any) -> Any:
        await self.set_many({key: value})
        return self.get(key)

    async def set_many(
        self,
        updates: Mapping[str, Any],
        *,
        group: str | None = None,
    ) -> list[str]:
        """Atomically validate and persist multiple keys; updates memory only after DB commit."""
        if not updates:
            raise ValueError("updates must not be empty")
        async with self._lock:
            allowed_group_keys: frozenset[str] | None = None
            if group is not None:
                allowed_group_keys = CONFIG_GROUP_KEYS.get(group)
                if allowed_group_keys is None:
                    raise ValueError(f"unknown config group: {group}")
            previous_effective = self._raw_effective_from(self._overrides, self._invalid_keys)
            current_overrides, current_invalid = await self._load_overrides_from_db(
                drop_inconsistent_ratios=False
            )
            prev_db_effective = self._raw_effective_from(current_overrides, current_invalid)
            candidate_overrides = dict(current_overrides)
            candidate_invalid = set(current_invalid)
            to_upsert: dict[str, Any] = {}
            touched: set[str] = set()
            cleared_or_updated_secrets: set[str] = set()
            for key, raw_value in updates.items():
                spec = PLATFORM_KEYS_BY_NAME.get(key)
                if spec is None:
                    raise KeyError(f"unknown platform key: {key}")
                if allowed_group_keys is not None and key not in allowed_group_keys:
                    raise ValueError(f"{key} does not belong to config group {group!r}")
                # secret 键留空语义：空串=不修改（不落库、不动内存），None=显式清除（存空串）
                if spec.secret and spec.value_type == "string" and raw_value == "":
                    continue
                validated = validate_platform_value(spec, raw_value)
                candidate_overrides[key] = validated
                candidate_invalid.discard(key)
                to_upsert[key] = validated
                touched.add(key)
                if spec.secret:
                    cleared_or_updated_secrets.add(key)

            candidate_effective = self._raw_effective_from(candidate_overrides, candidate_invalid)
            # 清空 SMTP 主机与发件账号时同步清除遗留密码（除非本次显式提交了新密码）
            if touched & frozenset(EMAIL_INTEGRATION_KEYS):
                next_host = str(candidate_effective.get("email.smtp") or "").strip()
                next_sender = str(candidate_effective.get("email.from") or "").strip()
                pw_explicitly_set = "email.password" in updates and updates[
                    "email.password"
                ] not in (
                    None,
                    "",
                )
                had_pw = (
                    bool(str(prev_db_effective.get("email.password") or ""))
                    or "email.password" in current_overrides
                    or "email.password" in current_invalid
                )
                if not next_host and not next_sender and not pw_explicitly_set and had_pw:
                    candidate_overrides["email.password"] = ""
                    candidate_invalid.discard("email.password")
                    to_upsert["email.password"] = ""
                    touched.add("email.password")
                    cleared_or_updated_secrets.add("email.password")
                    candidate_effective["email.password"] = ""

            validate_platform_bundle(
                candidate_effective,
                touched=touched,
                previous_effective=prev_db_effective,
                cleared_or_updated_secrets=cleared_or_updated_secrets,
            )
            if self._bundle_validator is not None:
                maybe = self._bundle_validator(candidate_effective, frozenset(touched))
                if maybe is not None:
                    await maybe

            enc_key = self._encryption_key()
            stored_upserts = {
                key: _encrypt_platform_secret(PLATFORM_KEYS_BY_NAME[key], val, key=enc_key)
                for key, val in to_upsert.items()
            }
            await self._app_config.apply_changes(upserts=stored_upserts)
            if not (touched & frozenset(COMPRESSION_RATIO_KEYS)):
                self._drop_inconsistent_ratios(candidate_overrides, candidate_invalid)
                candidate_effective = self._raw_effective_from(
                    candidate_overrides, candidate_invalid
                )
            self._overrides = candidate_overrides
            self._invalid_keys = candidate_invalid
            changed_keys = set(to_upsert) | {
                key
                for key in PLATFORM_KEYS_BY_NAME
                if previous_effective.get(key) != candidate_effective.get(key)
            }
            for key in sorted(changed_keys):
                await self._fire_hook(key, candidate_effective[key])
            return list(to_upsert.keys())

    async def reset_keys(self, keys: Sequence[str]) -> list[str]:
        """Atomically delete DB overrides for ``keys`` so built-in defaults apply."""
        unique_keys = list(dict.fromkeys(keys))
        if not unique_keys:
            raise ValueError("keys must not be empty")
        async with self._lock:
            previous_effective = self._raw_effective_from(self._overrides, self._invalid_keys)
            current_overrides, current_invalid = await self._load_overrides_from_db(
                drop_inconsistent_ratios=False
            )
            prev_db_effective = self._raw_effective_from(current_overrides, current_invalid)
            candidate_overrides = dict(current_overrides)
            candidate_invalid = set(current_invalid)
            cleared_or_updated_secrets: set[str] = set()
            for key in unique_keys:
                spec = PLATFORM_KEYS_BY_NAME.get(key)
                if spec is None:
                    raise KeyError(f"unknown platform key: {key}")
                candidate_overrides.pop(key, None)
                candidate_invalid.discard(key)
                if spec.secret:
                    cleared_or_updated_secrets.add(key)

            to_delete = list(unique_keys)
            touched = set(unique_keys)
            candidate_effective = self._raw_effective_from(candidate_overrides, candidate_invalid)
            if touched & frozenset(EMAIL_INTEGRATION_KEYS):
                next_host = str(candidate_effective.get("email.smtp") or "").strip()
                next_sender = str(candidate_effective.get("email.from") or "").strip()
                had_pw = (
                    bool(str(prev_db_effective.get("email.password") or ""))
                    or "email.password" in current_overrides
                    or "email.password" in current_invalid
                )
                if not next_host and not next_sender and had_pw:
                    candidate_overrides.pop("email.password", None)
                    candidate_invalid.discard("email.password")
                    if "email.password" not in to_delete:
                        to_delete.append("email.password")
                    touched.add("email.password")
                    cleared_or_updated_secrets.add("email.password")
                    candidate_effective["email.password"] = ""

            validate_platform_bundle(
                candidate_effective,
                touched=touched,
                previous_effective=prev_db_effective,
                cleared_or_updated_secrets=cleared_or_updated_secrets,
            )
            if self._bundle_validator is not None:
                maybe = self._bundle_validator(candidate_effective, frozenset(touched))
                if maybe is not None:
                    await maybe

            await self._app_config.apply_changes(deletes=to_delete)
            if not (touched & frozenset(COMPRESSION_RATIO_KEYS)):
                self._drop_inconsistent_ratios(candidate_overrides, candidate_invalid)
                candidate_effective = self._raw_effective_from(
                    candidate_overrides, candidate_invalid
                )
            self._overrides = candidate_overrides
            self._invalid_keys = candidate_invalid
            changed_keys = set(to_delete) | {
                key
                for key in PLATFORM_KEYS_BY_NAME
                if previous_effective.get(key) != candidate_effective.get(key)
            }
            for key in sorted(changed_keys):
                await self._fire_hook(key, candidate_effective[key])
            return to_delete

    async def _fire_hook(self, key: str, value: Any) -> None:
        hook = self._hooks.get(key)
        if hook is not None:
            await hook(key, value)

    def spec(self, key: str) -> PlatformKeySpec | None:
        return PLATFORM_KEYS_BY_NAME.get(key)
