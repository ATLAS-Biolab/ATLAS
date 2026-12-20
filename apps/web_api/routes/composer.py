"""Draft enhancement endpoint, independent of the Agent query lifecycle."""

from __future__ import annotations

from core.llm.errors import NoModelAvailableError
from core.llm.personal import PERSONAL_PREFIX, ModelAccessError
from core.messages.protocol.images import estimate_wire_tokens
from core.orchestration.context_assembler import BuiltContext
from core.orchestration.draft_enhancer import DraftEnhancementError
from core.orchestration.draft_models import DraftEnhancementRequest, DraftEnhancementResult
from core.orchestration.query_context import QueryContext
from fastapi import APIRouter, Depends, HTTPException, Request

from apps.web_api.adapters.draft_context import read_draft_context
from apps.web_api.routes.filesystem import _scope_for_request
from apps.web_api.routes.sessions import _can_access_session, require_user

router = APIRouter(prefix="/api/composer", tags=["composer"])


async def _draft_scope(container, draft, user):
    project_id = draft.project_id
    if draft.session_id:
        session = await container.sessions.find_by_id(draft.session_id)
        if not await _can_access_session(
            session=session,
            user_id=user.id,
            projects=container.projects,
            write=True,
        ):
            raise HTTPException(404, detail={"code": "session_not_found"})
        if project_id is not None and project_id != session.project_id:
            raise HTTPException(400, detail={"code": "draft_enhancement_invalid"})
        project_id = session.project_id
    scope = await _scope_for_request(
        user=user,
        projects=container.projects,
        sessions=container.sessions,
        project_id=project_id,
        session_id=draft.session_id,
        write=True,
    )
    return scope, project_id


@router.post("/enhance-draft", response_model=DraftEnhancementResult)
async def enhance_draft(
    body: DraftEnhancementRequest,
    request: Request,
    auth_ctx=Depends(require_user),
) -> DraftEnhancementResult:
    _, user = auth_ctx
    container = request.app.state.container
    _, resolved_project_id = await _draft_scope(container, body, user)
    service = container.create_draft_enhancer()
    try:
        service.prepare(body, [])  # Reject oversized requests before any context reads.
        context = await read_draft_context(container, body, service.config)
        messages, markers = service.prepare(body, context)
        await container.platform_config.refresh()
        pool, router = container.llm_pool, container.model_router
        llm_settings = user.settings.get("llm") if isinstance(user.settings, dict) else None
        user_context: dict = {"user_id": user.id}
        if isinstance(llm_settings, dict):
            user_context["llm_settings"] = llm_settings
        ctx = QueryContext(
            session_id=body.session_id or "",
            user_input="",
            system_prompt="",
            model_override=body.model_selection,
            user_context=user_context,
        )
        selection, _ = router.selection_for(ctx)
        if not selection.startswith(PERSONAL_PREFIX) and not pool.credentialed_providers():
            raise DraftEnhancementError("draft_enhancement_unavailable")
        resolved = await router.resolve_for(
            ctx, BuiltContext(messages=messages, tools=[]), pool, claim_circuit=False
        )
        output_budget = resolved.max_output_tokens or service.config.max_output_tokens
        if estimate_wire_tokens(messages) + output_budget > resolved.context_window:
            raise DraftEnhancementError("draft_enhancement_invalid")
        return await service.enhance(
            body,
            messages=messages,
            markers=markers,
            client=pool.for_model(resolved),
            model=resolved.api_model(),
            request_kwargs=resolved.request_kwargs(),
            usage_callback=(
                None
                if resolved.is_scripted_fallback
                else (
                    lambda usage: container.record_draft_usage(
                        user,
                        body,
                        resolved.model_id,
                        usage,
                        resolved.credential_source,
                        project_id=resolved_project_id,
                    )
                )
            ),
        )
    except DraftEnhancementError as exc:
        status = (
            400
            if exc.code == "draft_enhancement_invalid"
            else (504 if exc.code == "draft_enhancement_timeout" else 503)
        )
        raise HTTPException(status, detail={"code": exc.code}) from exc
    except NoModelAvailableError as exc:
        raise HTTPException(503, detail={"code": "draft_enhancement_unavailable"}) from exc
    except ModelAccessError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None
    except Exception as exc:
        raise HTTPException(502, detail={"code": "draft_enhancement_failed"}) from exc
