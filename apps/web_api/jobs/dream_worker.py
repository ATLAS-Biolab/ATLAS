"""Multi-tenant background Dream worker.

One lightweight scan loop feeds a bounded semaphore pool — never one thread per
user. Multi-instance safety comes from per-user distributed locks; idle users
with no new activity incur zero LLM calls.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from core.auth.models import User
from core.auth.repository import UserRepository
from core.config.models import AtlasSettings
from core.distributed import DistributedCoordinator, DistributedLockError
from core.dream.consolidator import DreamConsolidator
from core.dream.models import DreamRunOutcome
from core.dream.repository import DreamRepository
from core.providers.llm import LlmClient
from core.session.repository import SessionRepository
from core.tools.base import CancelSignal

from apps.web_api.stream.events import SUPPORTED_LANGUAGES
from apps.web_api.ws.active_queries import ActiveQueryRegistry

logger = logging.getLogger(__name__)


def user_has_byok(user: User) -> bool:
    llm_settings = user.settings.get("llm")
    if not isinstance(llm_settings, dict):
        return False
    provider_keys = llm_settings.get("provider_keys")
    return isinstance(provider_keys, dict) and any(bool(v) for v in provider_keys.values())


def is_dream_enabled_for_user(
    user: User,
    settings: AtlasSettings,
    *,
    has_byok: bool | None = None,
) -> bool:
    """System-off wins, then explicit user preference; BYOK users default off, others default on."""
    if not settings.dream.enabled:
        return False
    explicit = user.preferences.get("dream_enabled")
    if explicit is False:
        return False
    if explicit is True:
        return True
    return not (has_byok or user_has_byok(user))


class DreamWorker:
    def __init__(
        self,
        *,
        dream_repo: DreamRepository,
        consolidator: DreamConsolidator,
        users: UserRepository,
        sessions: SessionRepository,
        active_queries: ActiveQueryRegistry,
        coordinator_getter: Callable[[], DistributedCoordinator],
        settings: AtlasSettings,
        llm_resolver: Callable[[], LlmClient | tuple[LlmClient | None, str] | None] | None = None,
        has_byok_checker: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._repo = dream_repo
        self._consolidator = consolidator
        self._users = users
        self._sessions = sessions
        self._active = active_queries
        self._coordinator_getter = coordinator_getter
        self._settings = settings
        self._llm_resolver = llm_resolver
        self._has_byok_checker = has_byok_checker
        self._task: asyncio.Task[Any] | None = None
        self._shutdown_signal = CancelSignal()
        self._semaphore = asyncio.Semaphore(max(1, settings.dream.max_concurrency))

    def start(self) -> None:
        if not self._settings.dream.enabled or self._task is not None:
            return
        self._shutdown_signal = CancelSignal()
        self._task = asyncio.create_task(self._loop(), name="assistant-dream-worker")

    async def stop(self) -> None:
        self._shutdown_signal.cancel(reason="process_restart")
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def record_activity(self, user_id: str) -> None:
        if not user_id:
            return
        try:
            await self._repo.record_activity(user_id)
        except Exception:  # noqa: BLE001 — activity watermark must never break a turn
            logger.debug("dream.record_activity_failed user=%s", user_id, exc_info=True)

    async def run_once(self, *, now: datetime | None = None) -> dict[str, DreamRunOutcome]:
        """Scan due active users once and run Dream under bounded concurrency."""
        if not self._settings.dream.enabled:
            return {}
        await self._repo.prune_expired(now=now)
        due_users = await self._repo.list_due_user_ids(
            now=now,
            cooldown_hours=self._settings.dream.cooldown_hours,
        )
        if not due_users:
            return {}
        results: dict[str, DreamRunOutcome] = {}

        async def _run_one(uid: str) -> None:
            async with self._semaphore:
                outcome = await self._process_user(uid, now=now)
                if outcome is not None:
                    results[uid] = outcome

        await asyncio.gather(*(_run_one(uid) for uid in due_users))
        return results

    async def _process_user(
        self, user_id: str, *, now: datetime | None = None
    ) -> DreamRunOutcome | None:
        coordinator = self._coordinator_getter()
        try:
            async with coordinator.lock(f"dream:{user_id}", ttl=600.0):
                user = await self._users.find_by_id(user_id)
                if user is None or not user.is_active or user.is_banned:
                    return None
                has_byok = (
                    await self._has_byok_checker(user_id)
                    if self._has_byok_checker is not None
                    else False
                )
                if not is_dream_enabled_for_user(user, self._settings, has_byok=has_byok):
                    return DreamRunOutcome(status="skipped_cooldown", reason="disabled_for_user")
                assistant = await self._sessions.find_assistant(user_id)
                if assistant is not None and self._active.is_running(str(assistant.id)):
                    return DreamRunOutcome(status="skipped_cooldown", reason="assistant_running")
                resolved = self._llm_resolver() if self._llm_resolver is not None else None
                if self._llm_resolver is not None and resolved is None:
                    return DreamRunOutcome(status="skipped_cooldown", reason="no_llm_credentials")
                if isinstance(resolved, tuple):
                    llm, model_name = resolved
                else:
                    llm, model_name = resolved, None
                raw_lang = (
                    assistant.settings.get("language") if assistant is not None else None
                ) or user.preferences.get("language")
                lang = str(raw_lang).strip() if isinstance(raw_lang, str) else None
                effective_lang = lang if lang in SUPPORTED_LANGUAGES else None
                outcome = await self._consolidator.run_for_user(
                    user_id,
                    now=now,
                    llm_override=llm,
                    model_override=model_name,
                    username=user.username,
                    language=effective_lang,
                    cancel_signal=self._shutdown_signal,
                )
                if outcome.insight_created:
                    target = assistant or await self._sessions.find_assistant(user_id)
                    if target is not None:
                        self._active.invalidate_sessions(str(target.id))
                return outcome
        except DistributedLockError:
            return DreamRunOutcome(status="skipped_cooldown", reason="lock_busy")
        except Exception as exc:  # noqa: BLE001
            logger.warning("dream.worker_user_failed user=%s error=%s", user_id, exc)
            return DreamRunOutcome(status="failed", reason=str(exc))

    async def _loop(self) -> None:
        interval = max(5, int(self._settings.dream.scan_interval_seconds))
        while True:
            await asyncio.sleep(interval)
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("dream.worker_scan_failed")
