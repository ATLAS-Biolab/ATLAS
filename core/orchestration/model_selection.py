"""Session/turn model selection, routing preview, image capability limits, and title calls.

Extracts model override state, personal-model access checks, sticky-model
resolution, vision-capability prompt gating, and auxiliary session titling out
of ``QuerySession`` so ``QuerySession`` stays focused on session & context
orchestration.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from core.config.models import OrchestrationConfig
from core.llm.catalog import ModelCatalog
from core.llm.personal import PERSONAL_PREFIX, ModelAccessError
from core.llm.router import ModelRouter, ResolvedModel
from core.llm.settings import (
    AUTO_SELECTION,
    LlmSettingsValidationError,
    is_selectable_model,
    normalize_thinking_prefs,
)
from core.media.attachments import WorkspaceAttachment
from core.messages.compaction.overflow import collapse_large_tool_results
from core.messages.compression import (
    estimate_context_tokens,
    estimate_tokens,
    estimate_tools_tokens,
    wire_image_parts,
)
from core.messages.models import UnifiedMessage
from core.orchestration.context_assembler import BuiltContext
from core.orchestration.llm_transport import record_llm_usage
from core.orchestration.prompts import title_prompt
from core.orchestration.query_context import QueryContext, latest_assistant_model_id
from core.orchestration.tool_policy import ToolPolicy
from core.orchestration.tool_schema import tools_to_llm_schema
from core.providers.llm_clients.pool import LlmClientPool
from core.tools.base import Tool

if TYPE_CHECKING:
    from core.usage import UsageMeterService

_TITLE_PREVIEW_SESSION_ID = "web_title_preview"


class TurnModelSelector:
    """Single source of truth for per-session/per-turn model selection and routing."""

    def __init__(
        self,
        *,
        llm_pool: LlmClientPool,
        model_router: ModelRouter,
        model_catalog: ModelCatalog,
        usage_meter: UsageMeterService | None = None,
    ) -> None:
        self.llm_pool = llm_pool
        self.model_router = model_router
        self.model_catalog = model_catalog
        self.usage_meter = usage_meter
        self.session_override: str | None = None
        self.query_override: str | None = None
        self.last_resolved_model: ResolvedModel | None = None

    @property
    def effective_selection(self) -> str | None:
        return self.query_override or self.session_override

    def set_session_override(self, model: str | None) -> None:
        self.session_override = model

    def set_query_override(self, model: str | None) -> None:
        self.query_override = model

    def clear_query_override(self) -> None:
        self.query_override = None

    async def validate_selection(
        self,
        selection: str,
        user_id: str,
        *,
        thinking_effort: str | None = None,
    ) -> None:
        sel = selection.strip()
        if not sel:
            raise LlmSettingsValidationError("model selection must not be empty")
        credentialed = self.llm_pool.credentialed_providers()
        if sel.startswith(PERSONAL_PREFIX):
            personal = self.llm_pool.personal
            if (
                personal is None
                or sel.removeprefix(PERSONAL_PREFIX)
                not in (await personal.access(user_id)).revisions
            ):
                raise ModelAccessError()
        elif sel != AUTO_SELECTION and not is_selectable_model(
            sel,
            catalog=self.model_catalog,
            personal_ids=None,
            credentialed_providers=credentialed,
        ):
            raise LlmSettingsValidationError(f"unknown model: {sel}")
        if thinking_effort is not None:
            effort = thinking_effort.strip()
            if not effort:
                raise LlmSettingsValidationError("thinking_effort must not be empty")
            if sel != AUTO_SELECTION:
                normalize_thinking_prefs(
                    {sel: {"enabled": True, "effort": effort}},
                    catalog=self.model_catalog,
                    personal_ids=None,
                    credentialed_providers=credentialed,
                    strict_effort_for=sel,
                )

    def sticky_model_for(self, active_history: Sequence[UnifiedMessage]) -> str | None:
        """Return the latest active-history assistant model id so Auto stays cache-sticky."""
        return latest_assistant_model_id(active_history)

    def image_limits(self, resolved: ResolvedModel | None) -> tuple[bool, int | None]:
        """Return ``(accepts_images, max_images_per_request)`` for *resolved*."""
        if resolved is None:
            return True, None
        model = self.model_catalog.get_model(resolved.model_id)
        if model is None:
            return True, None
        return model.accepts_images(), model.max_images_per_request

    def accepts_images(self, resolved: ResolvedModel | None) -> bool:
        return self.image_limits(resolved)[0]

    def apply_resolved_to_context(
        self,
        ctx: QueryContext,
        resolved: ResolvedModel,
        *,
        user_id: str | None,
        has_file_read: bool,
        verify_personal_owner: bool = True,
    ) -> None:
        """Bind *resolved* onto *ctx*, verifying personal ownership and vision prompt gates."""
        ctx.resolved_model = resolved
        if resolved.personal_access is not None:
            if verify_personal_owner and resolved.personal_access.user_id != user_id:
                raise ModelAccessError()
            ctx.model_override = resolved.selection_id
        ctx.accepts_images, ctx.max_images_per_request = self.image_limits(resolved)
        want_vision = ctx.accepts_images and not ctx.images_rejected_by_provider and has_file_read
        if ctx.compiled_prompt is not None:
            ctx.compiled_prompt = ctx.compiled_prompt.with_vision(want_vision)
            ctx.system_prompt = ctx.compiled_prompt.render()

    async def preview_resolved_model(
        self,
        *,
        session_id: str,
        user_input: str,
        system_prompt: str,
        config: OrchestrationConfig,
        effective_tools: Sequence[Tool],
        user_context: dict | None = None,
        attachments: Sequence[WorkspaceAttachment] = (),
        active_history: Sequence[UnifiedMessage] | None = None,
    ) -> ResolvedModel:
        wire_tools = tools_to_llm_schema(effective_tools)
        sticky_model_id: str | None = None
        preview_tokens: int | None = None
        has_history_images = False
        if active_history is not None:
            sticky_model_id = latest_assistant_model_id(active_history)
            comp = config.compression
            collapsed, _ = collapse_large_tool_results(
                list(active_history),
                max_chars=comp.tool_result_max_chars,
                preview_chars=comp.tool_result_preview_chars,
                round_max_chars=comp.tool_result_round_max_chars,
            )
            fixed_tokens = estimate_tokens(system_prompt) + estimate_tools_tokens(wire_tools)
            accounting, _ = estimate_context_tokens(
                collapsed,
                fixed_tokens=fixed_tokens,
                system_prompt=system_prompt,
                tools=wire_tools,
                model_id=sticky_model_id,
            )
            preview_tokens = accounting.total_tokens + estimate_tokens(user_input)
            has_history_images = any(bool(wire_image_parts(m)) for m in collapsed)
        policy_cfg = config.tool_policy
        ctx = QueryContext(
            session_id=session_id,
            user_input=user_input,
            system_prompt=system_prompt,
            tools=list(effective_tools),
            attachments=list(attachments),
            user_context=dict(user_context or {}),
            model_override=self.effective_selection,
            sticky_model_id=sticky_model_id,
            tool_policy=ToolPolicy(
                readonly_tools=policy_cfg.readonly_tools,
                side_effect_tools=policy_cfg.side_effect_tools,
                max_readonly_per_iteration=policy_cfg.max_readonly_per_iteration,
            ),
        )
        built = BuiltContext(
            messages=[{"role": "user", "content": user_input}],
            tools=wire_tools,
            diagnostics={},
            packet_tokens=preview_tokens,
            has_images=has_history_images,
        )
        if isinstance(self.model_router, ModelRouter):
            return await self.model_router.resolve_for(
                ctx, built, self.llm_pool, claim_circuit=False
            )
        return await self.model_router.resolve_for(ctx, built, self.llm_pool)

    async def generate_session_title(
        self,
        *,
        first_user_message: str,
        second_user_message: str,
        system_prompt: str,
        config: OrchestrationConfig,
        effective_tools: Sequence[Tool],
        user_context: dict | None = None,
        language: str | None = None,
        username: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> str:
        selection = self.effective_selection
        title_ctx = dict(user_context or {})
        if selection:
            title_ctx["llm_selection"] = selection
        resolved = await self.preview_resolved_model(
            session_id=_TITLE_PREVIEW_SESSION_ID,
            user_input=second_user_message,
            system_prompt=system_prompt,
            config=config,
            effective_tools=effective_tools,
            user_context=title_ctx,
            active_history=None,
        )
        client = self.llm_pool.for_model(resolved)
        response = await client.complete(
            model=resolved.api_model(),
            messages=[
                {"role": "system", "content": title_prompt(language)},
                {
                    "role": "user",
                    "content": (
                        f"First user message:\n{first_user_message}\n\n"
                        f"Second user message:\n{second_user_message}"
                    ),
                },
            ],
            tools=None,
            **resolved.request_kwargs(),
        )
        raw_sid = str(session_id or title_ctx.get("session_id") or "").strip()
        record_sid = "" if raw_sid == _TITLE_PREVIEW_SESSION_ID else raw_sid
        eff_username = str(username or title_ctx.get("username") or "").strip()
        eff_project_id = str(project_id or title_ctx.get("project_id") or "").strip() or None
        if not resolved.is_scripted_fallback:
            raw_usage = response.get("usage") if isinstance(response, dict) else None
            record_llm_usage(
                self.usage_meter,
                username=eff_username,
                model=resolved.model_id,
                usage=raw_usage if isinstance(raw_usage, dict) else None,
                session_id=record_sid,
                project_id=eff_project_id,
                credential_source=resolved.credential_source,
            )
        return str(response.get("content") or "").strip()


__all__ = ["TurnModelSelector"]
