"""Web BFF session command adapter over the headless ``SessionRuntime`` kernel.

Owns Web-specific HTTP/auth concerns only:
- Session & project membership authorization (``authorize_session``)
- Review prompt preparation and HTTP attachment resolution
- Auth-session revocation checks via ``before_run``
- Mapping runtime domain errors to HTTP ``CommandError`` responses

All execution lifecycle (authorization ordering, occupancy claiming/release,
review locking, atomic turn replacement, task tracking, cancellation, HITL
permissions, persistent preferences, and atomic snapshots) lives in
``core.runtime.service.SessionRuntime``.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from core.auth.credentials import session_storage_key
from core.auth.errors import AuthError
from core.auth.models import User
from core.llm.personal import ModelAccessError
from core.messages.history import HISTORY_PAGE_SIZE
from core.orchestration.query_session import QuerySession
from core.orchestration.turn_replace import ReplaceTurnError
from core.projects.models import ProjectAccessPolicy, ProjectState
from core.runtime.active import ActiveQuery, SessionBusyError
from core.runtime.actor import ActorContext
from core.runtime.queue import QueuedMessage, QueueError
from core.runtime.service import (
    InvalidPreferenceError,
    SessionRuntime,
    TurnHandle,
    apply_thinking_preferences,
)
from core.session.ids import AuthSessionId, ChatSessionId, as_chat_session_id
from core.session.review import (
    ReviewSessionError,
    build_review_task,
    is_review_session_id,
    review_has_started,
    review_origin_of,
)
from core.tools.base import PORT_SESSION_REPO
from core.tools.paths import member_scope, session_scope

from apps.web_api.session_gate import review_service
from apps.web_api.stream.bus import auth_topic
from apps.web_api.ws.attachments import AttachmentResolutionError, resolve_attachments

logger = logging.getLogger(__name__)


class CommandError(Exception):
    """Structured command rejection mapped cleanly to HTTP status codes (or RPC errors)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "invalid_request",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.details = details

    def to_detail(self) -> dict[str, Any]:
        body: dict[str, Any] = {"message": str(self), "code": self.code}
        if self.details is not None:
            body["details"] = self.details
        return body


@dataclass(frozen=True)
class SessionAccess:
    chat_id: ChatSessionId
    chat_key: str
    user: User
    project_id: str | None
    existing_session: Any | None
    review_mode: bool
    review_source_id: str | None
    review_origin: Any | None
    archived_legacy: bool


def _container_storage_root(container: Any) -> str:
    fs = getattr(container, "filesystem", None)
    if fs is None:
        return ""
    root = getattr(fs, "storage_root", None)
    if root is None:
        root = getattr(fs, "_storage_root", "")
    return str(root)


def _build_fallback_runtime(container: Any) -> SessionRuntime:
    turn_context = getattr(container, "turn_context", None)
    projects = getattr(container, "projects", None)
    storage_root = _container_storage_root(container)
    user_context_factory = (
        (
            lambda user_id, session_id, project_id: turn_context.for_user_id(
                user_id, chat_key=session_id, project_id=project_id
            )
        )
        if turn_context is not None and hasattr(turn_context, "for_user_id")
        else None
    )

    async def _can_access_project(project_id: str, user_id: str) -> bool:
        project = await projects.find_by_id(project_id)
        if project is None or project.state != ProjectState.ACTIVE:
            return False
        return ProjectAccessPolicy.can_write(await projects.get_member(project_id, user_id))

    async def _resolve_queued_attachments(
        raw: list[dict[str, Any]], scope: Any, user_id: str
    ) -> list[Any]:
        return await resolve_attachments(
            raw,
            storage_root=storage_root,
            scope=scope,
            user_id=user_id,
            max_attachments=container.settings.orchestration.multimodal.max_attachments_per_query,
        )

    return SessionRuntime(
        sessions=container.sessions,
        turn_executor=container.query_handler,
        active_queries=container.active_queries,
        bus=container.fanout,
        permission_broker=container.permission_bridge,
        create_query_session=container.create_query_session,
        create_review_query_session=getattr(container, "create_review_query_session", None),
        storage_root=storage_root,
        agent_runs=getattr(container, "agent_runs", None),
        publisher=getattr(container, "publisher", None),
        hpc_job_index=getattr(container, "hpc_job_index", None),
        hpc_client=getattr(container, "hpc_client", None),
        sandbox_runtime=getattr(container, "container_runtime", None),
        remote_compute=getattr(container, "remote_compute", None),
        resources=getattr(container, "resources", None),
        resource_secrets=getattr(container, "resource_secrets", None),
        job_supervisor=getattr(container, "job_wake", None),
        user_context_factory=user_context_factory,
        can_access_project=_can_access_project if projects is not None else None,
        attachment_resolver=_resolve_queued_attachments if storage_root else None,
    )


class SessionCommandService:
    """Thin Web BFF facade delegating all turn lifecycle work to ``SessionRuntime``."""

    def __init__(self, container: Any) -> None:
        self._container = container
        runtime = getattr(container, "session_runtime", None)
        if runtime is None:
            runtime = _build_fallback_runtime(container)
        self._runtime: SessionRuntime = runtime

    @property
    def runtime(self) -> SessionRuntime:
        return self._runtime

    @property
    def _query_sessions(self) -> OrderedDict[str, QuerySession]:
        return self._runtime.cached_sessions

    @property
    def _prefs(self) -> OrderedDict[str, dict[str, Any]]:
        return self._runtime.cached_preferences_map

    async def authorize_session(
        self,
        *,
        user: User,
        chat_id_raw: str,
        requested_project_id: str | None = None,
        write: bool = False,
    ) -> SessionAccess:
        try:
            chat_id = as_chat_session_id(chat_id_raw)
        except TypeError as exc:
            raise CommandError(str(exc), status_code=400, code="invalid_session") from exc

        chat_key = str(chat_id)
        existing = await self._container.sessions.find_by_id(chat_key)
        review_mode = is_review_session_id(chat_key)
        archived_legacy = existing is not None and existing.is_archived_legacy()

        if existing is not None and existing.user_id != user.id:
            raise CommandError("session not found", status_code=404, code="not_found")
        if existing is None:
            # Guard in-flight brand-new session claims before TurnExecutor inserts chat_sessions.
            active = self._container.active_queries.get(chat_key)
            if active is not None and (
                (active.user_id and active.user_id != user.id)
                or (
                    requested_project_id is not None
                    and active.project_id is not None
                    and active.project_id != requested_project_id
                )
            ):
                raise CommandError("session not found", status_code=404, code="not_found")
        if existing is None and not requested_project_id and not review_mode:
            raise CommandError("project_id required", status_code=400, code="project_required")

        project_id = existing.project_id if existing is not None else requested_project_id
        if project_id is not None:
            member = await self._container.projects.get_member(project_id, user.id)
            if write:
                project = await self._container.projects.find_by_id(project_id)
                if (
                    project is None
                    or project.state != ProjectState.ACTIVE
                    or not ProjectAccessPolicy.can_write(member)
                ):
                    raise CommandError("project access denied", status_code=403, code="forbidden")
            elif not ProjectAccessPolicy.can_read(member):
                raise CommandError("project access denied", status_code=403, code="forbidden")

        review_source_id: str | None = None
        review_origin = None
        if review_mode:
            if existing is None:
                raise CommandError("session not found", status_code=404, code="not_found")
            origin = review_origin_of(existing)
            if origin is None or existing.parent_session_id != origin.source_session_id:
                raise CommandError("invalid review session", status_code=400, code="invalid_review")
            review_origin = origin
            review_source_id = origin.source_session_id

        return SessionAccess(
            chat_id=chat_id,
            chat_key=chat_key,
            user=user,
            project_id=project_id,
            existing_session=existing,
            review_mode=review_mode,
            review_source_id=review_source_id,
            review_origin=review_origin,
            archived_legacy=archived_legacy,
        )

    def ensure_attached(self, access: SessionAccess) -> QuerySession:
        """Ensure the session's QuerySession is cached and registered on ActiveQueryRegistry."""
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        return self._runtime.get_or_attach_query_session(
            access.chat_key,
            user_id=access.user.id,
            session_kind=kind,
            review_mode=access.review_mode,
            storage_root=_container_storage_root(self._container),
        )

    @staticmethod
    def _apply_thinking_prefs(ctx: dict[str, Any], prefs: dict[str, Any]) -> None:
        apply_thinking_preferences(ctx, prefs)

    def _build_user_context(self, access: SessionAccess) -> dict[str, Any]:
        ctx = {
            "connection_id": f"cmd_{uuid4().hex[:12]}",
            **self._container.turn_context.for_user(
                access.user,
                chat_key=access.chat_key,
                project_id=access.project_id,
            ),
        }
        if access.review_mode and access.review_source_id:
            ports = dict(ctx.get("_ports") or {})
            ports["review_source_session_id"] = access.review_source_id
            ports[PORT_SESSION_REPO] = self._container.sessions
            ports["agent_runs"] = self._container.agent_runs
            ctx["_ports"] = ports
            ctx["review_mode"] = True
            ctx["review_source_session_id"] = access.review_source_id
            if access.project_id is None:
                ctx["workspace_scope"] = session_scope(access.user.id, access.review_source_id)
        return ctx

    async def _publish(self, topic: str, event: Any) -> None:
        payload = event.model_dump(mode="json") if hasattr(event, "model_dump") else event
        await self._container.fanout.publish(topic, payload)

    def _make_before_run(
        self,
        *,
        access: SessionAccess,
        auth_session_id: AuthSessionId,
    ):
        chat_key = access.chat_key

        async def _before_run(user_context: dict[str, Any]) -> bool:
            fresh, auth_reason = await self._container.auth.resolve_user_with_reason(
                auth_session_id
            )
            if fresh is None:
                await self._publish(
                    auth_topic(session_storage_key(str(auth_session_id))),
                    self._container.publisher.auth_revoked(reason=auth_reason or "invalid_session"),
                )
                return False
            await self._container.platform_config.refresh()
            user_context["role"] = fresh.role.value
            user_context["tool_permission_level"] = self._container.turn_context.permission_level(
                fresh
            )
            current_prefs = await self._runtime.load_preferences(chat_key, refresh=True)
            if not current_prefs.get("model_override"):
                self._container.turn_context.apply_llm_settings(user_context, fresh)
            else:
                pinned_override = current_prefs["model_override"]
                user_context["llm_selection"] = pinned_override
                cached_qs = self._runtime.cached_sessions.get(chat_key)
                if cached_qs is not None:
                    cached_qs.set_model_override(pinned_override)
            # Re-apply session-scoped thinking overrides after refreshing user llm_settings.
            apply_thinking_preferences(user_context, current_prefs)
            return True

        return _before_run

    @staticmethod
    def _busy_to_command_error(
        exc: SessionBusyError, *, message_id: str | None = None
    ) -> CommandError:
        code = str(getattr(exc, "code", "") or "session_busy")
        if code == "review_in_progress":
            return CommandError("review in progress", status_code=409, code="review_in_progress")
        if code == "source_busy":
            return CommandError("source busy", status_code=409, code="source_busy")
        if code == "replace_in_progress":
            return CommandError("replace in progress", status_code=409, code="replace_in_progress")
        details = {"message_id": message_id} if message_id else None
        return CommandError(
            "session is busy", status_code=409, code="session_busy", details=details
        )

    async def submit_turn(
        self,
        *,
        access: SessionAccess,
        auth_session_id: AuthSessionId,
        content: str,
        message_id: str | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments_raw: list[dict[str, Any]] | None = None,
        input_origin: str | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
    ) -> dict[str, Any]:
        effective_msg_id = message_id or f"msg_{uuid4().hex[:12]}"
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        storage_root = _container_storage_root(self._container)
        before_run = self._make_before_run(access=access, auth_session_id=auth_session_id)

        if access.review_mode:
            assert access.review_source_id is not None and access.review_origin is not None
            if self._runtime.active_queries.is_running(access.chat_key) or review_has_started(
                await self._container.sessions.get_messages(access.chat_id)
            ):
                raise CommandError("review already ran", status_code=409, code="review_already_run")
            try:
                service = review_service(self._container)
                await service.require_reviewable(
                    access.review_source_id, access.review_origin.anchor_message_id
                )
                prior = await service.prior_round(
                    access.review_source_id,
                    user_id=access.user.id,
                    before=access.review_origin,
                )
                task_text = build_review_task(access.review_origin, content, prior)
            except ReviewSessionError as exc:
                raise CommandError(str(exc), status_code=400, code=exc.code) from exc

            try:
                handle = await self._runtime.submit_turn(
                    actor=ActorContext.from_user(access.user),
                    session_id=access.chat_key,
                    content=task_text,
                    project_id=access.project_id,
                    message_id=effective_msg_id,
                    language=language,
                    selection=selection,
                    thinking_enabled=thinking_enabled,
                    thinking_effort=thinking_effort,
                    session_kind=kind,
                    review_mode=True,
                    review_source_session_id=access.review_source_id,
                    storage_root=storage_root,
                    user_context_override=self._build_user_context(access),
                    before_run=before_run,
                )
            except SessionBusyError as exc:
                raise self._busy_to_command_error(exc, message_id=effective_msg_id) from exc
            except InvalidPreferenceError as exc:
                raise CommandError(
                    str(exc), status_code=400, code=exc.code, details=exc.details
                ) from exc
            except ModelAccessError as exc:
                raise CommandError(str(exc), status_code=403, code=exc.code) from exc
            return {
                "status": "accepted",
                "session_id": handle.session_id,
                "message_id": handle.message_id,
            }

        if access.archived_legacy:
            raise CommandError(
                "legacy daily session is archived and read-only",
                status_code=403,
                code="session_archived",
                details={"message_id": effective_msg_id},
            )

        attachment_scope = (
            member_scope(access.project_id, access.user.id)
            if access.project_id is not None
            else session_scope(access.user.id, access.chat_key)
        )

        async def _resolve_web_attachments(_claim: ActiveQuery) -> list[Any]:
            try:
                return await resolve_attachments(
                    attachments_raw,
                    storage_root=self._container.filesystem.storage_root,
                    scope=attachment_scope,
                    user_id=access.user.id,
                    max_attachments=(
                        self._container.settings.orchestration.multimodal.max_attachments_per_query
                    ),
                )
            except AttachmentResolutionError as exc:
                raise CommandError(str(exc), status_code=400, code=exc.code) from exc

        try:
            handle = await self._runtime.submit_turn(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                content=content,
                project_id=access.project_id,
                message_id=effective_msg_id,
                composer_context=composer_context,
                input_origin=input_origin,
                language=language,
                selection=selection,
                thinking_enabled=thinking_enabled,
                thinking_effort=thinking_effort,
                session_kind=kind,
                storage_root=storage_root,
                user_context_override=self._build_user_context(access),
                before_launch=_resolve_web_attachments,
                before_run=before_run,
            )
        except SessionBusyError as exc:
            raise self._busy_to_command_error(exc, message_id=effective_msg_id) from exc
        except InvalidPreferenceError as exc:
            raise CommandError(
                str(exc), status_code=400, code=exc.code, details=exc.details
            ) from exc
        except ModelAccessError as exc:
            raise CommandError(str(exc), status_code=403, code=exc.code) from exc
        return {
            "status": "accepted",
            "session_id": handle.session_id,
            "message_id": handle.message_id,
        }

    def _guard_replace_access(self, access: SessionAccess) -> None:
        if access.review_mode:
            raise CommandError(
                "review sessions cannot be edited", status_code=400, code="invalid_request"
            )
        if access.archived_legacy:
            raise CommandError(
                "legacy daily session is archived and read-only",
                status_code=403,
                code="session_archived",
            )

    async def preview_replace_turn(
        self,
        *,
        access: SessionAccess,
        message_id: str,
    ) -> dict[str, Any]:
        """Inspect whether replacing the latest user turn would interrupt active work."""
        self._guard_replace_access(access)
        try:
            preview = await self._runtime.preview_replace_turn(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                message_id=message_id,
            )
        except SessionBusyError as exc:
            raise self._busy_to_command_error(exc) from exc
        except AuthError as exc:
            status_code = 401 if exc.code in {"session_expired", "session_revoked"} else 403
            raise CommandError(str(exc), status_code=status_code, code=exc.code) from exc
        except ReplaceTurnError as exc:
            raise CommandError(str(exc), status_code=400, code=exc.code) from exc
        return preview.to_dict()

    async def replace_turn(
        self,
        *,
        access: SessionAccess,
        auth_session_id: AuthSessionId,
        message_id: str,
        content: str,
        expected_history_revision: int | None = None,
        expected_turn_generation: int | None = None,
    ) -> dict[str, Any]:
        self._guard_replace_access(access)
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        try:
            handle = await self._runtime.replace_turn(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                message_id=message_id,
                content=content,
                project_id=access.project_id,
                session_kind=kind,
                storage_root=_container_storage_root(self._container),
                user_context_override=self._build_user_context(access),
                before_run=self._make_before_run(access=access, auth_session_id=auth_session_id),
                expected_history_revision=expected_history_revision,
                expected_turn_generation=expected_turn_generation,
            )
        except CommandError:
            raise
        except SessionBusyError as exc:
            raise self._busy_to_command_error(exc) from exc
        except AuthError as exc:
            status_code = 401 if exc.code in {"session_expired", "session_revoked"} else 403
            raise CommandError(str(exc), status_code=status_code, code=exc.code) from exc
        except ReplaceTurnError as exc:
            status_code = 409 if exc.code == "source_changed" else 400
            raise CommandError(str(exc), status_code=status_code, code=exc.code) from exc
        except Exception as exc:
            raise CommandError(str(exc), status_code=400, code="query_failed") from exc
        return {
            "status": "accepted",
            "session_id": handle.session_id,
            "message_id": handle.message_id,
        }

    async def cancel_turn(self, *, access: SessionAccess) -> dict[str, Any]:
        was_running = await self._runtime.cancel_turn(access.chat_key)
        return {"cancelled": was_running}

    @staticmethod
    def _queue_error_to_command_error(exc: QueueError) -> CommandError:
        if exc.code in {"queue_full", "duplicate_message_id"}:
            return CommandError(str(exc), status_code=409, code=exc.code)
        if exc.code in {"queue_item_not_found", "session_not_found"}:
            return CommandError(str(exc), status_code=404, code=exc.code)
        return CommandError(str(exc), status_code=400, code=exc.code)

    async def enqueue_message(
        self,
        *,
        access: SessionAccess,
        auth_session_id: AuthSessionId,
        content: str,
        message_id: str | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments_raw: list[dict[str, Any]] | None = None,
        input_origin: str | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
    ) -> dict[str, Any]:
        self._guard_replace_access(access)
        effective_msg_id = message_id or f"msg_{uuid4().hex[:12]}"
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        attachment_scope = (
            member_scope(access.project_id, access.user.id)
            if access.project_id is not None
            else session_scope(access.user.id, access.chat_key)
        )
        try:
            resolved_attachments = await resolve_attachments(
                attachments_raw,
                storage_root=self._container.filesystem.storage_root,
                scope=attachment_scope,
                user_id=access.user.id,
                max_attachments=(
                    self._container.settings.orchestration.multimodal.max_attachments_per_query
                ),
            )
            outcome, result = await self._runtime.enqueue_or_dispatch(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                content=content,
                project_id=access.project_id,
                message_id=effective_msg_id,
                composer_context=composer_context,
                attachments=resolved_attachments,
                input_origin=input_origin,
                language=language,
                selection=selection,
                thinking_enabled=thinking_enabled,
                thinking_effort=thinking_effort,
                session_kind=kind,
                storage_root=_container_storage_root(self._container),
                user_context_override=self._build_user_context(access),
                before_run=self._make_before_run(access=access, auth_session_id=auth_session_id),
            )
        except AttachmentResolutionError as exc:
            raise CommandError(str(exc), status_code=400, code=exc.code) from exc
        except QueueError as exc:
            raise self._queue_error_to_command_error(exc) from exc
        except SessionBusyError as exc:
            raise self._busy_to_command_error(exc, message_id=effective_msg_id) from exc
        except InvalidPreferenceError as exc:
            raise CommandError(
                str(exc), status_code=400, code=exc.code, details=exc.details
            ) from exc
        except ModelAccessError as exc:
            raise CommandError(str(exc), status_code=403, code=exc.code) from exc
        if outcome == "dispatched":
            assert isinstance(result, TurnHandle)
            return {
                "status": "dispatched",
                "session_id": result.session_id,
                "message_id": result.message_id,
            }
        assert isinstance(result, QueuedMessage)
        return {
            "status": "queued",
            "session_id": result.session_id,
            "item": result.to_payload(),
        }

    async def update_queued_message(
        self, *, access: SessionAccess, item_id: str, content: str
    ) -> dict[str, Any]:
        self._guard_replace_access(access)
        try:
            updated = await self._runtime.update_queued_message(
                access.chat_key, item_id, content=content
            )
        except QueueError as exc:
            raise self._queue_error_to_command_error(exc) from exc
        return {"item": updated.to_payload()}

    async def delete_queued_message(self, *, access: SessionAccess, item_id: str) -> dict[str, Any]:
        self._guard_replace_access(access)
        try:
            await self._runtime.delete_queued_message(access.chat_key, item_id)
        except QueueError as exc:
            raise self._queue_error_to_command_error(exc) from exc
        return {"deleted": True}

    async def send_queued_message_now(
        self,
        *,
        access: SessionAccess,
        auth_session_id: AuthSessionId,
        item_id: str,
    ) -> dict[str, Any]:
        self._guard_replace_access(access)
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        try:
            handle = await self._runtime.send_queued_message_now(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                item_id=item_id,
                project_id=access.project_id,
                session_kind=kind,
                storage_root=_container_storage_root(self._container),
                user_context_override=self._build_user_context(access),
                before_run=self._make_before_run(access=access, auth_session_id=auth_session_id),
            )
        except AttachmentResolutionError as exc:
            raise CommandError(str(exc), status_code=400, code=exc.code) from exc
        except QueueError as exc:
            raise self._queue_error_to_command_error(exc) from exc
        except SessionBusyError as exc:
            raise self._busy_to_command_error(exc) from exc
        except InvalidPreferenceError as exc:
            raise CommandError(
                str(exc), status_code=400, code=exc.code, details=exc.details
            ) from exc
        except ModelAccessError as exc:
            raise CommandError(str(exc), status_code=403, code=exc.code) from exc
        return {
            "status": "accepted",
            "session_id": handle.session_id,
            "message_id": handle.message_id,
        }

    async def respond_permission(
        self,
        *,
        access: SessionAccess,
        request_id: str,
        decision: bool,
        remember: str | None = None,
    ) -> dict[str, Any]:
        resolved = await self._runtime.respond_permission(
            actor=ActorContext.from_user(access.user),
            session_id=access.chat_key,
            request_id=request_id,
            decision=decision,
            remember=remember,
        )
        return {"resolved": resolved}

    async def update_preferences(
        self,
        *,
        access: SessionAccess,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
    ) -> dict[str, Any]:
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        try:
            result = await self._runtime.update_preferences(
                actor=ActorContext.from_user(access.user),
                session_id=access.chat_key,
                language=language,
                selection=selection,
                thinking_enabled=thinking_enabled,
                thinking_effort=thinking_effort,
                session_kind=kind,
                review_mode=access.review_mode,
            )
        except InvalidPreferenceError as exc:
            raise CommandError(
                str(exc), status_code=400, code=exc.code, details=exc.details
            ) from exc
        except ModelAccessError as exc:
            raise CommandError(str(exc), status_code=403, code=exc.code) from exc
        return {
            "language": result.get("language"),
            "selection": result.get("selection"),
            "thinking_payload": result.get("thinking_payload"),
        }

    async def build_snapshot(
        self,
        *,
        access: SessionAccess,
        limit: int = HISTORY_PAGE_SIZE,
    ) -> tuple[Any, str | None]:
        kind = access.existing_session.kind if access.existing_session is not None else "chat"
        return await self._runtime.build_snapshot(
            access.chat_key,
            actor=ActorContext.from_user(access.user),
            limit=limit,
            session_kind=kind,
            review_mode=access.review_mode,
        )
