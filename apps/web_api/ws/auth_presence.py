"""Track live WS connections by auth_session_id for revoke notify (local + Redis fan-out)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from apps.web_api.ws.fanout import WsFanoutHub, auth_topic
from core.auth.credentials import session_storage_key

SendFn = Callable[[dict[str, Any]], Awaitable[None]]


class AuthPresenceHub:
    """Registry: auth_session_id → connection_id → revoke callback.

    When backed by ``WsFanoutHub``, revocations propagate across API instances
    over Redis pub/sub using the dedicated ``auth:<storage_key>`` topic.
    """

    def __init__(self, fanout: WsFanoutHub | None = None) -> None:
        self._fanout = fanout
        self._by_auth: dict[str, dict[str, SendFn]] = {}

    def register(self, *, auth_session_id: str, connection_id: str, send: SendFn) -> None:
        key = session_storage_key(auth_session_id)

        async def _safe(envelope: dict[str, Any]) -> None:
            try:
                await send(envelope)
            except Exception:  # noqa: BLE001 — best-effort revoke notify
                return

        if self._fanout is not None:
            self._fanout.register(auth_topic(key), connection_id, _safe)
            return
        self._by_auth.setdefault(key, {})[connection_id] = _safe

    def unregister(self, *, auth_session_id: str, connection_id: str) -> None:
        key = session_storage_key(auth_session_id)
        if self._fanout is not None:
            self._fanout.unregister(auth_topic(key), connection_id)
            return
        auth_conns = self._by_auth.get(key)
        if auth_conns is not None:
            auth_conns.pop(connection_id, None)
            if not auth_conns:
                self._by_auth.pop(key, None)

    async def notify_auth_sessions(
        self, auth_session_ids: list[str], envelope: dict[str, Any]
    ) -> None:
        seen: set[str] = set()
        for raw_id in auth_session_ids:
            key = session_storage_key(raw_id)
            if key in seen:
                continue
            seen.add(key)
            if self._fanout is not None:
                await self._fanout.publish(auth_topic(key), envelope)
                continue
            for send in list(self._by_auth.get(key, {}).values()):
                await send(envelope)
