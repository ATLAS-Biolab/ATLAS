"""Model routing — explicit selection and Auto."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.config.models import LlmCircuitConfig, LlmFallbackConfig
from core.llm.catalog import LlmModel, ModelCatalog
from core.llm.circuit import ModelCircuitBreaker, circuit_key
from core.llm.credentials import PLATFORM_SCOPE
from core.llm.personal import (
    PERSONAL_PREFIX,
    ModelAccessError,
    PersonalModelAccess,
    personal_access_key,
    split_personal_key,
)
from core.llm.thinking import resolve_thinking_request
from core.messages.protocol.images import (
    WireTokenBreakdown,
    analyze_wire_tokens,
    wire_has_images,
)

if TYPE_CHECKING:
    from core.orchestration.context_assembler import BuiltContext
    from core.orchestration.query_context import QueryContext
    from core.providers.llm_clients.pool import LlmClientPool


# 路由在"整个部署都没有配置凭证"时返回的伪 provider（见 ModelRouter._resolve_scripted）。
SCRIPTED_PROVIDER_ID = "scripted"
SCRIPTED_FALLBACK_REASONS: frozenset[str] = frozenset({"scripted_fallback", "platform_fallback"})


@dataclass(frozen=True)
class RouteContext:
    context_tokens: int
    has_multimodal: bool
    available_models: tuple[LlmModel, ...]
    sticky_model_id: str | None = None
    wire_tokens: WireTokenBreakdown | None = None

    def tokens_for_model(self, model: LlmModel) -> int:
        """Estimate context tokens using ``model``'s own outbound image caps."""
        if self.wire_tokens is None:
            return self.context_tokens
        return self.wire_tokens.tokens_for(
            accepts_images=model.accepts_images(),
            max_images=model.max_images_per_request,
        )


@dataclass(frozen=True)
class ResolvedModel:
    model_id: str
    provider_id: str
    tool_calling_mode: str
    context_window: int
    max_output_tokens: int
    route_reason: str
    was_auto: bool
    selection_source: str
    wire_model: str | None = None
    thinking: str | None = None
    thinking_effort: str | None = None
    # OpenAI-compat thinking wire. Default DeepSeek ``thinking.type``.
    thinking_param: str = "type"
    # Chat Completions 输出上限字段名。默认 ``max_tokens``。
    output_token_param: str = "max_tokens"
    # 因熔断在选型阶段被跳过的原模型 id；仅用于向用户通告降级。
    degraded_from: str | None = None
    personal_access: PersonalModelAccess | None = field(default=None, repr=False)
    custom_provider_id: str | None = None

    @property
    def personal_access_key(self) -> str:
        return personal_access_key(self.model_id, custom_provider_id=self.custom_provider_id)

    @property
    def selection_id(self) -> str:
        if self.personal_access:
            return f"{PERSONAL_PREFIX}{self.personal_access_key}"
        return self.model_id

    @property
    def is_scripted_fallback(self) -> bool:
        """True when routing selected the local no-credential scripted fallback."""
        return (
            self.provider_id == SCRIPTED_PROVIDER_ID
            or self.route_reason in SCRIPTED_FALLBACK_REASONS
        )

    @property
    def credential_source(self) -> str:
        return "personal" if self.personal_access else "platform"

    def api_model(self) -> str:
        return self.wire_model or self.model_id

    def request_kwargs(self) -> dict[str, Any]:
        """Chat-body extras from the catalog (output cap + thinking).

        ``max_output_tokens`` must go on the wire — OpenAI-compat maps it to
        ``max_tokens`` (MiMo maps it to ``max_completion_tokens``). Leaving it
        out lets the provider default much lower than the catalog (DeepSeek
        vision-exp defaults to 8k).
        """
        kwargs: dict[str, Any] = {}
        if self.max_output_tokens > 0:
            kwargs["max_output_tokens"] = self.max_output_tokens
            if self.output_token_param == "max_completion_tokens":
                kwargs["output_token_param"] = "max_completion_tokens"
        if self.thinking in {"enabled", "disabled"}:
            kwargs["thinking"] = self.thinking
            if self.thinking_param != "type":
                kwargs["thinking_param"] = self.thinking_param
        if self.thinking == "enabled" and self.thinking_effort:
            kwargs["reasoning_effort"] = self.thinking_effort
        return kwargs


class ModelRouter:
    AUTO = "auto"

    def __init__(
        self,
        catalog: ModelCatalog,
        *,
        default_model: str = "",
        default_model_provider: Callable[[], str] | None = None,
        circuit: ModelCircuitBreaker | None = None,
        fallback_config: LlmFallbackConfig | None = None,
        scope_of: Callable[[str], str] | None = None,
        personal_access: PersonalModelAccess | None = None,
        custom_provider_id: str | None = None,
    ) -> None:
        self._catalog = catalog
        self._default_model = default_model
        self._default_model_provider = default_model_provider
        self._circuit = circuit or ModelCircuitBreaker(LlmCircuitConfig())
        self._fallback_config = fallback_config or LlmFallbackConfig()
        # provider → 凭证作用域。由组合根接到 LlmClientPool：熔断与换模都必须按
        # "谁的 key" 隔离，而这个身份是随请求变化的（见 CredentialStore）。
        self._scope_of = scope_of or (lambda _provider_id: PLATFORM_SCOPE)
        self._personal_access = personal_access
        self._custom_provider_id = custom_provider_id

    def set_default_model_provider(self, provider: Callable[[], str] | None) -> None:
        """Inject a dynamic provider returning the effective platform default model id."""
        self._default_model_provider = provider

    def _effective_default_model(self) -> str:
        raw = (
            self._default_model_provider()
            if self._default_model_provider is not None
            else self._default_model
        )
        model_id = str(raw or "").strip()
        return "" if model_id == self.AUTO else model_id

    def for_personal(
        self, access: PersonalModelAccess, *, custom_provider_id: str | None = None
    ) -> ModelRouter:
        return ModelRouter(
            self._catalog,
            default_model=self._default_model,
            default_model_provider=self._default_model_provider,
            circuit=self._circuit,
            fallback_config=self._fallback_config,
            personal_access=access,
            custom_provider_id=custom_provider_id,
        )

    async def _authorize_personal(
        self,
        selection: str,
        *,
        user_id: str,
        pool: LlmClientPool,
        personal_access: PersonalModelAccess | None = None,
    ) -> tuple[ModelRouter, str]:
        """Validate BYOK ownership/revision and return ``(personal_router, catalog_id)``."""
        if pool.personal is None:
            raise ModelAccessError()
        access = personal_access or await pool.personal.access(user_id)
        if access.user_id != user_id:
            raise ModelAccessError()
        access_key = selection.removeprefix(PERSONAL_PREFIX)
        if access_key not in access.revisions:
            raise ModelAccessError()
        catalog_id, custom_pid = split_personal_key(access_key)
        return self.for_personal(access, custom_provider_id=custom_pid), catalog_id

    async def resolve_for(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        pool: LlmClientPool,
        *,
        personal_access: PersonalModelAccess | None = None,
        claim_circuit: bool = True,
    ) -> ResolvedModel:
        selection, source = self.selection_for(ctx)
        user_id = str(ctx.user_context.get("user_id") or "")
        if not selection.startswith(PERSONAL_PREFIX):
            providers = pool.credentialed_providers()
            if not providers and pool.personal and (await pool.personal.access(user_id)).revisions:
                raise ModelAccessError("no_model_available", 503)
            return self.resolve(
                ctx, built, credentialed_providers=providers, claim_circuit=claim_circuit
            )
        router, catalog_id = await self._authorize_personal(
            selection, user_id=user_id, pool=pool, personal_access=personal_access
        )
        available = router._available_models(frozenset())
        return router._resolve_explicit(
            catalog_id,
            ctx,
            built,
            source=source,
            available=available,
            healthy=router._exclude_blocked(available),
            claim_circuit=claim_circuit,
        )

    @property
    def catalog(self) -> ModelCatalog:
        return self._catalog

    @property
    def fallback_config(self) -> LlmFallbackConfig:
        return self._fallback_config

    def set_catalog(self, catalog: ModelCatalog) -> None:
        self._catalog = catalog

    async def resolve_direct(
        self,
        selection: str,
        *,
        user_id: str,
        pool: LlmClientPool,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        selection_source: str = "gateway",
    ) -> ResolvedModel:
        """Resolve an explicit/auto/personal selection strictly (no silent scripted fallback).

        Used by the OpenAI-compatible gateway and other non-orchestration callers so
        provider-level disable checks, BYOK authorization, circuit-breaker awareness,
        and ``ResolvedModel.request_kwargs()`` share one single routing contract.
        """
        normalized = selection.strip()
        if normalized.startswith(PERSONAL_PREFIX):
            router, catalog_id = await self._authorize_personal(
                normalized, user_id=user_id, pool=pool
            )
            model = self._catalog.get_model(catalog_id)
            if model is None or not model.byok_enabled:
                raise ModelAccessError()
            return router._to_resolved(
                model,
                route_reason="user_explicit",
                was_auto=False,
                selection_source=selection_source,
            )

        credentialed = pool.credentialed_providers()
        available = self._available_models(credentialed)
        healthy = self._exclude_blocked(available)
        del tools
        if not normalized or normalized == self.AUTO:
            if not available:
                raise ModelAccessError("no_model_available", 503)
            route_ctx = self._build_wire_route_context(messages, healthy)
            return self._resolve_auto(route_ctx, source=selection_source, claim_circuit=True)

        model = self._catalog.get_model(normalized)
        if (
            model is None
            or not self._catalog.is_model_enabled(normalized)
            or model.provider_id not in credentialed
        ):
            raise ModelAccessError()

        return self._resolve_model_with_circuit_guard(
            model,
            route_ctx_fn=lambda pool_models: self._build_wire_route_context(messages, pool_models),
            source=selection_source,
            healthy=healthy,
            respect_fallback_flag=True,
            claim_circuit=True,
        )

    def resolve_direct_fallback(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        failed: ResolvedModel,
        error_class: str,
        credentialed_providers: frozenset[str],
        excluded: frozenset[str],
    ) -> ResolvedModel | None:
        """Pick a fallback candidate for non-orchestration callers without QueryContext."""
        del tools
        return self._resolve_fallback_core(
            route_ctx_fn=lambda pool_models: self._build_wire_route_context(messages, pool_models),
            failed=failed,
            error_class=error_class,
            credentialed_providers=credentialed_providers,
            excluded=excluded,
            allow_mode_switch=True,
        )

    @property
    def circuit(self) -> ModelCircuitBreaker:
        return self._circuit

    def record_failure(self, resolved: ResolvedModel, *, error_class: str) -> None:
        self._circuit.record_failure(self._key_of(resolved), error_class=error_class)

    def record_success(self, resolved: ResolvedModel) -> None:
        self._circuit.record_success(self._key_of(resolved))

    def _effective_provider_id(self, model: LlmModel) -> str:
        return self._custom_provider_id or model.provider_id

    def _effective_tool_mode(self, model: LlmModel) -> str:
        return "openai" if self._custom_provider_id else model.tool_calling_mode

    def _key_of(self, resolved: ResolvedModel) -> str:
        if resolved.personal_access:
            access_key = resolved.personal_access_key
            return circuit_key(access_key, resolved.personal_access.scope(access_key))
        return circuit_key(resolved.model_id, self._scope_of(resolved.provider_id))

    def _key_for(self, model: LlmModel) -> str:
        if self._personal_access:
            access_key = personal_access_key(model.id, custom_provider_id=self._custom_provider_id)
            return circuit_key(access_key, self._personal_access.scope(access_key))
        return circuit_key(model.id, self._scope_of(model.provider_id))

    def circuit_blocked(self, model: LlmModel) -> bool:
        """只读的熔断查询，供路由外的选型使用（如辅助视觉）。

        走 ``blocked_keys()`` 而非 ``allow()``：后者会推进状态机并消耗半开探针
        配额，用它做过滤等于让每次筛选都偷走一次真实请求的恢复机会。
        """
        return self._key_for(model) in self._circuit.blocked_keys()

    def resolve(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        *,
        credentialed_providers: frozenset[str],
        claim_circuit: bool = True,
    ) -> ResolvedModel:
        selection, source = self.selection_for(ctx)
        if selection.startswith(PERSONAL_PREFIX):
            raise ModelAccessError()
        available = self._available_models(credentialed_providers)
        if not available:
            if credentialed_providers and selection != self.AUTO:
                raise ModelAccessError()
            override = (ctx.model_override or "").strip()
            preferred = (
                override if override and override != self.AUTO else self._effective_default_model()
            )
            return self._resolve_scripted(
                preferred,
                source="platform_fallback",
            )

        # 熔断中的模型不参与选型。这对显式选择同样生效：明知
        # 这个模型正在故障还每轮先撞一次，只是白白让用户多等一次重试退避。
        healthy = self._exclude_blocked(available)
        if selection == self.AUTO:
            route_ctx = self._build_route_context(ctx, built, healthy)
            return self._resolve_auto(
                route_ctx,
                source=source,
                user_context=ctx.user_context,
                claim_circuit=claim_circuit,
            )
        return self._resolve_explicit(
            selection,
            ctx,
            built,
            source=source,
            available=available,
            healthy=healthy,
            claim_circuit=claim_circuit,
        )

    def resolve_fallback(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        *,
        failed: ResolvedModel,
        error_class: str,
        credentialed_providers: frozenset[str],
        excluded: frozenset[str],
    ) -> ResolvedModel | None:
        """调用失败后挑下一个模型；无可用候选返回 None。

        候选池只取自 ``_available_models``，因此管理员禁用的模型/provider 永远
        进不来。``excluded`` 是本轮已经试过的模型。
        """
        return self._resolve_fallback_core(
            route_ctx_fn=lambda pool_models: self._build_route_context(ctx, built, pool_models),
            failed=failed,
            error_class=error_class,
            credentialed_providers=credentialed_providers,
            excluded=excluded,
            allow_mode_switch=ctx.total_iter == 0,
            user_context=ctx.user_context,
        )

    def _resolve_fallback_core(
        self,
        *,
        route_ctx_fn: Callable[[tuple[LlmModel, ...]], RouteContext],
        failed: ResolvedModel,
        error_class: str,
        credentialed_providers: frozenset[str],
        excluded: frozenset[str],
        allow_mode_switch: bool,
        user_context: dict[str, Any] | None = None,
    ) -> ResolvedModel | None:
        if not self._fallback_config.enabled:
            return None
        if failed.personal_access is not None and self._personal_access is None:
            return self.for_personal(
                failed.personal_access, custom_provider_id=failed.custom_provider_id
            )._resolve_fallback_core(
                route_ctx_fn=route_ctx_fn,
                failed=failed,
                error_class=error_class,
                credentialed_providers=credentialed_providers,
                excluded=excluded,
                allow_mode_switch=allow_mode_switch,
                user_context=user_context,
            )
        available = self._available_models(credentialed_providers)
        if not available:
            return None
        route_ctx = route_ctx_fn(available)
        candidates = self._fallback_candidates(
            route_ctx,
            failed=failed,
            excluded=excluded,
            allow_mode_switch=allow_mode_switch,
            error_class=error_class,
        )
        for candidate in candidates:
            # allow() 会推进状态机（消耗半开探针配额），所以只对真正要用的候选调用，
            # 不能在过滤阶段对整个池子调一遍。
            if not self._circuit.allow(self._key_for(candidate)):
                continue
            return self._to_resolved(
                candidate,
                route_reason=f"fallback:{error_class}",
                was_auto=failed.was_auto,
                selection_source=failed.selection_source,
                user_context=user_context,
            )
        return None

    def _fallback_candidates(
        self,
        route_ctx: RouteContext,
        *,
        failed: ResolvedModel,
        excluded: frozenset[str],
        allow_mode_switch: bool,
        error_class: str = "transient",
    ) -> list[LlmModel]:
        # 凭证来源必须保持一致：用户自带 key 的调用只能降级到
        # 同样自带 key 的 provider，反之亦然。否则会跨凭证来源归属。
        failed_scope = self._scope_of(failed.provider_id)
        blocked = self._circuit.blocked_keys()
        # 配额/余额耗尽是**按 key** 的，该 provider 名下所有模型都用同一把 key，
        # 换兄弟模型只会再撞一次同样的 402，白烧掉一次 max_switches 额度。
        drop_provider = failed.provider_id if error_class == "quota_exhausted" else None
        # BYOK 个人凭证绝不静默跨厂商降级（避免个人 DeepSeek 跳到个人 Opus/GPT 产生高额账单）。
        restrict_provider = failed.provider_id if self._personal_access is not None else None
        pool = [
            model
            for model in route_ctx.available_models
            if model.id not in excluded
            and model.id != failed.model_id
            and self._effective_provider_id(model) != drop_provider
            and (
                restrict_provider is None or self._effective_provider_id(model) == restrict_provider
            )
            and self._key_for(model) not in blocked
            and self._scope_of(self._effective_provider_id(model)) == failed_scope
            # 换到装不下当前上下文的模型只会再失败一次。
            and model.context_window >= route_ctx.tokens_for_model(model)
            # 多模态请求降级时不得切到明确不支持图片的纯文本模型。
            and (not route_ctx.has_multimodal or model.accepts_images())
            # 历史里已有该格式的 tool_calls，中途换 mode 会让下一轮请求非法。
            and (allow_mode_switch or self._effective_tool_mode(model) == failed.tool_calling_mode)
        ]
        # Python Timsort is stable: preserves catalog YAML order inside
        # same-provider and cross-provider buckets without alphabetical blind picking.
        return sorted(pool, key=lambda m: self._fallback_sort_key(m, failed))

    def _fallback_sort_key(self, model: LlmModel, failed: ResolvedModel) -> int:
        same_provider = self._effective_provider_id(model) == failed.provider_id
        # prefer_same_provider：先在同 provider 内找（保留延迟/成本特征），
        # 用完再跨 provider（可用性更强的保险）。
        return (
            (0 if same_provider else 1)
            if self._fallback_config.prefer_same_provider
            else (1 if same_provider else 0)
        )

    def selection_for(self, ctx: QueryContext) -> tuple[str, str]:
        if ctx.model_override:
            if ctx.model_override == self.AUTO:
                return self.AUTO, "query_override"
            return ctx.model_override, "query_override"
        meta = ctx.user_context.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("llm_model"):
            return str(meta["llm_model"]), "metadata"
        session_sel = ctx.user_context.get("llm_selection")
        if session_sel:
            return str(session_sel), "session"
        user_settings = ctx.user_context.get("llm_settings") or {}
        if isinstance(user_settings, dict) and user_settings.get("default_selection"):
            return str(user_settings["default_selection"]), "user"
        return self.AUTO, "platform"

    def _build_wire_route_context(
        self,
        messages: list[dict[str, Any]],
        available: tuple[LlmModel, ...],
        *,
        packet_tokens: int | None = None,
        has_images: bool = False,
        sticky_model_id: str | None = None,
    ) -> RouteContext:
        # 优先复用装配/预览阶段已算好的整包水位（含 usage_anchor）；无预估时单次拆出
        # 文本与图片成本（覆盖 image_ref 与 OpenAI image_url），按各候选模型自身图片上限计价。
        wire_tokens: WireTokenBreakdown | None = None
        if packet_tokens is not None and packet_tokens > 0:
            tokens = packet_tokens
        else:
            wire_tokens = analyze_wire_tokens(messages)
            vision_models = [m for m in available if m.accepts_images()]
            if available and not vision_models:
                tokens = wire_tokens.tokens_for(accepts_images=False)
            elif vision_models and all(
                m.max_images_per_request is not None and m.max_images_per_request > 0
                for m in vision_models
            ):
                cap = max(m.max_images_per_request or 0 for m in vision_models)
                tokens = wire_tokens.tokens_for(accepts_images=True, max_images=cap)
            else:
                tokens = wire_tokens.tokens_for(accepts_images=True)
        return RouteContext(
            context_tokens=tokens,
            has_multimodal=has_images or wire_has_images(messages),
            available_models=available,
            sticky_model_id=sticky_model_id,
            wire_tokens=wire_tokens,
        )

    def _build_route_context(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        available: tuple[LlmModel, ...],
    ) -> RouteContext:
        # 结构感知：content 变成块列表后，str() 会把 JSON 标点当文本估价，既低估
        # 图片又用结构噪声污染路由决策。
        return self._build_wire_route_context(
            built.messages,
            available,
            packet_tokens=built.packet_tokens,
            has_images=built.has_images or any(att.kind == "image" for att in ctx.attachments),
            sticky_model_id=ctx.sticky_model_id,
        )

    def _available_models(self, credentialed_providers: frozenset[str]) -> tuple[LlmModel, ...]:
        if self._personal_access is not None:
            return tuple(
                m
                for m in self._catalog.list_models(enabled_only=False, sort_by_name=False)
                if personal_access_key(m.id, custom_provider_id=self._custom_provider_id)
                in self._personal_access.revisions
            )
        models = [
            m
            for m in self._catalog.list_models(sort_by_name=False)
            if m.provider_id in credentialed_providers
        ]
        return tuple(models)

    def _exclude_blocked(self, models: tuple[LlmModel, ...]) -> tuple[LlmModel, ...]:
        blocked = self._circuit.blocked_keys()
        if not blocked:
            return models
        healthy = tuple(m for m in models if self._key_for(m) not in blocked)
        # 全熔断时宁可撞上游拿到真实错误，也不能让候选池空掉退回 scripted 假数据。
        return healthy or models

    def _pick_auto_candidate(self, route_ctx: RouteContext) -> tuple[LlmModel, str]:
        # 1. Session Sticky：同会话锁定已有模型以保护 Prompt Cache；仅在模型不可用、
        #    窗口装不下、或新轮带图且存在原生视觉模型可升级时才切换。
        sticky = self._pick_sticky(route_ctx)
        if sticky is not None:
            reason = (
                "auto:sticky:vision"
                if route_ctx.has_multimodal and sticky.declares_image_support()
                else "auto:sticky"
            )
            return sticky, reason

        # 2. 窗口硬约束优先（LLM-5）：先过滤装得下当前上下文的候选；其中带图优先原生视觉，
        #    否则按 default_model -> YAML 声明顺序确定性选型。
        fitting = tuple(
            m
            for m in route_ctx.available_models
            if m.context_window >= route_ctx.tokens_for_model(m)
        )
        pool = fitting or route_ctx.available_models
        model: LlmModel | None = None
        if route_ctx.has_multimodal:
            vision_pool = tuple(m for m in pool if m.declares_image_support())
            model = self._pick_preferred(vision_pool)
        if model is None:
            model = self._pick_preferred(pool)
        if model is None:
            model = route_ctx.available_models[0]

        reason = (
            "auto:vision"
            if route_ctx.has_multimodal and model.declares_image_support()
            else "auto:default"
        )
        return model, reason

    def _resolve_auto(
        self,
        route_ctx: RouteContext,
        *,
        source: str,
        user_context: dict[str, Any] | None = None,
        claim_circuit: bool = False,
    ) -> ResolvedModel:
        first_pick: tuple[LlmModel, str] | None = None
        remaining = route_ctx.available_models
        while remaining:
            step_ctx = (
                route_ctx
                if remaining is route_ctx.available_models
                else RouteContext(
                    context_tokens=route_ctx.context_tokens,
                    has_multimodal=route_ctx.has_multimodal,
                    available_models=remaining,
                    sticky_model_id=route_ctx.sticky_model_id,
                    wire_tokens=route_ctx.wire_tokens,
                )
            )
            model, reason = self._pick_auto_candidate(step_ctx)
            if first_pick is None:
                first_pick = (model, reason)
            if not claim_circuit or self._circuit.allow(self._key_for(model)):
                return self._to_resolved(
                    model,
                    route_reason=reason,
                    was_auto=True,
                    selection_source=source,
                    user_context=user_context,
                )
            remaining = tuple(m for m in remaining if m.id != model.id)

        assert first_pick is not None
        return self._to_resolved(
            first_pick[0],
            route_reason=first_pick[1],
            was_auto=True,
            selection_source=source,
            user_context=user_context,
        )

    def _pick_sticky(self, route_ctx: RouteContext) -> LlmModel | None:
        if not route_ctx.sticky_model_id:
            return None
        sticky = next(
            (m for m in route_ctx.available_models if m.id == route_ctx.sticky_model_id),
            None,
        )
        if sticky is None:
            return None
        any_fits = any(
            m.context_window >= route_ctx.tokens_for_model(m) for m in route_ctx.available_models
        )
        if sticky.context_window < route_ctx.tokens_for_model(sticky) and any_fits:
            return None
        if (
            route_ctx.has_multimodal
            and not sticky.declares_image_support()
            and any(
                m.declares_image_support()
                and (not any_fits or m.context_window >= route_ctx.tokens_for_model(m))
                for m in route_ctx.available_models
            )
        ):
            return None
        return sticky

    def _pick_preferred(self, pool: Sequence[LlmModel]) -> LlmModel | None:
        """Pick deterministically: effective default model -> catalog YAML declaration order."""
        if not pool:
            return None
        default_model = self._effective_default_model()
        if default_model:
            for model in pool:
                if model.id == default_model:
                    return model
        return pool[0]

    def _resolve_explicit(
        self,
        model_id: str,
        ctx: QueryContext,
        built: BuiltContext,
        *,
        source: str,
        available: tuple[LlmModel, ...],
        healthy: tuple[LlmModel, ...],
        claim_circuit: bool = False,
    ) -> ResolvedModel:
        model = self._catalog.get_model(model_id)
        if model is None or (
            self._personal_access is None and not self._catalog.is_model_enabled(model_id)
        ):
            raise ModelAccessError()
        if model not in available and available:
            raise ModelAccessError()
        return self._resolve_model_with_circuit_guard(
            model,
            route_ctx_fn=lambda pool_models: self._build_route_context(ctx, built, pool_models),
            source=source,
            healthy=healthy,
            user_context=ctx.user_context,
            claim_circuit=claim_circuit,
        )

    def _resolve_model_with_circuit_guard(
        self,
        model: LlmModel,
        *,
        route_ctx_fn: Callable[[tuple[LlmModel, ...]], RouteContext],
        source: str,
        healthy: tuple[LlmModel, ...],
        user_context: dict[str, Any] | None = None,
        respect_fallback_flag: bool = False,
        claim_circuit: bool = False,
    ) -> ResolvedModel:
        resolved = self._to_resolved(
            model,
            route_reason="user_explicit",
            was_auto=False,
            selection_source=source,
            user_context=user_context,
        )
        if model in healthy and (not claim_circuit or self._circuit.allow(self._key_for(model))):
            return resolved
        if respect_fallback_flag and not self._fallback_config.enabled:
            if claim_circuit:
                self._circuit.allow(self._key_for(model))
            return resolved
        # 用户点名的模型正在熔断或半开探针已满：直接选一个健康的，别让他每轮重演一次失败+重试。
        # 换模仍然可见——degraded_from 会经 state_update 告诉用户换了谁。
        route_ctx = route_ctx_fn(healthy)
        substitutes = self._fallback_candidates(
            route_ctx,
            failed=resolved,
            excluded=frozenset(),
            allow_mode_switch=True,
        )
        chosen: LlmModel | None = None
        for candidate in substitutes:
            if not claim_circuit or self._circuit.allow(self._key_for(candidate)):
                chosen = candidate
                break
        if chosen is None:
            # 没有健康替补时仍按用户选择走，让他拿到上游的真实错误。
            return resolved
        return self._to_resolved(
            chosen,
            route_reason="fallback:circuit_open",
            was_auto=False,
            selection_source=source,
            degraded_from=model.id,
            user_context=user_context,
        )

    def _to_resolved(
        self,
        model: LlmModel,
        *,
        route_reason: str,
        was_auto: bool,
        selection_source: str,
        degraded_from: str | None = None,
        user_context: dict[str, Any] | None = None,
    ) -> ResolvedModel:
        if self._personal_access is not None and user_context is not None:
            settings = user_context.get("llm_settings") or {}
            preferences = settings.get("thinking") or {}
            access_key = personal_access_key(model.id, custom_provider_id=self._custom_provider_id)
            selected = preferences.get(f"{PERSONAL_PREFIX}{access_key}")
            user_context = {
                **user_context,
                "llm_settings": {**settings, "thinking": {model.id: selected} if selected else {}},
            }
        thinking, effort = resolve_thinking_request(model, user_context=user_context)
        provider = self._catalog.get_provider(model.provider_id)
        thinking_param = provider.thinking_param if provider is not None else "type"
        output_token_param = provider.output_token_param if provider is not None else "max_tokens"
        return ResolvedModel(
            model_id=model.id,
            provider_id=self._effective_provider_id(model),
            tool_calling_mode=self._effective_tool_mode(model),
            context_window=model.context_window,
            max_output_tokens=model.max_output_tokens,
            route_reason=route_reason,
            was_auto=was_auto,
            selection_source=selection_source,
            wire_model=model.wire_model,
            thinking=thinking,
            thinking_effort=effort,
            thinking_param=thinking_param,
            output_token_param=output_token_param,
            degraded_from=degraded_from,
            personal_access=self._personal_access,
            custom_provider_id=self._custom_provider_id,
        )

    def _resolve_scripted(self, model_id: str, *, source: str) -> ResolvedModel:
        resolved_id = str(model_id or "").strip()
        if not resolved_id:
            enabled = self._catalog.list_models(enabled_only=True, sort_by_name=False)
            resolved_id = enabled[0].id if enabled else "default"
        return ResolvedModel(
            model_id=resolved_id,
            provider_id=SCRIPTED_PROVIDER_ID,
            tool_calling_mode="generic",
            # The scripted fallback stands in for real models (200k+ windows) when no
            # provider is credentialed. It cannot run LLM summarization, so its window
            # must comfortably hold the full builtin tool schema plus a normal turn of
            # history; an over-tight window would spuriously raise ContextOverBudget in
            # non-compaction flows. Kept modest ("test-sized") but realistic.
            context_window=32768,
            # Reserved output stays modest relative to the window so the fallback leaves
            # room for system + tool prompts. Budget reserves the model's max_output.
            max_output_tokens=1024,
            route_reason="scripted_fallback",
            was_auto=False,
            selection_source=source,
        )
