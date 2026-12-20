"""AsyncSSH connection pool and SFTP streaming file sync."""

from __future__ import annotations

import asyncio
import contextlib
import os
import posixpath
import stat
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncssh
from apps.web_api.adapters.remote_compute.auth import (
    HostKeyAudit,
    build_connect_kwargs,
    credential_fingerprint,
)
from apps.web_api.adapters.remote_compute.ssrf import resolve_and_pin_host
from core.config.models import RemoteComputeConfig
from core.filesystem.safe_open import open_regular_path_nofollow
from core.providers.remote_compute import (
    ComputeHostCredentials,
    ComputeHostSpec,
    RemoteComputeError,
    RemoteSyncResult,
)

_CHUNK_SIZE = 256 * 1024
_MAX_WALK_DEPTH = 20
_MAX_WALK_FILES = 5000


@dataclass
class _PooledConnection:
    conn: asyncssh.SSHClientConnection
    resource_id: str
    owner_user_id: str
    pool_key: tuple[str, str, str]
    host_key_fingerprint: str
    last_used: float
    in_use: int = 0
    detached: bool = False

    def is_alive(self) -> bool:
        return not self.conn.is_closed()


class SshConnectionPool:
    """Bounded asyncssh connection pool with per-user cap, in-use refcounting, and idle eviction."""

    def __init__(self, config: RemoteComputeConfig) -> None:
        self._config = config
        self._entries: dict[tuple[str, str, str], _PooledConnection] = {}
        self._lock = asyncio.Lock()
        self._dial_locks: dict[tuple[str, str, str], tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def _dial_guard(self, key: tuple[str, str, str]) -> AsyncIterator[None]:
        lock, count = self._dial_locks.get(key) or (asyncio.Lock(), 0)
        self._dial_locks[key] = (lock, count + 1)
        try:
            async with lock:
                yield
        finally:
            cur_lock, cur_count = self._dial_locks[key]
            if cur_count <= 1:
                self._dial_locks.pop(key, None)
            else:
                self._dial_locks[key] = (cur_lock, cur_count - 1)

    @asynccontextmanager
    async def borrow(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        trust_on_first_use: bool = False,
        reuse: bool = True,
    ) -> AsyncIterator[tuple[asyncssh.SSHClientConnection, HostKeyAudit]]:
        """Borrow a connection with in-use refcounting so idle/cap eviction never kills it."""
        conn, audit, entry = await self._acquire_internal(
            spec,
            creds,
            trust_on_first_use=trust_on_first_use,
            reuse=reuse,
            increment_use=True,
        )
        try:
            yield conn, audit
        finally:
            if entry is not None:
                should_close = False
                async with self._lock:
                    entry.in_use = max(0, entry.in_use - 1)
                    entry.last_used = time.monotonic()
                    if entry.detached and entry.in_use == 0 and entry.is_alive():
                        should_close = True
                if should_close:
                    await _close_entries([entry])
            elif not reuse and not conn.is_closed():
                conn.close()

    async def acquire(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        trust_on_first_use: bool = False,
        reuse: bool = True,
    ) -> tuple[asyncssh.SSHClientConnection, HostKeyAudit]:
        conn, audit, _entry = await self._acquire_internal(
            spec,
            creds,
            trust_on_first_use=trust_on_first_use,
            reuse=reuse,
            increment_use=False,
        )
        return conn, audit

    async def _acquire_internal(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        trust_on_first_use: bool,
        reuse: bool,
        increment_use: bool,
    ) -> tuple[asyncssh.SSHClientConnection, HostKeyAudit, _PooledConnection | None]:
        cred_hash = credential_fingerprint(creds)
        key = (spec.resource_id, cred_hash, spec.host_key_fingerprint or "")
        now = time.monotonic()

        if reuse:
            hit = await self._lookup_hit(key, now, increment_use=increment_use)
            if hit is not None:
                return hit

            async with self._dial_guard(key):
                hit = await self._lookup_hit(key, time.monotonic(), increment_use=increment_use)
                if hit is not None:
                    return hit
                return await self._dial_and_store(
                    spec,
                    creds,
                    cred_hash=cred_hash,
                    trust_on_first_use=trust_on_first_use,
                    reuse=True,
                    increment_use=increment_use,
                )

        return await self._dial_and_store(
            spec,
            creds,
            cred_hash=cred_hash,
            trust_on_first_use=trust_on_first_use,
            reuse=False,
            increment_use=False,
        )

    async def _lookup_hit(
        self,
        key: tuple[str, str, str],
        now: float,
        *,
        increment_use: bool,
    ) -> tuple[asyncssh.SSHClientConnection, HostKeyAudit, _PooledConnection] | None:
        async with self._lock:
            self._evict_expired_locked(now)
            entry = self._entries.get(key)
            if entry is not None and entry.is_alive():
                entry.last_used = now
                if increment_use:
                    entry.in_use += 1
                return (
                    entry.conn,
                    HostKeyAudit(
                        observed_fingerprint=entry.host_key_fingerprint,
                        status="matched",
                    ),
                    entry,
                )
            if entry is not None:
                entry.detached = True
                self._entries.pop(key, None)
        return None

    async def _dial_and_store(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        cred_hash: str,
        trust_on_first_use: bool,
        reuse: bool,
        increment_use: bool,
    ) -> tuple[asyncssh.SSHClientConnection, HostKeyAudit, _PooledConnection | None]:
        pinned_ip = await resolve_and_pin_host(
            spec.host,
            spec.port,
            allow_private_hosts=self._config.allow_private_hosts,
            allowed_cidrs=self._config.allowed_cidrs,
        )
        kwargs, audit = build_connect_kwargs(
            spec,
            creds,
            pinned_ip=pinned_ip,
            trust_on_first_use=trust_on_first_use,
            connect_timeout=self._config.connect_timeout_seconds,
        )
        conn = await _dial_ssh(spec, kwargs, audit)

        stored_entry: _PooledConnection | None = None
        if reuse and audit.observed_fingerprint:
            effective_key = (spec.resource_id, cred_hash, audit.observed_fingerprint)
            async with self._lock:
                self._evict_expired_locked(time.monotonic())
                self._enforce_user_cap_locked(spec.owner_user_id or "")
                old = self._entries.get(effective_key)
                if old is not None and old.is_alive() and old.in_use > 0:
                    # Keep the actively borrowed entry in pool; close redundant fresh dial.
                    old.last_used = time.monotonic()
                    if increment_use:
                        old.in_use += 1
                    conn.close()
                    return (
                        old.conn,
                        HostKeyAudit(
                            observed_fingerprint=old.host_key_fingerprint,
                            status="matched",
                        ),
                        old,
                    )
                if old is not None:
                    self._entries.pop(effective_key, None)
                    old.detached = True
                    if old.is_alive() and old.in_use == 0:
                        old.conn.close()
                stored_entry = _PooledConnection(
                    conn=conn,
                    resource_id=spec.resource_id,
                    owner_user_id=spec.owner_user_id or "",
                    pool_key=effective_key,
                    host_key_fingerprint=audit.observed_fingerprint,
                    last_used=time.monotonic(),
                    in_use=1 if increment_use else 0,
                )
                self._entries[effective_key] = stored_entry
        return conn, audit, stored_entry

    async def evict(self, conn: asyncssh.SSHClientConnection) -> None:
        """Remove and close a specific broken connection from the pool."""
        async with self._lock:
            to_close = [k for k, v in self._entries.items() if v.conn is conn]
            entries = [self._entries.pop(key) for key in to_close]
            for entry in entries:
                entry.detached = True
        if entries:
            await _close_entries(entries)
        elif not conn.is_closed():
            conn.close()

    async def close_host(self, resource_id: str) -> None:
        async with self._lock:
            to_close = [k for k, v in self._entries.items() if v.resource_id == resource_id]
            entries = [self._entries.pop(key) for key in to_close]
            for entry in entries:
                entry.detached = True
        await _close_entries(entries)

    async def close_all(self) -> None:
        async with self._lock:
            entries = list(self._entries.values())
            for entry in entries:
                entry.detached = True
            self._entries.clear()
        await _close_entries(entries)

    def _evict_expired_locked(self, now: float) -> None:
        ttl = float(self._config.idle_ttl_seconds)
        expired = [
            key
            for key, entry in self._entries.items()
            if not entry.is_alive() or (entry.in_use == 0 and (now - entry.last_used) > ttl)
        ]
        for key in expired:
            entry = self._entries.pop(key)
            entry.detached = True
            if entry.is_alive() and entry.in_use == 0:
                entry.conn.close()

    def _enforce_user_cap_locked(self, owner_user_id: str) -> None:
        cap = max(1, int(self._config.max_connections_per_user))
        user_entries = [e for e in self._entries.values() if e.owner_user_id == owner_user_id]
        if len(user_entries) < cap:
            return
        idle_entries = [e for e in user_entries if e.in_use == 0]
        idle_entries.sort(key=lambda item: item.last_used)
        need = len(user_entries) - cap + 1
        for victim in idle_entries[:need]:
            self._entries.pop(victim.pool_key, None)
            victim.detached = True
            if victim.is_alive():
                victim.conn.close()


async def _close_entries(entries: list[_PooledConnection]) -> None:
    for entry in entries:
        entry.conn.close()
    if not entries:
        return
    try:
        await asyncio.wait_for(
            asyncio.gather(
                *(entry.conn.wait_closed() for entry in entries), return_exceptions=True
            ),
            timeout=2.0,
        )
    except TimeoutError:
        for entry in entries:
            entry.conn.abort()


async def _dial_ssh(
    spec: ComputeHostSpec,
    kwargs: dict,
    audit: HostKeyAudit,
) -> asyncssh.SSHClientConnection:
    try:
        return await asyncssh.connect(**kwargs)
    except asyncssh.HostKeyNotVerifiable as exc:
        if audit.status == "mismatch":
            raise RemoteComputeError(
                "host_key_mismatch",
                (
                    f"SSH host key changed for {spec.host}:{spec.port}! "
                    f"Expected {spec.host_key_fingerprint}, got {audit.observed_fingerprint}."
                ),
                details={"observed_fingerprint": audit.observed_fingerprint},
            ) from exc
        raise RemoteComputeError(
            "host_key_untrusted",
            (
                f"SSH host key for {spec.host}:{spec.port} is not trusted yet "
                f"(fingerprint: {audit.observed_fingerprint}). Confirm via Probe to trust."
            ),
            details={"observed_fingerprint": audit.observed_fingerprint},
        ) from exc
    except asyncssh.PermissionDenied as exc:
        raise RemoteComputeError(
            "auth_failed",
            f"SSH authentication failed for {spec.username}@{spec.host}:{spec.port}",
        ) from exc
    except TimeoutError as exc:
        raise RemoteComputeError(
            "timeout",
            f"SSH connection timed out for {spec.host}:{spec.port}",
        ) from exc
    except (OSError, asyncssh.Error) as exc:
        raise RemoteComputeError(
            "connect_failed",
            f"SSH connection failed for {spec.host}:{spec.port}: {exc}",
        ) from exc


async def resolve_remote_path(sftp: asyncssh.SFTPClient, raw_path: str) -> str:
    """Resolve ``~`` or relative paths against the remote user's home directory."""
    cleaned = (raw_path or "").strip()
    home = await sftp.realpath(".")
    if not cleaned or cleaned == "~":
        return home
    if cleaned.startswith("~/"):
        return posixpath.normpath(posixpath.join(home, cleaned[2:]))
    if not cleaned.startswith("/"):
        return posixpath.normpath(posixpath.join(home, cleaned))
    return posixpath.normpath(cleaned)


async def ensure_remote_dir(sftp: asyncssh.SFTPClient, remote_dir: str) -> None:
    """``mkdir -p`` over SFTP."""
    parts = [part for part in remote_dir.split("/") if part]
    current = "/" if remote_dir.startswith("/") else ""
    for part in parts:
        current = posixpath.join(current, part) if current else part
        try:
            attrs = await sftp.stat(current)
            if attrs.permissions is not None and not stat.S_ISDIR(attrs.permissions):
                raise RemoteComputeError("path_error", f"remote path is not a directory: {current}")
        except asyncssh.SFTPNoSuchFile:
            await sftp.mkdir(current)


async def sftp_push_files(
    conn: asyncssh.SSHClientConnection,
    *,
    local_paths: list[tuple[Path, str]],
    remote_dir: str,
    max_file_bytes: int,
) -> RemoteSyncResult:
    """Stream local files to ``remote_dir`` via SFTP with per-file size checks."""
    pushed: list[str] = []
    errors: list[str] = []
    total_bytes = 0
    async with conn.start_sftp_client() as sftp:
        base_remote = await resolve_remote_path(sftp, remote_dir)
        await ensure_remote_dir(sftp, base_remote)
        for local_path, rel_name in local_paths:
            safe_rel = _sanitize_rel_path(rel_name)
            try:
                fh, st = open_regular_path_nofollow(local_path)
            except OSError:
                errors.append(f"missing or unsafe local file: {safe_rel}")
                continue
            with fh:
                size = st.st_size
                if size > max_file_bytes:
                    errors.append(f"file exceeds limit ({size} > {max_file_bytes}): {safe_rel}")
                    continue
                remote_target = posixpath.join(base_remote, safe_rel)
                await ensure_remote_dir(sftp, posixpath.dirname(remote_target))
                await _stream_upload(sftp, fh, remote_target, max_bytes=max_file_bytes)
                pushed.append(remote_target)
                total_bytes += size
    return RemoteSyncResult(
        direction="push",
        files=tuple(pushed),
        total_bytes=total_bytes,
        bytes_written=0,
        errors=tuple(errors),
    )


async def sftp_pull_files(
    conn: asyncssh.SSHClientConnection,
    *,
    remote_paths: list[str],
    local_dir: Path,
    max_bytes: int | None,
    max_file_bytes: int,
) -> RemoteSyncResult:
    """Stream remote files into ``local_dir`` after pre-flight size & quota validation."""
    local_dir.mkdir(parents=True, exist_ok=True)
    pulled: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    total_bytes = 0
    bytes_written = 0

    local_root = local_dir.resolve()
    async with conn.start_sftp_client() as sftp:
        planned: list[tuple[str, str, int]] = []
        file_budget = [_MAX_WALK_FILES]
        for raw in remote_paths:
            resolved = await resolve_remote_path(sftp, raw)
            before_skipped = len(skipped)
            entries = await _collect_remote_files(
                sftp,
                resolved,
                base_label=posixpath.basename(resolved),
                skipped=skipped,
                file_budget=file_budget,
            )
            if not entries and len(skipped) == before_skipped:
                errors.append(f"remote path not found: {raw}")
                continue
            planned.extend(entries)

        eligible: list[tuple[str, str, int]] = []
        for remote_file, rel_name, size in planned:
            if size > max_file_bytes:
                skipped.append(f"{rel_name} ({size} bytes > per-file cap {max_file_bytes})")
                continue
            eligible.append((remote_file, rel_name, size))

        planned_bytes = sum(size for _, _, size in eligible)
        if max_bytes is not None and planned_bytes > max_bytes:
            raise RemoteComputeError(
                "quota_exceeded",
                (
                    f"remote pull size ({planned_bytes} bytes) exceeds available limit "
                    f"({max_bytes} bytes); pull smaller files or inspect summaries remotely."
                ),
                details={"planned_bytes": planned_bytes, "max_bytes": max_bytes},
            )

        for remote_file, rel_name, _size in eligible:
            safe_rel = _sanitize_rel_path(rel_name)
            dest = (local_root / safe_rel).resolve()
            if not dest.is_relative_to(local_root):
                errors.append(f"unsafe relative path: {rel_name}")
                continue
            file_cap = max_file_bytes
            if max_bytes is not None:
                remaining = max(0, max_bytes - total_bytes)
                file_cap = min(max_file_bytes, remaining)
            dest.parent.mkdir(parents=True, exist_ok=True)
            prev_size = dest.stat().st_size if dest.is_file() else 0
            written_size = await _stream_download(sftp, remote_file, dest, max_bytes=file_cap)
            pulled.append(safe_rel)
            total_bytes += written_size
            bytes_written += max(0, written_size - prev_size)

    return RemoteSyncResult(
        direction="pull",
        files=tuple(pulled),
        total_bytes=total_bytes,
        bytes_written=bytes_written,
        skipped=tuple(skipped),
        errors=tuple(errors),
    )


async def _collect_remote_files(
    sftp: asyncssh.SFTPClient,
    remote_path: str,
    *,
    base_label: str,
    prefix: str = "",
    depth: int = 0,
    skipped: list[str] | None = None,
    file_budget: list[int] | None = None,
) -> list[tuple[str, str, int]]:
    if depth > _MAX_WALK_DEPTH:
        raise RemoteComputeError(
            "path_error",
            f"remote directory depth exceeds limit ({_MAX_WALK_DEPTH}): {remote_path}",
        )
    try:
        attrs = await sftp.lstat(remote_path)
    except asyncssh.SFTPNoSuchFile:
        return []
    perms = attrs.permissions or 0
    rel_name = prefix or base_label or posixpath.basename(remote_path)
    if stat.S_ISLNK(perms):
        if skipped is not None:
            skipped.append(f"{rel_name} (symlink skipped)")
        return []
    if stat.S_ISDIR(perms):
        found: list[tuple[str, str, int]] = []
        for name in sorted(await sftp.listdir(remote_path)):
            if name in {".", ".."}:
                continue
            child = posixpath.join(remote_path, name)
            rel = (
                posixpath.join(prefix, base_label, name)
                if not prefix
                else posixpath.join(prefix, name)
            )
            found.extend(
                await _collect_remote_files(
                    sftp,
                    child,
                    base_label=name,
                    prefix=rel,
                    depth=depth + 1,
                    skipped=skipped,
                    file_budget=file_budget,
                )
            )
        return found
    if perms and not stat.S_ISREG(perms):
        if skipped is not None:
            skipped.append(f"{rel_name} (non-regular file skipped)")
        return []
    if file_budget is not None:
        if file_budget[0] <= 0:
            raise RemoteComputeError(
                "quota_exceeded",
                f"remote pull exceeds max file count ({_MAX_WALK_FILES})",
            )
        file_budget[0] -= 1
    return [(remote_path, rel_name, int(attrs.size or 0))]


async def _stream_upload(
    sftp: asyncssh.SFTPClient,
    local_file: Any,
    remote_target: str,
    *,
    max_bytes: int | None = None,
) -> None:
    tmp_remote = f"{remote_target}.{uuid4().hex[:8]}.part"
    sent = 0
    try:
        async with sftp.open(tmp_remote, "wb") as remote_file:
            while chunk := local_file.read(_CHUNK_SIZE):
                sent += len(chunk)
                if max_bytes is not None and sent > max_bytes:
                    raise RemoteComputeError(
                        "file_too_large", f"local file grew past limit ({max_bytes} bytes)"
                    )
                await remote_file.write(chunk)
        await sftp.posix_rename(tmp_remote, remote_target)
    except Exception:
        with contextlib.suppress(Exception):
            await sftp.remove(tmp_remote)
        raise


async def _stream_download(
    sftp: asyncssh.SFTPClient,
    remote_file: str,
    dest: Path,
    *,
    max_bytes: int | None = None,
) -> int:
    part = dest.with_name(f".{dest.name}.{uuid4().hex[:8]}.part")
    total = 0
    try:
        async with sftp.open(remote_file, "rb") as src:
            with part.open("wb") as dst:
                while chunk := await src.read(_CHUNK_SIZE):
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise RemoteComputeError(
                            "quota_exceeded",
                            (
                                f"remote file {remote_file} exceeded transfer limit "
                                f"({max_bytes} bytes) while streaming"
                            ),
                            details={"limit_bytes": max_bytes},
                        )
                    dst.write(chunk)
        os.replace(part, dest)
        return total
    except Exception:
        part.unlink(missing_ok=True)
        raise


def _sanitize_rel_path(rel_name: str) -> str:
    cleaned = rel_name.replace("\\", "/").lstrip("/")
    parts = [p for p in cleaned.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise RemoteComputeError("path_error", f"invalid relative path: {rel_name!r}")
    return "/".join(parts)
