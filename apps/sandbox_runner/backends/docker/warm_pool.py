"""Guarded warm container lease pool for ordinary short interactive exec & filesystem ops.

Hard invariants:
1. Lease Key hashes ``(purpose, image, network, gvisor_net_args, limits, workspace,
   canonical_mounts, mount_inodes)`` so skill updates (including atomic ``os.replace``),
   plugin pack CAS upgrades, subagent strict allowlists, offline (``--network none``)
   vs networked runs, and ``foreground`` vs ``filesystem`` NEVER share a container.
2. Protected executions (``secret_egress``) and detached background jobs are
   excluded by the caller and NEVER enter this pool.
3. ``foreground`` (``bash``/``python``) acquires exclusive leases (``in_flight <= 1``) so
   concurrent shells never interfere or suffer collateral kills on timeout/cancel;
   ``filesystem`` (``atlas_fs.py``) may multiplex and defers teardown until ``in_flight == 0``.
4. Global pool lock guarantees ``len(leases) + pending_starts <= max_containers``.
   When all slots are busy, callers fall back cleanly to ephemeral ``docker run --rm``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import uuid4

logger = logging.getLogger(__name__)

WARM_CONTAINER_ENTRYPOINT = [
    "sh",
    "-c",
    "trap 'exit 0' TERM INT; while :; do sleep 30 & wait $!; done",
]

_DAEMON_ERROR_PREFIXES = (
    "error response from daemon:",
    "error: no such container:",
)

_CONTAINER_GONE_MARKERS = (
    "no such container",
    "is not running",
    "is restarting",
    "is dead",
    "cannot exec in a stopped state",
)

_CONTAINER_UNHEALTHY_MARKERS = (
    "oci runtime exec failed",
    "resource temporarily unavailable",
    "cannot allocate memory",
)


def is_warm_container_gone(exit_code: int, stderr: str, *, stdout_bytes: int = 0) -> bool:
    """True only when Docker CLI itself reports the backing container disappeared/stopped.

    Requiring ``stdout_bytes == 0`` and a Docker daemon error prefix prevents false-positive
    retries of non-idempotent user scripts that print phrases like ``"worker is dead"``.
    """
    if stdout_bytes > 0 or exit_code not in {1, 125, 126, 137}:
        return False
    lowered = (stderr or "").lower()
    if not any(prefix in lowered for prefix in _DAEMON_ERROR_PREFIXES):
        return False
    return any(marker in lowered for marker in _CONTAINER_GONE_MARKERS)


def is_warm_container_unhealthy(exit_code: int, stderr: str) -> bool:
    """True when cgroup/PID/OOM exec errors indicate the warm container should be recycled."""
    if exit_code not in {125, 126}:
        return False
    lowered = (stderr or "").lower()
    return any(marker in lowered for marker in _CONTAINER_UNHEALTHY_MARKERS)


@dataclass
class WarmLease:
    lease_key: str
    container_name: str
    image: str
    created_at: float
    last_used_at: float
    in_flight: int = 0
    broken: bool = False


class WarmContainerPool:
    """Manages reusable idle warm containers with strict concurrency & lifecycle bounds."""

    def __init__(
        self,
        *,
        idle_ttl_seconds: float = 300.0,
        max_containers: int = 32,
        max_age_seconds: float = 3600.0,
        reap_interval_seconds: float = 30.0,
        force_remove: Callable[[str], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_ttl = max(1.0, float(idle_ttl_seconds))
        self._max_containers = max(1, int(max_containers))
        self._max_age = max(self._idle_ttl, float(max_age_seconds))
        self._reap_interval = max(1.0, float(reap_interval_seconds))
        self._force_remove = force_remove
        self._clock = clock
        self._leases: dict[str, WarmLease] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        self._pool_lock = asyncio.Lock()
        self._pending_starts = 0
        self._reaper_task: asyncio.Task[None] | None = None
        self._closed = False

    def _lock_for(self, lease_key: str) -> asyncio.Lock:
        lock = self._key_locks.get(lease_key)
        if lock is None:
            lock = asyncio.Lock()
            self._key_locks[lease_key] = lock
        return lock

    def _prune_key_lock(self, lease_key: str) -> None:
        lock = self._key_locks.get(lease_key)
        if lock is not None and not lock.locked() and lease_key not in self._leases:
            self._key_locks.pop(lease_key, None)

    def _ensure_reaper(self) -> None:
        if self._closed or (self._reaper_task is not None and not self._reaper_task.done()):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._reaper_task = loop.create_task(self._reap_loop())

    async def _reap_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self._reap_interval)
                try:
                    await self.reap_idle()
                except Exception:  # noqa: BLE001 — keep background reaper alive
                    logger.warning("warm container idle reaper sweep failed", exc_info=True)
        except asyncio.CancelledError:
            return

    def _is_expired(self, lease: WarmLease, now: float) -> bool:
        if lease.broken:
            return True
        if (now - lease.created_at) >= self._max_age:
            return True
        return (now - lease.last_used_at) >= self._idle_ttl

    async def _safe_remove(self, container_name: str) -> None:
        try:
            await self._force_remove(container_name)
        except Exception:  # noqa: BLE001 — isolate batch cleanup failures
            logger.warning("failed to remove warm container %s", container_name, exc_info=True)

    async def acquire(
        self,
        *,
        lease_key: str,
        image: str,
        start_container: Callable[[str], Awaitable[bool]],
        exclusive: bool = False,
    ) -> WarmLease | None:
        """Acquire an active warm container lease, or ``None`` to fall back to ephemeral run."""
        if self._closed:
            return None
        self._ensure_reaper()
        key_lock = self._lock_for(lease_key)
        try:
            async with key_lock:
                to_remove: list[str] = []
                reserved = False
                async with self._pool_lock:
                    if self._closed:
                        return None
                    now = self._clock()
                    existing = self._leases.get(lease_key)
                    if existing is not None:
                        if not self._is_expired(existing, now):
                            if exclusive and existing.in_flight > 0:
                                # Exclusive caller (bash/python) avoids sharing an active shell.
                                return None
                            existing.in_flight += 1
                            existing.last_used_at = now
                            return existing
                        if existing.in_flight == 0:
                            self._leases.pop(lease_key, None)
                            to_remove.append(existing.container_name)
                        else:
                            # Active execs still draining an expiring lease; fall back to ephemeral.
                            return None

                    if (len(self._leases) + self._pending_starts) >= self._max_containers:
                        to_remove.extend(self._pop_idle_victims_locked(now))
                    if (len(self._leases) + self._pending_starts) >= self._max_containers:
                        reserved = False
                    else:
                        self._pending_starts += 1
                        reserved = True

                for old_name in to_remove:
                    await self._safe_remove(old_name)
                if not reserved:
                    return None

                container_name = f"atlas-warm-{lease_key[:12]}-{uuid4().hex[:8]}"
                started = False
                try:
                    started = await start_container(container_name)
                except BaseException:
                    async with self._pool_lock:
                        self._pending_starts = max(0, self._pending_starts - 1)
                    with contextlib.suppress(BaseException):
                        await asyncio.shield(self._safe_remove(container_name))
                    raise

                if not started:
                    async with self._pool_lock:
                        self._pending_starts = max(0, self._pending_starts - 1)
                    await self._safe_remove(container_name)
                    return None

                async with self._pool_lock:
                    self._pending_starts = max(0, self._pending_starts - 1)
                    if self._closed:
                        aborted = True
                        lease = None
                    else:
                        aborted = False
                        now = self._clock()
                        lease = WarmLease(
                            lease_key=lease_key,
                            container_name=container_name,
                            image=image,
                            created_at=now,
                            last_used_at=now,
                            in_flight=1,
                        )
                        self._leases[lease_key] = lease
                if aborted:
                    await self._safe_remove(container_name)
                    return None
                return lease
        finally:
            self._prune_key_lock(lease_key)

    async def release(
        self,
        lease: WarmLease,
        *,
        broken: bool = False,
        refresh_last_used: bool = True,
    ) -> None:
        """Release a lease; immediately detach broken leases and remove once ``in_flight == 0``."""
        remove_name: str | None = None
        async with self._pool_lock:
            now = self._clock()
            lease.in_flight = max(0, lease.in_flight - 1)
            if refresh_last_used and not broken:
                lease.last_used_at = now
            if broken:
                lease.broken = True
                if self._leases.get(lease.lease_key) is lease:
                    self._leases.pop(lease.lease_key, None)
            if lease.in_flight == 0 and (lease.broken or self._is_expired(lease, now)):
                if self._leases.get(lease.lease_key) is lease:
                    self._leases.pop(lease.lease_key, None)
                remove_name = lease.container_name
        if remove_name:
            await self._safe_remove(remove_name)
        self._prune_key_lock(lease.lease_key)

    def _pop_idle_victims_locked(self, now: float) -> list[str]:
        idle = [item for item in self._leases.values() if item.in_flight == 0]
        idle.sort(key=lambda item: (not self._is_expired(item, now), item.last_used_at))
        victims: list[str] = []
        used_slots = len(self._leases) + self._pending_starts
        for item in idle:
            if used_slots < self._max_containers and not self._is_expired(item, now):
                break
            if self._leases.get(item.lease_key) is item:
                self._leases.pop(item.lease_key, None)
                victims.append(item.container_name)
                used_slots -= 1
        return victims

    async def reap_idle(self) -> int:
        """Evict all idle containers past idle TTL, max age, or marked broken."""
        async with self._pool_lock:
            now = self._clock()
            victims: list[WarmLease] = []
            for key, lease in list(self._leases.items()):
                if lease.in_flight == 0 and self._is_expired(lease, now):
                    self._leases.pop(key, None)
                    victims.append(lease)
        for lease in victims:
            await self._safe_remove(lease.container_name)
            self._prune_key_lock(lease.lease_key)
        return len(victims)

    async def cleanup_orphaned_warm_containers(self) -> int:
        """Remove any leftover ``atlas.kind=warm`` containers from a prior runner process."""
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-aq",
            "--filter",
            "label=atlas.managed=true",
            "--filter",
            "label=atlas.kind=warm",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return 0
        ids = [
            line.strip()
            for line in stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if not ids:
            return 0
        rm = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            *ids,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await rm.wait()
        return len(ids)

    async def close(self) -> None:
        """Stop reaper and force-remove all tracked warm containers."""
        async with self._pool_lock:
            self._closed = True
            leases = list(self._leases.values())
            self._leases.clear()
        if self._reaper_task is not None and not self._reaper_task.done():
            self._reaper_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper_task
        for lease in leases:
            await self._safe_remove(lease.container_name)
        self._key_locks.clear()

    @property
    def active_count(self) -> int:
        return len(self._leases)
