"""Token usage metering service with tracked background writes and shutdown draining."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from core.usage.normalization import UsageSource
from core.usage.repository import UsageRepository

logger = logging.getLogger(__name__)


class UsageMeterService:
    """Thin facade over :class:`UsageRepository` with observable async write tracking."""

    def __init__(self, repo: UsageRepository) -> None:
        self._repo = repo
        self._pending: set[asyncio.Task[Any]] = set()
        self.failed_writes = 0

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    async def record(
        self,
        *,
        username: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        session_id: str = "",
        project_id: str = "",
        credential_source: str | None = None,
        usage_source: UsageSource = "provider",
        created_at: str | None = None,
    ) -> str:
        """Record one actual LLM request (including missing-usage calls with 0 tokens)."""
        return await self._repo.record(
            username=username,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            session_id=session_id,
            project_id=project_id,
            credential_source=credential_source,
            usage_source=usage_source,
            created_at=created_at,
        )

    def record_background(
        self,
        *,
        username: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        session_id: str = "",
        project_id: str = "",
        credential_source: str | None = None,
        usage_source: UsageSource = "provider",
    ) -> asyncio.Task[str | None] | None:
        """Schedule a tracked write that never breaks the caller's LLM reply."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.failed_writes += 1
            logger.warning(
                "usage background write dropped: no running event loop (model=%s)", model
            )
            return None

        async def _write() -> str | None:
            try:
                return await self.record(
                    username=username,
                    model=model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    cached_tokens=cached_tokens,
                    session_id=session_id,
                    project_id=project_id,
                    credential_source=credential_source,
                    usage_source=usage_source,
                )
            except Exception as exc:  # noqa: BLE001 — telemetry failure must not break LLM replies
                self.failed_writes += 1
                logger.warning(
                    "usage record write failed (model=%s source=%s): %s",
                    model,
                    usage_source,
                    exc,
                )
                return None

        task: asyncio.Task[str | None] = loop.create_task(_write())
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return task

    async def record_shielded(
        self,
        *,
        username: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        session_id: str = "",
        project_id: str = "",
        credential_source: str | None = None,
        usage_source: UsageSource = "provider",
    ) -> str | None:
        """Schedule a tracked write and await it shielded so ``_pending`` retains it."""
        task = self.record_background(
            username=username,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            session_id=session_id,
            project_id=project_id,
            credential_source=credential_source,
            usage_source=usage_source,
        )
        if task is None:
            return None
        return await asyncio.shield(task)

    async def drain(self, timeout: float = 5.0) -> None:
        """Wait for all in-flight and newly spawned usage writes until timeout."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while self._pending:
            remaining = deadline - loop.time()
            pending = list(self._pending)
            if remaining <= 0:
                self.failed_writes += len(pending)
                logger.warning("usage meter drain timed out with %d pending write(s)", len(pending))
                for task in pending:
                    task.cancel()
                await asyncio.wait(pending, timeout=1.0)
                return
            _, still = await asyncio.wait(pending, timeout=remaining)
            if still:
                self.failed_writes += len(still)
                logger.warning("usage meter drain timed out with %d pending write(s)", len(still))
                for task in still:
                    task.cancel()
                await asyncio.wait(still, timeout=1.0)
                return

    async def summary_for_user(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        return await self._repo.summary_for_user(
            username, start=start, end=end, tz_offset_minutes=tz_offset_minutes
        )

    async def summary_all(self) -> list[dict[str, Any]]:
        return await self._repo.summary_all()

    async def summary_by_time_range(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        group_by: str = "day",
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        return await self._repo.summary_by_time_range(
            username,
            start=start,
            end=end,
            group_by=group_by,
            tz_offset_minutes=tz_offset_minutes,
        )

    async def summary_by_session(self, session_id: str) -> dict[str, Any]:
        return await self._repo.summary_by_session(session_id)

    async def summaries_by_sessions(self, session_ids: list[str]) -> dict[str, dict[str, int]]:
        return await self._repo.summaries_by_sessions(session_ids)

    async def summary_by_project(self, project_id: str) -> dict[str, Any]:
        return await self._repo.summary_by_project(project_id)

    async def summary_by_model(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        tz_offset_minutes: int = 0,
    ) -> list[dict[str, Any]]:
        return await self._repo.summary_by_model(
            username, start=start, end=end, tz_offset_minutes=tz_offset_minutes
        )

    async def summary_global(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        usernames: list[str] | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        return await self._repo.summary_global(
            start=start,
            end=end,
            usernames=usernames,
            tz_offset_minutes=tz_offset_minutes,
        )

    async def summary_global_by_time_range(
        self,
        *,
        start: str,
        end: str,
        group_by: str = "day",
        usernames: list[str] | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        return await self._repo.summary_global_by_time_range(
            start=start,
            end=end,
            group_by=group_by,
            usernames=usernames,
            tz_offset_minutes=tz_offset_minutes,
        )
