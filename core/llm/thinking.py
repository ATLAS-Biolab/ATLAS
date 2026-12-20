"""Resolve per-model thinking switch / effort for a request."""

from __future__ import annotations

from typing import Any

from core.llm.catalog import LlmModel


def thinking_prefs_map(user_context: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    settings = (user_context or {}).get("llm_settings")
    if not isinstance(settings, dict):
        return {}
    raw = settings.get("thinking")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for model_id, pref in raw.items():
        if isinstance(pref, dict):
            out[str(model_id)] = pref
    return out


def apply_session_thinking_pref(user_context: dict[str, Any], payload: dict[str, Any]) -> None:
    """Write ``set_model`` thinking fields into the connection's llm_settings."""
    selection = str(payload.get("selection") or "").strip()
    if not selection or selection == "auto":
        return
    enabled = payload.get("thinking_enabled")
    effort = payload.get("thinking_effort")
    if enabled is None and not effort:
        return
    settings = user_context.get("llm_settings")
    if not isinstance(settings, dict):
        settings = {}
        user_context["llm_settings"] = settings
    thinking = settings.get("thinking")
    if not isinstance(thinking, dict):
        thinking = {}
        settings["thinking"] = thinking
    raw = thinking.get(selection)
    pref = dict(raw) if isinstance(raw, dict) else {}
    if isinstance(enabled, bool):
        pref["enabled"] = enabled
    if isinstance(effort, str) and effort.strip():
        pref["effort"] = effort.strip().lower()
    thinking[selection] = pref


def apply_agent_thinking_pref(
    user_context: dict[str, Any],
    *,
    model: str | None,
    thinking_enabled: bool | None = None,
    thinking_effort: str | None = None,
) -> None:
    """Pin a locked-model subagent to its own thinking prefs.

    Delegation context does not carry the parent chat's llm_settings. Writing
    the agent's prefs here is what ``resolve_thinking_request`` reads. Absent
    prefs leave the key unset so the catalog default applies.
    """
    selection = (model or "").strip()
    if not selection or selection == "auto":
        return
    settings = user_context.get("llm_settings")
    if not isinstance(settings, dict):
        settings = {}
        user_context["llm_settings"] = settings
    raw_thinking = settings.get("thinking")
    thinking = dict(raw_thinking) if isinstance(raw_thinking, dict) else {}
    settings["thinking"] = thinking
    pref: dict[str, Any] = {}
    if isinstance(thinking_enabled, bool):
        pref["enabled"] = thinking_enabled
    if isinstance(thinking_effort, str) and thinking_effort.strip():
        pref["effort"] = thinking_effort.strip().lower()
    if pref:
        thinking[selection] = pref


def resolve_thinking_request(
    model: LlmModel,
    *,
    user_context: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Return ``(thinking_mode, effort)`` for the wire.

    User prefs override catalog defaults. Models that do not declare thinking
    support send nothing so we do not invent vendor parameters.
    """
    if not model.supports_thinking():
        return None, None
    pref = thinking_prefs_map(user_context).get(model.id, {})
    enabled = pref.get("enabled")
    if isinstance(enabled, bool):
        mode = "enabled" if enabled else "disabled"
    elif model.thinking in {"enabled", "disabled"}:
        mode = model.thinking
    else:
        mode = "enabled" if model.default_thinking_enabled() else "disabled"

    effort: str | None = None
    if mode == "enabled" and model.thinking_efforts:
        raw_effort = str(pref.get("effort") or "").strip().lower()
        if raw_effort in model.thinking_efforts:
            effort = raw_effort
        else:
            effort = model.default_thinking_effort()
    return mode, effort
