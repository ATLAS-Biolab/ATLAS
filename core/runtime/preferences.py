"""Session-scoped preference cache and durable persistence helper."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from core.llm.thinking import apply_session_thinking_pref
from core.runtime.events import SUPPORTED_LANGUAGES
from core.session.repository import SessionRepository, filter_preference_seed_patch

_MAX_CACHED_PREFS = 1024


class InvalidPreferenceError(ValueError):
    """Raised when a session preference update supplies an invalid value."""

    def __init__(self, message: str, *, code: str = "invalid_request", details: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def project_session_preferences(prefs: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project stored ``preferences_json`` to the canonical REST/SSE shape."""
    data = prefs if isinstance(prefs, Mapping) else {}
    raw_lang = data.get("language")
    language = raw_lang.strip() if isinstance(raw_lang, str) and raw_lang.strip() else None
    raw_sel = data.get("model_override")
    selection = raw_sel.strip() if isinstance(raw_sel, str) and raw_sel.strip() else None
    raw_thinking = data.get("thinking_payload")
    thinking_payload: dict[str, Any] | None = None
    if isinstance(raw_thinking, Mapping):
        projected: dict[str, Any] = {}
        t_sel = raw_thinking.get("selection")
        if isinstance(t_sel, str) and t_sel.strip():
            projected["selection"] = t_sel.strip()
        t_enabled = raw_thinking.get("thinking_enabled")
        if isinstance(t_enabled, bool):
            projected["thinking_enabled"] = t_enabled
        t_effort = raw_thinking.get("thinking_effort")
        if isinstance(t_effort, str) and t_effort.strip():
            projected["thinking_effort"] = t_effort.strip().lower()
        elif t_effort is None and "thinking_effort" in raw_thinking:
            projected["thinking_effort"] = None
        if projected:
            thinking_payload = projected
    return {
        "language": language,
        "selection": selection,
        "thinking_payload": thinking_payload,
    }


def apply_thinking_preferences(ctx: dict[str, Any], prefs: dict[str, Any]) -> None:
    """Apply session-scoped thinking toggle/effort preferences onto *ctx*."""
    raw = prefs.get("thinking_payload")
    if not isinstance(raw, dict):
        return
    payload = dict(raw)
    if not payload.get("selection"):
        effective = str(prefs.get("model_override") or ctx.get("llm_selection") or "").strip()
        if effective and effective != "auto":
            payload["selection"] = effective
    apply_session_thinking_pref(ctx, payload)


class SessionPreferenceCache:
    """Bounded LRU cache + pre-creation dirty buffer for durable session preferences."""

    def __init__(
        self, sessions: SessionRepository, *, max_entries: int = _MAX_CACHED_PREFS
    ) -> None:
        self._sessions = sessions
        self._max_entries = max(1, int(max_entries))
        self._prefs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._dirty: set[str] = set()
        self._versions: dict[str, int] = {}

    def _bump(self, key: str) -> None:
        self._versions[key] = self._versions.get(key, 0) + 1

    @property
    def cache(self) -> OrderedDict[str, dict[str, Any]]:
        return self._prefs

    def put(self, key: str, prefs: dict[str, Any]) -> None:
        self._prefs[key] = dict(prefs)
        self._prefs.move_to_end(key)
        self._bump(key)
        while len(self._prefs) > self._max_entries:
            old_key, _ = self._prefs.popitem(last=False)
            self._dirty.discard(old_key)
            self._versions.pop(old_key, None)

    def sync(self, session_id: str, prefs: dict[str, Any]) -> None:
        key = str(session_id)
        self.put(key, prefs)
        self._dirty.discard(key)

    def pending(self, session_id: str) -> dict[str, Any] | None:
        key = str(session_id)
        if key not in self._dirty:
            return None
        cached = self._prefs.get(key)
        return dict(cached) if cached else None

    def cached(self, session_id: str) -> dict[str, Any]:
        return dict(self._prefs.get(str(session_id)) or {})

    def evict_if_clean(self, key: str) -> None:
        if key not in self._dirty:
            self._prefs.pop(key, None)

    async def load(self, session_id: str, *, refresh: bool = False) -> dict[str, Any]:
        key = str(session_id)
        if not (refresh and key not in self._dirty):
            cached = self._prefs.get(key)
            if cached is not None:
                self._prefs.move_to_end(key)
                return dict(cached)
        version_before = self._versions.get(key, 0)
        stored = await self._sessions.get_preferences(key)
        if key in self._dirty or self._versions.get(key, 0) != version_before:
            latest = self._prefs.get(key)
            if latest is not None:
                return dict(latest)
        self.put(key, stored)
        return dict(stored)

    async def persist_patch(
        self,
        key: str,
        current: dict[str, Any],
        patch: dict[str, Any],
        *,
        seed_keys: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        was_dirty = key in self._dirty
        effective_patch = filter_preference_seed_patch(current, patch, seed_keys)
        merged_local = dict(current)
        for k, v in effective_patch.items():
            if v is None:
                merged_local.pop(k, None)
            else:
                merged_local[k] = v
        if not effective_patch and not was_dirty:
            self.put(key, merged_local)
            return merged_local
        updater = getattr(self._sessions, "update_preferences_with_status", None)
        if callable(updater):
            # When flushing onto a newly created row while other keys are still buffered
            # dirty (e.g. pre-creation language), send the full dirty merge plus explicit
            # removals so unrelated dirty keys are never discarded.
            db_patch = (
                {**merged_local, **{k: None for k, v in effective_patch.items() if v is None}}
                if was_dirty
                else effective_patch
            )
            persisted_dict, updated = (
                await updater(key, db_patch, seed_keys=seed_keys)
                if seed_keys
                else await updater(key, db_patch)
            )
            if updated:
                self._dirty.discard(key)
                self.put(key, persisted_dict)
                return dict(persisted_dict)
            self._dirty.add(key)
            self.put(key, merged_local)
            return dict(merged_local)
        persisted = await self._sessions.update_preferences(key, effective_patch)
        final = dict(persisted or merged_local)
        self._dirty.discard(key)
        self.put(key, final)
        return final

    async def set_language(self, session_id: str, language: str) -> dict[str, Any]:
        if language not in SUPPORTED_LANGUAGES:
            raise InvalidPreferenceError(
                "invalid language",
                code="invalid_language",
                details={"supported": list(SUPPORTED_LANGUAGES)},
            )
        key = str(session_id)
        prefs = await self.load(key, refresh=True)
        if prefs.get("language") == language and key not in self._dirty:
            return prefs
        return await self.persist_patch(key, prefs, {"language": language})

    def apply_to_context(
        self, ctx: dict[str, Any], *, session_id: str, prefs: dict[str, Any]
    ) -> dict[str, Any]:
        if prefs.get("language"):
            ctx["language"] = prefs["language"]
        if prefs.get("model_override"):
            ctx["llm_selection"] = prefs["model_override"]
        apply_thinking_preferences(ctx, prefs)
        pending_prefs = self.pending(session_id)
        if pending_prefs:
            ctx["_pending_preferences"] = pending_prefs
        return ctx


__all__ = [
    "InvalidPreferenceError",
    "SessionPreferenceCache",
    "apply_thinking_preferences",
    "project_session_preferences",
]
