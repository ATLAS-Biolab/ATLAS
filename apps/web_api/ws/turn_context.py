"""Per-turn ``user_context`` shared by WS turns and background turns."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from core.auth.models import User
from core.config.models import AtlasSettings
from core.config.platform_config import PlatformConfigService
from core.llm.settings import project_llm_settings
from core.providers.llm_clients.pool import LlmClientPool


class TurnContextBuilder:
    def __init__(
        self,
        *,
        settings: AtlasSettings,
        platform_config: PlatformConfigService,
        get_user: Callable[[str], Awaitable[User | None]],
        llm_pool: LlmClientPool | None = None,
        record_personal_job: Callable[[str, str, str, str], Awaitable[None]] | None = None,
    ) -> None:
        self._settings = settings
        self._platform = platform_config
        self._get_user = get_user
        self._llm_pool = llm_pool
        self._record_personal_job = record_personal_job

    def permission_level(self, user: User) -> str:
        # 用户级安全级别：preferences > 平台配置默认（R6）
        return (
            user.preferences.get("tool_permission_level")
            or self._platform.get("orchestration.default_permission_level")
            or self._settings.orchestration.default_permission_level
        )

    def apply_llm_settings(self, context: dict[str, Any], user: User) -> None:
        """Refresh user-level LLM selection and thinking prefs into ``context``."""
        raw_llm = user.settings.get("llm")
        raw_dict = raw_llm if isinstance(raw_llm, dict) else {}
        has_stored_selection = bool(str(raw_dict.get("default_selection") or "").strip())
        if self._llm_pool is not None:
            projected = project_llm_settings(
                raw_dict,
                catalog=self._llm_pool.catalog,
                personal_ids=None,
                credentialed_providers=self._llm_pool.credentialed_providers(),
            )
            llm_settings = projected.as_dict()
            selection: str | None = projected.default_selection if has_stored_selection else None
        else:
            llm_settings = {
                key: raw_dict[key]
                for key in ("default_selection", "pinned_models", "thinking")
                if key in raw_dict
            }
            selection = llm_settings.get("default_selection")
        context["llm_settings"] = llm_settings
        if selection:
            context["llm_selection"] = selection
        else:
            context.pop("llm_selection", None)

    def for_user(self, user: User, *, chat_key: str, project_id: str | None) -> dict[str, Any]:
        del chat_key
        ports: dict[str, Any] = {}
        if self._record_personal_job is not None:
            ports["record_personal_job"] = self._record_personal_job
        context: dict[str, Any] = {
            "user_id": user.id,
            "username": user.username,
            "role": user.role.value,
            "tool_permission_level": self.permission_level(user),
            "_ports": ports,
        }
        if project_id is not None:
            context["project_id"] = project_id
        self.apply_llm_settings(context, user)
        return context

    async def for_user_id(
        self, user_id: str, *, chat_key: str, project_id: str | None
    ) -> dict[str, Any] | None:
        """Background turns: None when the user is gone, inactive, banned or retired."""
        user = await self._get_user(user_id)
        if user is None or not user.is_active or user.is_banned or user.account_state != "active":
            return None
        await self._platform.refresh()
        return self.for_user(user, chat_key=chat_key, project_id=project_id)
