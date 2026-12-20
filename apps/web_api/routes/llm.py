"""LLM catalog and user settings routes."""

from __future__ import annotations

from core.auth.service import AuthService
from core.llm.personal import (
    PERSONAL_PREFIX,
    ModelAccessError,
    is_custom_provider_id,
)
from core.llm.settings import (
    LlmSettingsValidationError,
    project_llm_settings,
    validate_llm_settings_update,
)
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/auth", tags=["llm"])


class ThinkingPref(BaseModel):
    enabled: bool
    effort: str | None = None


class LlmSettingsUpdate(BaseModel):
    default_selection: str = Field(default="auto")
    pinned_models: list[str] = Field(default_factory=list)
    thinking: dict[str, ThinkingPref] | None = None


class ByokUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider_id: str
    model_ids: list[str] = Field(min_length=1)
    api_key: SecretStr | None = None
    project_id: str | None = None
    base_url: str | None = None
    display_name: str | None = None


@router.get("/llm-providers")
async def list_providers(
    request: Request,
    response: Response,
    auth_ctx=Depends(require_user),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    _, user = auth_ctx
    container = request.app.state.container
    available = await container.llm_pool.available_models(user.id)
    credentialed = {item.provider_id for item in available}
    custom_names: dict[str, str] = {}
    for item in available:
        if item.custom_provider_id and item.custom_provider_id not in custom_names:
            custom_names[item.custom_provider_id] = (
                item.custom_provider_name or "Custom Endpoint (OpenAI)"
            )
    items = [
        {
            "id": p.id,
            "display_name": p.display_name,
            "kind": p.kind.value,
            "supports_tools": p.supports_tools,
            "has_credentials": p.id in credentialed,
        }
        for p in container.model_catalog.list_providers(enabled_only=False)
        if p.enabled or p.id in credentialed
    ]
    for custom_pid in sorted(custom_names, key=lambda pid: (custom_names[pid].lower(), pid)):
        if is_custom_provider_id(custom_pid):
            items.append(
                {
                    "id": custom_pid,
                    "display_name": custom_names[custom_pid],
                    "kind": "openai_compat",
                    "supports_tools": True,
                    "has_credentials": True,
                }
            )
    return {"items": items}


@router.get("/llm-models")
async def list_models(
    request: Request,
    response: Response,
    auth_ctx=Depends(require_user),
    provider: str | None = None,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    _, user = auth_ctx
    pool = request.app.state.container.llm_pool
    models = await pool.available_models(user.id, provider_id=provider)
    return {
        "items": [
            {
                "id": item.selection_id,
                "model_id": item.model.id,
                "credential_source": "personal" if item.personal else "platform",
                "provider_id": item.provider_id,
                **(
                    {"provider_label": item.custom_provider_name}
                    if item.custom_provider_name
                    else {}
                ),
                "display_name": item.model.display_name,
                "context_window": item.model.context_window,
                "tool_calling_mode": item.tool_calling_mode,
                "input_modalities": list(item.model.input_modalities),
                "thinking_supported": item.model.supports_thinking(),
                "thinking_efforts": list(item.model.thinking_efforts),
                "thinking_default_enabled": item.model.default_thinking_enabled(),
                "thinking_default_effort": item.model.default_thinking_effort(),
            }
            for item in models
        ],
        "total": len(models),
    }


@router.get("/llm-settings")
async def get_llm_settings(
    request: Request,
    response: Response,
    auth_ctx=Depends(require_user),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    _, user = auth_ctx
    container = request.app.state.container
    await container.platform_config.refresh()
    pool = container.llm_pool
    available = await pool.available_models(user.id)
    personal_ids = {
        item.selection_id.removeprefix(PERSONAL_PREFIX) for item in available if item.personal
    }
    personal_providers = {item.provider_id for item in available if item.personal}
    projected = project_llm_settings(
        user.settings.get("llm"),
        catalog=container.model_catalog,
        personal_ids=personal_ids,
        credentialed_providers=pool.credentialed_providers(),
    )
    return {
        **projected.as_dict(),
        "byok_providers": sorted(personal_providers),
        "platform_default_selection": container.effective_default_selection(),
    }


@router.post("/llm-settings")
async def update_llm_settings(
    body: LlmSettingsUpdate,
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    container = request.app.state.container
    pool = container.llm_pool
    personal_ids = set((await container.personal_models.access(user.id)).revisions)
    raw_thinking = (
        {model_id: pref.model_dump() for model_id, pref in body.thinking.items()}
        if body.thinking is not None
        else None
    )
    try:
        normalized = validate_llm_settings_update(
            default_selection=body.default_selection,
            pinned_models=body.pinned_models,
            thinking=raw_thinking,
            existing_raw=user.settings.get("llm"),
            catalog=container.model_catalog,
            personal_ids=personal_ids,
            credentialed_providers=pool.credentialed_providers(),
        )
    except LlmSettingsValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    auth: AuthService = container.auth
    updated = await auth.replace_user_settings_section(user.id, "llm", normalized.as_dict())
    saved = project_llm_settings(
        updated.settings.get("llm"),
        catalog=container.model_catalog,
        personal_ids=personal_ids,
        credentialed_providers=pool.credentialed_providers(),
    )
    return saved.as_dict()


@router.get("/llm-byok")
async def get_byok(request: Request, response: Response, auth_ctx=Depends(require_user)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    _, user = auth_ctx
    service = request.app.state.container.personal_models
    return {"available": await service.available(), "providers": await service.options(user.id)}


@router.post("/llm-byok")
async def update_byok(request: Request, response: Response, auth_ctx=Depends(require_user)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    _, user = auth_ctx
    try:
        raw = await request.json()
        if not isinstance(raw, dict):
            raise ValueError("invalid BYOK input")
        body = ByokUpdate.model_validate(raw)
        if any(
            key in raw and raw[key] is None
            for key in ("api_key", "project_id", "base_url", "display_name")
        ):
            raise ValueError("invalid BYOK input")
    except ValueError:
        raise HTTPException(400, detail={"code": "invalid_byok_input"}) from None
    try:
        service = request.app.state.container.personal_models
        api_key = body.api_key.get_secret_value() if body.api_key is not None else None
        return await service.save(
            user.id,
            body.provider_id,
            body.model_ids,
            api_key,
            project_id=body.project_id,
            base_url=body.base_url,
            display_name=body.display_name,
        )
    except ModelAccessError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None


@router.delete("/llm-byok/{provider_id}", status_code=204)
async def delete_byok(
    provider_id: str, request: Request, auth_ctx=Depends(require_user)
) -> Response:
    _, user = auth_ctx
    await request.app.state.container.personal_models.delete(user.id, provider_id)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
