"""Auxiliary vision stage.

An orchestration stage, **not** a tool: it is never registered in
``ToolRegistry``, so the model can neither see nor call it. Making it a tool
would have created three problems at once — the auxiliary model could recurse
into vision analysis, tool registration would have to become conditional on the
main model's capabilities, and under a vision-capable main model the tool's mere
presence would tempt the model to ask for a text description instead of just
looking at the picture.

It runs between ``ContextAssembler`` and ``LlmCaller``, and only when the main
model *explicitly* declares it cannot accept images.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.config.models import MultimodalConfig
from core.llm.catalog import LlmModel, ModelCatalog
from core.llm.errors import VisionAnalysisFailedError, VisionModelUnavailableError
from core.llm.personal import personal_access_key, split_personal_key
from core.llm.router import SCRIPTED_PROVIDER_ID, ModelRouter
from core.llm.vision_selection import vision_candidates
from core.media.normalize import VisionImageCache
from core.messages.context import MessageContext
from core.messages.models import DisplayMessage, MessageType, UnifiedMessage
from core.messages.protocol.images import (
    collect_image_keys,
    image_ref_key,
    iter_image_refs,
    messages_since_last_user,
    text_block,
)
from core.messages.store import MessageStore
from core.monitoring import get_logger
from core.orchestration.context_assembler import BuiltContext
from core.orchestration.llm_transport import record_llm_usage
from core.orchestration.query_context import QueryContext
from core.orchestration.request_images import resolve_request_images, workspace_scope_from
from core.orchestration.vision_prompt import (
    VISION_ANALYSIS_PROMPT_VERSION,
    VISION_ANALYST_SYSTEM_PROMPT,
    vision_analysis_preamble,
    vision_analysis_request,
)
from core.providers.llm_clients.pool import LlmClientPool

if TYPE_CHECKING:
    from core.usage import UsageMeterService

logger = get_logger(__name__)

ANALYZED_IMAGE_REFS_META = "image_refs"
_LEGACY_ANALYZED_ASSET_IDS_META = "asset_ids"


@dataclass(frozen=True)
class _Analysis:
    text: str
    model: LlmModel
    image_refs: tuple[str, ...]
    duration_ms: float


class VisionAnalyzer:
    def __init__(
        self,
        *,
        pool: LlmClientPool,
        catalog: ModelCatalog,
        router: ModelRouter,
        config: MultimodalConfig,
        store: MessageStore,
        context: MessageContext,
        storage_root: str | None = None,
        image_cache: VisionImageCache | None = None,
        usage_meter: UsageMeterService | None = None,
    ) -> None:
        self._pool = pool
        self._catalog = catalog
        self._router = router
        self._config = config
        self._store = store
        self._context = context
        self._storage_root = storage_root
        self._image_cache = image_cache
        self._usage_meter = usage_meter

    def should_run(self, ctx: QueryContext, built: BuiltContext) -> bool:
        """True when this turn needs a text stand-in for images it carries."""
        if not (self._config.enabled and self._config.auxiliary_vision.enabled):
            return False
        resolved = ctx.resolved_model
        if resolved is None:
            return False
        model = self._catalog.get_model(resolved.model_id)
        # "未声明"按能看图处理：本地拒绝会把自建网关整条堵死。但 provider 已经
        # 明确拒图时（ctx.images_rejected_by_provider），未知也必须走这一阶段，
        # 否则用户只看到一句"模型接口报错"。
        if model is None:
            if not ctx.images_rejected_by_provider:
                return False
        elif model.accepts_images() and not ctx.images_rejected_by_provider:
            return False
        return bool(self._pending_image_refs(ctx, built))

    async def run(
        self,
        ctx: QueryContext,
        built: BuiltContext,
    ) -> AsyncIterator[DisplayMessage]:
        """Analyse this turn's images and persist the result as its own message."""
        pending = self._pending_image_refs(ctx, built)
        if not pending:
            return
        analysis = await self._analyse(ctx, built, pending)
        await self._persist(ctx, analysis)
        return
        yield  # pragma: no cover — keep this an async generator for IterationLoop

    def _pending_image_refs(self, ctx: QueryContext, built: BuiltContext) -> tuple[str, ...]:
        on_this_turn = collect_image_keys(messages_since_last_user(built.messages))
        if not on_this_turn:
            return ()
        analyzed = analyzed_image_refs(self._context.get_all(ctx.session_id))
        return tuple(ref_key for ref_key in on_this_turn if ref_key not in analyzed)

    async def _analyse(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        pending: tuple[str, ...],
    ) -> _Analysis:
        access = ctx.resolved_model.personal_access if ctx.resolved_model else None
        custom_pid = ctx.resolved_model.custom_provider_id if ctx.resolved_model else None
        allowed_ids = (
            frozenset(
                catalog_id
                for key in access.revisions
                for catalog_id, key_custom_pid in (split_personal_key(key),)
                if key_custom_pid == custom_pid
            )
            if access
            else None
        )
        candidates = vision_candidates(
            self._catalog,
            config=self._config.auxiliary_vision,
            credentialed_providers=self._pool.credentialed_providers(),
            is_blocked=(
                self._router.for_personal(access, custom_provider_id=custom_pid).circuit_blocked
                if access
                else self._router.circuit_blocked
            ),
            allowed_model_ids=allowed_ids,
        )
        if not candidates:
            raise VisionModelUnavailableError(
                "no auxiliary vision model is available for image analysis",
            )
        aux = self._config.auxiliary_vision
        attempted: list[str] = []
        last_error: Exception | None = None
        timed_out = False
        for model in candidates:
            attempted.append(model.id)
            started = time.monotonic()
            try:
                text = await asyncio.wait_for(
                    self._call(ctx, built, model, pending),
                    timeout=aux.timeout_seconds,
                )
            except TimeoutError as exc:
                last_error = exc
                timed_out = True
                logger.warning(
                    "vision.analysis_timeout",
                    model=model.id,
                    provider=model.provider_id,
                    timeout_seconds=aux.timeout_seconds,
                    session_id=ctx.session_id,
                )
                continue
            except Exception as exc:
                last_error = exc
                timed_out = False
                logger.warning(
                    "vision.analysis_failed",
                    model=model.id,
                    provider=model.provider_id,
                    error=str(exc),
                    session_id=ctx.session_id,
                )
                continue
            duration_ms = (time.monotonic() - started) * 1000.0
            if not text.strip():
                last_error = VisionAnalysisFailedError(
                    f"vision model {model.id} returned an empty analysis",
                    model_id=model.id,
                )
                timed_out = False
                logger.warning("vision.analysis_empty", model=model.id, session_id=ctx.session_id)
                continue
            # 只记模型、张数与耗时：完整分析文本禁止进日志。
            logger.info(
                "vision.analysis_ok",
                multimodal_route="auxiliary_vision",
                main_model_id=ctx.resolved_model.model_id if ctx.resolved_model else "",
                vision_model_id=model.id,
                image_count=len(pending),
                prompt_version=VISION_ANALYSIS_PROMPT_VERSION,
                duration_ms=round(duration_ms, 1),
                session_id=ctx.session_id,
            )
            return _Analysis(
                text=text.strip(),
                model=model,
                image_refs=pending,
                duration_ms=duration_ms,
            )
        raise VisionAnalysisFailedError(
            "every auxiliary vision candidate failed: " + ", ".join(attempted),
            model_id=attempted[-1] if attempted else "",
            attempted=tuple(attempted),
            timed_out=timed_out,
        ) from last_error

    async def _call(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        model: LlmModel,
        pending: tuple[str, ...],
    ) -> str:
        """One shot: platform prompt, this turn's question, the images. No tools.

        The main session history is deliberately absent — it costs tokens the
        analysis does not need and would drag prior tool output (and prior
        injected image text) into a call whose only job is to look at pixels.
        """
        messages = await self._vision_messages(ctx, built, model, pending)
        access = ctx.resolved_model.personal_access if ctx.resolved_model else None
        custom_pid = ctx.resolved_model.custom_provider_id if ctx.resolved_model else None
        client = (
            self._pool.personal_client(
                personal_access_key(model.id, custom_provider_id=custom_pid), access
            )
            if access
            else self._pool.get(model.provider_id)
        )
        provider = self._catalog.get_provider(model.provider_id)
        request_kwargs: dict[str, object] = {
            "max_output_tokens": self._config.auxiliary_vision.max_output_tokens,
        }
        if provider is not None and provider.output_token_param == "max_completion_tokens":
            request_kwargs["output_token_param"] = "max_completion_tokens"
        if model.supports_thinking():
            request_kwargs["thinking"] = "disabled"
            if provider is not None and provider.thinking_param != "type":
                request_kwargs["thinking_param"] = provider.thinking_param
        response = await client.complete(
            model=model.api_model(),
            messages=messages,
            tools=None,
            **request_kwargs,
        )
        if access is not None or model.provider_id != SCRIPTED_PROVIDER_ID:
            raw_usage = response.get("usage") if isinstance(response, dict) else None
            record_llm_usage(
                self._usage_meter,
                username=ctx.username,
                model=model.id,
                usage=raw_usage if isinstance(raw_usage, dict) else None,
                session_id=ctx.session_id,
                project_id=ctx.project_id,
                credential_source="personal" if access is not None else "platform",
            )
        return str(response.get("content") or "")

    async def _vision_messages(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        model: LlmModel,
        pending: tuple[str, ...],
    ) -> list[dict]:
        refs = [
            dict(block)
            for block in iter_image_refs(built.messages)
            if image_ref_key(block) in pending
        ]
        content: list[dict] = [
            text_block(vision_analysis_request(ctx.user_input, image_count=len(refs)))
        ]
        content.extend(refs)
        resolved = await resolve_request_images(
            [{"role": "user", "content": content}],
            storage_root=self._storage_root,
            workspace_scope=workspace_scope_from(ctx.user_context),
            user_id=str(ctx.user_context.get("user_id") or "") or None,
            config=self._config,
            cache=self._image_cache,
            max_request_image_bytes=self._config.max_request_image_bytes,
            max_images=model.max_images_per_request,
            detail=model.default_image_detail,
        )
        return [
            {"role": "system", "content": VISION_ANALYST_SYSTEM_PROMPT},
            *resolved.messages,
        ]

    async def _persist(self, ctx: QueryContext, analysis: _Analysis) -> UnifiedMessage:
        preamble = vision_analysis_preamble(
            model_display=analysis.model.display_name,
            image_count=len(analysis.image_refs),
        )
        message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.VISION_ANALYSIS,
            content=f"{preamble}\n\n{analysis.text}",
            display_content=analysis.text,
            metadata={
                "vision_model_id": analysis.model.id,
                "vision_provider_id": analysis.model.provider_id,
                "prompt_version": VISION_ANALYSIS_PROMPT_VERSION,
                "route_reason": "main_model_text_only",
                ANALYZED_IMAGE_REFS_META: list(analysis.image_refs),
            },
            message_index=await self._store.next_index(ctx.session_id),
        )
        await self._store.append(message)
        self._context.append(message)
        return message


def analyzed_image_refs(messages: list[UnifiedMessage]) -> frozenset[str]:
    """Image refs already covered by a vision analysis in this session."""
    seen: set[str] = set()
    for message in messages:
        if message.message_type is not MessageType.VISION_ANALYSIS:
            continue
        for key in (ANALYZED_IMAGE_REFS_META, _LEGACY_ANALYZED_ASSET_IDS_META):
            raw = message.metadata.get(key)
            if isinstance(raw, list):
                seen.update(str(item) for item in raw if item)
    return frozenset(seen)


def analysis_pointer_for(analyzed: frozenset[str]) -> Callable[[dict], str | None]:
    """Replacement text for an image that already has an analysis in history."""

    def describe(block: dict) -> str | None:
        ref = image_ref_key(block)
        if ref not in analyzed:
            return None
        name = str(block.get("display_name") or block.get("path") or "").strip()
        label = f" ({name})" if name else ""
        return (
            f"[image{label} not shown here: a written analysis of it appears as a "
            "separate message in this conversation — rely on that description, and "
            "do not claim to have seen the image yourself.]"
        )

    return describe
