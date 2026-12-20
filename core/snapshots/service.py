"""Conversation snapshots: freeze, share, read and revoke.

快照是分享时的一份独立拷贝：冻结的消息投影与勾选产物写进
``storage/snapshots/<id>/``，消息附件以快照专属的媒体授权引用（不复制 blob）。
之后源会话、成员关系或项目删除都不影响快照；只有创建者撤销才会让正文和资源
同时不可读——撤销即删除快照内容，不可恢复。

冻结投影只保留用户输入（正文与附件）、助手回复和工具调用的名称/摘要；工具
输出不进快照：它常含未勾选文件的内容，而快照只应开放创建者勾选的产物。

冻结后按"条"勾选：每条用户消息一条，两条用户消息之间的回复合为一条（id 取其
第一条消息的 id），与会话页的行一一对应。用户消息总可勾选；没有生成回答的回复
（最后一条不是非空助手回复：中断在工具调用、仍在生成）不能进快照。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import os
import secrets
import shutil
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.filesystem.quota import StorageQuotaService
from core.filesystem.safe_open import open_regular_nofollow
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.llm.encryption import EncryptionError, decrypt_secret, encrypt_secret
from core.messages.models import MessageType, is_user_visible, to_history_display
from core.monitoring import get_logger
from core.session.ids import as_chat_session_id
from core.session.models import ChatSession
from core.session.repository import SessionRepository
from core.snapshots.models import (
    ConversationSnapshot,
    SnapshotAudience,
    SnapshotResource,
    SnapshotResourceKind,
)
from core.snapshots.repository import SnapshotRepository, SnapshotResourceRepository
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    normalize_workspace_path,
    resolve_workspace_path,
    storage_base,
    workspace_root,
)

if TYPE_CHECKING:
    from core.auth.repository import UserRepository
    from core.projects.repository import ProjectRepository

logger = get_logger(__name__)

_HISTORY_PAGE = 200
_COPY_CHUNK = 1024 * 1024
_FROZEN_TYPES = frozenset(
    {MessageType.USER_INPUT, MessageType.ASSISTANT_RESPONSE, MessageType.TOOL_CALL}
)


class SnapshotError(Exception):
    code = "snapshot_error"


class SnapshotNotFoundError(SnapshotError):
    code = "not_found"


class SnapshotRevokedError(SnapshotError):
    code = "revoked"


class SnapshotForbiddenError(SnapshotError):
    code = "forbidden"


class SnapshotAuthRequiredError(SnapshotError):
    code = "auth_required"


class SnapshotLimitError(SnapshotError):
    code = "limit_exceeded"


class SnapshotSourceError(SnapshotError):
    code = "invalid_source"


@dataclass(frozen=True)
class SnapshotLimits:
    max_files: int
    max_total_bytes: int


def hash_snapshot_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_workspace_mention_id(raw: object) -> str | None:
    path = str(raw or "").strip().replace("\\", "/")
    if not path.startswith("/workspace/"):
        return None
    parts = [
        part
        for part in PurePosixPath(path.removeprefix("/workspace/")).parts
        if part not in {"", "."}
    ]
    if not parts or any(part == ".." or part in INTERNAL_WORKSPACE_DIRS for part in parts):
        return None
    return "/workspace/" + "/".join(parts)


def _extract_workspace_mentions(raw: object) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or item.get("kind") != "workspace_path":
            continue
        mention_id = _normalize_workspace_mention_id(item.get("id"))
        if not mention_id or mention_id in seen:
            continue
        seen.add(mention_id)
        label = str(item.get("label") or "").strip() or mention_id.rsplit("/", 1)[-1]
        out.append({"kind": "workspace_path", "id": mention_id, "label": label})
    return out


def _filter_shared_workspace_mentions(
    messages: list[dict[str, Any]], shared_paths: set[str]
) -> list[dict[str, Any]]:
    """只保留随快照一起打包的 /workspace 引用；未分享路径不外泄。"""
    out: list[dict[str, Any]] = []
    for message in messages:
        data = dict(message.get("data") or {})
        mentions = data.get("composer_mentions")
        if mentions:
            kept = [
                item
                for item in mentions
                if isinstance(item, dict) and item.get("id") in shared_paths
            ]
            if kept:
                data["composer_mentions"] = kept
            else:
                data.pop("composer_mentions", None)
        if (
            message.get("message_type") == MessageType.USER_INPUT.value
            and not str(message.get("display_content") or "").strip()
            and not data
        ):
            continue
        out.append({**message, "data": data})
    return out


def freeze_messages(messages: list[Any]) -> list[dict[str, Any]]:
    """把 ``UnifiedMessage`` 历史投影为快照内的只读消息列表。"""
    frozen: list[dict[str, Any]] = []
    for message in messages:
        if not is_user_visible(message) or message.message_type not in _FROZEN_TYPES:
            continue
        display = to_history_display(message)
        if display.agent_id or display.run_id:
            continue
        data: dict[str, Any] = {}
        if message.message_type == MessageType.USER_INPUT:
            if display.data.get("attachments"):
                data["attachments"] = display.data["attachments"]
            workspace_mentions = _extract_workspace_mentions(display.data.get("composer_mentions"))
            if workspace_mentions:
                data["composer_mentions"] = workspace_mentions
        content = display.display_content
        if message.message_type == MessageType.TOOL_CALL:
            # 只留工具名，供查看页区分过程叙述与最终回答；参数摘要可能带出未分享的路径或查询。
            content = ""
        elif not content.strip() and not data:
            continue
        frozen.append(
            {
                "id": display.id,
                "message_type": display.message_type.value,
                "display_content": content,
                "is_error": display.is_error,
                "tool_name": display.tool_name,
                "created_at": display.created_at,
                "data": data,
            }
        )
    return frozen


def split_turns(frozen: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """冻结消息切成可勾选的条：``{"id", "role", "selectable", "messages"}``，保持原顺序。"""
    turns: list[dict[str, Any]] = []
    for message in frozen:
        role = "user" if message["message_type"] == MessageType.USER_INPUT.value else "agent"
        if role == "user" or not turns or turns[-1]["role"] == "user":
            turns.append({"id": message["id"], "role": role, "messages": []})
        turns[-1]["messages"].append(message)
    for turn in turns:
        last = turn["messages"][-1]
        turn["selectable"] = turn["role"] == "user" or (
            last["message_type"] == MessageType.ASSISTANT_RESPONSE.value
            and bool(last["display_content"].strip())
        )
    return turns


def _visible_files(relative_root: str, root: Path) -> list[tuple[str, Path]]:
    """目录下用户可见的普通文件（跳过点开头的条目、平台内部目录与符号链接），按路径排序。"""
    found: list[tuple[str, Path]] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [
            name
            for name in dirs
            if not name.startswith(".") and name not in INTERNAL_WORKSPACE_DIRS
        ]
        base = Path(current)
        for name in names:
            path = base / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            found.append((f"{relative_root}/{path.relative_to(root).as_posix()}", path))
    return sorted(found)


_LINK_AUDIENCES = frozenset({SnapshotAudience.LINK, SnapshotAudience.AUTHENTICATED})


def _copy_with_hash(
    ws_root: Path, src: Path, dest: Path, *, max_bytes: int | None = None
) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    reader, st = open_regular_nofollow(ws_root, src)
    with reader:
        if max_bytes is not None and st.st_size > max_bytes:
            raise SnapshotLimitError("selected files exceed the snapshot size limit")
        with dest.open("wb") as writer:
            while chunk := reader.read(_COPY_CHUNK):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise SnapshotLimitError("selected files exceed the snapshot size limit")
                digest.update(chunk)
                writer.write(chunk)
    return digest.hexdigest(), size


class SnapshotService:
    def __init__(
        self,
        storage_root: str,
        snapshots: SnapshotRepository,
        resources: SnapshotResourceRepository,
        sessions: SessionRepository,
        *,
        projects: ProjectRepository | None = None,
        users: UserRepository | None = None,
        storage_quota: StorageQuotaService | None = None,
        encryption_key: Callable[[], str | None] | str | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._snapshots = snapshots
        self._resources = resources
        self._sessions = sessions
        self._projects = projects
        self._users = users
        self._quota = storage_quota
        self._encryption_key = encryption_key

    # ── 创建 ────────────────────────────────────────────────────────────────

    async def create(
        self,
        *,
        creator_id: str,
        session: ChatSession,
        scope: WorkspaceScope,
        audience: SnapshotAudience,
        viewer_ids: list[str],
        files: list[str],
        limits: SnapshotLimits,
        title: str | None = None,
        turn_ids: list[str] | None = None,
    ) -> tuple[ConversationSnapshot, str | None]:
        """冻结 ``session`` 并返回 (快照, 原始 token)；token 仅 ``link`` / ``authenticated`` 受众。

        ``scope`` 是调用方按会话解析、已鉴权的创建者工作区；产物只能取自其 ``/workspace``。
        ``turn_ids`` 为勾选的条 id，``None`` 表示全部；不可勾选的回复总被排除。
        """
        turns = await self.preview(creator_id=creator_id, session=session)
        wanted = None if turn_ids is None else set(turn_ids)
        messages = [
            message
            for turn in turns
            if turn["selectable"] and (wanted is None or turn["id"] in wanted)
            for message in turn["messages"]
        ]
        if not messages:
            raise SnapshotSourceError("the conversation has nothing to share yet")
        sources = await asyncio.to_thread(self._resolve_files, scope, files, limits)
        shared_paths = {f"/workspace/{name}" for name, _ in sources}
        messages = _filter_shared_workspace_mentions(messages, shared_paths)
        if not messages:
            raise SnapshotSourceError("the conversation has nothing to share yet")

        snapshot_id = f"snap_{uuid4().hex[:16]}"
        is_link = audience in _LINK_AUDIENCES
        token = secrets.token_urlsafe(24) if is_link else None
        token_encrypted = encrypt_secret(token, secret=self._secret()) if token else None
        planned_bytes = await asyncio.to_thread(
            self._estimate_total_bytes, scope, sources, messages
        )
        if planned_bytes > limits.max_total_bytes:
            raise SnapshotLimitError("selected files exceed the snapshot size limit")
        if self._quota is not None and planned_bytes > 0:
            await self._quota.check(creator_id, planned_bytes)
        staging = self._root() / ".staging" / snapshot_id
        final = self._dir(snapshot_id)
        try:
            file_resources, attachments = await asyncio.to_thread(
                self._write_content, staging, snapshot_id, scope, messages, sources, limits
            )
            actual_bytes = sum(r.size_bytes for r in file_resources) + sum(
                r.size_bytes for r in attachments
            )
            if self._quota is not None and actual_bytes > planned_bytes:
                await self._quota.check(creator_id, actual_bytes)
            await asyncio.to_thread(self._publish_dir, staging, final)
            snapshot = ConversationSnapshot(
                id=snapshot_id,
                created_by=creator_id,
                source_session_id=str(session.id),
                source_project_id=session.project_id,
                title=(title or session.title or "").strip()[:200],
                audience=audience,
                token_hash=hash_snapshot_token(token) if token else None,
                token_encrypted=token_encrypted,
                message_count=len(messages),
                created_at=datetime.now(UTC),
            )
            async with AsyncExitStack() as stack:
                if session.project_id is not None and self._projects is not None:
                    member = await stack.enter_async_context(
                        self._projects.guard_membership(session.project_id, creator_id)
                    )
                    if member is None:
                        raise SnapshotForbiddenError("project access denied")
                else:
                    await stack.enter_async_context(self._snapshots.guard_creator(creator_id))
                await self._snapshots.create(snapshot)
                if audience == SnapshotAudience.USERS:
                    await self._snapshots.add_viewers(
                        snapshot_id, sorted({uid for uid in viewer_ids if uid != creator_id})
                    )
                for resource in [*file_resources, *attachments]:
                    await self._resources.create(resource)
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, staging, True)
            await asyncio.to_thread(shutil.rmtree, final, True)
            if await self._snapshots.find_by_id(snapshot_id) is not None:
                await self._snapshots.delete(snapshot_id)
            raise
        return snapshot, token

    async def preview(self, *, creator_id: str, session: ChatSession) -> list[dict[str, Any]]:
        """会话冻结后按条切分的视图，供创建前勾选；与 ``create`` 用同一份冻结与切分规则。"""
        if session.user_id != creator_id:
            raise SnapshotForbiddenError("only the session creator can share it")
        return split_turns(freeze_messages(await self._load_history(session)))

    async def _load_history(self, session: ChatSession) -> list[Any]:
        chat_id = as_chat_session_id(str(session.id))
        pages: list[list[Any]] = []
        before: int | None = None
        while True:
            page = await self._sessions.get_history_page(
                chat_id, limit=_HISTORY_PAGE, before_index=before, for_display=True
            )
            if not page.messages:
                break
            pages.append(page.messages)
            if not page.has_more or page.oldest_index is None:
                break
            before = page.oldest_index
        return [message for chunk in reversed(pages) for message in chunk]

    def _regular_file_size(self, ws_root: Path, src: Path, display: str) -> int:
        try:
            fh, st = open_regular_nofollow(ws_root, src)
        except (OSError, ValueError) as exc:
            raise SnapshotSourceError(f"file is not readable: {display}") from exc
        fh.close()
        return st.st_size

    def _resolve_files(
        self, scope: WorkspaceScope, files: list[str], limits: SnapshotLimits
    ) -> list[tuple[str, Path]]:
        """勾选项可以是文件或目录；目录展开为其中的可见文件，上限按展开后的文件计。"""
        resolved: dict[str, Path] = {}
        total = 0
        ws_root = workspace_root(self._storage_root, scope)
        for item in dict.fromkeys(item.strip() for item in files if item and item.strip()):
            relative, path = self._resolve_source(scope, item)
            entries = _visible_files(relative, path) if path.is_dir() else [(relative, path)]
            for name, src in entries:
                if name in resolved:
                    continue
                if len(resolved) >= limits.max_files:
                    raise SnapshotLimitError(f"at most {limits.max_files} files per snapshot")
                total += self._regular_file_size(ws_root, src, name)
                if total > limits.max_total_bytes:
                    raise SnapshotLimitError("selected files exceed the snapshot size limit")
                resolved[name] = src
        return list(resolved.items())

    def _resolve_source(self, scope: WorkspaceScope, item: str) -> tuple[str, Path]:
        try:
            normalized = normalize_workspace_path(self._storage_root, scope, item)
        except PathEscapeError as exc:
            raise SnapshotSourceError(str(exc)) from exc
        if not normalized.startswith("/workspace/"):
            raise SnapshotSourceError(f"only files in /workspace can be shared: {item}")
        relative = normalized.removeprefix("/workspace/")
        if any(part in INTERNAL_WORKSPACE_DIRS for part in PurePosixPath(relative).parts):
            raise SnapshotSourceError(f"path is not available: {item}")
        try:
            path = resolve_workspace_path(self._storage_root, scope, normalized)
        except PathEscapeError as exc:
            raise SnapshotSourceError(str(exc)) from exc
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise SnapshotSourceError(f"{normalized} is not a file or folder")
        return relative, path

    def _estimate_total_bytes(
        self,
        scope: WorkspaceScope,
        sources: list[tuple[str, Path]],
        messages: list[dict[str, Any]],
    ) -> int:
        ws_root = workspace_root(self._storage_root, scope)
        total = 0
        for _, src in sources:
            try:
                reader, st = open_regular_nofollow(ws_root, src)
                with reader:
                    total += st.st_size
            except (OSError, ValueError):
                continue
        seen_attachments: set[str] = set()
        for message in messages:
            raw_atts = (message.get("data") or {}).get("attachments")
            if not isinstance(raw_atts, list):
                continue
            for item in raw_atts:
                if not isinstance(item, dict):
                    continue
                raw_path = str(item.get("path") or "").strip().replace("\\", "/")
                if not raw_path:
                    continue
                expected_sha = str(item.get("sha256") or "").strip().lower() or None
                cache_key = f"{raw_path}#{expected_sha}" if expected_sha else raw_path
                if cache_key in seen_attachments:
                    continue
                seen_attachments.add(cache_key)
                try:
                    _, src = self._resolve_source(scope, raw_path)
                    reader, st = open_regular_nofollow(ws_root, src)
                    with reader:
                        total += st.st_size
                except (SnapshotSourceError, OSError, ValueError):
                    continue
        return total

    def _write_content(
        self,
        staging: Path,
        snapshot_id: str,
        scope: WorkspaceScope,
        messages: list[dict[str, Any]],
        sources: list[tuple[str, Path]],
        limits: SnapshotLimits,
    ) -> tuple[list[SnapshotResource], list[SnapshotResource]]:
        files_dir = staging / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        resources: list[SnapshotResource] = []
        total = 0
        ws_root = workspace_root(self._storage_root, scope)
        for name, src in sources:
            resource_id = f"file_{uuid4().hex[:12]}"
            remaining = max(0, limits.max_total_bytes - total)
            try:
                sha256, size = _copy_with_hash(
                    ws_root, src, files_dir / resource_id, max_bytes=remaining
                )
            except (OSError, ValueError) as exc:
                raise SnapshotSourceError(f"file is not readable: {name}") from exc
            # 复制期间源文件可能被改大；循环内已拦截，此处同步累计。
            total += size
            resources.append(
                SnapshotResource(
                    id=resource_id,
                    snapshot_id=snapshot_id,
                    kind=SnapshotResourceKind.FILE,
                    name=name,
                    mime_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                    size_bytes=size,
                    sha256=sha256,
                )
            )
        rewritten, attachments = self._copy_attachments(
            files_dir, snapshot_id, scope, messages, limits, total
        )
        (staging / "messages.json").write_text(
            json.dumps(rewritten, ensure_ascii=False), encoding="utf-8"
        )
        return resources, attachments

    def _copy_attachments(
        self,
        files_dir: Path,
        snapshot_id: str,
        scope: WorkspaceScope,
        messages: list[dict[str, Any]],
        limits: SnapshotLimits,
        running_total: int,
    ) -> tuple[list[dict[str, Any]], list[SnapshotResource]]:
        """Copy workspace attachments referenced by selected user turns into snapshot/files/."""
        copied_by_path: dict[str, SnapshotResource] = {}
        attachments: list[SnapshotResource] = []
        total = running_total
        rewritten: list[dict[str, Any]] = []
        for message in messages:
            data = dict(message.get("data") or {})
            raw_atts = data.get("attachments")
            if not isinstance(raw_atts, list) or not raw_atts:
                rewritten.append(message)
                continue
            projected: list[dict[str, Any]] = []
            for item in raw_atts:
                if not isinstance(item, dict):
                    continue
                raw_path = str(item.get("path") or "").strip().replace("\\", "/")
                if not raw_path:
                    continue
                expected_sha = str(item.get("sha256") or "").strip().lower() or None
                cache_key = f"{raw_path}#{expected_sha}" if expected_sha else raw_path
                resource = copied_by_path.get(cache_key)
                if resource is None:
                    resource, total = self._copy_one_attachment(
                        files_dir=files_dir,
                        snapshot_id=snapshot_id,
                        scope=scope,
                        raw_path=raw_path,
                        mime_hint=str(item.get("mime_type") or ""),
                        expected_sha256=expected_sha,
                        limits=limits,
                        running_total=total,
                    )
                    if resource is not None:
                        copied_by_path[cache_key] = resource
                        attachments.append(resource)
                if resource is None:
                    logger.info(
                        "snapshot_attachment_skipped",
                        snapshot_id=snapshot_id,
                        path=raw_path,
                    )
                    continue
                projected.append(
                    {
                        "resource_id": resource.id,
                        "name": str(item.get("name") or resource.name),
                        "mime_type": str(item.get("mime_type") or resource.mime_type),
                        "size": resource.size_bytes,
                        "kind": str(
                            item.get("kind")
                            or ("image" if resource.mime_type.startswith("image/") else "file")
                        ),
                    }
                )
            if projected:
                data["attachments"] = projected
            else:
                data.pop("attachments", None)
            rewritten.append({**message, "data": data})
        return rewritten, attachments

    def _copy_one_attachment(
        self,
        *,
        files_dir: Path,
        snapshot_id: str,
        scope: WorkspaceScope,
        raw_path: str,
        mime_hint: str,
        expected_sha256: str | None = None,
        limits: SnapshotLimits,
        running_total: int,
    ) -> tuple[SnapshotResource | None, int]:
        try:
            relative, src = self._resolve_source(scope, raw_path)
        except SnapshotSourceError:
            return None, running_total
        if not src.is_file():
            return None, running_total
        resource_id = f"att_{uuid4().hex[:12]}"
        dest = files_dir / resource_id
        ws_root = workspace_root(self._storage_root, scope)
        remaining = max(0, limits.max_total_bytes - running_total)
        try:
            sha256, size = _copy_with_hash(ws_root, src, dest, max_bytes=remaining)
        except SnapshotLimitError:
            dest.unlink(missing_ok=True)
            raise
        except (OSError, ValueError):
            dest.unlink(missing_ok=True)
            return None, running_total
        if expected_sha256 and sha256 != expected_sha256:
            dest.unlink(missing_ok=True)
            return None, running_total
        mime = mime_hint or mimetypes.guess_type(src.name)[0] or "application/octet-stream"
        return (
            SnapshotResource(
                id=resource_id,
                snapshot_id=snapshot_id,
                kind=SnapshotResourceKind.ATTACHMENT,
                name=PurePosixPath(relative).name or src.name,
                mime_type=mime,
                size_bytes=size,
                sha256=sha256,
            ),
            running_total + size,
        )

    # ── 读取 ────────────────────────────────────────────────────────────────

    async def _require_active_creator(self, creator_id: str) -> None:
        if self._users is None:
            return
        creator = await self._users.find_by_id(creator_id)
        if (
            creator is None
            or creator.account_state != "active"
            or not creator.is_active
            or creator.is_banned
        ):
            raise SnapshotNotFoundError("snapshot not found")

    async def open_by_id(self, snapshot_id: str, viewer_id: str) -> ConversationSnapshot:
        """创建者或指定账号可按 id 打开；``link`` 受众的他人只能走 token。"""
        snapshot = await self._snapshots.find_by_id(snapshot_id)
        if snapshot is None:
            raise SnapshotNotFoundError("snapshot not found")
        if snapshot.created_by != viewer_id:
            allowed = snapshot.audience == SnapshotAudience.USERS and (
                await self._snapshots.is_viewer(snapshot_id, viewer_id)
            )
            if not allowed:
                raise SnapshotNotFoundError("snapshot not found")
            await self._require_active_creator(snapshot.created_by)
        if snapshot.revoked:
            raise SnapshotRevokedError("the snapshot was revoked by its creator")
        return snapshot

    async def open_by_token(
        self,
        token: str,
        *,
        viewer_id: str | None = None,
        allow_public: bool = True,
    ) -> ConversationSnapshot:
        snapshot = await self._snapshots.find_by_token_hash(hash_snapshot_token(token))
        if snapshot is None or snapshot.audience not in _LINK_AUDIENCES:
            raise SnapshotNotFoundError("snapshot not found")
        if snapshot.revoked:
            raise SnapshotRevokedError("the snapshot was revoked by its creator")
        await self._require_active_creator(snapshot.created_by)
        if snapshot.audience == SnapshotAudience.AUTHENTICATED and not viewer_id:
            raise SnapshotAuthRequiredError("sign in to view this snapshot")
        if snapshot.audience == SnapshotAudience.LINK and not allow_public and not viewer_id:
            raise SnapshotAuthRequiredError("public snapshot links require signing in")
        return snapshot

    def decrypt_share_token(self, snapshot: ConversationSnapshot) -> str | None:
        """解密创建者保存的原始分享 token；无密文、已撤销或密钥轮换后安全返回 None。"""
        if snapshot.revoked or not snapshot.token_encrypted:
            return None
        try:
            return decrypt_secret(snapshot.token_encrypted, secret=self._secret())
        except EncryptionError:
            return None

    async def messages(self, snapshot: ConversationSnapshot) -> list[dict[str, Any]]:
        path = self._dir(snapshot.id) / "messages.json"
        try:
            raw = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except OSError as exc:
            raise SnapshotNotFoundError("snapshot content is missing") from exc
        return list(json.loads(raw))

    async def resources(self, snapshot: ConversationSnapshot) -> list[SnapshotResource]:
        return await self._resources.list_for_snapshot(snapshot.id)

    async def viewers(self, snapshot: ConversationSnapshot) -> list[str]:
        return await self._snapshots.viewers(snapshot.id)

    async def file(
        self, snapshot: ConversationSnapshot, resource_id: str
    ) -> tuple[SnapshotResource, Path]:
        resource = await self._resources.get(snapshot.id, resource_id)
        if resource is None or resource.kind != SnapshotResourceKind.FILE:
            raise SnapshotNotFoundError("file not found in snapshot")
        path = self._dir(snapshot.id) / "files" / resource.id
        if not await asyncio.to_thread(path.is_file):
            raise SnapshotNotFoundError("file not found in snapshot")
        return resource, path

    async def attachment(
        self, snapshot: ConversationSnapshot, resource_id: str
    ) -> tuple[SnapshotResource, Path]:
        resource = await self._resources.get(snapshot.id, resource_id)
        if resource is None or resource.kind != SnapshotResourceKind.ATTACHMENT:
            raise SnapshotNotFoundError("attachment not found in snapshot")
        path = self._dir(snapshot.id) / "files" / resource.id
        if not await asyncio.to_thread(path.is_file):
            raise SnapshotNotFoundError("attachment not found in snapshot")
        return resource, path

    async def list_mine(self, user_id: str) -> list[ConversationSnapshot]:
        return await self._snapshots.list_by_creator(user_id)

    async def list_shared_with(self, user_id: str) -> list[ConversationSnapshot]:
        return await self._snapshots.list_shared_with(user_id)

    # ── 撤销 ────────────────────────────────────────────────────────────────

    async def revoke(
        self, snapshot_id: str, actor_id: str, *, as_admin: bool = False
    ) -> ConversationSnapshot:
        """创建者（或管理员）撤销快照：清空密文并删除快照目录及全部文件副本。幂等。"""
        snapshot = await self._snapshots.find_by_id(snapshot_id)
        if snapshot is None or (not as_admin and snapshot.created_by != actor_id):
            raise SnapshotNotFoundError("snapshot not found")
        now = datetime.now(UTC)
        if not snapshot.revoked:
            await self._snapshots.revoke(snapshot_id, now)
        await asyncio.to_thread(shutil.rmtree, self._dir(snapshot_id), True)
        return snapshot.model_copy(
            update={"revoked_at": snapshot.revoked_at or now, "token_encrypted": None}
        )

    def _secret(self) -> str | None:
        return self._encryption_key() if callable(self._encryption_key) else self._encryption_key

    # ── 存储 ────────────────────────────────────────────────────────────────

    def _root(self) -> Path:
        return storage_base(self._storage_root) / "snapshots"

    def _dir(self, snapshot_id: str) -> Path:
        if not snapshot_id or "/" in snapshot_id or snapshot_id.startswith("."):
            raise SnapshotNotFoundError("snapshot not found")
        return self._root() / snapshot_id

    @staticmethod
    def _publish_dir(staging: Path, final: Path) -> None:
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final)
