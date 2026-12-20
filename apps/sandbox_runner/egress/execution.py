"""Bind proxy grants to foreground and background sandbox process lifetimes."""

from __future__ import annotations

import asyncio
import contextlib

from core.container.tasks import TERMINAL_SANDBOX_JOB_STATES, spawn_detached
from core.skills.mounts import sandbox_owner_user_id

from apps.sandbox_runner.egress.grants import EgressDenied

# Executed inside the untrusted container. It receives only the PUBLIC CA bundle.
_BOOTSTRAP = """import os, pathlib, ssl, sys, tempfile
p = pathlib.Path(tempfile.mkdtemp(prefix='atlas-ca-')) / 'bundle.pem'
base = ssl.get_default_verify_paths().cafile
public = pathlib.Path(base).read_text() if base else ''
p.write_text(public + '\\n' + os.environ.pop('ATLAS_SECRET_EGRESS_CA'))
p.chmod(0o444)
for name in ('SSL_CERT_FILE', 'CURL_CA_BUNDLE', 'REQUESTS_CA_BUNDLE', 'GIT_SSL_CAINFO', 'NODE_EXTRA_CA_CERTS'):
    os.environ[name] = str(p)
os.execvpe(sys.argv[1], sys.argv[1:], os.environ)
"""


class ProtectedExecution:
    def __init__(self, runtime, proxy, max_timeout: float) -> None:
        self.runtime = runtime
        self.proxy = proxy
        self.max_timeout = max_timeout
        self._watchers: set[asyncio.Task] = set()
        self._jobs: dict[str, object] = {}

    def _prepare(self, kwargs, context):
        if context is None:
            env = kwargs.get("env")
            if isinstance(env, dict) and "ATLAS_SECRET_EGRESS_CA" in env:
                cleaned = {k: v for k, v in env.items() if k != "ATLAS_SECRET_EGRESS_CA"}
                return {**kwargs, "env": cleaned or None}, None
            return kwargs, None
        if self.proxy is None or sandbox_owner_user_id(kwargs["workspace"]) != context.user_id:
            raise EgressDenied()
        timeout = min(float(kwargs.get("timeout_seconds") or self.max_timeout), self.max_timeout)
        grant = self.proxy.grants.issue(context, timeout)
        env = dict(kwargs.get("env") or {})
        env.update(grant.environment(self.proxy.url, self.proxy.certificates.public_pem))
        return {
            **kwargs,
            "env": env,
            "command": ["python", "-c", _BOOTSTRAP, *kwargs["command"]],
        }, grant

    async def exec(self, *, secret_egress=None, **kwargs):
        prepared, grant = self._prepare(kwargs, secret_egress)
        try:
            return await self.runtime.exec(**prepared)
        finally:
            if grant:
                self.proxy.grants.revoke(grant)

    async def start_background(self, *, secret_egress=None, **kwargs):
        prepared, grant = self._prepare(kwargs, secret_egress)
        try:
            result = await self.runtime.start_background(**prepared)
        except BaseException:
            if grant:
                self.proxy.grants.revoke(grant)
            raise
        if grant:
            if result.get("state") in TERMINAL_SANDBOX_JOB_STATES:
                self.proxy.grants.revoke(grant)
            else:
                job_id = str(result["job_id"])
                self._jobs[job_id] = grant
                await spawn_detached(
                    self._watchers, self._watch(job_id, grant, workspace=kwargs.get("workspace"))
                )
        return result

    async def cancel_job(self, job_id, *, workspace=None):
        # Verify ownership immediately (in-memory poll), revoke credentials BEFORE waiting
        # for container teardown and HTTP callback retries, then cancel the runtime job.
        if workspace is not None:
            polled = await self.runtime.poll_job(job_id, workspace=workspace)
            if polled.get("state") == "unknown":
                return polled
            grant = self._jobs.pop(job_id, None)
            if grant:
                self.proxy.grants.revoke(grant)
            return await self.runtime.cancel_job(job_id, workspace=workspace)
        grant = self._jobs.pop(job_id, None)
        if grant:
            self.proxy.grants.revoke(grant)
        return await self.runtime.cancel_job(job_id)

    async def _watch(self, job_id, grant, *, workspace=None):
        try:
            while grant.valid:
                try:
                    result = await self.runtime.poll_job(job_id, workspace=workspace)
                except TypeError:
                    result = await self.runtime.poll_job(job_id)
                if result.get("state") in TERMINAL_SANDBOX_JOB_STATES:
                    return
                await asyncio.sleep(0.5)
        except Exception:
            # A lost job monitor cannot keep credential access alive.
            return
        finally:
            self.proxy.grants.revoke(grant)
            if self._jobs.get(job_id) is grant:
                self._jobs.pop(job_id, None)

    async def close(self):
        for task in tuple(self._watchers):
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*self._watchers, return_exceptions=True)
        if self.proxy:
            await self.proxy.close()


class ClientDisconnectedError(RuntimeError):
    """Raised when the HTTP caller disconnects before foreground exec finishes."""


async def while_connected(
    connection,
    operation,
    *,
    disconnect_error: type[BaseException] = EgressDenied,
):
    """ASGI does not cancel foreground handlers when their HTTP caller disconnects."""
    task = asyncio.create_task(operation)
    try:
        while not task.done():
            if await connection.is_disconnected():
                raise disconnect_error()
            await asyncio.wait({task}, timeout=0.25)
        return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
