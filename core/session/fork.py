"""Independent conversation forks; no runtime ownership is inherited."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated, Any
from uuid import uuid4

from pydantic import BaseModel, Field

from core.auth.repository import UserRepository
from core.filesystem.quota import StorageQuotaService
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.messages.models import (
    FORK_CONTEXT_META,
    FORK_SOURCE_META,
    JOB_CALLBACK_SOURCE,
    DisplayStyle,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
    is_superseded,
    is_user_visible,
)
from core.projects.models import ProjectAccessPolicy
from core.projects.repository import ProjectRepository
from core.prompts.directives import wrap_system_reminder
from core.runtime.activity import pending_interactive_message
from core.runtime.models import AgentRunState
from core.runtime.runs import AgentRunRepository
from core.session.ids import as_chat_session_id, is_user_facing_chat_session_id
from core.session.models import ChatSession, ForkOrigin
from core.session.repository import SessionRepository, prepare_message_rows
from core.tools.paths import (
    PathEscapeError,
    normalize_workspace_path,
    resolve_workspace_path,
    session_scope,
    workspace_root,
)

MessageId = Annotated[
    str, Field(strict=True, pattern=r"^msg_[0-9a-f]{12}$", min_length=16, max_length=16)
]
ChatId = Annotated[
    str, Field(strict=True, pattern=r"^web_[0-9a-f]{12}$", min_length=16, max_length=16)
]

# 日常会话分支时自动复制已引用工作区附件的总量保护上限（避免整盘大数据集阻塞分支）。
FORK_MAX_COPY_BYTES = 200 * 1024 * 1024


class SessionForkRequest(BaseModel):
    through_message_id: MessageId
    new_session_id: ChatId
    model_config = {"extra": "forbid"}


class SessionForkError(Exception):
    def __init__(self, code: str, status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def _pending_card_blocks_anchor(messages: list[UnifiedMessage], anchor_id: str) -> bool:
    """An unanswered card blocks only a fork that would copy that card."""
    pending = pending_interactive_message(messages)
    if pending is None:
        return False
    anchor = next((item for item in messages if item.id == anchor_id), None)
    return anchor is not None and pending.message_index <= anchor.message_index


def fork_prefix(messages: list[UnifiedMessage], message_id: str) -> list[UnifiedMessage]:
    """Validate a completed answer anchor against the entire active transcript."""
    target = next((m for m in messages if m.id == message_id), None)
    if target is None:
        raise SessionForkError("message_not_found", 404)
    if is_superseded(target) or not is_user_visible(target):
        raise SessionForkError("invalid_fork_point")
    active = [m for m in messages if not is_superseded(m)]
    position = active.index(target)
    end = next((i for i in range(position + 1, len(active)) if _turn_start(active[i])), len(active))
    start = next((i for i in range(position, -1, -1) if _turn_start(active[i])), -1)
    visible = [
        m
        for m in active[start + 1 : end]
        if is_user_visible(m) and m.message_type != MessageType.COMPACTION_SUMMARY
    ]
    if (
        start < 0
        or not visible
        or visible[-1].id != target.id
        or target.message_type != MessageType.ASSISTANT_RESPONSE
        or target.display_style != DisplayStyle.DEFAULT.value
        or target.is_error
        or target.tool_calls
        or not (target.display_content or target.content).strip()
        or any(m.is_error and m.message_type == MessageType.SYSTEM for m in visible)
    ):
        raise SessionForkError("invalid_fork_point")
    prefix = [m for m in active[: position + 1] if not m.metadata.get(FORK_CONTEXT_META)]
    _require_closed_tools(active[start + 1 : position + 1])
    return prefix


def _turn_start(message: UnifiedMessage) -> bool:
    return (
        message.message_type == MessageType.USER_INPUT
        and not is_model_only_metadata(message.metadata)
    ) or message.metadata.get("source") == JOB_CALLBACK_SOURCE


def _require_closed_tools(messages: list[UnifiedMessage]) -> None:
    calls: set[str] = set()
    results: set[str] = set()
    for message in messages:
        if message.message_type == MessageType.TOOL_CALL and message.tool_call_id:
            calls.add(message.tool_call_id)
        for call in message.tool_calls or []:
            if call.get("id"):
                calls.add(str(call["id"]))
        if message.message_type == MessageType.TOOL_RESULT and message.tool_call_id:
            if message.tool_call_id not in calls:
                raise SessionForkError("invalid_fork_point")
            results.add(message.tool_call_id)
    if calls != results:
        raise SessionForkError("invalid_fork_point")


def copy_fork_messages(messages: list[UnifiedMessage], target_id: str) -> list[UnifiedMessage]:
    ids = {m.id: f"msg_{uuid4().hex[:12]}" for m in messages}
    copied: list[UnifiedMessage] = []
    for message in messages:
        metadata = _remap_metadata(message.metadata, ids)
        for key in ("replaces", "superseded", "turn_generation"):
            metadata.pop(key, None)
        metadata[FORK_SOURCE_META] = message.id
        copied.append(
            message.model_copy(
                deep=True,
                update={
                    "id": ids[message.id],
                    "session_id": target_id,
                    "metadata": metadata,
                },
            )
        )
    return copied


def _remap_metadata(value: Any, ids: dict[str, str], key: str = "") -> Any:
    if isinstance(value, dict):
        return {name: _remap_metadata(item, ids, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_remap_metadata(item, ids, key) for item in value]
    references = {
        "message_id",
        "origin_message_id",
        "parent_message_id",
        "reply_to_message_id",
        "anchor_message_id",
    }
    return ids.get(value, value) if key in references and isinstance(value, str) else value


@dataclass
class PreparedFork:
    source: ChatSession
    target: ChatSession
    revision: int | None
    rows: list[dict[str, Any]]
    workspace_paths: tuple[str, ...]


class SessionForkService:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        users: UserRepository,
        projects: ProjectRepository,
        is_busy: Callable[[str], Awaitable[bool]],
        storage_root: str | None = None,
        storage_quota: StorageQuotaService | None = None,
        runs: AgentRunRepository | None = None,
        is_locally_busy: Callable[[str], bool] | None = None,
    ) -> None:
        self._sessions = sessions
        self._users = users
        self._projects = projects
        self._storage_root = storage_root
        self._storage_quota = storage_quota
        self._is_busy = is_busy
        self._runs = runs
        self._is_locally_busy = is_locally_busy or (lambda _: False)

    async def fork(
        self,
        source_id: str,
        user_id: str,
        request: SessionForkRequest,
        *,
        language: str = "zh-CN",
    ) -> tuple[ChatSession, bool]:
        if request.new_session_id == source_id:
            raise SessionForkError("target_session_conflict")
        if not is_user_facing_chat_session_id(source_id):
            raise SessionForkError("session_not_found", 404)
        existing = await self._sessions.find_by_id(request.new_session_id)
        if existing is not None:
            await self._replay(existing, source_id, user_id, request)
            async with self._guard_access(existing, user_id, write=False):
                current = await self._sessions.find_by_id(str(existing.id))
                if current is None:
                    raise SessionForkError("session_not_found", 404)
                return await self._replay(current, source_id, user_id, request), False
        prepared = await self._prepare(source_id, user_id, request, language)
        return await self._commit(prepared, user_id, request)

    async def _prepare(
        self, source_id: str, user_id: str, request: SessionForkRequest, language: str
    ) -> PreparedFork:
        source = await self._sessions.find_by_id(source_id)
        await self._require_access(source, user_id, write=True)
        assert source is not None
        if source.kind == "assistant":
            raise SessionForkError("assistant_session")
        if source.is_archived_legacy():
            raise SessionForkError("session_archived")
        await self._require_idle(source_id)
        revision = await self._sessions.history_revision(source_id)
        history = await self._sessions.get_messages(as_chat_session_id(source_id))
        if _pending_card_blocks_anchor(history, request.through_message_id):
            raise SessionForkError("source_busy")
        prefix = await asyncio.to_thread(fork_prefix, history, request.through_message_id)
        if self._runs is not None:
            outcome = await self._runs.outcome_at_message(prefix[-1])
            if outcome is not None and outcome != "done":
                raise SessionForkError("invalid_fork_point")
        target = self._new_session(source, request, prefix[-1].message_index, language)
        rows, workspace_paths = await asyncio.to_thread(_prepare_copy, target, prefix)
        await self._require_idle(source_id)
        return PreparedFork(source, target, revision, rows, workspace_paths)

    async def _commit(
        self, prepared: PreparedFork, user_id: str, request: SessionForkRequest
    ) -> tuple[ChatSession, bool]:
        source, target = prepared.source, prepared.target
        created = False
        async with self._guard_access(source, user_id, write=True):
            existing = await self._sessions.find_by_id(str(target.id))
            if existing is not None:
                return await self._replay(existing, str(source.id), user_id, request), False
            async with self._sessions.guard_history(str(source.id)) as revision:
                current = await self._sessions.find_by_id(str(source.id))
                await self._require_access(current, user_id, write=True)
                if (
                    revision != prepared.revision
                    or current is None
                    or current.project_id != source.project_id
                ):
                    raise SessionForkError("source_changed")
                if not await self._sessions.create_if_absent(target):
                    existing = await self._sessions.find_by_id(str(target.id))
                    if existing is None:
                        raise SessionForkError("target_session_conflict")
                    return await self._replay(existing, str(source.id), user_id, request), False
                if hasattr(self._sessions, "get_preferences") and hasattr(
                    self._sessions, "update_preferences"
                ):
                    source_prefs = await self._sessions.get_preferences(str(source.id))
                    if source_prefs:
                        await self._sessions.update_preferences(str(target.id), source_prefs)
                await self._sessions.save_message_rows(target.id, prepared.rows, touch=False)
                if self._runs is not None:
                    run = await self._runs.latest_for_session(str(source.id))
                    if run is not None and AgentRunState.is_active(run.state):
                        raise SessionForkError("source_busy")
                if self._is_locally_busy(str(source.id)):
                    raise SessionForkError("source_busy")
                created = True
        if (
            created
            and source.project_id is None
            and self._storage_root
            and prepared.workspace_paths
        ):
            copied_count = await asyncio.to_thread(
                _copy_daily_referenced_files,
                storage_root=self._storage_root,
                user_id=source.user_id,
                source_session_id=str(source.id),
                target_session_id=str(target.id),
                paths=prepared.workspace_paths,
            )
            if copied_count > 0 and self._storage_quota is not None:
                await self._storage_quota.mark_dirty(session_scope(source.user_id, str(target.id)))
        return target, True

    @asynccontextmanager
    async def _guard_access(
        self, session: ChatSession, user_id: str, *, write: bool
    ) -> AsyncIterator[None]:
        if session.project_id is not None:
            async with self._projects.guard_membership(session.project_id, user_id) as member:
                if not ProjectAccessPolicy.can_read(member):
                    raise SessionForkError("session_not_found", 404)
                if write and not ProjectAccessPolicy.can_write(member):
                    raise SessionForkError("forbidden", 403)
                await self._require_access(session, user_id, write=write)
                yield
            return
        async with self._users.guard_available_user(user_id):
            await self._require_access(session, user_id, write=write)
            yield

    async def _require_idle(self, source_id: str) -> None:
        if await self._is_busy(source_id):
            raise SessionForkError("source_busy")

    async def _require_access(
        self, session: ChatSession | None, user_id: str, *, write: bool
    ) -> None:
        if session is None or session.user_id != user_id or not session.is_active:
            raise SessionForkError("session_not_found", 404)
        if session.project_id is not None:
            member = await self._projects.get_member(session.project_id, user_id)
            if not ProjectAccessPolicy.can_read(member):
                raise SessionForkError("session_not_found", 404)
            if write and not ProjectAccessPolicy.can_write(member):
                raise SessionForkError("forbidden", 403)

    async def _replay(
        self,
        existing: ChatSession,
        source_id: str,
        user_id: str,
        request: SessionForkRequest,
    ) -> ChatSession:
        origin = existing.fork_origin
        if (
            existing.user_id != user_id
            or origin is None
            or (
                origin.source_session_id != source_id
                or origin.source_message_id != request.through_message_id
            )
        ):
            raise SessionForkError("target_session_conflict")
        await self._require_access(existing, user_id, write=False)
        return existing

    def _new_session(
        self,
        source: ChatSession,
        request: SessionForkRequest,
        index: int,
        language: str,
    ) -> ChatSession:
        chinese = language.lower().startswith("zh")
        title = source.title or ("新聊天" if chinese else "New chat")
        now = datetime.now(UTC)
        origin = ForkOrigin(
            source_session_id=str(source.id),
            source_message_id=request.through_message_id,
            source_message_index=index,
        )
        return ChatSession(
            id=as_chat_session_id(request.new_session_id),
            user_id=source.user_id,
            project_id=source.project_id,
            title=f"{title} · {'分支' if chinese else 'Branch'}",
            metadata={"fork_origin": origin.model_dump()},
            created_at=now,
            updated_at=now,
        )


def _referenced_workspace_paths(prefix: list[UnifiedMessage]) -> tuple[str, ...]:
    paths: dict[str, None] = {}
    for message in prefix:
        data = message.metadata.get("data")
        if isinstance(data, dict) and isinstance(data.get("attachments"), list):
            for item in data["attachments"]:
                if isinstance(item, dict):
                    raw = str(item.get("path") or "").strip().replace("\\", "/")
                    if raw.startswith("/workspace/"):
                        paths.setdefault(raw, None)
        for image in message.images():
            if image.path.startswith("/workspace/"):
                paths.setdefault(image.path, None)
    return tuple(paths)


def _copy_daily_referenced_files(
    *,
    storage_root: str,
    user_id: str,
    source_session_id: str,
    target_session_id: str,
    paths: tuple[str, ...],
) -> int:
    """Copy referenced /workspace files for daily-chat forks."""
    src_scope = session_scope(user_id, source_session_id)
    dst_scope = session_scope(user_id, target_session_id)
    dst_root = workspace_root(storage_root, dst_scope)
    copied = 0
    total_bytes = 0
    for virtual_path in paths:
        try:
            normalized = normalize_workspace_path(
                storage_root, src_scope, virtual_path, user_id=user_id
            )
        except PathEscapeError:
            continue
        if not normalized.startswith("/workspace/"):
            continue
        rel = normalized.removeprefix("/workspace/")
        parts = PurePosixPath(rel).parts
        if not parts or any(
            part in {".", ".."} or part in INTERNAL_WORKSPACE_DIRS for part in parts
        ):
            continue
        try:
            src_file = resolve_workspace_path(storage_root, src_scope, normalized, user_id=user_id)
        except PathEscapeError:
            continue
        if src_file.is_symlink() or not src_file.is_file():
            continue
        try:
            size = src_file.stat().st_size
        except OSError:
            continue
        if total_bytes + size > FORK_MAX_COPY_BYTES:
            continue
        dst_file = dst_root.joinpath(*parts)
        try:
            mkdir_sandbox(dst_file.parent)
            shutil.copy2(src_file, dst_file)
            chown_sandbox(dst_file)
        except OSError:
            continue
        total_bytes += size
        copied += 1
    return copied


def _prepare_copy(
    target: ChatSession, prefix: list[UnifiedMessage]
) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
    copied = copy_fork_messages(prefix, str(target.id))
    rows = prepare_message_rows(target.id, [*copied, _fork_context(target, copied)])
    return rows, _referenced_workspace_paths(prefix)


def _fork_context(target: ChatSession, copied: list[UnifiedMessage]) -> UnifiedMessage:
    workspace = (
        "The workspace is shared with your other chats in this project."
        if target.project_id
        else (
            "This chat has a new workspace; referenced chat attachments were copied, "
            "while other source workspace files were not copied."
        )
    )
    return UnifiedMessage(
        session_id=str(target.id),
        message_type=MessageType.SYSTEM,
        content=wrap_system_reminder(
            "This is an independent conversation fork. Inherited tool/job/agent records are "
            "historical; their processes and permissions were not transferred. "
            "Do not assume those jobs are running here. " + workspace
        ),
        metadata={FORK_CONTEXT_META: True},
        message_index=max(m.message_index for m in copied) + 1,
    )
