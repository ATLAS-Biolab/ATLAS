"""Docker container spec builder: mounts, ownership, validation, and lease fingerprints."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import shlex
import stat
from pathlib import Path
from typing import Any

from core.filesystem.access import public_bind_mount
from core.providers.container import SandboxResourceLimits, SandboxWorkspace
from core.skills.mounts import sandbox_owner_user_id, skill_bind_mounts

_OWNER_MARKER = ".atlas_sandbox_owner"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_SIZE_RE = re.compile(r"^\d+[kmgKMG]?[bB]?$")
_OCI_RUNTIME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,52}$")


def validate_size(value: str, *, field: str) -> str:
    cleaned = str(value or "").strip()
    if not _SIZE_RE.fullmatch(cleaned):
        raise ValueError(f"invalid sandbox {field}: {value!r}")
    return cleaned


def validate_oci_runtime(value: str | None) -> str | None:
    cleaned = str(value or "").strip()
    if not cleaned:
        return None
    if not _OCI_RUNTIME_RE.fullmatch(cleaned):
        raise ValueError(f"invalid sandbox oci_runtime: {value!r}")
    return cleaned


def memory_limit_mb(value: str) -> int:
    normalized = value.strip().lower()
    multipliers = {"g": 1024, "gb": 1024, "m": 1, "mb": 1}
    for suffix, multiplier in multipliers.items():
        if normalized.endswith(suffix):
            number = normalized[: -len(suffix)]
            return max(int(float(number) * multiplier), 16)
    return max(int(normalized) // (1024 * 1024), 16)


def shell_join(command: list[str]) -> str:
    """Join argv into a shell snippet; unwrap ``sh -lc`` so we do not double-wrap."""
    if (
        len(command) >= 3
        and command[0] in {"sh", "/bin/sh", "bash", "/bin/bash"}
        and command[1] in {"-lc", "-c"}
    ):
        return command[2]
    return " ".join(shlex.quote(part) for part in command)


def _assert_no_symlink_components(base: Path, *parts: str) -> Path:
    resolved_base = base.resolve()
    current = resolved_base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"sandbox workspace component cannot be a symlink: {part}")
    resolved = current.resolve()
    if resolved != current:
        raise ValueError("sandbox workspace resolved outside expected path")
    resolved.relative_to(resolved_base)
    return resolved


def workspace_path(root: Path, workspace: SandboxWorkspace) -> Path:
    """Resolve host workspace directory for ``user``, ``session``, or ``member`` scope."""
    if workspace.kind not in {"user", "session", "member"}:
        raise ValueError("invalid sandbox workspace kind")
    parts = workspace.id.split("/")
    if any(not part or part in {".", ".."} or "\\" in part or "\x00" in part for part in parts):
        raise ValueError("invalid sandbox workspace id")
    if workspace.kind == "member":
        if len(parts) != 2:
            raise ValueError("member sandbox workspace requires project/user id")
        project_id, user_id = parts
        return _assert_no_symlink_components(
            root, "projects", project_id, "members", user_id, "workspace"
        )
    if workspace.kind == "session":
        if len(parts) != 2:
            raise ValueError("session sandbox workspace requires user/session id")
        return _assert_no_symlink_components(
            root, "users", parts[0], "sessions", parts[1], "workspace"
        )
    if len(parts) != 1:
        raise ValueError("invalid user sandbox workspace id")
    return _assert_no_symlink_components(root, "users", workspace.id)


def personal_data_dir(storage_root: Path, workspace: SandboxWorkspace) -> Path | None:
    """Account disk for this workspace, or ``None`` when it has no owner."""
    owner = sandbox_owner_user_id(workspace)
    if not owner or "/" in owner or owner in {".", ".."}:
        return None
    return storage_root / "users" / owner / "data"


def mount_inode_stamps(
    mounts: list[tuple[str, str, str]],
    *,
    storage_root: Path,
    host_storage_root: Path,
) -> list[tuple[str, int, int]]:
    """Return ``(container_path, st_dev, st_ino)`` for read-only skill/shared bind mounts.

    Detects atomic host directory replacements (``os.replace`` + ``shutil.rmtree`` during
    skill publishing) so warm containers automatically rotate instead of seeing an unlinked
    empty directory.
    """
    stamps: list[tuple[str, int, int]] = []
    for host_str, container_path, mode in mounts:
        if mode != "ro" or not container_path.startswith("/skills"):
            continue
        host_p = Path(host_str)
        local_p = host_p
        try:
            rel = host_p.relative_to(host_storage_root)
            local_p = storage_root / rel
        except ValueError:
            pass
        try:
            st = local_p.stat()
            stamps.append((container_path, int(st.st_dev), int(st.st_ino)))
        except OSError:
            stamps.append((container_path, -1, -1))
    return stamps


def compute_mount_fingerprint(
    *,
    image: str,
    network: str,
    cpu_limit: float,
    memory_limit: str,
    pids_limit: int,
    workspace: SandboxWorkspace,
    mounts: list[tuple[str, str, str]],
    purpose: str = "foreground",
    gvisor_net_args: list[str] | tuple[str, ...] = (),
    mount_inodes: list[tuple[str, int, int]] | tuple[tuple[str, int, int], ...] = (),
) -> str:
    """Deterministic digest over all immutable container creation properties.

    Any change to purpose (``foreground`` vs ``filesystem``), skill visibility or skill
    directory inode, plugin pack CAS digests, subagent strict allowlist, image/profile,
    resource limits, or network/gVisor proxy IP changes the fingerprint and isolates
    execution into a matching warm container.
    """
    payload = {
        "purpose": purpose,
        "image": image,
        "network": network,
        "gvisor_net_args": list(gvisor_net_args),
        "cpu": cpu_limit,
        "memory": memory_limit,
        "pids": pids_limit,
        "ws_kind": workspace.kind,
        "ws_id": workspace.id,
        "ws_user": workspace.user_id or "",
        "mounts": mounts,
        "mount_inodes": [list(item) for item in mount_inodes],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class DockerSpecBuilder:
    """Builds mounts, security flags, env vars, and docker run/exec argv lists."""

    def __init__(
        self,
        *,
        storage_root: Path,
        host_storage_root: Path,
        shared_conda_root: Path,
        host_shared_conda_root: Path,
        repo_root: Path,
        host_repo_root: Path,
        cpu_limit: float,
        memory_limit: str,
        pids_limit: int,
        shm_size: str,
        tmpfs_size: str,
        nofile_limit: int,
        oci_runtime: str | None,
        run_uid: int,
        run_gid: int,
        prepare_gvisor_resolv: Any,
    ) -> None:
        self.storage_root = storage_root
        self.host_storage_root = host_storage_root
        self.shared_conda_root = shared_conda_root
        self.host_shared_conda_root = host_shared_conda_root
        self.repo_root = repo_root
        self.host_repo_root = host_repo_root
        self.cpu_limit = max(float(cpu_limit), 0.1)
        self.memory_limit = memory_limit
        self.memory_limit_mb = memory_limit_mb(memory_limit)
        self.pids_limit = max(int(pids_limit), 16)
        self.shm_size = validate_size(shm_size, field="shm_size")
        self.tmpfs_size = validate_size(tmpfs_size, field="tmpfs_size")
        self.nofile_limit = max(int(nofile_limit), 256)
        self.oci_runtime = validate_oci_runtime(oci_runtime)
        self.run_uid = run_uid
        self.run_gid = run_gid
        self._prepare_gvisor_resolv = prepare_gvisor_resolv
        self.static_mounts_ready = False
        self._owner_walks: dict[str, asyncio.Task[None]] = {}

    def resolve_effective_limits(
        self,
        limits: SandboxResourceLimits | None,
        *,
        profile_cpu: float | None = None,
        profile_memory: str | None = None,
        profile_pids: int | None = None,
    ) -> tuple[float, str, int]:
        cap_cpu = min(profile_cpu, self.cpu_limit) if profile_cpu is not None else self.cpu_limit
        cap_mem_mb = (
            min(memory_limit_mb(profile_memory), self.memory_limit_mb)
            if profile_memory is not None
            else self.memory_limit_mb
        )
        cap_pids = (
            min(profile_pids, self.pids_limit) if profile_pids is not None else self.pids_limit
        )
        cpu = min(limits.cpu, cap_cpu) if limits else cap_cpu
        pids = min(limits.pids, cap_pids) if limits else cap_pids
        if limits:
            memory = f"{min(limits.memory_mb, cap_mem_mb)}m"
        elif profile_memory is not None:
            memory = f"{cap_mem_mb}m"
        else:
            memory = self.memory_limit
        return cpu, memory, pids

    def ensure_static_mounts(self) -> tuple[Path, str]:
        if not self.static_mounts_ready:
            host_public, public_container = public_bind_mount(
                storage_root=self.storage_root,
                host_storage_root=self.host_storage_root,
            )
            self.prepare_conda_mounts()
            (self.storage_root / "skills" / "platform").mkdir(parents=True, exist_ok=True)
            (self.storage_root / "skills" / "community").mkdir(parents=True, exist_ok=True)
            (self.storage_root / "skills" / ".empty").mkdir(parents=True, exist_ok=True)
            self.static_mounts_ready = True
            return host_public, public_container
        return self.host_storage_root / "public", "/public"

    def prepare_conda_mounts(self) -> None:
        for name in ("envs", "pkgs"):
            path = self.shared_conda_root / name
            path.mkdir(parents=True, exist_ok=True)
        self._prepare_gvisor_resolv()

    def build_mounts(
        self, workspace: SandboxWorkspace, *, skill_mounts_fn: Any = None
    ) -> list[tuple[str, str, str]]:
        """Return canonical ``(host_path, container_path, mode)`` tuples."""
        host_workspace_path = workspace_path(self.host_storage_root, workspace)
        host_public, public_container = self.ensure_static_mounts()
        mounts: list[tuple[str, str, str]] = [(str(host_workspace_path), "/workspace", "rw")]
        data_local = personal_data_dir(self.storage_root, workspace)
        if data_local is not None:
            data_local.mkdir(parents=True, exist_ok=True)
            data_host = self.host_storage_root / data_local.relative_to(self.storage_root)
            mounts.append((str(data_host), "/data", "rw"))
        mounts.append((str(host_public), public_container, "ro"))
        if workspace.kind == "member":
            project_id = workspace.id.split("/", 1)[0]
            local_shared = self.storage_root / "projects" / project_id / "shared" / "workspace"
            local_shared.mkdir(parents=True, exist_ok=True)
            host_shared = self.host_storage_root / "projects" / project_id / "shared" / "workspace"
            mounts.append((str(host_shared), "/shared", "ro"))
        mounts.append((str(self.host_shared_conda_root / "envs"), "/opt/atlas-conda/envs", "ro"))
        mounts.append((str(self.host_shared_conda_root / "pkgs"), "/opt/atlas-conda/pkgs", "ro"))
        resolve_skills = skill_mounts_fn or skill_bind_mounts
        for host_path, container_path in resolve_skills(
            storage_root=self.storage_root,
            host_storage_root=self.host_storage_root,
            workspace=workspace,
            repo_root=self.repo_root,
            host_repo_root=self.host_repo_root,
            ensure_static_dirs=not self.static_mounts_ready,
        ):
            mounts.append((str(host_path), container_path, "ro"))
        return mounts

    @staticmethod
    def base_env(cpu_limit: float) -> dict[str, str]:
        thread_cap = str(max(1, math.ceil(cpu_limit)))
        return {
            "HOME": "/workspace/.home",
            "WORKON_HOME": "/workspace/.venvs",
            "CONDA_ENVS_PATH": "/workspace/.conda/envs:/opt/atlas-conda/envs",
            "CONDA_PKGS_DIRS": "/workspace/.conda/pkgs:/opt/atlas-conda/pkgs",
            "OMP_NUM_THREADS": thread_cap,
            "OPENBLAS_NUM_THREADS": thread_cap,
            "MKL_NUM_THREADS": thread_cap,
            "NUMEXPR_NUM_THREADS": thread_cap,
            "VECLIB_MAXIMUM_THREADS": thread_cap,
            "MPLCONFIGDIR": "/tmp/mpl",
            "NUMBA_CACHE_DIR": "/tmp/numba",
            "XDG_CACHE_HOME": "/tmp/xdg-cache",
            "TEXMFVAR": "/tmp/texmf-var",
            "FONTCONFIG_CACHE": "/tmp/fontconfig",
        }

    def build_run_args(
        self,
        *,
        image: str,
        workspace: SandboxWorkspace,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        cpu_limit: float,
        memory_limit: str,
        pids_limit: int,
        network: str,
        gvisor_net_args: list[str],
        mounts: list[tuple[str, str, str]],
        detached: bool,
        container_name: str,
        stdin: bool = False,
        kind: str = "foreground",
        job_id: str | None = None,
        extra_labels: dict[str, str] | None = None,
    ) -> list[str]:
        if not image or image.startswith("-") or any(ch.isspace() for ch in image):
            raise ValueError(f"invalid sandbox image: {image!r}")
        args = ["docker", "run", "--pull", "never"]
        if self.oci_runtime:
            args.extend(["--runtime", self.oci_runtime])
        if kind == "warm" and self.oci_runtime != "runsc":
            # gVisor (`runsc`) with `--read-only` can clash with Docker's injected `/dev/init`;
            # warm PID 1 (`sh -c "while :; do sleep 30 & wait $!; done"`) already reaps zombies.
            args.append("--init")
        args.extend(["--name", container_name, "--hostname", "atlas-sandbox"])
        args.append("-d" if detached else "--rm")
        args.extend(
            [
                "--network",
                network,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                str(pids_limit),
                "--memory",
                memory_limit,
                "--memory-swap",
                memory_limit,
                "--cpus",
                str(cpu_limit),
                "--shm-size",
                self.shm_size,
                "--tmpfs",
                f"/tmp:rw,noexec,nosuid,size={self.tmpfs_size}",
                "--ulimit",
                "core=0",
                "--ulimit",
                f"nofile={self.nofile_limit}:{self.nofile_limit}",
                "--label",
                "atlas.managed=true",
                "--label",
                f"atlas.kind={kind}",
                "--label",
                f"atlas.workspace={workspace.kind}:{workspace.id}",
            ]
        )
        if job_id:
            args.extend(["--label", f"atlas.job_id={job_id}"])
        if extra_labels:
            for label_key, label_value in extra_labels.items():
                args.extend(["--label", f"{label_key}={label_value}"])
        if gvisor_net_args:
            args.extend(gvisor_net_args)
        args.extend(["--user", f"{self.run_uid}:{self.run_gid}"])
        for host_path, container_path, mode in mounts:
            args.extend(["-v", f"{host_path}:{container_path}:{mode}"])
        merged_env = self.base_env(cpu_limit)
        if env:
            merged_env.update(env)
        for key, value in merged_env.items():
            args.extend(["-e", f"{key}={value}"])
        if stdin:
            args.append("-i")
        if workdir:
            args.extend(["-w", workdir])
        args.append(image)
        args.extend(command)
        return args

    def build_exec_in_warm_args(
        self,
        *,
        container_name: str,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        stdin: bool,
    ) -> list[str]:
        args = ["docker", "exec"]
        if stdin:
            args.append("-i")
        args.extend(["--user", f"{self.run_uid}:{self.run_gid}"])
        if workdir:
            args.extend(["-w", workdir])
        if env:
            for key, value in env.items():
                args.extend(["-e", f"{key}={value}"])
        args.append(container_name)
        args.extend(command)
        return args

    async def prepare_mounts(self, workspace: SandboxWorkspace) -> None:
        """Hand the workspace and the account disk to the sandbox user before mounting."""
        await self._prepare_workspace(workspace_path(self.storage_root, workspace))
        data = personal_data_dir(self.storage_root, workspace)
        if data is not None:
            await self._prepare_workspace(data)

    async def _prepare_workspace(self, path: Path) -> None:
        await asyncio.to_thread(path.mkdir, parents=True, exist_ok=True)
        if os.getuid() == 0:
            await self._ensure_workspace_owner(path)

    async def _ensure_workspace_owner(self, ws_path: Path) -> None:
        if await asyncio.to_thread(self._has_valid_owner_marker, ws_path):
            return
        key = str(ws_path)
        walk = self._owner_walks.get(key)
        if walk is None:
            walk = asyncio.ensure_future(asyncio.to_thread(self._chown_workspace_tree, ws_path))
            self._owner_walks[key] = walk
            walk.add_done_callback(lambda done: self._finish_owner_walk(key, done))
        await asyncio.shield(walk)

    @staticmethod
    def _has_valid_owner_marker(ws_path: Path) -> bool:
        try:
            st = os.lstat(ws_path / _OWNER_MARKER)
        except OSError:
            return False
        return stat.S_ISREG(st.st_mode)

    def _finish_owner_walk(self, key: str, walk: asyncio.Future[None]) -> None:
        self._owner_walks.pop(key, None)
        if not walk.cancelled():
            walk.exception()

    def _chown_workspace_tree(self, root: Path) -> None:
        # Walk strictly via pinned dir_fd + O_NOFOLLOW so a concurrent sandbox process
        # swapping a subdirectory to a symlink cannot redirect root-privileged chown.
        try:
            root_fd = os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(f"unsafe symlink or non-directory workspace: {root}") from exc
            raise
        try:
            os.chown(root, self.run_uid, self.run_gid, follow_symlinks=False)
            self._chown_dir_fd(root_fd)
            try:
                # O_NONBLOCK prevents hanging forever if an attacker placed a FIFO at the marker.
                marker_fd = os.open(
                    _OWNER_MARKER,
                    os.O_CREAT | os.O_WRONLY | _O_NOFOLLOW | _O_NONBLOCK,
                    0o644,
                    dir_fd=root_fd,
                )
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENXIO, errno.EISDIR):
                    raise ValueError(f"unsafe workspace owner marker: {root}") from exc
                raise
            try:
                st = os.fstat(marker_fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"workspace owner marker is not a regular file: {root}")
            finally:
                os.close(marker_fd)
            os.chown(
                _OWNER_MARKER,
                self.run_uid,
                self.run_gid,
                dir_fd=root_fd,
                follow_symlinks=False,
            )
        finally:
            os.close(root_fd)

    def _chown_dir_fd(self, dir_fd: int) -> None:
        for name in os.listdir(dir_fd):
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            if stat.S_ISDIR(st.st_mode):
                try:
                    child_fd = os.open(
                        name,
                        os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW,
                        dir_fd=dir_fd,
                    )
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
                        continue
                    raise
                try:
                    with contextlib.suppress(FileNotFoundError):
                        os.chown(
                            name, self.run_uid, self.run_gid, dir_fd=dir_fd, follow_symlinks=False
                        )
                    self._chown_dir_fd(child_fd)
                finally:
                    os.close(child_fd)
            else:
                with contextlib.suppress(FileNotFoundError):
                    os.chown(name, self.run_uid, self.run_gid, dir_fd=dir_fd, follow_symlinks=False)

    @staticmethod
    def _ensure_subdir_nofollow(parent_fd: int, name: str) -> int:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o755, dir_fd=parent_fd)
        try:
            return os.open(name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(
                    f"unsafe symlink or non-directory in job log path: {name}"
                ) from exc
            raise

    def prepare_job_log_dir(self, ws_path: Path, job_id: str) -> Path:
        if not _JOB_ID_RE.fullmatch(job_id) or job_id in {".", ".."}:
            raise ValueError(f"unsafe sandbox job id: {job_id}")
        ws_path.mkdir(parents=True, exist_ok=True)
        try:
            ws_fd = os.open(ws_path, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(f"unsafe symlink or non-directory workspace: {ws_path}") from exc
            raise
        try:
            jobs_fd = self._ensure_subdir_nofollow(ws_fd, ".jobs")
            try:
                log_fd = self._ensure_subdir_nofollow(jobs_fd, job_id)
                os.close(log_fd)
                if os.getuid() == 0:
                    os.chown(
                        ".jobs",
                        self.run_uid,
                        self.run_gid,
                        dir_fd=ws_fd,
                        follow_symlinks=False,
                    )
                    os.chown(
                        job_id,
                        self.run_uid,
                        self.run_gid,
                        dir_fd=jobs_fd,
                        follow_symlinks=False,
                    )
            finally:
                os.close(jobs_fd)
        finally:
            os.close(ws_fd)
        return (ws_path / ".jobs") / job_id

    def chown_run_user(self, *paths: Path) -> None:
        if os.getuid() != 0:
            return
        for path in paths:
            if path.exists() and not path.is_symlink():
                os.chown(path, self.run_uid, self.run_gid, follow_symlinks=False)
