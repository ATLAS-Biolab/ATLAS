"""Auxiliary vision model selection.

Deliberately *not* routed through :class:`~core.llm.router.ModelRouter`'s Auto
path. Auto is driven by ``has_multimodal``, so reusing it here would either pick
a model that cannot see images at all, or re-trigger the very same
"images present" rule that asked for an auxiliary analysis in the first place.

Selection order is ``selection`` then ``fallback_chain``, and only when an
operator has configured neither does it discover vision models from the catalog
— a fresh install should degrade rather than error, but an explicit
configuration must never be silently overridden by discovery.
"""

from __future__ import annotations

from collections.abc import Callable

from core.config.models import AuxiliaryVisionConfig
from core.llm.catalog import LlmModel, ModelCatalog


def vision_candidates(
    catalog: ModelCatalog,
    *,
    config: AuxiliaryVisionConfig,
    credentialed_providers: frozenset[str],
    is_blocked: Callable[[LlmModel], bool] | None = None,
    allowed_model_ids: frozenset[str] | None = None,
) -> tuple[LlmModel, ...]:
    """Usable auxiliary vision models, best first.

    A candidate must be enabled, have a credentialed provider, *explicitly*
    declare image support, and not be in an open circuit. "Unknown" modality is
    good enough to send a user's image to their chosen main model, but not to
    silently pick a model on their behalf.
    """
    blocked = is_blocked or (lambda _model: False)

    def usable(model: LlmModel | None) -> bool:
        return (
            model is not None
            and (allowed_model_ids is not None or catalog.is_model_enabled(model.id))
            and (
                model.id in allowed_model_ids
                if allowed_model_ids is not None
                else model.provider_id in credentialed_providers
            )
            and model.declares_image_support()
            and not blocked(model)
        )

    configured = [config.selection, *config.fallback_chain]
    ordered: list[LlmModel] = []
    seen: set[str] = set()
    for model_id in configured:
        if not model_id:
            continue
        model = catalog.get_model(model_id)
        if usable(model) and model.id not in seen:
            seen.add(model.id)
            ordered.append(model)
    if ordered or any(configured):
        # 配过就只认配置：管理员写了名单却因为熔断/停用全不可用时，正确结果是
        # vision_model_unavailable，而不是悄悄换一个他没批准的模型。
        return tuple(ordered)
    discovered = [
        model
        for model in catalog.list_models(
            enabled_only=allowed_model_ids is None,
            sort_by_name=False,
        )
        if usable(model)
    ]
    return tuple(discovered)
