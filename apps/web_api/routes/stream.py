"""Unified SSE streams and HTTP session command routes.

Replaces the legacy ``/ws/{chat_id}`` multiplexed socket with:
- ``GET /api/sessions/{session_id}/events`` — session SSE stream (``Last-Event-ID`` / ``after_seq``)
- ``GET /api/events`` — user-scoped SSE stream (cross-session ``run.state``, ``activity.seen``,
  global ``notice``, ``auth.revoked``)
- ``POST /api/sessions/{session_id}/turns`` — start a turn (202 Accepted)
- ``GET /api/sessions/{session_id}/turns/{message_id}/replace-preview`` — inspect active tasks before replacing a turn
- ``POST /api/sessions/{session_id}/turns/{message_id}/replace`` — replace a turn (202 Accepted)
- ``POST /api/sessions/{session_id}/cancel`` — cancel active turn
- ``POST /api/sessions/{session_id}/permissions/{request_id}`` — resolve tool approval
- ``PATCH /api/sessions/{session_id}/preferences`` — update session language / model / thinking
"""

from __future__ import annotations

from typing import Any, Literal

from core.auth.credentials import session_storage_key
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.auth_cookie import is_trusted_origin
from apps.web_api.auth_deps import require_user
from apps.web_api.stream.bus import _StreamOverflowError, auth_topic, user_topic
from apps.web_api.stream.commands import CommandError, SessionCommandService
from apps.web_api.stream.events import StreamEventType, format_sse

router = APIRouter(tags=["stream"])

_SSE_KEEPALIVE_SECONDS = 15.0
_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class AttachmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    name: str | None = None
    mime_type: str | None = None
    size: int | None = Field(default=None, ge=0)


class SubmitTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = ""
    message_id: str | None = Field(default=None, min_length=1)
    project_id: str | None = None
    language: Literal["zh-CN", "en-US"] | None = None
    input_origin: Literal["composer", "ui"] | None = None
    selection: str | None = Field(default=None, min_length=1)
    thinking_enabled: bool | None = None
    thinking_effort: str | None = Field(default=None, min_length=1)
    attachments: list[AttachmentInput] | None = None
    context: dict[str, Any] | None = None
    composer_context: dict[str, Any] | None = None


class ReplaceTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)
    expected_history_revision: int | None = Field(default=None, ge=0)
    expected_turn_generation: int | None = Field(default=None, ge=1)


class UpdateQueuedMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)


class PermissionResponseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: bool
    remember: Literal["session", "global"] | None = None


class SessionPreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str | None = None
    language: Literal["zh-CN", "en-US"] | None = None
    selection: str | None = Field(default=None, min_length=1)
    thinking_enabled: bool | None = None
    thinking_effort: str | None = Field(default=None, min_length=1)


def _commands(request: Request) -> SessionCommandService:
    svc = request.app.state.container.session_commands
    if svc is None:
        raise HTTPException(status_code=503, detail="session command service unavailable")
    return svc


def _parse_last_event_id(raw: str | None) -> tuple[str | None, int | None]:
    if not raw:
        return None, None
    text = raw.strip()
    if ":" in text:
        epoch_part, seq_part = text.split(":", 1)
        epoch_clean = epoch_part.strip()
        seq_clean = seq_part.strip()
        if epoch_clean and seq_clean.isascii() and seq_clean.isdigit():
            return epoch_clean, int(seq_clean)
        return None, None
    if text.isascii() and text.isdigit():
        return None, int(text)
    return None, None


def _require_trusted_origin(request: Request) -> None:
    container = request.app.state.container
    if not is_trusted_origin(request, container.settings.cors_allow_origins, required=False):
        raise HTTPException(
            status_code=403, detail={"message": "invalid origin", "code": "forbidden"}
        )


def _raise_http(exc: CommandError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.to_detail())


@router.get("/api/sessions/{session_id}/events")
async def session_events_stream(
    session_id: str,
    request: Request,
    project_id: str | None = Query(default=None),
    after_seq: int | None = Query(default=None, ge=0),
    _origin_ok: None = Depends(_require_trusted_origin),
    auth_ctx: tuple = Depends(require_user),
) -> StreamingResponse:
    auth_session_id, user = auth_ctx
    container = request.app.state.container
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=False,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc

    commands.ensure_attached(access)
    auth_topic_key = auth_topic(session_storage_key(str(auth_session_id)))
    # Subscribe BEFORE reading replay/snapshot so no live event is missed in the handoff gap.
    sub = container.fanout.subscribe([access.chat_key, auth_topic_key])
    try:
        if after_seq is not None:
            resume_epoch, resume_seq = None, after_seq
        else:
            resume_epoch, resume_seq = _parse_last_event_id(request.headers.get("last-event-id"))
        initial_frames: list[str] = []
        min_epoch: str | None = None
        min_seq = 0
        resumed = False
        if resume_seq is not None and resume_seq > 0:
            replayed, ok = container.fanout.replay_after(
                access.chat_key, resume_seq, epoch=resume_epoch
            )
            if ok:
                resumed = True
                min_epoch = container.fanout.topic_epoch(access.chat_key)
                initial_frames = [format_sse(ev, epoch=min_epoch) for ev in replayed]
                min_seq = int(replayed[-1]["seq"]) if replayed else resume_seq
                if not initial_frames:
                    initial_frames = [": resumed\n\n"]
        if not resumed:
            snapshot, snap_epoch = await commands.build_snapshot(access=access)
            snap_dict = snapshot.model_dump(mode="json")
            min_seq = int((snap_dict.get("payload") or {}).get("snapshot_seq") or 0)
            min_epoch = snap_epoch if min_seq > 0 else None
            initial_frames = [format_sse(snap_dict, epoch=min_epoch)]
    except BaseException:
        sub.close()
        raise

    async def event_generator():
        try:
            for frame in initial_frames:
                yield frame
            while True:
                if await request.is_disconnected():
                    break
                try:
                    delivery = await sub.get_delivery(timeout=_SSE_KEEPALIVE_SECONDS)
                except TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": keepalive\n\n"
                    continue
                except _StreamOverflowError:
                    break
                if delivery is None:
                    break
                ev = delivery.event
                seq = ev.get("seq")
                if (
                    not delivery.is_remote
                    and min_epoch is not None
                    and delivery.origin_epoch == min_epoch
                    and isinstance(seq, int)
                    and 0 < seq <= min_seq
                ):
                    continue
                yield format_sse(ev, epoch=delivery.origin_epoch)
                if ev.get("type") == StreamEventType.AUTH_REVOKED.value:
                    break
        finally:
            sub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.get("/api/events")
async def user_events_stream(
    request: Request,
    _origin_ok: None = Depends(_require_trusted_origin),
    auth_ctx: tuple = Depends(require_user),
) -> StreamingResponse:
    auth_session_id, user = auth_ctx
    container = request.app.state.container
    auth_topic_key = auth_topic(session_storage_key(str(auth_session_id)))
    sub = container.fanout.subscribe([user_topic(user.id), auth_topic_key])

    async def event_generator():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await sub.get(timeout=_SSE_KEEPALIVE_SECONDS)
                except TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": keepalive\n\n"
                    continue
                except _StreamOverflowError:
                    break
                if ev is None:
                    break
                yield format_sse(ev)
                if ev.get("type") == StreamEventType.AUTH_REVOKED.value:
                    break
        finally:
            sub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/api/sessions/{session_id}/turns", status_code=202)
async def submit_session_turn(
    session_id: str,
    body: SubmitTurnRequest,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    auth_session_id, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=body.project_id or project_id,
            write=True,
        )
        attachments_raw = (
            [item.model_dump(exclude_none=True) for item in body.attachments]
            if body.attachments is not None
            else None
        )
        return await commands.submit_turn(
            access=access,
            auth_session_id=auth_session_id,
            content=body.content,
            message_id=body.message_id,
            composer_context=(
                body.composer_context if body.composer_context is not None else body.context
            ),
            attachments_raw=attachments_raw,
            input_origin=body.input_origin,
            language=body.language,
            selection=body.selection,
            thinking_enabled=body.thinking_enabled,
            thinking_effort=body.thinking_effort,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.get("/api/sessions/{session_id}/turns/{message_id}/replace-preview")
async def preview_replace_session_turn(
    session_id: str,
    message_id: str,
    request: Request,
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            write=True,
        )
        return await commands.preview_replace_turn(
            access=access,
            message_id=message_id,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.post("/api/sessions/{session_id}/turns/{message_id}/replace", status_code=202)
async def replace_session_turn(
    session_id: str,
    message_id: str,
    body: ReplaceTurnRequest,
    request: Request,
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    auth_session_id, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            write=True,
        )
        return await commands.replace_turn(
            access=access,
            auth_session_id=auth_session_id,
            message_id=message_id,
            content=body.content,
            expected_history_revision=body.expected_history_revision,
            expected_turn_generation=body.expected_turn_generation,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.post("/api/sessions/{session_id}/cancel")
async def cancel_session_turn(
    session_id: str,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=False,
        )
        return await commands.cancel_turn(access=access)
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.post("/api/sessions/{session_id}/queue", status_code=202)
async def enqueue_session_message(
    session_id: str,
    body: SubmitTurnRequest,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    auth_session_id, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=body.project_id or project_id,
            write=True,
        )
        attachments_raw = (
            [item.model_dump(exclude_none=True) for item in body.attachments]
            if body.attachments is not None
            else None
        )
        return await commands.enqueue_message(
            access=access,
            auth_session_id=auth_session_id,
            content=body.content,
            message_id=body.message_id,
            composer_context=(
                body.composer_context if body.composer_context is not None else body.context
            ),
            attachments_raw=attachments_raw,
            input_origin=body.input_origin,
            language=body.language,
            selection=body.selection,
            thinking_enabled=body.thinking_enabled,
            thinking_effort=body.thinking_effort,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.patch("/api/sessions/{session_id}/queue/{item_id}")
async def update_session_queued_message(
    session_id: str,
    item_id: str,
    body: UpdateQueuedMessageRequest,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=True,
        )
        return await commands.update_queued_message(
            access=access, item_id=item_id, content=body.content
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.delete("/api/sessions/{session_id}/queue/{item_id}")
async def delete_session_queued_message(
    session_id: str,
    item_id: str,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=True,
        )
        return await commands.delete_queued_message(access=access, item_id=item_id)
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.post("/api/sessions/{session_id}/queue/{item_id}/send", status_code=202)
async def send_session_queued_message_now(
    session_id: str,
    item_id: str,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    auth_session_id, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=True,
        )
        return await commands.send_queued_message_now(
            access=access, auth_session_id=auth_session_id, item_id=item_id
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.post("/api/sessions/{session_id}/permissions/{request_id}")
async def respond_session_permission(
    session_id: str,
    request_id: str,
    body: PermissionResponseRequest,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=project_id,
            write=False,
        )
        return await commands.respond_permission(
            access=access,
            request_id=request_id,
            decision=body.decision,
            remember=body.remember,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc


@router.patch("/api/sessions/{session_id}/preferences")
async def update_session_preferences(
    session_id: str,
    body: SessionPreferencesRequest,
    request: Request,
    project_id: str | None = Query(default=None),
    auth_ctx: tuple = Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    commands = _commands(request)
    try:
        access = await commands.authorize_session(
            user=user,
            chat_id_raw=session_id,
            requested_project_id=body.project_id or project_id,
            write=bool(
                body.selection is not None
                or body.thinking_enabled is not None
                or body.thinking_effort is not None
            ),
        )
        return await commands.update_preferences(
            access=access,
            language=body.language,
            selection=body.selection,
            thinking_enabled=body.thinking_enabled,
            thinking_effort=body.thinking_effort,
        )
    except CommandError as exc:
        raise _raise_http(exc) from exc
