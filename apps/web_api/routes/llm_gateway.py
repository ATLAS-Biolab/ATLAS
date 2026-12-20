"""OpenAI-compatible LLM gateway routes."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from core.llm.errors import LlmApiError, NoModelAvailableError
from core.llm.personal import ModelAccessError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictInt

from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/llm/v1", tags=["llm-gateway"])


class ChatCompletionRequest(BaseModel):
    model: str | None = None
    messages: list[dict[str, Any]] = Field(default_factory=list)
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    max_tokens: StrictInt | None = Field(default=None, ge=1)
    max_completion_tokens: StrictInt | None = Field(default=None, ge=1)
    stream_options: dict[str, Any] | None = None


def get_gateway(request: Request):
    return request.app.state.container.llm_gateway


@router.get("/models")
async def list_models(
    response: Response,
    gateway=Depends(get_gateway),
    auth_ctx=Depends(require_user),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"object": "list", "data": await gateway.list_models(auth_ctx[1].id)}


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
    response: Response,
    gateway=Depends(get_gateway),
    auth_ctx=Depends(require_user),
) -> Any:
    _, user = auth_ctx
    container = getattr(request.app.state, "container", None)
    platform_config = getattr(container, "platform_config", None)
    if platform_config is not None:
        await platform_config.refresh()
    payload = body.model_dump(exclude_none=True)
    try:
        if body.stream:
            handle = await gateway.open_chat_stream(user=user, body=payload)
            headers = {
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            }
            if handle.degraded_from:
                headers["X-Atlas-Degraded-From"] = handle.degraded_from
            return StreamingResponse(
                _sse_events(handle.chunks),
                media_type="text/event-stream",
                headers=headers,
            )
        result = await gateway.chat_completions(user=user, body=payload)
        if result.degraded_from:
            response.headers["X-Atlas-Degraded-From"] = result.degraded_from
        return result.payload
    except ModelAccessError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None
    except NoModelAvailableError as exc:
        raise HTTPException(status_code=503, detail={"code": "no_model_available"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LlmApiError as exc:
        status_code, detail = _map_upstream_error(exc)
        raise HTTPException(status_code=status_code, detail=detail) from None


def _map_upstream_error(exc: LlmApiError) -> tuple[int, dict[str, str]]:
    """Map upstream LLM errors to safe gateway HTTP statuses without leaking platform secrets."""
    status = exc.status_code
    if status == 429:
        return 429, {"code": "rate_limited", "message": "upstream rate limit exceeded"}
    if status in {400, 413, 422}:
        return 400, {"code": "invalid_request", "message": "upstream rejected request payload"}
    return 502, {"code": "upstream_error", "message": "upstream model provider error"}


async def _sse_events(chunks: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
    async with contextlib.aclosing(chunks):
        try:
            async for chunk in chunks:
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
        except ModelAccessError as exc:
            yield _sse_error(exc.code, "model access denied")
            return
        except NoModelAvailableError:
            yield _sse_error("no_model_available", "no healthy model available")
            return
        except LlmApiError as exc:
            _, detail = _map_upstream_error(exc)
            yield _sse_error(detail["code"], detail["message"])
            return
        except Exception:
            yield _sse_error("internal_error", "internal streaming error")
            return
        yield "data: [DONE]\n\n"


def _sse_error(code: str, message: str) -> str:
    payload = {"error": {"code": code, "message": message}}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
