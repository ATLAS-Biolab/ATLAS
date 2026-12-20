"""Single source of truth for LLM user settings validation and projection."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from core.llm.catalog import ModelCatalog
from core.llm.personal import PERSONAL_PREFIX, split_personal_key

AUTO_SELECTION = "auto"


class LlmSettingsValidationError(ValueError):
    """Raised when an explicit LLM settings update specifies an invalid value."""


@dataclass(frozen=True)
class NormalizedLlmSettings:
    default_selection: str
    pinned_models: list[str]
    thinking: dict[str, dict[str, object]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "default_selection": self.default_selection,
            "pinned_models": list(self.pinned_models),
            "thinking": {k: dict(v) for k, v in self.thinking.items()},
        }


def is_selectable_model(
    model_id: str,
    *,
    catalog: ModelCatalog,
    personal_ids: AbstractSet[str] | None = frozenset(),
    credentialed_providers: AbstractSet[str] | None = None,
) -> bool:
    """Return whether ``model_id`` can be selected by this user right now.

    Platform enablement checks both model and provider via ``catalog.is_model_enabled``.
    When platform credentials are configured, platform models also require a credentialed
    provider so read/write settings stay aligned with ``/api/auth/llm-models``.
    Personal (BYOK) models stay independent of platform enablement;
    passing ``personal_ids=None`` preserves personal entries for sync runtime contexts
    whose authorization is enforced later by ``ModelRouter.resolve_for``.
    """
    if model_id == AUTO_SELECTION:
        return True
    if model_id.startswith(PERSONAL_PREFIX):
        if personal_ids is None:
            return True
        return model_id.removeprefix(PERSONAL_PREFIX) in personal_ids
    if not catalog.is_model_enabled(model_id):
        return False
    if credentialed_providers:
        model = catalog.get_model(model_id)
        return model is not None and model.provider_id in credentialed_providers
    return True


def _catalog_id_for(selection_id: str) -> str:
    if selection_id.startswith(PERSONAL_PREFIX):
        catalog_id, _ = split_personal_key(selection_id.removeprefix(PERSONAL_PREFIX))
        return catalog_id
    return selection_id


def normalize_pinned_models(
    raw: Iterable[object] | None,
    *,
    catalog: ModelCatalog,
    personal_ids: AbstractSet[str] | None = frozenset(),
    credentialed_providers: AbstractSet[str] | None = None,
) -> list[str]:
    """Keep unique, currently selectable model IDs in order; silently drop stale ones."""
    if raw is None or isinstance(raw, (str, bytes)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        model_id = item.strip()
        if not model_id or model_id == AUTO_SELECTION or model_id in seen:
            continue
        if is_selectable_model(
            model_id,
            catalog=catalog,
            personal_ids=personal_ids,
            credentialed_providers=credentialed_providers,
        ):
            seen.add(model_id)
            out.append(model_id)
    return out


def normalize_thinking_prefs(
    raw: Mapping[str, Any] | None,
    *,
    catalog: ModelCatalog,
    personal_ids: AbstractSet[str] | None = frozenset(),
    credentialed_providers: AbstractSet[str] | None = None,
    strict_effort_for: str | None = None,
) -> dict[str, dict[str, object]]:
    """Normalize per-model thinking preferences and prune disabled/removed models.

    Historical preferences for models that were later disabled by an admin or removed
    from BYOK are silently dropped so they never block updating active settings.
    """
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, dict[str, object]] = {}
    for key, pref in raw.items():
        if not isinstance(key, str) or not isinstance(pref, Mapping):
            continue
        model_id = key.strip()
        if not model_id or model_id == AUTO_SELECTION:
            continue
        enabled = pref.get("enabled")
        if not isinstance(enabled, bool):
            continue
        if not is_selectable_model(
            model_id,
            catalog=catalog,
            personal_ids=personal_ids,
            credentialed_providers=credentialed_providers,
        ):
            continue
        model = catalog.get_model(_catalog_id_for(model_id))
        if model is None or not model.supports_thinking():
            continue
        raw_effort = pref.get("effort")
        effort = raw_effort.strip().lower() if isinstance(raw_effort, str) else ""
        effort_val: str | None = effort or None
        if effort_val and effort_val not in model.thinking_efforts:
            if strict_effort_for is not None and model_id == strict_effort_for:
                raise LlmSettingsValidationError(f"invalid thinking_effort for {model_id}")
            effort_val = None
        if enabled and not effort_val:
            effort_val = model.default_thinking_effort()
        entry: dict[str, object] = {"enabled": enabled}
        if effort_val:
            entry["effort"] = effort_val
        out[model_id] = entry
    return out


def project_llm_settings(
    raw: Mapping[str, Any] | None,
    *,
    catalog: ModelCatalog,
    personal_ids: AbstractSet[str] | None = frozenset(),
    credentialed_providers: AbstractSet[str] | None = None,
) -> NormalizedLlmSettings:
    """Project stored ``users.settings['llm']`` to its canonical active representation.

    - Disabled/removed platform ``default_selection`` projects cleanly to ``"auto"``.
    - Revoked ``personal:*`` ``default_selection`` is preserved verbatim so the UI
      surfaces an explicit unavailable notice and runtime never silently bills the platform.
    - ``pinned_models`` and ``thinking`` drop entries for models that are no longer selectable.
    """
    data = raw if isinstance(raw, Mapping) else {}
    raw_sel = data.get("default_selection")
    sel = raw_sel.strip() if isinstance(raw_sel, str) else ""
    if not sel or sel == AUTO_SELECTION:
        selection = AUTO_SELECTION
    elif sel.startswith(PERSONAL_PREFIX) or is_selectable_model(
        sel,
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
    ):
        selection = sel
    else:
        selection = AUTO_SELECTION
    pinned = normalize_pinned_models(
        data.get("pinned_models"),
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
    )
    thinking = normalize_thinking_prefs(
        data.get("thinking"),
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
    )
    return NormalizedLlmSettings(
        default_selection=selection,
        pinned_models=pinned,
        thinking=thinking,
    )


def validate_llm_settings_update(
    *,
    default_selection: str,
    pinned_models: Iterable[object] | None,
    thinking: Mapping[str, Any] | None,
    existing_raw: Mapping[str, Any] | None,
    catalog: ModelCatalog,
    personal_ids: AbstractSet[str] = frozenset(),
    credentialed_providers: AbstractSet[str] | None = None,
) -> NormalizedLlmSettings:
    """Validate an explicit settings update and produce the replacement document.

    Only ``default_selection`` (and the active model's thinking effort, if submitted)
    is rejected on invalid input; stale sibling entries in ``pinned_models`` /
    ``thinking`` are pruned cleanly.
    """
    selection = default_selection.strip() or AUTO_SELECTION
    if not is_selectable_model(
        selection,
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
    ):
        raise LlmSettingsValidationError("unknown model")
    clean_pinned = normalize_pinned_models(
        pinned_models,
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
    )
    existing_thinking = existing_raw.get("thinking") if isinstance(existing_raw, Mapping) else None
    thinking_source = thinking if thinking is not None else existing_thinking
    clean_thinking = normalize_thinking_prefs(
        thinking_source,
        catalog=catalog,
        personal_ids=personal_ids,
        credentialed_providers=credentialed_providers,
        strict_effort_for=selection if thinking is not None else None,
    )
    return NormalizedLlmSettings(
        default_selection=selection,
        pinned_models=clean_pinned,
        thinking=clean_thinking,
    )
