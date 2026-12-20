"""Config-driven object-store routing: S3 when fully configured, local otherwise."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.config.platform_config import PlatformConfigService
from core.config.platform_keys import STORAGE_INTEGRATION_KEYS, redact_secrets
from core.monitoring import get_logger
from core.providers.object_store_clients.local import LocalObjectStore
from core.providers.object_store_clients.s3 import S3ObjectStore

logger = get_logger(__name__)

_SECRET_KEYS = ("storage.access_key_id", "storage.secret_access_key")


def _redact_secrets(text: str, values: Mapping[str, str], *, max_len: int | None = None) -> str:
    return redact_secrets(
        text, [values.get(secret_key, "") for secret_key in _SECRET_KEYS], max_len=max_len
    )


class RoutedObjectStore:
    """``ObjectStorePort`` that re-reads platform config on every call (hot reload).

    远程 PUT 失败（异常或非 2xx）→ 降级本地并告警；DELETE 远程失败仅告警——
    本地本来就没有该对象，降级无意义。
    """

    def __init__(
        self,
        platform_config: PlatformConfigService,
        local_root: Path | str,
        *,
        url_prefixes: Mapping[str, str] | None = None,
    ) -> None:
        self._config = platform_config
        self._local = LocalObjectStore(local_root, url_prefixes=url_prefixes)

    @property
    def local(self) -> LocalObjectStore:
        return self._local

    async def _remote(
        self, cfg_snapshot: Mapping[str, Any] | None = None
    ) -> tuple[S3ObjectStore | None, dict[str, str]]:
        raw = (
            cfg_snapshot
            if cfg_snapshot is not None
            else await self._config.get_group_current(STORAGE_INTEGRATION_KEYS)
        )
        values = {key: str(raw.get(key) or "").strip() for key in STORAGE_INTEGRATION_KEYS}
        if not all(values.values()):
            return None, values
        return (
            S3ObjectStore(
                endpoint=values["storage.endpoint"],
                bucket=values["storage.bucket"],
                region=values["storage.region"],
                access_key_id=values["storage.access_key_id"],
                secret_access_key=values["storage.secret_access_key"],
            ),
            values,
        )

    async def put(self, *, key: str, data: bytes, content_type: str) -> str:
        remote, values = await self._remote()
        if remote is None:
            return await self._local.put(key=key, data=data, content_type=content_type)
        try:
            return await remote.put(key=key, data=data, content_type=content_type)
        except Exception as exc:
            logger.warning(
                "object store remote put failed, falling back to local: %s",
                _redact_secrets(f"{type(exc).__name__}: {exc}", values),
            )
            return await self._local.put(key=key, data=data, content_type=content_type)

    async def delete(self, *, key: str) -> None:
        remote, values = await self._remote()
        if remote is None:
            await self._local.delete(key=key)
            return
        try:
            await remote.delete(key=key)
        except Exception as exc:
            logger.warning(
                "object store remote delete failed (no local fallback): %s",
                _redact_secrets(f"{type(exc).__name__}: {exc}", values),
            )

    async def test_connection(
        self, cfg_snapshot: Mapping[str, Any] | None = None
    ) -> tuple[bool, str]:
        """Probe bucket reachability with a signed HEAD request; never leaks credentials."""
        remote, values = await self._remote(cfg_snapshot)
        if remote is None:
            return False, "storage_not_configured"
        try:
            await remote.test_connection()
        except Exception as exc:  # noqa: BLE001 — return sanitized connectivity error
            return False, _redact_secrets(f"{type(exc).__name__}: {exc}", values, max_len=240)
        return True, ""
