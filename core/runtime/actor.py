"""Transport-agnostic actor identity and access guard for headless runtime execution (RT-3.2)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.auth.permissions import DEFAULT_PERMISSION_LEVEL
from core.runtime.events import SUPPORTED_LANGUAGES
from core.tools.paths import WorkspaceScope

# Optional per-turn authorization check injected by multi-tenant shells (Web BFF).
# Desktop / local headless callers omit it (always allowed).
AccessGuard = Callable[[], Awaitable[None]]


@dataclass(frozen=True)
class ActorContext:
    """Pure domain actor context — zero HTTP cookies, CSRF tokens, or AuthSessionId."""

    user_id: str
    username: str
    role: str = "user"
    permission_level: str = DEFAULT_PERMISSION_LEVEL
    language: str = "zh-CN"
    llm_settings: dict[str, Any] = field(default_factory=dict)
    llm_selection: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_user_context(
        self,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        ports: dict[str, Any] | None = None,
        review_mode: bool = False,
        session_preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build the canonical ``user_context`` dict for ``TurnExecutor``/``QuerySession``."""
        prefs = dict(session_preferences or {})
        effective_lang = str(prefs.get("language") or self.language or "zh-CN")
        if effective_lang not in SUPPORTED_LANGUAGES:
            effective_lang = "zh-CN"
        effective_llm = dict(self.llm_settings)
        effective_selection = (
            str(prefs.get("model_override") or "").strip()
            or str(prefs.get("llm_selection") or "").strip()
            or (str(self.llm_selection).strip() if self.llm_selection else "")
            or str(effective_llm.get("default_selection") or "").strip()
            or str(effective_llm.get("selection") or "").strip()
        )
        ctx: dict[str, Any] = {
            **self.extra,
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "tool_permission_level": str(
                prefs.get("tool_permission_level")
                or self.permission_level
                or DEFAULT_PERMISSION_LEVEL
            ),
            "language": effective_lang,
            "_ports": dict(ports or {}),
        }
        if effective_llm:
            ctx["llm_settings"] = effective_llm
        if effective_selection:
            ctx["llm_selection"] = effective_selection
        if session_id is not None:
            ctx["session_id"] = session_id
        if project_id is not None:
            ctx["project_id"] = project_id
        if workspace_scope is not None:
            ctx["workspace_scope"] = workspace_scope
        if review_mode:
            ctx["review_mode"] = True
        return ctx

    @classmethod
    def from_user(
        cls,
        user: Any,
        *,
        default_permission_level: str = DEFAULT_PERMISSION_LEVEL,
        language: str | None = None,
    ) -> ActorContext:
        prefs = dict(getattr(user, "preferences", None) or {})
        settings = dict(getattr(user, "settings", None) or {})
        role_raw = getattr(user, "role", "user")
        role_val = role_raw.value if hasattr(role_raw, "value") else str(role_raw or "user")
        llm_raw = settings.get("llm")
        if not isinstance(llm_raw, dict):
            llm_raw = prefs.get("llm")
        llm_dict = dict(llm_raw) if isinstance(llm_raw, dict) else {}
        raw_sel = llm_dict.get("default_selection") or llm_dict.get("selection")
        lang = str(language or prefs.get("language") or "zh-CN")
        if lang not in SUPPORTED_LANGUAGES:
            lang = "zh-CN"
        return cls(
            user_id=str(getattr(user, "id", "")),
            username=str(getattr(user, "username", "") or getattr(user, "id", "")),
            role=role_val,
            permission_level=str(prefs.get("tool_permission_level") or default_permission_level),
            language=lang,
            llm_settings=llm_dict,
            llm_selection=(
                str(raw_sel).strip() if isinstance(raw_sel, str) and raw_sel.strip() else None
            ),
        )
