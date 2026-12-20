"""Mock HPC client for local development and tests."""

from __future__ import annotations

from uuid import uuid4

from core.providers.hpc import HpcClient, JobHandle, JobSpec, JobState, JobStatus, ResourceUsage


class MockHpcClient(HpcClient):
    name = "mock"
    app_catalog = None

    def __init__(self, *, usage: ResourceUsage | None = None) -> None:
        self._status_by_id: dict[str, JobStatus] = {}
        self._log_by_id: dict[str, str] = {}
        self._usage_by_id: dict[str, ResourceUsage] = {}
        self._idempotency: dict[str, JobHandle] = {}
        self._default_usage = usage or ResourceUsage()

    def owns_service(self, service: str) -> bool:
        token = (service or "").strip().rstrip("/")
        return not token or token == self.name

    async def submit(self, spec: JobSpec) -> JobHandle:
        if spec.idempotency_key and spec.idempotency_key in self._idempotency:
            return self._idempotency[spec.idempotency_key]
        handle = JobHandle(
            service=self.name,
            job_id=f"mock_{uuid4().hex[:12]}",
            raw={"job_name": spec.job_name, "workdir": spec.workdir},
        )
        self._status_by_id[handle.job_id] = JobStatus(
            state=JobState.COMPLETED,
            message="mock job completed",
        )
        self._log_by_id[handle.job_id] = f"mock completed: {spec.job_name}"
        self._usage_by_id[handle.job_id] = self._default_usage
        if spec.idempotency_key:
            self._idempotency[spec.idempotency_key] = handle
        return handle

    async def poll(self, handle: JobHandle) -> JobStatus:
        return self._status_by_id.get(
            handle.job_id, JobStatus(state=JobState.UNKNOWN, message="unknown mock job")
        )

    async def cancel(self, handle: JobHandle) -> None:
        self._status_by_id[handle.job_id] = JobStatus(
            state=JobState.CANCELLED,
            message="mock job cancelled",
        )

    async def fetch_log(self, handle: JobHandle, *, tail_kb: int = 64) -> str:
        del tail_kb
        return self._log_by_id.get(handle.job_id, "")

    async def get_usage(self, handle: JobHandle) -> ResourceUsage | None:
        return self._usage_by_id.get(handle.job_id)

    async def close(self) -> None:
        return None
