"""Remote probe, non-interactive exec, Slurm & detached Linux job runner."""

from __future__ import annotations

import asyncio
import json
import shlex
import time
from typing import Any

import asyncssh
from apps.web_api.adapters.remote_compute.auth import HostKeyAudit
from core.providers.hpc import JobState
from core.providers.remote_compute import (
    ComputeHostSpec,
    HostProbeResult,
    RemoteComputeError,
    RemoteExecResult,
    RemoteJobHandle,
    RemoteJobSpec,
    RemoteJobStatus,
)

_PROBE_SCRIPT = r"""
set +e
HN=$(hostname 2>/dev/null || uname -n)
OS=$(uname -srm 2>/dev/null)
CPUS=$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo "")
MEM_KB=$(awk '/MemTotal:/ {print $2; exit}' /proc/meminfo 2>/dev/null || echo "")
WD_RAW=$1
case "$WD_RAW" in
  "~"|"") WD="$HOME" ;;
  "~/"*) WD="$HOME/${WD_RAW#\~/}" ;;
  /*) WD="$WD_RAW" ;;
  *) WD="$HOME/$WD_RAW" ;;
esac
mkdir -p "$WD" 2>/dev/null || true
DISK_KB=$(df -Pk "$WD" 2>/dev/null | awk 'NR==2 {print $4}')
GPUS=""
CUDA=""
if command -v nvidia-smi >/dev/null 2>&1; then
  GPUS=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | tr '\n' '|')
  CUDA=$(nvidia-smi 2>/dev/null | awk '/CUDA Version:/ {for(i=1;i<=NF;i++) if($i=="Version:") {print $(i+1); exit}}')
fi
SCHEDS=""
PARTS=""
if command -v sbatch >/dev/null 2>&1; then
  SCHEDS="slurm"
  PARTS=$(sinfo -h -o '%P' 2>/dev/null | tr -d '*' | sort -u | tr '\n' ',')
fi
TOOLS=""
for t in python3 conda mamba docker apptainer singularity tmux git rsync; do
  if command -v "$t" >/dev/null 2>&1; then
    TOOLS="${TOOLS}${t},"
  fi
done
printf 'HOSTNAME=%s\nOS=%s\nCPUS=%s\nMEM_KB=%s\nDISK_KB=%s\nWORKDIR=%s\n' \
  "$HN" "$OS" "$CPUS" "$MEM_KB" "$DISK_KB" "$WD"
printf 'GPUS=%s\nCUDA=%s\nSCHEDS=%s\nPARTS=%s\nTOOLS=%s\n' \
  "$GPUS" "$CUDA" "$SCHEDS" "$PARTS" "$TOOLS"
""".strip()  # noqa: E501


async def run_probe(
    conn: asyncssh.SSHClientConnection,
    spec: ComputeHostSpec,
    audit: HostKeyAudit,
    *,
    timeout_s: float = 20.0,
) -> HostProbeResult:
    """Run a single fast read-only POSIX probe on the remote host."""
    cmd = f"sh -s -- {shlex.quote(spec.workdir)}"
    try:
        completed = await asyncio.wait_for(
            conn.run(cmd, input=_PROBE_SCRIPT + "\n", check=False),
            timeout=timeout_s,
        )
    except TimeoutError as exc:
        raise RemoteComputeError("timeout", f"probe timed out on {spec.host}") from exc
    return parse_probe_output(
        str(completed.stdout or ""),
        stderr=str(completed.stderr or ""),
        audit=audit,
        fallback_workdir=spec.workdir,
    )


def parse_probe_output(
    stdout: str,
    *,
    stderr: str,
    audit: HostKeyAudit,
    fallback_workdir: str,
) -> HostProbeResult:
    kv: dict[str, str] = {}
    for line in stdout.splitlines():
        if "=" in line:
            key, _, value = line.partition("=")
            kv[key.strip()] = value.strip()
    cpus = _parse_int(kv.get("CPUS"))
    mem_kb = _parse_float(kv.get("MEM_KB"))
    disk_kb = _parse_float(kv.get("DISK_KB"))
    gpus = tuple(item.strip() for item in kv.get("GPUS", "").split("|") if item.strip())
    scheds = tuple(item.strip() for item in kv.get("SCHEDS", "").split(",") if item.strip())
    parts = tuple(item.strip() for item in kv.get("PARTS", "").split(",") if item.strip())
    tools = tuple(item.strip() for item in kv.get("TOOLS", "").split(",") if item.strip())
    return HostProbeResult(
        reachable=True,
        host_key_fingerprint=audit.observed_fingerprint,
        host_key_status=audit.status,
        hostname=kv.get("HOSTNAME", ""),
        os_info=kv.get("OS", ""),
        cpus=cpus,
        memory_gb=round(mem_kb / (1024 * 1024), 1) if mem_kb else None,
        disk_free_gb=round(disk_kb / (1024 * 1024), 1) if disk_kb else None,
        gpus=gpus,
        cuda_version=kv.get("CUDA") or None,
        schedulers=scheds,
        slurm_partitions=parts,
        tools=tools,
        workdir=kv.get("WORKDIR") or fallback_workdir,
        error=stderr.strip() if not kv else "",
        raw=kv,
    )


async def install_authorized_key(
    conn: asyncssh.SSHClientConnection,
    public_key_openssh: str,
) -> None:
    """Append ``public_key_openssh`` to ``~/.ssh/authorized_keys`` idempotently."""
    key_line = public_key_openssh.strip()
    if not key_line or "\n" in key_line or "\r" in key_line:
        raise RemoteComputeError("invalid_credentials", "public key must be a single OpenSSH line")
    script = (
        "set -e; "
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
        "touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
        "KEY=$(cat); "
        'grep -qxF "$KEY" ~/.ssh/authorized_keys '
        '|| printf "%s\\n" "$KEY" >> ~/.ssh/authorized_keys'
    )
    res = await asyncio.wait_for(conn.run(script, input=key_line + "\n", check=False), timeout=15.0)
    if res.exit_status != 0:
        raise RemoteComputeError(
            "exec_failed",
            f"failed to install public key: {str(res.stderr or '').strip()}",
        )


async def run_exec(
    conn: asyncssh.SSHClientConnection,
    *,
    command: str,
    workdir: str,
    timeout_s: float,
    max_output_bytes: int,
    env: dict[str, str] | None = None,
) -> RemoteExecResult:
    """Run a non-interactive shell command in ``workdir`` with bounded output."""
    if not command.strip():
        raise RemoteComputeError("invalid_command", "command must not be empty")
    wrapped = _wrap_workdir_command(command, workdir=workdir, env=env)
    start = time.monotonic()
    timed_out = False
    try:
        completed = await asyncio.wait_for(
            conn.run(wrapped, input="", check=False),
            timeout=timeout_s,
        )
        exit_code = int(completed.exit_status if completed.exit_status is not None else 1)
        raw_out = str(completed.stdout or "")
        raw_err = str(completed.stderr or "")
    except TimeoutError:
        timed_out = True
        exit_code = 124
        raw_out = ""
        raw_err = f"command timed out after {timeout_s:.0f}s (use ssh_submit for long computations)"
    duration_s = round(time.monotonic() - start, 3)
    stdout, trunc_out = _truncate_text(raw_out, max_output_bytes)
    stderr, trunc_err = _truncate_text(raw_err, max_output_bytes // 2)
    return RemoteExecResult(
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        truncated=trunc_out or trunc_err,
        timed_out=timed_out,
        duration_s=duration_s,
    )


async def submit_remote_job(
    conn: asyncssh.SSHClientConnection,
    spec: ComputeHostSpec,
    job: RemoteJobSpec,
) -> RemoteJobHandle:
    """Submit a persistent background job (Slurm ``sbatch`` or detached Linux process)."""
    workdir = (job.workdir or spec.workdir or "~").strip()
    use_slurm = await _should_use_slurm(conn, spec, job)
    remote_run_dir = await _prepare_run_dir(conn, workdir, job.job_id)
    log_path = f"{remote_run_dir}/stdout.log"

    if use_slurm:
        backend_id = await _submit_slurm(conn, job, remote_run_dir, workdir, log_path)
        return RemoteJobHandle(
            job_id=job.job_id,
            host_id=spec.resource_id,
            host_slug=spec.slug,
            backend="slurm",
            backend_job_id=backend_id,
            remote_run_dir=remote_run_dir,
            log_path=log_path,
            workdir=workdir,
        )

    pid = await _submit_detached(conn, job, remote_run_dir, workdir, log_path)
    return RemoteJobHandle(
        job_id=job.job_id,
        host_id=spec.resource_id,
        host_slug=spec.slug,
        backend="detached",
        backend_job_id=pid,
        remote_run_dir=remote_run_dir,
        log_path=log_path,
        workdir=workdir,
    )


async def poll_remote_job(
    conn: asyncssh.SSHClientConnection,
    handle: RemoteJobHandle,
) -> RemoteJobStatus:
    if handle.backend == "slurm":
        return await _poll_slurm(conn, handle)
    return await _poll_detached(conn, handle)


async def cancel_remote_job(
    conn: asyncssh.SSHClientConnection,
    handle: RemoteJobHandle,
) -> None:
    if handle.backend == "slurm":
        res = await asyncio.wait_for(
            conn.run(f"scancel {shlex.quote(handle.backend_job_id)}", input="", check=False),
            timeout=15.0,
        )
        if res.exit_status != 0:
            raise RemoteComputeError("cancel_failed", str(res.stderr or "scancel failed").strip())
        return
    run_q = shlex.quote(handle.remote_run_dir)
    cmd = (
        f"if [ -f {run_q}/pid ]; then "
        f"PID=$(cat {run_q}/pid); "
        f'kill -TERM -"$PID" 2>/dev/null || kill -TERM "$PID" 2>/dev/null || true; '
        f"printf '143\\n' > {run_q}/exit_code.tmp && mv {run_q}/exit_code.tmp {run_q}/exit_code; "
        f"fi"
    )
    await asyncio.wait_for(conn.run(cmd, input="", check=False), timeout=15.0)


async def fetch_remote_log(
    conn: asyncssh.SSHClientConnection,
    handle: RemoteJobHandle,
    *,
    tail_kb: int = 64,
) -> str:
    nbytes = max(1024, min(int(tail_kb), 512) * 1024)
    log_q = shlex.quote(handle.log_path)
    res = await asyncio.wait_for(
        conn.run(f"if [ -f {log_q} ]; then tail -c {nbytes} {log_q}; fi", input="", check=False),
        timeout=20.0,
    )
    return str(res.stdout or "")


async def _should_use_slurm(
    conn: asyncssh.SSHClientConnection,
    spec: ComputeHostSpec,
    job: RemoteJobSpec,
) -> bool:
    mode = job.scheduler if job.scheduler != "auto" else spec.scheduler
    if mode == "none":
        return False
    if mode == "slurm":
        return True
    if (
        spec.probe
        and isinstance(spec.probe.get("schedulers"), list)
        and "slurm" in spec.probe["schedulers"]
    ):
        return True
    check = await asyncio.wait_for(
        conn.run("command -v sbatch >/dev/null 2>&1", input="", check=False), timeout=10.0
    )
    return check.exit_status == 0


async def _prepare_run_dir(
    conn: asyncssh.SSHClientConnection,
    workdir: str,
    job_id: str,
) -> str:
    safe_job = "".join(ch for ch in job_id if ch.isalnum() or ch in "_-") or "job"
    script = (
        "WD_RAW=$1; JID=$2; "
        'case "$WD_RAW" in '
        '"~"|"") WD="$HOME" ;; '
        '"~/"*) WD="$HOME/${WD_RAW#\\~/}" ;; '
        '/*) WD="$WD_RAW" ;; '
        '*) WD="$HOME/$WD_RAW" ;; '
        "esac; "
        'RUN="$WD/.atlas_runs/$JID"; mkdir -p "$RUN" && printf "%s" "$RUN"'
    )
    res = await asyncio.wait_for(
        conn.run(
            f"sh -s -- {shlex.quote(workdir)} {shlex.quote(safe_job)}",
            input=script + "\n",
            check=False,
        ),
        timeout=15.0,
    )
    run_dir = str(res.stdout or "").strip()
    if res.exit_status != 0 or not run_dir:
        raise RemoteComputeError("submit_failed", f"failed to create remote run dir: {res.stderr}")
    return run_dir


async def _submit_detached(
    conn: asyncssh.SSHClientConnection,
    job: RemoteJobSpec,
    remote_run_dir: str,
    workdir: str,
    log_path: str,
) -> str:
    script_body = _build_job_script(job, workdir=workdir, remote_run_dir=remote_run_dir)
    run_q = shlex.quote(remote_run_dir)
    log_q = shlex.quote(log_path)
    write_cmd = f"cat > {run_q}/run.sh && chmod +x {run_q}/run.sh"
    res = await asyncio.wait_for(conn.run(write_cmd, input=script_body, check=False), timeout=15.0)
    if res.exit_status != 0:
        raise RemoteComputeError("submit_failed", f"failed to stage run.sh: {res.stderr}")

    launch_cmd = (
        f"if command -v setsid >/dev/null 2>&1; then "
        f"  nohup setsid sh {run_q}/run.sh </dev/null >{log_q} 2>&1 & "
        f"else "
        f"  nohup sh {run_q}/run.sh </dev/null >{log_q} 2>&1 & "
        f"fi; "
        f"PID=$!; printf '%s\\n' \"$PID\" > {run_q}/pid; printf '%s' \"$PID\""
    )
    launched = await asyncio.wait_for(conn.run(launch_cmd, input="", check=False), timeout=15.0)
    pid = str(launched.stdout or "").strip()
    if launched.exit_status != 0 or not pid.isdigit():
        raise RemoteComputeError(
            "submit_failed",
            f"failed to launch detached process: {str(launched.stderr or '').strip()}",
        )
    return pid


async def _submit_slurm(
    conn: asyncssh.SSHClientConnection,
    job: RemoteJobSpec,
    remote_run_dir: str,
    workdir: str,
    log_path: str,
) -> str:
    safe_name = _sanitize_slurm_token(job.job_name or job.job_id, fallback=job.job_id)
    lines = [
        "#!/usr/bin/env bash",
        f"#SBATCH --job-name={safe_name}",
        f"#SBATCH --output={log_path}",
    ]
    res_spec = job.resources
    if res_spec.cpus:
        lines.append(f"#SBATCH --cpus-per-task={int(res_spec.cpus)}")
    if res_spec.gpus:
        lines.append(f"#SBATCH --gres=gpu:{int(res_spec.gpus)}")
    if res_spec.mem_gb:
        lines.append(f"#SBATCH --mem={int(res_spec.mem_gb * 1024)}M")
    if res_spec.walltime_s:
        h, rem = divmod(int(res_spec.walltime_s), 3600)
        m, s = divmod(rem, 60)
        lines.append(f"#SBATCH --time={h:02d}:{m:02d}:{s:02d}")
    if res_spec.queue:
        safe_queue = _sanitize_slurm_token(res_spec.queue, fallback="")
        if not safe_queue:
            raise RemoteComputeError(
                "invalid_resources", "Slurm partition contains disallowed characters"
            )
        lines.append(f"#SBATCH --partition={safe_queue}")
    lines.append("")
    lines.append(
        _build_job_script(
            job, workdir=workdir, remote_run_dir=remote_run_dir, include_shebang=False
        )
    )
    sbatch_text = "\n".join(lines) + "\n"
    run_q = shlex.quote(remote_run_dir)
    stage_cmd = f"cat > {run_q}/job.sbatch && chmod +x {run_q}/job.sbatch"
    staged = await asyncio.wait_for(
        conn.run(stage_cmd, input=sbatch_text, check=False),
        timeout=15.0,
    )
    if staged.exit_status != 0:
        raise RemoteComputeError("submit_failed", f"failed to stage job.sbatch: {staged.stderr}")
    submitted = await asyncio.wait_for(
        conn.run(f"sbatch --parsable {run_q}/job.sbatch", input="", check=False),
        timeout=20.0,
    )
    raw_id = str(submitted.stdout or "").strip().split(";")[0].strip()
    if submitted.exit_status != 0 or not raw_id:
        raise RemoteComputeError(
            "submit_failed",
            f"sbatch failed: {str(submitted.stderr or submitted.stdout or '').strip()}",
        )
    return raw_id


async def _poll_detached(
    conn: asyncssh.SSHClientConnection,
    handle: RemoteJobHandle,
) -> RemoteJobStatus:
    run_q = shlex.quote(handle.remote_run_dir)
    cmd = (
        f"if [ -f {run_q}/exit_code ]; then "
        f"  printf 'DONE:%s' \"$(cat {run_q}/exit_code)\"; "
        f'elif [ -f {run_q}/pid ] && kill -0 "$(cat {run_q}/pid)" 2>/dev/null; then '
        f"  printf 'RUNNING'; "
        f"else "
        f"  printf 'GONE'; "
        f"fi"
    )
    res = await asyncio.wait_for(conn.run(cmd, input="", check=False), timeout=15.0)
    out = str(res.stdout or "").strip()
    if out.startswith("DONE:"):
        code = _parse_int(out.split(":", 1)[1])
        if code == 0:
            return RemoteJobStatus(state=JobState.COMPLETED, message="completed", exit_code=0)
        if code == 143:
            return RemoteJobStatus(state=JobState.CANCELLED, message="cancelled", exit_code=143)
        return RemoteJobStatus(
            state=JobState.FAILED,
            message=f"exited with code {code}",
            exit_code=code,
        )
    if out == "RUNNING":
        return RemoteJobStatus(
            state=JobState.RUNNING, message=f"pid {handle.backend_job_id} running"
        )
    return RemoteJobStatus(
        state=JobState.FAILED,
        message="process terminated without exit status",
        exit_code=1,
    )


async def _poll_slurm(
    conn: asyncssh.SSHClientConnection,
    handle: RemoteJobHandle,
) -> RemoteJobStatus:
    jid = shlex.quote(handle.backend_job_id)
    run_q = shlex.quote(handle.remote_run_dir)
    cmd = (
        f"SQ=$(squeue -h -j {jid} -o '%T' 2>/dev/null | head -n 1); "
        f'if [ -n "$SQ" ]; then printf \'SQUEUE:%s\' "$SQ"; '
        f"elif [ -f {run_q}/exit_code ]; then printf 'EXIT:%s' \"$(cat {run_q}/exit_code)\"; "
        f"elif command -v sacct >/dev/null 2>&1; then "
        f"  SA=$(sacct -n -X -j {jid} -o State,ExitCode 2>/dev/null | head -n 1); "
        f"  printf 'SACCT:%s' \"$SA\"; "
        f"else printf 'UNKNOWN'; fi"
    )
    res = await asyncio.wait_for(conn.run(cmd, input="", check=False), timeout=15.0)
    out = str(res.stdout or "").strip()
    if out.startswith("SQUEUE:"):
        token = out.split(":", 1)[1].strip().upper()
        return RemoteJobStatus(
            state=_map_slurm_state(token), message=f"slurm {token}", raw={"squeue": token}
        )
    if out.startswith("EXIT:"):
        code = _parse_int(out.split(":", 1)[1])
        if code == 0:
            state = JobState.COMPLETED
        elif code in {130, 143}:
            state = JobState.CANCELLED
        else:
            state = JobState.FAILED
        return RemoteJobStatus(state=state, message=f"slurm exit {code}", exit_code=code)
    if out.startswith("SACCT:"):
        parts = out.split(":", 1)[1].strip().split()
        token = parts[0].upper() if parts else "UNKNOWN"
        code = _parse_int(parts[1].split(":")[0]) if len(parts) > 1 else None
        return RemoteJobStatus(
            state=_map_slurm_state(token), message=f"slurm {token}", exit_code=code
        )
    return RemoteJobStatus(state=JobState.UNKNOWN, message="unable to query slurm status")


def _map_slurm_state(token: str) -> JobState:
    base = token.split("+")[0].strip().upper()
    if base in {"PENDING", "CONFIGURING", "RESIZING", "SUSPENDED"}:
        return JobState.PENDING
    if base in {"RUNNING", "COMPLETING", "STAGE_OUT"}:
        return JobState.RUNNING
    if base == "COMPLETED":
        return JobState.COMPLETED
    if base.startswith("CANCELLED"):
        return JobState.CANCELLED
    if base == "TIMEOUT":
        return JobState.TIMEOUT
    if base in {"FAILED", "BOOT_FAIL", "DEADLINE", "NODE_FAIL", "OUT_OF_MEMORY", "PREEMPTED"}:
        return JobState.FAILED
    return JobState.UNKNOWN


def _build_job_script(
    job: RemoteJobSpec,
    *,
    workdir: str,
    remote_run_dir: str,
    include_shebang: bool = True,
) -> str:
    env_lines = [
        f"export {k}={shlex.quote(str(v))}" for k, v in (job.env or {}).items() if _valid_env(k)
    ]
    run_q = shlex.quote(remote_run_dir)
    wd_setup = _workdir_resolve_snippet(workdir)
    lines = ["#!/usr/bin/env sh"] if include_shebang else []
    exit_write = (
        f'printf "%s\\n" "$RC" > {run_q}/exit_code.tmp '
        f"&& mv {run_q}/exit_code.tmp {run_q}/exit_code"
    )
    lines.extend(
        [
            "export DEBIAN_FRONTEND=noninteractive",
            *env_lines,
            wd_setup,
            'if ! (mkdir -p "$ATLAS_WD" && cd "$ATLAS_WD"); then',
            "  RC=$?",
            f"  {exit_write}",
            '  exit "$RC"',
            "fi",
            'cd "$ATLAS_WD"',
            "(",
            job.command,
            ")",
            "RC=$?",
            exit_write,
            'exit "$RC"',
        ]
    )
    return "\n".join(lines) + "\n"


def _sanitize_slurm_token(raw: str, *, fallback: str) -> str:
    text = str(raw or "").strip()
    if any(ch in text for ch in ("\n", "\r", "\0")) or any(ch.isspace() for ch in text):
        return fallback
    cleaned = "".join(ch for ch in text if ch.isalnum() or ch in "._-")
    if cleaned != text or not cleaned:
        return fallback
    return cleaned[:128]


def _wrap_workdir_command(command: str, *, workdir: str, env: dict[str, str] | None) -> str:
    env_parts = [
        f"export {k}={shlex.quote(str(v))}" for k, v in (env or {}).items() if _valid_env(k)
    ]
    prefix = [
        "export DEBIAN_FRONTEND=noninteractive",
        *env_parts,
        _workdir_resolve_snippet(workdir),
        'mkdir -p "$ATLAS_WD" && cd "$ATLAS_WD"',
        command,
    ]
    return "\n".join(prefix)


def _workdir_resolve_snippet(workdir: str) -> str:
    wd_q = shlex.quote(workdir or "~")
    return (
        f"ATLAS_WD_RAW={wd_q}; "
        'case "$ATLAS_WD_RAW" in '
        '"~"|"") ATLAS_WD="$HOME" ;; '
        '"~/"*) ATLAS_WD="$HOME/${ATLAS_WD_RAW#\\~/}" ;; '
        '/*) ATLAS_WD="$ATLAS_WD_RAW" ;; '
        '*) ATLAS_WD="$HOME/$ATLAS_WD_RAW" ;; '
        "esac"
    )


def _truncate_text(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    half = max(256, max_bytes // 2)
    head = encoded[:half].decode("utf-8", errors="ignore")
    tail = encoded[-half:].decode("utf-8", errors="ignore")
    omitted = len(encoded) - (half * 2)
    return f"{head}\n... [truncated {omitted} bytes] ...\n{tail}", True


def _valid_env(name: str) -> bool:
    return (
        bool(name)
        and (name[0].isalpha() or name[0] == "_")
        and all(ch.isalnum() or ch == "_" for ch in name)
    )


def _parse_int(raw: str | None) -> int | None:
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _parse_float(raw: str | None) -> float | None:
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return None


def format_probe_digest(probe: dict[str, Any] | None) -> str:
    """Compact human/LLM summary of cached probe output."""
    if not probe:
        return "unprobed"
    return json.dumps(
        {k: v for k, v in probe.items() if k not in {"raw", "error"} and v not in (None, "", [])},
        ensure_ascii=False,
    )
