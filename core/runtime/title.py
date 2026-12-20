"""Session title lifecycle helpers for headless runtime (RT-3.2)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from core.messages.models import MessageType as CoreMessageType
from core.messages.models import is_user_visible
from core.session.ids import ChatSessionId

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

_TITLE_STAGE_KEY = "auto_title_stage"
_TITLE_STAGE_FIRST = "first_message"
_TITLE_STAGE_LLM = "llm_generated"
_MAX_TITLE_CHARS = 40


def _session_language(user_context: dict[str, Any]) -> str | None:
    """Session locale; returns None when absent so core falls back to default."""
    raw = user_context.get("language")
    return str(raw) if isinstance(raw, str) and raw.strip() else None


def _title_from_user_message(message: str) -> str:
    """空标题交给前端渲染 `chat.session.untitled`，后端不落中文占位。"""
    return _normalize_title(message)


def _normalize_title(value: str) -> str:
    title = " ".join(value.strip().split())
    title = title.strip(" \t\r\n\"'`“”‘’。.!！?")
    return title[:_MAX_TITLE_CHARS]


class SessionTitleMixin:
    """Two-stage session auto-titling (first message immediate, 2nd turn LLM title)."""

    _sessions: Any
    _publisher: Any

    async def refresh_early_title_after_replace(
        self,
        *,
        chat_id: ChatSessionId,
        previous_display: str,
        new_text: str,
        send: Any,
    ) -> None:
        """Keep the first-message title in step when that prompt is rewritten."""
        session = await self._sessions.find_by_id(str(chat_id))
        if session is None:
            return
        if str(session.metadata.get(_TITLE_STAGE_KEY) or "") != _TITLE_STAGE_FIRST:
            return
        if session.title != _title_from_user_message(previous_display):
            return
        title = _title_from_user_message(new_text)
        if not title or title == session.title:
            return
        updated = await self._sessions.update_title(
            chat_id,
            title=title,
            metadata_patch={_TITLE_STAGE_KEY: _TITLE_STAGE_FIRST},
        )
        await send(
            self._publisher.session_updated(
                session_id=str(chat_id),
                title=updated.title,
            )
        )

    async def _set_early_session_title(
        self,
        *,
        chat_id: ChatSessionId,
        text: str,
        send: Any,
    ) -> None:
        title = _title_from_user_message(text)
        if not title:
            return
        session = await self._sessions.find_by_id(str(chat_id))
        if session is None:
            return
        if session.title.strip() or session.metadata.get(_TITLE_STAGE_KEY):
            return
        updated = await self._sessions.update_title(
            chat_id,
            title=title,
            metadata_patch={_TITLE_STAGE_KEY: _TITLE_STAGE_FIRST},
        )
        await send(
            self._publisher.session_updated(
                session_id=str(chat_id),
                title=updated.title,
            )
        )

    async def _maybe_update_session_title(
        self,
        *,
        chat_id: ChatSessionId,
        user_context: dict[str, Any],
        query_session: QuerySession,
        send: Any,
    ) -> None:
        # Single-flight per session so an auto-drained Turn 2 finishing early cannot race
        # Turn 1's LLM title call and generate duplicate titles.
        locks = getattr(self, "_title_locks", None)
        if locks is None:
            locks = WeakValueDictionary()
            self._title_locks = locks
        lock = locks.get(str(chat_id))
        if lock is None:
            lock = asyncio.Lock()
            locks[str(chat_id)] = lock
        async with lock:
            await self._maybe_update_session_title_locked(
                chat_id=chat_id,
                user_context=user_context,
                query_session=query_session,
                send=send,
            )

    async def _maybe_update_session_title_locked(
        self,
        *,
        chat_id: ChatSessionId,
        user_context: dict[str, Any],
        query_session: QuerySession,
        send: Any,
    ) -> None:
        session = await self._sessions.find_by_id(str(chat_id))
        if session is None:
            return
        stage = str(session.metadata.get(_TITLE_STAGE_KEY) or "")
        # 标题定型后不再需要数消息；长线程每轮全量读一遍代价随历史线性增长。
        if stage == _TITLE_STAGE_LLM or (stage != _TITLE_STAGE_FIRST and session.title.strip()):
            return
        messages = await self._sessions.get_messages(chat_id)
        user_messages = [
            item.display_content or item.content
            for item in messages
            if item.message_type == CoreMessageType.USER_INPUT and is_user_visible(item)
        ]
        if len(user_messages) == 1 and not session.title.strip() and not stage:
            title = _title_from_user_message(user_messages[0])
            updated = await self._sessions.update_title(
                chat_id,
                title=title,
                metadata_patch={_TITLE_STAGE_KEY: _TITLE_STAGE_FIRST},
            )
            await send(
                self._publisher.session_updated(
                    session_id=str(chat_id),
                    title=updated.title,
                )
            )
            return
        if len(user_messages) != 2 or stage != _TITLE_STAGE_FIRST:
            return
        title = await self._generate_llm_title(
            query_session=query_session,
            user_context=user_context,
            first_user_message=user_messages[0],
            second_user_message=user_messages[1],
            session_id=str(chat_id),
            project_id=str(session.project_id or user_context.get("project_id") or "").strip()
            or None,
        )
        if not title:
            return
        updated = await self._sessions.update_title(
            chat_id,
            title=title,
            metadata_patch={_TITLE_STAGE_KEY: _TITLE_STAGE_LLM},
        )
        await send(
            self._publisher.session_updated(
                session_id=str(chat_id),
                title=updated.title,
            )
        )

    async def _generate_llm_title(
        self,
        *,
        query_session: QuerySession,
        user_context: dict[str, Any],
        first_user_message: str,
        second_user_message: str,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> str:
        try:
            generated = await query_session.generate_session_title(
                first_user_message=first_user_message,
                second_user_message=second_user_message,
                user_context=user_context,
                language=_session_language(user_context),
                username=str(user_context.get("username") or "").strip() or None,
                session_id=session_id,
                project_id=project_id,
            )
        except Exception:
            return ""
        return _normalize_title(generated)
