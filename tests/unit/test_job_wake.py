"""Sandbox job completion inject / wake budget."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from apps.web_api.jobs.wake import DEFAULT_MAX_TOTAL_WAKES, JobWakeService
from apps.web_api.ws.active_queries import ActiveQueryRegistry
from apps.web_api.ws.stream_publisher import StreamPublisher
from core.hpc.jobs import HpcJobIndexService
from core.messages.models import MessageType
from core.providers.hpc import JobHandle, JobState, JobStatus
from core.tools.base import CancelSignal
from core.tools.paths import conversation_scope
from tests.fakes.sandbox_runtime import ScriptedSandboxRuntime


class _FakeSessions:
    def __init__(self) -> None:
        self.saved: list = []
        self.messages: dict[str, object] = {}
        self._n = 0

    async def save_message(
        self,
        session_id,
        message,
        *,
        touch: bool = True,
        expected_ownership=None,
    ) -> None:
        del session_id, touch, expected_ownership
        self.saved.append(message)

    async def next_message_index(self, session_id) -> int:
        del session_id
        self._n += 1
        return self._n

    async def get_message(self, session_id, message_id):
        del session_id
        return self.messages.get(message_id)

    async def find_by_id(self, session_id):
        del session_id
        return None


class _FakeFanout:
    def __init__(self) -> None:
        self.published: list = []

    async def publish(self, chat_id, envelope) -> None:
        self.published.append((chat_id, envelope))


class _FakeQuerySession:
    effective_model_selection = None

    def __init__(self) -> None:
        self.ingested: list = []
        self.restored = False
        self.query_model_override: str | None = None

    def set_query_model_override(self, model: str | None) -> None:
        self.query_model_override = model

    def ingest_external_message(self, message) -> None:
        self.ingested.append(message)

    async def restore_context_from_db(self, session_id, limit=None) -> int:
        del session_id, limit
        self.restored = True
        return 0


class _FakeHandler:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def handle_query(self, **kwargs) -> None:
        self.calls.append(kwargs)


SESSION = "web_0123456789ab"


def _payload(**overrides) -> dict:
    body = {
        "job_id": "bash_1",
        "state": "completed",
        "exit_code": 0,
        "log_path": "/workspace/.jobs/bash_1/stdout.log",
        "session_id": SESSION,
        "workspace": {"kind": "user", "id": "u1", "user_id": "u1"},
    }
    body.update(overrides)
    return body


def _service(tmp_path, *, handler=None, active=None, sessions=None, quota=None, catalog=None):
    from types import SimpleNamespace

    sessions = sessions or _FakeSessions()
    active = active or ActiveQueryRegistry()
    handler = handler or _FakeHandler()
    created: list[_FakeQuerySession] = []

    def _create(**kwargs):
        qs = _FakeQuerySession()
        qs.create_kwargs = kwargs
        created.append(qs)
        return qs

    hpc_client = (
        SimpleNamespace(name="mock", app_catalog=catalog, owns_service=lambda s: True)
        if catalog is not None
        else None
    )
    wake = JobWakeService(
        sessions=sessions,
        job_index=HpcJobIndexService(storage_root=str(tmp_path)),
        active_queries=active,
        fanout=_FakeFanout(),
        publisher=StreamPublisher(),
        query_handler=handler,
        create_query_session=_create,
        storage_root=str(tmp_path),
        storage_quota=quota,
        hpc_client=hpc_client,
    )
    return wake, handler, active, sessions, created


class _CountingCatalog:
    def __init__(self) -> None:
        self.n = 0
        self.ok_after = 10**9
        self.error = "size mismatch: got 8 want 99"
        self.retryable = True
        self.unreachable = False

    async def list_apps(self):
        return []

    async def get_app(self, app_id):
        del app_id
        return None

    async def submit_app(self, app, payload, ctx):
        del app, payload, ctx
        raise AssertionError("submit unused")

    async def collect_app(self, pointer):
        from core.hpc.apps import HpcJobOutcome

        self.n += 1
        if self.unreachable:
            raise RuntimeError("hpc client transport error")
        error = "" if self.n >= self.ok_after else self.error
        return HpcJobOutcome(
            job_id=str(pointer.get("job_id") or ""),
            app="gnina",
            state="completed",
            output_dir="/workspace/vs-out",
            artifacts=("poses.sdf",) if not error else (),
            exit_code=0,
            error=error,
            log_path="/workspace/vs-out",
            retryable=self.retryable or not error,
        )


@pytest.mark.asyncio
async def test_callback_defers_while_a_review_holds_the_source(tmp_path) -> None:
    active = ActiveQueryRegistry()
    review_id = "web_review_0123456789ab"

    async def _hang() -> None:
        await asyncio.sleep(3600)

    review_task = asyncio.create_task(_hang())
    active.bind(review_id, task=review_task, cancel_signal=CancelSignal())
    assert active.hold_for_review(SESSION, review_id)
    wake, handler, _, sessions, _created = _service(tmp_path, active=active)
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    result = await wake.handle_completed(_payload())
    assert result["busy"] is True
    assert sessions.saved == [] and handler.calls == []

    review_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await review_task
    active.clear(review_id, task=review_task)
    active.release_review(SESSION, review_id)
    await wake.on_query_finished(SESSION)
    assert sessions.saved[0].metadata["source"] == "job_callback"
    await asyncio.sleep(0)
    assert handler.calls
    running = active.get(SESSION)
    if running is not None:
        running.cancel_signal.cancel()
        running.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await running.task


@pytest.mark.asyncio
async def test_callback_defers_notice_until_agent_is_idle(tmp_path) -> None:
    handler = _FakeHandler()
    active = ActiveQueryRegistry()
    live = _FakeQuerySession()

    async def _hang() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_hang())
    active.bind(SESSION, task=task, cancel_signal=CancelSignal(), query_session=live)
    wake, handler, _, sessions, created = _service(tmp_path, handler=handler, active=active)
    index = wake._job_index  # noqa: SLF001
    now = "2026-08-17T00:00:00+00:00"
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at=now,
        kind="sandbox",
        session_id=SESSION,
    )
    result = await wake.handle_completed(_payload())
    assert result["busy"] is True
    assert handler.calls == []
    assert created == []
    assert sessions.saved == []
    assert live.ingested == []

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    active.clear(SESSION, task=task)
    await wake.on_query_finished(SESSION)
    assert sessions.saved[0].message_type == MessageType.SYSTEM
    assert sessions.saved[0].metadata["source"] == "job_callback"
    assert sessions.saved[0].display_content == ""
    assert "Tell the user the job is done" in sessions.saved[0].content
    await asyncio.sleep(0)
    assert handler.calls
    running = active.get(SESSION)
    if running is not None:
        running.cancel_signal.cancel()
        running.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await running.task


@pytest.mark.asyncio
async def test_wake_builds_assistant_session_for_assistant_thread(tmp_path) -> None:
    """ASST-8: a woken assistant thread keeps the assistant prompt and toolset."""

    class _AssistantSessions(_FakeSessions):
        async def find_by_id(self, session_id):
            return SimpleNamespace(id=session_id, user_id="u1", project_id=None, kind="assistant")

    wake, handler, active, _sessions, created = _service(tmp_path, sessions=_AssistantSessions())
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    result = await wake.handle_completed(_payload())
    assert result["woken"] is True
    assert created[0].create_kwargs["session_kind"] == "assistant"
    assert created[0].create_kwargs["user_id"] == "u1"
    running = active.get(SESSION)
    if running is not None and running.task is not None:
        await running.task
    assert handler.calls


@pytest.mark.asyncio
async def test_user_query_drains_deferred_notices_without_wake(tmp_path) -> None:
    handler = _FakeHandler()
    active = ActiveQueryRegistry()
    live = _FakeQuerySession()

    async def _hang() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_hang())
    active.bind(SESSION, task=task, cancel_signal=CancelSignal(), query_session=live)
    wake, handler, _, sessions, _ = _service(tmp_path, handler=handler, active=active)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    await wake.handle_completed(_payload())
    next_session = _FakeQuerySession()
    await wake.deliver_deferred_for_user_query(SESSION, next_session)
    assert sessions.saved[0].message_type == MessageType.SYSTEM
    assert sessions.saved[0].display_content == ""
    assert next_session.ingested
    assert handler.calls == []
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_user_query_skips_deferred_notice_after_origin_replaced(tmp_path) -> None:
    from core.messages.models import UnifiedMessage

    handler = _FakeHandler()
    active = ActiveQueryRegistry()
    live = _FakeQuerySession()

    async def _hang() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_hang())
    active.bind(SESSION, task=task, cancel_signal=CancelSignal(), query_session=live)
    sessions = _FakeSessions()
    origin = UnifiedMessage(
        id="msg_origin000001",
        session_id=SESSION,
        message_type=MessageType.USER_INPUT,
        content="原来的提示",
        display_content="原来的提示",
    )
    sessions.messages[origin.id] = origin
    wake, handler, _, sessions, _ = _service(
        tmp_path, handler=handler, active=active, sessions=sessions
    )
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
        user_id="u1",
        origin_message_id=origin.id,
        origin_generation=1,
    )
    await wake.handle_completed(_payload())
    origin.metadata = {"superseded": {"generation": 1, "replaced_by": "msg_new00000001", "at": "t"}}
    next_session = _FakeQuerySession()
    await wake.deliver_deferred_for_user_query(SESSION, next_session)
    assert sessions.saved == []
    assert next_session.ingested == []
    assert handler.calls == []
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_callback_wakes_when_idle(tmp_path) -> None:
    handler = _FakeHandler()
    wake, handler, active, sessions, created = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    result = await wake.handle_completed(_payload())
    assert result["woken"] is True
    await asyncio.sleep(0)
    assert handler.calls
    assert handler.calls[0]["persist_user_message"] is False
    assert sessions.saved[0].metadata["source"] == "job_callback"
    assert sessions.saved[0].display_content == ""
    assert created and created[0].restored
    running = active.get(SESSION)
    if running is not None:
        running.cancel_signal.cancel()
        running.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await running.task


@pytest.mark.asyncio
async def test_callback_is_idempotent_and_respects_wake_budget(tmp_path) -> None:
    handler = _FakeHandler()
    wake, handler, _, sessions, _ = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    first = await wake.handle_completed(_payload())
    assert first["woken"] is True
    await asyncio.sleep(0)
    dup = await wake.handle_completed(_payload())
    assert dup.get("duplicate") is True
    wake.reset(SESSION)
    for index_i in range(DEFAULT_MAX_TOTAL_WAKES):
        job_id = f"bash_{index_i + 2}"
        index.record(
            conversation_scope(user_id="u1", session_id=SESSION),
            handle=JobHandle(service="sandbox", job_id=job_id),
            job_name=job_id,
            state=JobState.RUNNING.value,
            submitted_at="2026-08-17T00:00:00+00:00",
            kind="sandbox",
            session_id=SESSION,
        )
        res = await wake.handle_completed(_payload(job_id=job_id))
        assert res.get("woken") is True
        await asyncio.sleep(0)
    extra_id = "bash_overflow"
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id=extra_id),
        job_name=extra_id,
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    overflow = await wake.handle_completed(_payload(job_id=extra_id))
    assert overflow.get("budget_exhausted") is True
    # Hard cap never goes silent: callback + deterministic assistant handoff are persisted.
    assert extra_id in {m.metadata.get("job_id") for m in sessions.saved}
    handoffs = [m for m in sessions.saved if m.message_type == MessageType.ASSISTANT_RESPONSE]
    assert handoffs and extra_id in handoffs[-1].content


@pytest.mark.asyncio
async def test_occupy_during_attachments_defers_wake(tmp_path) -> None:
    handler = _FakeHandler()
    active = ActiveQueryRegistry()
    active.occupy(SESSION, cancel_signal=CancelSignal(), query_session=_FakeQuerySession())
    wake, handler, _, sessions, created = _service(tmp_path, handler=handler, active=active)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    result = await wake.handle_completed(_payload())
    assert result.get("busy") is True
    assert handler.calls == []
    assert created == []
    assert sessions.saved == []


@pytest.mark.asyncio
async def test_concurrent_completions_coalesce_into_one_wake(tmp_path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class _HoldHandler:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def handle_query(self, **kwargs) -> None:
            self.calls.append(kwargs)
            started.set()
            await release.wait()

    handler = _HoldHandler()
    wake, _, active, sessions, _ = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    now = "2026-08-17T00:00:00+00:00"
    for i in range(10):
        job_id = f"bash_burst_{i}"
        index.record(
            conversation_scope(user_id="u1", session_id=SESSION),
            handle=JobHandle(service="sandbox", job_id=job_id),
            job_name=job_id,
            state=JobState.RUNNING.value,
            submitted_at=now,
            kind="sandbox",
            session_id=SESSION,
        )
    results = await asyncio.gather(
        *[wake.handle_completed(_payload(job_id=f"bash_burst_{i}")) for i in range(10)]
    )
    assert sum(1 for item in results if item.get("woken")) == 1
    assert sum(1 for item in results if item.get("busy")) == 9
    await started.wait()
    assert len(handler.calls) == 1
    assert len(sessions.saved) == 10
    assert active.is_running(SESSION)
    running = active.get(SESSION)
    assert running is not None
    assert running.task is not None
    release.set()
    await running.task


@pytest.mark.asyncio
async def test_reconcile_wakes_when_runner_already_completed(tmp_path) -> None:
    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-17T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
        log_path="/workspace/.jobs/bash_1/stdout.log",
    )
    runtime = ScriptedSandboxRuntime()
    runtime.background_jobs["bash_1"] = {
        "job_id": "bash_1",
        "state": "completed",
        "exit_code": 0,
        "log_path": "/workspace/.jobs/bash_1/stdout.log",
    }
    items = [
        {
            "job_id": "bash_1",
            "kind": "sandbox",
            "service": "sandbox",
            "state": "running",
            "reported": False,
            "session_id": SESSION,
            "scope_kind": "user",
            "scope_id": "u1",
            "user_id": "u1",
            "log_path": "/workspace/.jobs/bash_1/stdout.log",
        }
    ]
    out = await wake.reconcile_sandbox_jobs(items, runtime)
    assert out[0]["state"] == "completed"
    await asyncio.sleep(0)
    assert handler.calls
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "bash_1")
    assert record is not None
    assert record.reported is True


@pytest.mark.asyncio
async def test_reconcile_hpc_jobs_wakes_with_collect_error(tmp_path) -> None:
    from core.hpc.apps import HpcJobOutcome

    class _StubCatalog:
        async def list_apps(self):
            return []

        async def get_app(self, app_id):
            del app_id
            return None

        async def submit_app(self, app, payload, ctx):
            del app, payload, ctx
            raise AssertionError("submit unused")

        async def collect_app(self, pointer):
            return HpcJobOutcome(
                job_id=str(pointer.get("job_id") or ""),
                app="vina",
                state="failed",
                output_dir="/workspace/vina-out",
                artifacts=("vina.log",),
                exit_code=1,
                error="PDBQT parsing error: Atom number 13 is missing in this branch.",
                log_path="/workspace/vina-out/vina.log",
            )

    handler = _FakeHandler()
    wake, handler, _, sessions, _ = _service(tmp_path, handler=handler, catalog=_StubCatalog())
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-5"),
        job_name="vina",
        state=JobState.FAILED.value,
        submitted_at="2026-08-27T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="vina",
        output_dir="/workspace/vina-out",
    )
    items = [
        {
            "job_id": "slurm-5",
            "kind": "hpc",
            "service": "mock",
            "state": "failed",
            "reported": False,
            "session_id": SESSION,
            "user_id": "u1",
            "app": "vina",
            "output_dir": "/workspace/vina-out",
        }
    ]
    out = await wake.reconcile_hpc_jobs(items)
    assert out[0]["reported"] is True
    await asyncio.sleep(0)
    assert handler.calls
    notice = handler.calls[0]["content"]
    assert "PDBQT parsing error" in notice
    assert "/workspace/vina-out" in notice
    assert sessions.saved[0].metadata["kind"] == "hpc"


@pytest.mark.asyncio
async def test_watch_hpc_polls_until_terminal_then_wakes(tmp_path) -> None:
    class _PollClient:
        name = "mock"

        def __init__(self) -> None:
            self.n = 0

        async def poll(self, handle):
            del handle
            self.n += 1
            if self.n < 2:
                return JobStatus(state=JobState.RUNNING, message="running")
            return JobStatus(state=JobState.COMPLETED, message="ok")

    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-8"),
        job_name="vina",
        state=JobState.PENDING.value,
        submitted_at="2026-08-27T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="vina",
        output_dir="/workspace/vina-out",
    )
    client = _PollClient()
    await wake._follow_hpc(  # noqa: SLF001
        {
            "job_id": "slurm-8",
            "service": "mock",
            "poll_s": 0.01,
            "session_id": SESSION,
            "user_id": "u1",
            "output_dir": "/workspace/vina-out",
        },
        client,
    )
    await asyncio.sleep(0)
    assert client.n >= 2
    assert handler.calls
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-8")
    assert record is not None
    assert record.reported is True
    assert record.state in {JobState.COMPLETED.value, JobState.FAILED.value}


@pytest.mark.asyncio
async def test_resume_open_jobs_follows_hub_url_after_restart(tmp_path) -> None:
    class _PollClient:
        name = "atlas-compute"
        endpoint = "http://compute:8080"

        def __init__(self) -> None:
            self.n = 0

        def owns_service(self, service: str) -> bool:
            token = (service or "").strip().rstrip("/")
            return not token or token == self.name or token.startswith(("http://", "https://"))

        async def poll(self, handle):
            del handle
            self.n += 1
            if self.n < 2:
                return JobStatus(state=JobState.RUNNING, message="running")
            return JobStatus(state=JobState.COMPLETED, message="ok")

    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="http://192.0.2.42:18080", job_id="slurm-9"),
        job_name="vina",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-27T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="vina",
        output_dir="/workspace/vina-out",
    )
    client = _PollClient()
    assert wake.resume_open_jobs(client, poll_s=0.01) == 1
    assert wake.resume_open_jobs(client, poll_s=0.01) == 0
    for _ in range(80):
        if handler.calls:
            break
        await asyncio.sleep(0.05)
    assert handler.calls
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-9")
    assert record is not None
    assert record.reported is True
    assert record.state in {JobState.COMPLETED.value, JobState.FAILED.value}


@pytest.mark.asyncio
async def test_hpc_callback_collects_then_wakes(tmp_path) -> None:
    from core.hpc.apps import HpcJobOutcome

    class _StubCatalog:
        async def list_apps(self):
            return []

        async def get_app(self, app_id):
            del app_id
            return None

        async def submit_app(self, app, payload, ctx):
            del app, payload, ctx
            raise AssertionError("submit unused")

        async def collect_app(self, pointer):
            assert pointer["job_id"] == "slurm-7"
            return HpcJobOutcome(
                job_id="slurm-7",
                app="vina",
                state="failed",
                output_dir="/workspace/vina-out",
                artifacts=("vina.log",),
                exit_code=1,
                error="PDBQT parsing error: Atom number 13 is missing in this branch.",
                log_path="/workspace/vina-out/vina.log",
            )

    handler = _FakeHandler()
    wake, handler, _, sessions, _ = _service(tmp_path, handler=handler, catalog=_StubCatalog())
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="slurm", job_id="slurm-7"),
        job_name="vina",
        state=JobState.RUNNING.value,
        submitted_at="2026-08-27T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="vina",
        output_dir="/workspace/vina-out",
    )
    result = await wake.handle_completed(
        {
            "job_id": "slurm-7",
            "state": "failed",
            "exit_code": 1,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert result["woken"] is True
    await asyncio.sleep(0)
    assert handler.calls
    notice = handler.calls[0]["content"]
    assert "PDBQT parsing error" in notice
    assert "/workspace/vina-out" in notice
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-7")
    assert record is not None
    assert record.reported is True
    assert record.state == "failed"


@pytest.mark.asyncio
async def test_completed_collect_error_stays_unreported_until_verified(tmp_path) -> None:
    catalog = _CountingCatalog()
    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler, catalog=catalog)
    wake.collect_retry_delays = (0.0, 0.0, 0.0)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-10"),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-09-17T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    result = await wake.handle_completed(
        {
            "job_id": "slurm-10",
            "state": "completed",
            "exit_code": 0,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert result.get("collect_pending") is True
    assert catalog.n == 3
    assert handler.calls == []
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-10")
    assert record is not None
    assert record.reported is False
    assert record.state == "completed"
    assert "size mismatch" in record.message

    items = [
        {
            "job_id": "slurm-10",
            "kind": "hpc",
            "service": "mock",
            "state": "completed",
            "reported": False,
            "session_id": SESSION,
            "user_id": "u1",
            "app": "gnina",
            "output_dir": "/workspace/vs-out",
        }
    ]
    catalog.ok_after = 4
    out = await wake.reconcile_hpc_jobs(items)
    assert catalog.n == 4
    assert out[0]["reported"] is True
    await asyncio.sleep(0)
    assert handler.calls
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-10")
    assert record is not None
    assert record.reported is True
    assert record.state == "completed"


@pytest.mark.asyncio
async def test_job_wakes_when_own_collect_ok_even_if_sibling_running(tmp_path) -> None:
    catalog = _CountingCatalog()
    catalog.ok_after = 1
    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler, catalog=catalog)
    wake.collect_retry_delays = (0.0,)
    index = wake._job_index  # noqa: SLF001
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    index.record(
        scope,
        handle=JobHandle(service="mock", job_id="slurm-ready"),
        job_name="gnina",
        state=JobState.COMPLETED.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    index.record(
        scope,
        handle=JobHandle(service="mock", job_id="slurm-sibling"),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out-2",
    )
    result = await wake.handle_completed(
        {
            "job_id": "slurm-ready",
            "state": "completed",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert result.get("woken") is True
    await asyncio.sleep(0)
    assert handler.calls
    ready = index.get(scope, "slurm-ready")
    sibling = index.get(scope, "slurm-sibling")
    assert ready is not None and ready.reported is True
    assert sibling is not None and sibling.reported is False
    assert sibling.state == JobState.RUNNING.value


@pytest.mark.asyncio
async def test_follow_retries_collect_then_wakes_this_job_only(tmp_path) -> None:
    catalog = _CountingCatalog()
    catalog.ok_after = 4
    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler, catalog=catalog)
    wake.collect_retry_delays = (0.0,)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-11"),
        job_name="gnina",
        state=JobState.PENDING.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-12"),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out-2",
    )

    class _PollClient:
        name = "mock"

        async def poll(self, handle):
            del handle
            return JobStatus(state=JobState.COMPLETED, message="ok")

    await wake._follow_hpc(  # noqa: SLF001
        {
            "job_id": "slurm-11",
            "service": "mock",
            "poll_s": 0.01,
            "session_id": SESSION,
            "user_id": "u1",
            "output_dir": "/workspace/vs-out",
        },
        _PollClient(),
    )
    await asyncio.sleep(0)
    assert handler.calls
    done = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-11")
    other = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-12")
    assert done is not None and done.reported is True
    assert other is not None and other.reported is False
    assert other.state == JobState.RUNNING.value


@pytest.mark.asyncio
async def test_reconcile_skips_job_already_being_followed(tmp_path) -> None:
    catalog = _CountingCatalog()
    wake, _, _, _, _ = _service(tmp_path, catalog=catalog)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-13"),
        job_name="gnina",
        state=JobState.COMPLETED.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    wake._watching.add("slurm-13")  # noqa: SLF001
    out = await wake.reconcile_hpc_jobs(
        [
            {
                "job_id": "slurm-13",
                "kind": "hpc",
                "service": "mock",
                "state": "completed",
                "reported": False,
                "session_id": SESSION,
                "user_id": "u1",
                "app": "gnina",
                "output_dir": "/workspace/vs-out",
            }
        ]
    )
    assert catalog.n == 0
    assert out[0]["reported"] is False


@pytest.mark.asyncio
async def test_follow_retries_after_handle_completed_error(tmp_path) -> None:
    catalog = _CountingCatalog()
    catalog.ok_after = 1
    handler = _FakeHandler()
    wake, handler, _, _, _ = _service(tmp_path, handler=handler, catalog=catalog)
    wake.collect_retry_delays = (0.0,)
    index = wake._job_index  # noqa: SLF001
    index.record(
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-14"),
        job_name="gnina",
        state=JobState.PENDING.value,
        submitted_at="2026-09-20T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    original = wake.handle_completed
    calls = {"n": 0}

    async def _flaky(payload, *, retry_collect=True, give_up=False):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("persist flake")
        return await original(payload, retry_collect=retry_collect, give_up=give_up)

    wake.handle_completed = _flaky  # type: ignore[method-assign]

    class _PollClient:
        name = "mock"

        async def poll(self, handle):
            del handle
            return JobStatus(state=JobState.COMPLETED, message="ok")

    await wake._follow_hpc(  # noqa: SLF001
        {
            "job_id": "slurm-14",
            "service": "mock",
            "poll_s": 0.01,
            "session_id": SESSION,
            "user_id": "u1",
            "output_dir": "/workspace/vs-out",
        },
        _PollClient(),
    )
    await asyncio.sleep(0)
    assert handler.calls
    record = index.get(conversation_scope(user_id="u1", session_id=SESSION), "slurm-14")
    assert record is not None and record.reported is True


class _CompletedPoll:
    name = "mock"

    async def poll(self, handle):
        del handle
        return JobStatus(state=JobState.COMPLETED, message="ok")


def _open_gnina_job(wake, job_id: str) -> dict:
    """Index one running HPC job and return the follow snapshot for it."""
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id=job_id),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-11-12T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
    )
    return {
        "job_id": job_id,
        "service": "mock",
        "poll_s": 0.01,
        "session_id": SESSION,
        "user_id": "u1",
        "output_dir": "/workspace/vs-out",
    }


@pytest.mark.asyncio
async def test_follow_reports_refused_artifacts_without_retrying(tmp_path) -> None:
    """The Hub said no (HTTP 400): asking again changes nothing, so report at once."""
    catalog = _CountingCatalog()
    catalog.error = "3_Ranked/!_Ranked.csv: 产物已不可取 (HTTP 400)"
    catalog.retryable = False
    wake, handler, _, _, _ = _service(tmp_path, catalog=catalog)
    wake.collect_retry_delays = (0.0, 0.0, 0.0)
    snapshot = _open_gnina_job(wake, "slurm-20")

    await asyncio.wait_for(wake._follow_hpc(snapshot, _CompletedPoll()), 5)  # noqa: SLF001
    await asyncio.sleep(0)

    assert catalog.n == 1
    record = wake._job_index.get(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION), "slurm-20"
    )
    assert record is not None and record.reported is True
    assert record.collected is False
    assert record.state == "completed"
    assert "!_Ranked.csv" in record.message
    assert "!_Ranked.csv" in handler.calls[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unreachable", [False, True])
async def test_follow_stops_waiting_for_outputs_and_reports(tmp_path, unreachable) -> None:
    """Outputs that never arrive must not keep the follow alive: report what is missing."""
    catalog = _CountingCatalog()
    catalog.unreachable = unreachable
    wake, handler, _, _, _ = _service(tmp_path, catalog=catalog)
    wake.collect_retry_delays = (0.0,)
    wake.collect_give_up_s = 0.05
    snapshot = _open_gnina_job(wake, "slurm-21")

    await asyncio.wait_for(wake._follow_hpc(snapshot, _CompletedPoll()), 5)  # noqa: SLF001
    await asyncio.sleep(0)

    assert catalog.n >= 2
    settled = catalog.n
    record = wake._job_index.get(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION), "slurm-21"
    )
    assert record is not None and record.reported is True
    assert record.collected is False
    assert record.message
    if not unreachable:
        assert "size mismatch" in record.message
    assert record.message in handler.calls[0]["content"]
    assert "slurm-21" not in wake._watching  # noqa: SLF001
    await asyncio.sleep(0.05)
    assert catalog.n == settled


@pytest.mark.asyncio
async def test_follow_collect_retry_backs_off_to_a_cap(tmp_path, monkeypatch) -> None:
    catalog = _CountingCatalog()
    catalog.ok_after = 6
    waits: list[float] = []
    real_sleep = asyncio.sleep

    async def _record(delay, *args, **kwargs):
        del args, kwargs
        if delay:
            waits.append(delay)
        await real_sleep(0)

    try:
        wake, handler, _, _, _ = _service(tmp_path, catalog=catalog)
        wake.collect_retry_delays = (0.0,)
        wake.collect_backoff_max_s = 40.0
        snapshot = _open_gnina_job(wake, "slurm-22")
        snapshot["poll_s"] = 10.0
        monkeypatch.setattr(asyncio, "sleep", _record)

        await wake._follow_hpc(snapshot, _CompletedPoll())  # noqa: SLF001

        assert waits == [10.0, 20.0, 40.0, 40.0, 40.0]
        assert catalog.n == 6
    finally:
        monkeypatch.undo()
    await asyncio.sleep(0)
    assert handler.calls


@pytest.mark.asyncio
async def test_ensure_follows_starts_unreported_only(tmp_path) -> None:
    wake, _, _, _, _ = _service(tmp_path)
    started = wake.ensure_follows(
        [
            {
                "job_id": "slurm-open",
                "kind": "hpc",
                "service": "mock",
                "state": "completed",
                "reported": False,
                "session_id": SESSION,
                "user_id": "u1",
            },
            {
                "job_id": "slurm-done",
                "kind": "hpc",
                "service": "mock",
                "state": "completed",
                "reported": True,
                "session_id": SESSION,
                "user_id": "u1",
            },
            {
                "job_id": "bash_1",
                "kind": "sandbox",
                "service": "sandbox",
                "state": "running",
                "reported": False,
                "session_id": SESSION,
            },
        ],
        _PollOnlyClient(),
    )
    assert started == 1
    assert "slurm-open" in wake._watching  # noqa: SLF001
    assert "slurm-done" not in wake._watching  # noqa: SLF001
    for task in list(wake._tasks):
        task.cancel()


class _PollOnlyClient:
    name = "mock"

    async def poll(self, handle):
        del handle
        return JobStatus(state=JobState.COMPLETED, message="ok")


class _RecordingQuota:
    def __init__(self) -> None:
        self.dirty: list[tuple[str, str]] = []
        self.recorded: list[tuple[str, str, int]] = []

    async def mark_pointer_dirty(self, kind: str, ident: str) -> None:
        self.dirty.append((kind, ident))

    async def mark_dirty(self, scope) -> None:
        self.dirty.append((scope.kind, scope.id))

    async def record_pointer(self, kind: str, ident: str, delta: int) -> None:
        self.recorded.append((kind, ident, delta))


@pytest.mark.asyncio
async def test_sandbox_job_completion_queues_its_workspace_rescan(tmp_path) -> None:
    """QUOTA-5：后台作业的写入不经过拦截入口，结束后排队重扫作业所在工作区。"""
    quota = _RecordingQuota()
    wake, _, _, _, _ = _service(tmp_path, quota=quota)
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-10-22T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    await wake.handle_completed(_payload(workspace={"kind": "member", "id": "p1/u1"}))
    assert quota.dirty == [("member", "p1/u1")]
    assert quota.recorded == []


@pytest.mark.asyncio
async def test_sandbox_job_rescans_the_account_row_only_when_it_names_data(tmp_path) -> None:
    quota = _RecordingQuota()
    wake, _, _, _, _ = _service(tmp_path, quota=quota)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-10-22T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
        output_dir="/workspace",
        input={"command": "ls /workspace"},
    )
    workspace = {"kind": "member", "id": "p1/u1", "user_id": "u1"}
    await wake.handle_completed(_payload(workspace=workspace))
    assert quota.dirty == [("member", "p1/u1")]

    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="sandbox", job_id="bash_2"),
        job_name="bash_2",
        state=JobState.RUNNING.value,
        submitted_at="2026-10-22T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
        output_dir="/data",
        input={"command": "cp /workspace/a.csv /data/a.csv"},
    )
    quota.dirty.clear()
    await wake.handle_completed(_payload(job_id="bash_2", workspace=workspace))
    assert quota.dirty == [("member", "p1/u1"), ("user", "u1")]


class _SizedCatalog(_CountingCatalog):
    async def collect_app(self, pointer):
        from core.hpc.apps import HpcJobOutcome

        self.n += 1
        return HpcJobOutcome(
            job_id=str(pointer.get("job_id") or ""),
            app="gnina",
            state="completed",
            output_dir="/workspace/vs-out",
            artifacts=("poses.sdf",),
            exit_code=0,
            log_path="/workspace/vs-out",
            bytes_written=123,
        )


@pytest.mark.asyncio
async def test_hpc_collect_records_pulled_bytes_on_the_job_workspace(tmp_path) -> None:
    """QUOTA-5：HPC 拉回按插件返回的 ``bytes_written`` 精确记账，不排队重扫。"""
    quota = _RecordingQuota()
    wake, _, _, _, _ = _service(tmp_path, quota=quota, catalog=_SizedCatalog())
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-77"),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-10-22T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/vs-out",
        workspace_kind="member",
        workspace_id="p1/u1",
    )
    await wake.handle_completed(
        {
            "job_id": "slurm-77",
            "state": "completed",
            "exit_code": 0,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert quota.recorded == [("member", "p1/u1", 123)]
    assert quota.dirty == []


@pytest.mark.asyncio
async def test_hpc_collect_books_data_output_on_the_account_row(tmp_path) -> None:
    quota = _RecordingQuota()
    wake, _, _, _, _ = _service(tmp_path, quota=quota, catalog=_SizedCatalog())
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="mock", job_id="slurm-77"),
        job_name="gnina",
        state=JobState.RUNNING.value,
        submitted_at="2026-10-22T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/data/vs-out",
        workspace_kind="member",
        workspace_id="p1/u1",
    )
    await wake.handle_completed(
        {
            "job_id": "slurm-77",
            "state": "completed",
            "exit_code": 0,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert quota.recorded == [("user", "u1", 123)]
    assert quota.dirty == []


@pytest.mark.asyncio
async def test_personal_job_wake_rechecks_project_membership_and_occupancy(tmp_path) -> None:
    from types import SimpleNamespace

    claimed: list[tuple[str, str]] = []
    membership = {"allowed": False}

    class _ProjectSessions(_FakeSessions):
        async def find_by_id(self, session_id):
            del session_id
            return SimpleNamespace(user_id="owner", project_id="proj-1")

    async def claim_personal_job(session_id: str, job_id: str) -> tuple[str, str] | None:
        claimed.append((session_id, job_id))
        return ("member-a", "personal:gpt-6.2-astra")

    async def can_access_project(project_id: str, user_id: str) -> bool:
        assert project_id == "proj-1"
        if user_id == "owner":
            return True
        assert user_id == "member-a"
        return membership["allowed"]

    handler = _FakeHandler()
    active = ActiveQueryRegistry()
    wake = JobWakeService(
        sessions=_ProjectSessions(),
        job_index=HpcJobIndexService(storage_root=str(tmp_path)),
        active_queries=active,
        fanout=_FakeFanout(),
        publisher=StreamPublisher(),
        query_handler=handler,
        create_query_session=lambda **_: _FakeQuerySession(),
        storage_root=str(tmp_path),
        claim_personal_job=claim_personal_job,
        can_access_project=can_access_project,
    )
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_1"),
        job_name="bash_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-11-21T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    denied = await wake.handle_completed(_payload())
    assert denied == {"ok": True, "woken": False}
    assert claimed == [(SESSION, "bash_1")]
    assert handler.calls == []

    # When occupancy is stolen during session lookup, claim_personal_job is never consumed.
    claimed.clear()

    class _StealingSessions(_ProjectSessions):
        async def find_by_id(self, session_id):
            active.clear(session_id)
            return await super().find_by_id(session_id)

    wake._sessions = _StealingSessions()  # noqa: SLF001
    wake._job_index.record(  # noqa: SLF001
        conversation_scope(user_id="u1", session_id=SESSION),
        handle=JobHandle(service="sandbox", job_id="bash_2"),
        job_name="bash_2",
        state=JobState.RUNNING.value,
        submitted_at="2026-11-21T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
    )
    stolen = await wake.handle_completed(_payload(job_id="bash_2"))
    assert stolen == {"ok": True, "woken": False, "stolen": True}
    assert claimed == []


@pytest.mark.asyncio
async def test_ensure_follows_skips_collected_jobs_preventing_polling_storm(tmp_path) -> None:
    """Already-collected jobs waiting in coalesce/busy state must NOT re-spawn _follow_hpc."""
    wake, _, _, _, _ = _service(tmp_path)
    started = wake.ensure_follows(
        [
            {
                "job_id": "gpu-collected",
                "kind": "hpc",
                "service": "mock",
                "state": "completed",
                "collected": True,
                "reported": False,
                "session_id": SESSION,
                "user_id": "u1",
            },
            {
                "job_id": "cpu-running",
                "kind": "hpc",
                "service": "mock",
                "state": "running",
                "collected": False,
                "reported": False,
                "session_id": SESSION,
                "user_id": "u1",
            },
        ],
        _PollOnlyClient(),
    )
    assert started == 1
    assert "gpu-collected" not in wake._watching  # noqa: SLF001
    assert "cpu-running" in wake._watching  # noqa: SLF001
    for task in list(wake._tasks):
        task.cancel()


@pytest.mark.asyncio
async def test_handle_completed_short_circuits_already_collected_without_recollect(
    tmp_path,
) -> None:
    """Calling handle_completed on a collected=True, reported=False job skips collect & WS event."""
    catalog = _CountingCatalog()
    catalog.ok_after = 1
    active = ActiveQueryRegistry()
    active.claim(SESSION, cancel_signal=CancelSignal())
    wake, handler, _, _, _ = _service(tmp_path, active=active, catalog=catalog)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="gpu-1"),
        job_name="ESMFold2",
        state=JobState.COMPLETED.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="ESMFold2",
        output_dir="/workspace/jobs/esm",
        collected=True,
        reported=False,
    )
    res = await wake.handle_completed(
        {
            "job_id": "gpu-1",
            "state": "completed",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert res == {"ok": True, "woken": False, "busy": True}
    assert catalog.n == 0
    assert wake._fanout.published == []  # noqa: SLF001
    assert handler.calls == []


@pytest.mark.asyncio
async def test_slow_collect_cannot_clobber_concurrent_reported_true(tmp_path) -> None:
    """If a job is marked reported=True mid-collect (cancel or sibling delivery), never regress."""
    collect_entered = asyncio.Event()
    release_collect = asyncio.Event()

    class _SlowCatalog(_CountingCatalog):
        async def collect_app(self, pointer):
            collect_entered.set()
            await release_collect.wait()
            return await super().collect_app(pointer)

    catalog = _SlowCatalog()
    catalog.ok_after = 1
    wake, handler, _, sessions, _ = _service(tmp_path, catalog=catalog)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="gpu-race"),
        job_name="ESMFold2",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="ESMFold2",
        output_dir="/workspace/jobs/esm",
    )

    task = asyncio.create_task(
        wake.handle_completed(
            {
                "job_id": "gpu-race",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
    )
    await collect_entered.wait()
    # Concurrent manual cancel or sibling wake marks the job reported=True while collect is running.
    wake._job_index.update(  # noqa: SLF001
        scope,
        "gpu-race",
        state=JobState.CANCELLED.value,
        collected=True,
        reported=True,
    )
    release_collect.set()
    res = await task
    assert res == {"ok": True, "duplicate": True}
    rec = wake._job_index.get(scope, "gpu-race")  # noqa: SLF001
    assert rec is not None
    assert rec.reported is True
    assert rec.state == JobState.CANCELLED.value
    assert sessions.saved == []
    assert handler.calls == []


@pytest.mark.asyncio
async def test_already_persisted_callback_never_starts_duplicate_llm_wake(tmp_path) -> None:
    """When _persist_pending skips already-persisted job_ids, turns.start() must NOT fire."""
    from core.messages.models import JOB_CALLBACK_SOURCE, UnifiedMessage

    existing_cb = UnifiedMessage(
        session_id=SESSION,
        message_type=MessageType.SYSTEM,
        content="already persisted",
        display_content="",
        metadata={"source": JOB_CALLBACK_SOURCE, "job_id": "hpc-dup"},
        message_index=1,
    )

    class _SessionsWithHistory(_FakeSessions):
        async def get_messages(self, session_id, limit=50):
            del session_id, limit
            return [existing_cb]

    sessions = _SessionsWithHistory()
    wake, handler, active, _, _ = _service(tmp_path, sessions=sessions)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="hpc-dup"),
        job_name="ESMFold2",
        state=JobState.COMPLETED.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        collected=True,
        reported=False,
    )
    res = await wake._try_deliver_session(SESSION, flush_now=True)  # noqa: SLF001
    await asyncio.sleep(0)
    assert res == {"ok": True, "woken": False}
    assert sessions.saved == []
    assert handler.calls == []
    assert not active.is_running(SESSION)
    rec = wake._job_index.get(scope, "hpc-dup")  # noqa: SLF001
    assert rec is not None and rec.reported is True


@pytest.mark.asyncio
async def test_redis_delivery_guard_retries_on_distributed_lock_contention(tmp_path) -> None:
    """Redis-mode _session_delivery_guard retries DistributedLockError instead of crashing."""
    from core.distributed.coordinator import DistributedLockError

    class _ContendedDistributed:
        mode = "redis"

        def __init__(self) -> None:
            self.attempts = 0

        @contextlib.asynccontextmanager
        async def lock(self, key: str, ttl: float = 30.0):
            del ttl
            self.attempts += 1
            if self.attempts < 2:
                raise DistributedLockError(key)
            yield

    wake, handler, _, sessions, _ = _service(tmp_path)
    dist = _ContendedDistributed()
    wake.set_distributed(dist)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="sandbox", job_id="bash_redis"),
        job_name="bash_redis",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="sandbox",
        session_id=SESSION,
        user_id="u1",
    )
    res = await wake.handle_completed(_payload(job_id="bash_redis"))
    await asyncio.sleep(0)
    assert res == {"ok": True, "woken": True}
    assert dist.attempts >= 2
    assert len(sessions.saved) == 1
    assert len(handler.calls) == 1


@pytest.mark.asyncio
async def test_handle_completed_forwards_log_path_and_preserves_outcome_message(tmp_path) -> None:
    """collect_app receives record.log_path and its non-error message (.url note) survives."""
    from core.hpc.apps import HpcJobOutcome

    seen_pointers: list[dict] = []

    class _NoteCatalog(_CountingCatalog):
        async def collect_app(self, pointer):
            seen_pointers.append(dict(pointer))
            return HpcJobOutcome(
                job_id=str(pointer["job_id"]),
                app="gromacs",
                state="completed",
                output_dir="/workspace/gmx",
                artifacts=("md.xtc.url",),
                exit_code=0,
                log_path="/workspace/gmx/job.log",
                message="大文件（>2 GiB 或轨迹）未写入工作区，下载链接见 md.xtc.url",
            )

    wake, handler, _, sessions, _ = _service(tmp_path, catalog=_NoteCatalog())
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="gmx-1"),
        job_name="GROMACS",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gromacs",
        output_dir="/workspace/gmx",
        log_path="/workspace/gmx/job.log",
    )
    res = await wake.handle_completed(
        {
            "job_id": "gmx-1",
            "state": "completed",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    await asyncio.sleep(0)
    assert res == {"ok": True, "woken": True}
    assert seen_pointers[0]["log_path"] == "/workspace/gmx/job.log"
    rec = wake._job_index.get(scope, "gmx-1")  # noqa: SLF001
    assert rec is not None and "md.xtc.url" in rec.message
    assert "md.xtc.url" in sessions.saved[0].content
    assert handler.calls


@pytest.mark.asyncio
async def test_follow_until_terminal_stops_on_non_retryable_hpc_error() -> None:
    """follow_until_terminal exits cleanly on non-retryable HpcError instead of spinning forever."""
    from core.hpc.follow import follow_until_terminal
    from core.providers.hpc import HpcError

    class _AuthFailClient:
        name = "mock"

        def __init__(self) -> None:
            self.calls = 0

        async def poll(self, handle):
            del handle
            self.calls += 1
            raise HpcError("auth_failed", "token revoked", retryable=False)

    client = _AuthFailClient()
    status = await follow_until_terminal(
        client,
        JobHandle(service="mock", job_id="dead-1"),
        poll_s=0.01,
    )
    assert status.state is JobState.FAILED
    assert "token revoked" in status.message
    assert client.calls == 1


@pytest.mark.asyncio
async def test_hpc_cancel_tool_marks_reported_preventing_spurious_wake(tmp_path) -> None:
    """Agent-invoked hpc_cancel marks collected=True, reported=True before cancelling."""
    from core.tools.base import ToolExecutionContext
    from core.tools.builtin.hpc_tools import HpcCancelTool
    from core.tools.paths import user_scope

    class _CancelClient:
        name = "mock"

        async def cancel(self, handle):
            del handle

        async def poll(self, handle):
            del handle
            return JobStatus(state=JobState.CANCELLED, message="cancelled")

    index = HpcJobIndexService(storage_root=str(tmp_path))
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    index.record(
        scope,
        handle=JobHandle(service="mock", job_id="job-c1"),
        job_name="RNAfold",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
    )
    ctx = ToolExecutionContext(
        session_id=SESSION,
        user_id="u1",
        username="u1",
        connection_id="conn-1",
        container_name="sandbox-1",
        registry=SimpleNamespace(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        ports={"hpc_client": _CancelClient(), "hpc_job_index": index},
    )
    outputs = [out async for out in HpcCancelTool().call({"job_id": "job-c1"}, ctx)]
    assert len(outputs) == 1
    assert not outputs[0].is_error
    rec = index.get(scope, "job-c1")
    assert rec is not None
    assert rec.state == JobState.CANCELLED.value
    assert rec.collected is True
    assert rec.reported is True


@pytest.mark.asyncio
async def test_hpc_batch_poller_multiplexes_poll_batch_and_skips_panel_repoll(tmp_path) -> None:
    """HpcBatchPoller polls N jobs in 1 poll_batch call, flushes via update_many, and guards panel."""
    import time

    from core.hpc.batch_poller import HpcBatchPoller
    from core.providers.hpc import QueueInfo

    class _BatchClient:
        name = "hub"

        def __init__(self) -> None:
            self.batch_calls: list[list[str]] = []
            self.single_calls: list[str] = []
            self.states: dict[str, JobState] = {f"j{i}": JobState.PENDING for i in range(4)}

        async def poll(self, handle: JobHandle) -> JobStatus:
            self.single_calls.append(handle.job_id)
            return JobStatus(state=self.states[handle.job_id])

        async def poll_batch(self, handles: list[JobHandle]) -> dict[str, JobStatus]:
            ids = sorted(h.job_id for h in handles)
            self.batch_calls.append(ids)
            return {
                h.job_id: JobStatus(
                    state=self.states[h.job_id],
                    queue=(
                        QueueInfo(position=1) if self.states[h.job_id] is JobState.PENDING else None
                    ),
                )
                for h in handles
            }

    client = _BatchClient()
    index = HpcJobIndexService(storage_root=str(tmp_path))
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(4):
        index.record(
            scope,
            handle=JobHandle(service="hub", job_id=f"j{i}"),
            job_name=f"job-{i}",
            state=JobState.PENDING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
        )

    status_batches: list[list[str]] = []
    terminal_seen: list[str] = []
    done_event = asyncio.Event()

    async def on_status_batch(updates: list[tuple[str, JobStatus]]) -> None:
        status_batches.append(sorted(jid for jid, _ in updates))
        index.update_many(scope, {jid: {"state": st.state.value} for jid, st in updates})

    async def on_terminal(job_id: str, status: JobStatus) -> None:
        del status
        terminal_seen.append(job_id)
        if len(terminal_seen) == 2:
            done_event.set()

    poller = HpcBatchPoller(on_status_batch=on_status_batch, on_terminal=on_terminal)
    try:
        for i in range(4):
            assert poller.register(
                f"j{i}",
                handle=JobHandle(service="hub", job_id=f"j{i}"),
                client=client,  # type: ignore[arg-type]
                poll_s=0.5,
                initial_state=JobState.PENDING.value,
            )
        # Wait for first multiplexed tick.
        for _ in range(50):
            if client.batch_calls:
                break
            await asyncio.sleep(0.01)
        assert len(client.batch_calls) == 1
        assert client.batch_calls[0] == ["j0", "j1", "j2", "j3"]
        assert client.single_calls == []

        # Freshly watched jobs must skip redundant Hub polling on panel list_refreshed().
        fresh = poller.freshly_watched_ids()
        assert fresh == {"j0", "j1", "j2", "j3"}
        await index.list_refreshed(scope, client, skip_job_ids=fresh)  # type: ignore[arg-type]
        assert len(client.batch_calls) == 1
        assert client.single_calls == []

        # Transition 2 jobs to COMPLETED -> dispatched via on_terminal & removed from poller.
        client.states["j0"] = JobState.COMPLETED
        client.states["j2"] = JobState.COMPLETED
        # Stagger next_poll_at across j0..j3 within the phase-align sweep window -> still ONE batch!
        now_m = time.monotonic()
        for idx, entry in enumerate(poller._entries.values()):  # noqa: SLF001
            entry.next_poll_at = now_m + idx * 0.05
        poller._wake.set()  # noqa: SLF001
        await asyncio.wait_for(done_event.wait(), timeout=2.0)
        assert sorted(terminal_seen) == ["j0", "j2"]
        assert poller.watched_ids() == {"j1", "j3"}
        assert len(client.batch_calls) == 2
        assert client.batch_calls[1] == ["j0", "j1", "j2", "j3"]
        assert client.single_calls == []
    finally:
        await poller.aclose()


@pytest.mark.asyncio
async def test_barrier_wake_holds_siblings_and_wakes_once_with_compact_summary(tmp_path) -> None:
    """wake_policy='barrier' collects silently and wakes ONCE with 1 consolidated DB callback."""
    wake, handler, _, sessions, _ = _service(tmp_path)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(5):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"af3_{i}"),
            job_name=f"AF3 #{i + 1}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            output_dir=f"/workspace/af3/item_{i + 1:03d}",
            batch_id="batch_af3",
            wake_policy="barrier",
        )

    for i in range(4):
        res = await wake.handle_completed(
            {
                "job_id": f"af3_{i}",
                "state": "completed",
                "exit_code": 0,
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        assert res == {"ok": True, "woken": False, "barrier_waiting": True}
    assert handler.calls == []
    assert sessions.saved == []

    # 5th and final job releases the barrier -> ONE wake, ONE consolidated DB message.
    res_last = await wake.handle_completed(
        {
            "job_id": "af3_4",
            "state": "completed",
            "exit_code": 0,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    await asyncio.sleep(0)
    assert res_last == {"ok": True, "woken": True}
    assert len(handler.calls) == 1
    assert "Batch `batch_af3` has FINISHED (5 job(s): completed=5)" in handler.calls[0]["content"]
    assert len(sessions.saved) == 1
    assert sessions.saved[0].metadata.get("batch_id") == "batch_af3"
    assert sorted(sessions.saved[0].metadata.get("job_ids") or []) == [f"af3_{i}" for i in range(5)]
    for i in range(5):
        rec = wake._job_index.get(scope, f"af3_{i}")  # noqa: SLF001
        assert rec is not None and rec.reported is True


@pytest.mark.asyncio
async def test_barrier_fail_fast_wakes_once_early_and_suppresses_follow_up_spam(tmp_path) -> None:
    """First 3 consecutive failures in a barrier batch trigger 1 fail-fast alert; 4th holds."""
    wake, handler, _, _, _ = _service(tmp_path)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(6):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"ff_{i}"),
            job_name=f"Boltz #{i + 1}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            batch_id="batch_ff",
            wake_policy="barrier",
        )

    for i in range(2):
        r = await wake.handle_completed(
            {
                "job_id": f"ff_{i}",
                "state": "failed",
                "exit_code": 1,
                "message": "bad FASTA",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        assert r == {"ok": True, "woken": False, "barrier_waiting": True}
    assert handler.calls == []

    # 3rd failure with 0 successes -> fires FAIL-FAST ALERT once.
    r3 = await wake.handle_completed(
        {
            "job_id": "ff_2",
            "state": "failed",
            "exit_code": 1,
            "message": "bad FASTA",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    await asyncio.sleep(0)
    assert r3 == {"ok": True, "woken": True}
    assert len(handler.calls) == 1
    assert "FAIL-FAST ALERT" in handler.calls[0]["content"]

    # 4th failure while ff_4 and ff_5 still running -> held quietly (no spam!).
    r4 = await wake.handle_completed(
        {
            "job_id": "ff_3",
            "state": "failed",
            "exit_code": 1,
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert r4 == {"ok": True, "woken": False, "barrier_waiting": True}
    assert len(handler.calls) == 1

    # Cancelling ff_4 and ff_5 (marking reported=True) + nudge_session releases ff_3!
    wake._job_index.update_many(  # noqa: SLF001
        scope,
        {
            "ff_4": {"state": "cancelled", "collected": True, "reported": True},
            "ff_5": {"state": "cancelled", "collected": True, "reported": True},
        },
    )
    wake.nudge_session(SESSION)
    for _ in range(30):
        if len(handler.calls) >= 2:
            break
        await asyncio.sleep(0.01)
    assert len(handler.calls) == 2
    assert "ff_3" in handler.calls[1]["content"]


@pytest.mark.asyncio
async def test_each_mode_final_drain_barrier_guarantees_zero_missed_jobs(tmp_path) -> None:
    """Final wake slot (max_total_wakes - 1) waits for remaining open jobs so ZERO jobs stall."""
    wake, handler, _, sessions, _ = _service(tmp_path)
    wake._max_total_wakes = 4  # noqa: SLF001
    wake._max_chain_depth = 5  # noqa: SLF001
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(7):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"each_{i}"),
            job_name=f"each_{i}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            wake_policy="each",
        )

    # First 3 staggered jobs wake normally (wakes 1, 2, 3).
    for i in range(3):
        r = await wake.handle_completed(
            {
                "job_id": f"each_{i}",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        await asyncio.sleep(0)
        assert r == {"ok": True, "woken": True}
    assert len(handler.calls) == 3

    # Jobs 3, 4, 5 hit wakes_since_user == 3 (max_total_wakes - 1) while each_6 is open -> hold!
    for i in (3, 4, 5):
        r = await wake.handle_completed(
            {
                "job_id": f"each_{i}",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        assert r == {"ok": True, "woken": False, "drain_barrier": True}
    assert len(handler.calls) == 3

    # Final open job (each_6) finishes -> 4th and final wake delivers ALL of each_3..each_6!
    r_final = await wake.handle_completed(
        {
            "job_id": "each_6",
            "state": "completed",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    await asyncio.sleep(0)
    assert r_final == {"ok": True, "woken": True}
    assert len(handler.calls) == 4
    final_prompt = handler.calls[-1]["content"]
    for jid in ("each_3", "each_4", "each_5", "each_6"):
        assert jid in final_prompt
    assert "final automatic wake" in final_prompt.lower()
    assert {m.metadata.get("job_id") for m in sessions.saved} == {f"each_{i}" for i in range(7)}


@pytest.mark.asyncio
async def test_hpc_submit_batch_items_uses_barrier_and_stops_on_quota_exceeded(tmp_path) -> None:
    """hpc_submit batch_items submits under shared batch_id+barrier and stops on quota_exceeded."""
    from core.hpc.apps import HpcApp, HpcJobAccepted
    from core.providers.hpc import HpcError
    from core.tools.base import ToolExecutionContext
    from core.tools.builtin.hpc_tools import HpcSubmitTool
    from core.tools.paths import user_scope

    class _QuotaCatalog:
        def __init__(self) -> None:
            self.submitted_payloads: list[dict] = []

        async def list_apps(self):
            return (HpcApp(id="AlphaFold3", name="AlphaFold 3"),)

        async def get_app(self, app_id: str):
            return HpcApp(id="AlphaFold3", name="AlphaFold 3") if app_id == "AlphaFold3" else None

        async def submit_app(self, app, payload, ctx):
            del app, ctx
            if len(self.submitted_payloads) >= 3:
                raise HpcError("quota_exceeded", "user queued job cap reached", retryable=False)
            idx = len(self.submitted_payloads) + 1
            self.submitted_payloads.append(dict(payload))
            return HpcJobAccepted(
                job_id=f"af3-job-{idx}",
                service="hub",
                app="AlphaFold3",
                state=JobState.PENDING.value,
                output_dir=str(payload.get("output_dir") or "/workspace"),
                log_path=f"{payload.get('output_dir') or '/workspace'}/job.log",
            )

    class _QuotaClient:
        name = "hub"

        def __init__(self) -> None:
            self.app_catalog = _QuotaCatalog()

    client = _QuotaClient()
    index = HpcJobIndexService(storage_root=str(tmp_path))
    watched: list[dict] = []

    ctx = ToolExecutionContext(
        session_id=SESSION,
        user_id="u1",
        username="u1",
        connection_id="conn-1",
        container_name="sandbox-1",
        registry=SimpleNamespace(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        ports={
            "hpc_client": client,
            "hpc_job_index": index,
            "hpc_job_watch": lambda accepted, _ctx: watched.append(dict(accepted)),
        },
    )
    items = [{"input": {"sequence": f"/workspace/seq_{i}.fasta"}} for i in range(6)]
    outputs = [
        out
        async for out in HpcSubmitTool(client=client).call(  # type: ignore[arg-type]
            {"app": "AlphaFold3", "workdir": "/workspace/af3_batch", "batch_items": items},
            ctx,
        )
    ]
    assert len(outputs) == 1
    out = outputs[0]
    assert not out.is_error
    extra = out.extra_data or {}
    assert extra["wake_policy"] == "barrier"
    assert str(extra["batch_id"]).startswith("batch_")
    assert len(extra["submitted"]) == 3
    assert len(extra["failed"]) == 3
    assert len(watched) == 3

    scope = conversation_scope(user_id="u1", session_id=SESSION)
    records = index.list(scope)
    assert len(records) == 3
    assert all(r.batch_id == extra["batch_id"] for r in records)
    assert all(r.wake_policy == "barrier" for r in records)
    assert all(r.output_dir.startswith("/workspace/af3_batch/item_") for r in records)


@pytest.mark.asyncio
async def test_barrier_straggler_stall_flush_wakes_partial_progress_and_never_hangs(
    tmp_path,
) -> None:
    """If 1 straggler stalls in a barrier batch, stall timeout flushes completed results once."""
    wake, handler, _, sessions, _ = _service(tmp_path)
    wake._barrier_stall_seconds = 0.05  # noqa: SLF001
    wake._barrier_max_hold_seconds = 0.2  # noqa: SLF001
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(4):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"strag_{i}"),
            job_name=f"AF3 #{i + 1}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            batch_id="batch_strag",
            wake_policy="barrier",
        )

    try:
        for i in range(3):
            res = await wake.handle_completed(
                {
                    "job_id": f"strag_{i}",
                    "state": "completed",
                    "exit_code": 0,
                    "kind": "hpc",
                    "session_id": SESSION,
                    "user_id": "u1",
                }
            )
            assert res == {"ok": True, "woken": False, "barrier_waiting": True}
        assert handler.calls == []

        # Wait past stall timeout -> partial progress wake fires ONCE naming strag_3!
        for _ in range(30):
            if handler.calls:
                break
            await asyncio.sleep(0.01)
        assert len(handler.calls) == 1
        partial = handler.calls[0]["content"]
        assert "PARTIAL PROGRESS UPDATE" in partial
        assert "strag_0" in partial and "strag_1" in partial and "strag_2" in partial
        assert "strag_3" in partial and "state=running" in partial
        for i in range(3):
            rec = wake._job_index.get(scope, f"strag_{i}")  # noqa: SLF001
            assert rec is not None and rec.reported is True

        # Wait past another stall interval -> ZERO spam wakes!
        await asyncio.sleep(0.08)
        assert len(handler.calls) == 1

        # Straggler finally finishes -> final wake delivers strag_3 cleanly.
        r_last = await wake.handle_completed(
            {
                "job_id": "strag_3",
                "state": "completed",
                "exit_code": 0,
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        await asyncio.sleep(0)
        assert r_last == {"ok": True, "woken": True}
        assert len(handler.calls) == 2
        assert "strag_3" in handler.calls[1]["content"]
        assert "PARTIAL PROGRESS UPDATE" not in handler.calls[1]["content"]
        assert len(sessions.saved) == 2
    finally:
        await wake.aclose()


@pytest.mark.asyncio
async def test_drain_barrier_stall_flush_and_user_speaks_escape_hatch(tmp_path) -> None:
    """Both drain_barrier stragglers and user-speaks during a held barrier never hide results."""
    # Part A: drain_barrier straggler flush in 'each' mode
    wake, handler, _, _, _ = _service(tmp_path)
    wake._max_total_wakes = 2  # noqa: SLF001
    wake._barrier_stall_seconds = 0.05  # noqa: SLF001
    wake._barrier_max_hold_seconds = 0.2  # noqa: SLF001
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(3):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"dstrag_{i}"),
            job_name=f"dstrag_{i}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            wake_policy="each",
        )
    try:
        r0 = await wake.handle_completed(
            {
                "job_id": "dstrag_0",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        await asyncio.sleep(0)
        assert r0 == {"ok": True, "woken": True}
        r1 = await wake.handle_completed(
            {
                "job_id": "dstrag_1",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        assert r1 == {"ok": True, "woken": False, "drain_barrier": True}
        for _ in range(30):
            if len(handler.calls) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(handler.calls) == 2
        assert "PARTIAL PROGRESS UPDATE" in handler.calls[1]["content"]
        assert "dstrag_1" in handler.calls[1]["content"]
        assert "dstrag_2" in handler.calls[1]["content"]
    finally:
        await wake.aclose()

    # Part B: User speaks while 3 of 4 barrier jobs finished -> immediately folds into context!
    wake2, handler2, _, _, _ = _service(tmp_path / "b")
    scope2 = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(4):
        wake2._job_index.record(  # noqa: SLF001
            scope2,
            handle=JobHandle(service="mock", job_id=f"ub_{i}"),
            job_name=f"ub_{i}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            batch_id="batch_user_escape",
            wake_policy="barrier",
        )
    try:
        for i in range(3):
            res = await wake2.handle_completed(
                {
                    "job_id": f"ub_{i}",
                    "state": "completed",
                    "kind": "hpc",
                    "session_id": SESSION,
                    "user_id": "u1",
                }
            )
            assert res == {"ok": True, "woken": False, "barrier_waiting": True}

        qs = _FakeQuerySession()
        await wake2.deliver_deferred_for_user_query(SESSION, qs)
        assert handler2.calls == []  # User's own turn handles it; no extra auto-wake!
        assert len(qs.ingested) == 1
        assert "PARTIAL PROGRESS UPDATE" in qs.ingested[0].content
        assert "ub_3" in qs.ingested[0].content
        for i in range(3):
            rec = wake2._job_index.get(scope2, f"ub_{i}")  # noqa: SLF001
            assert rec is not None and rec.reported is True
        assert SESSION not in wake2._stall_tasks  # noqa: SLF001
    finally:
        await wake2.aclose()


@pytest.mark.asyncio
async def test_collect_retry_drops_stale_raw_job_bounds_concurrency_and_serializes_same_job(
    tmp_path,
) -> None:
    """_on_hpc_terminal drops stale _raw_job on retry, caps parallel collects, and locks per-job."""
    from core.hpc.apps import HpcJobOutcome

    seen_raw_hints: list[bool] = []
    in_flight = 0
    peak_in_flight = 0

    class _AuditCatalog(_CountingCatalog):
        async def collect_app(self, pointer):
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            try:
                jid = str(pointer["job_id"])
                if jid == "retry_raw":
                    seen_raw_hints.append("_raw_job" in pointer)
                    if len(seen_raw_hints) == 1:
                        return HpcJobOutcome(
                            job_id=jid,
                            app="gnina",
                            state="completed",
                            output_dir="/workspace/out",
                            artifacts=(),
                            error="HTTP 403 (external presigned URL expired)",
                            retryable=True,
                        )
                else:
                    await asyncio.sleep(0.03)
                return HpcJobOutcome(
                    job_id=jid,
                    app="gnina",
                    state="completed",
                    output_dir="/workspace/out",
                    artifacts=("ok.txt",),
                    exit_code=0,
                    error="",
                )
            finally:
                in_flight -= 1

    wake, _, _, _, _ = _service(tmp_path, catalog=_AuditCatalog())
    wake._collect_sem = asyncio.Semaphore(2)  # noqa: SLF001
    wake.collect_retry_delays = (0.0,)
    scope = conversation_scope(user_id="u1", session_id=SESSION)

    # 1) _on_hpc_terminal drops _raw_job after first attempt so retry fetches fresh URLs!
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="retry_raw"),
        job_name="retry_raw",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        app="gnina",
        output_dir="/workspace/out",
    )
    wake._hpc_snapshots["retry_raw"] = {  # noqa: SLF001
        "job_id": "retry_raw",
        "service": "mock",
        "poll_s": 0.01,
        "session_id": SESSION,
        "user_id": "u1",
        "output_dir": "/workspace/out",
    }
    await wake._on_hpc_terminal(  # noqa: SLF001
        "retry_raw",
        JobStatus(
            state=JobState.COMPLETED,
            raw={"job_id": "retry_raw", "artifacts": [{"name": "ok.txt", "url": "stale"}]},
        ),
    )
    assert seen_raw_hints == [True, False]

    # 2) Same-job concurrent handle_completed collects ONCE; 6 parallel jobs cap at <=2 in flight!
    for i in range(6):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"par_{i}"),
            job_name=f"par_{i}",
            state=JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            app="gnina",
            output_dir=f"/workspace/par_{i}",
            batch_id="batch_cap",
            wake_policy="barrier",
        )
    calls = [
        wake.handle_completed(
            {
                "job_id": f"par_{i}",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
        for i in range(6)
    ]
    # Add a duplicate racing handle_completed for par_0 to verify per-job collect serialization.
    calls.append(
        wake.handle_completed(
            {
                "job_id": "par_0",
                "state": "completed",
                "kind": "hpc",
                "session_id": SESSION,
                "user_id": "u1",
            }
        )
    )
    await asyncio.gather(*calls)
    assert peak_in_flight <= 2
    await wake.aclose()


@pytest.mark.asyncio
async def test_fail_fast_survives_restart_and_batch_items_without_workdir_isolates_dirs(
    tmp_path,
) -> None:
    """Restarted wake suppresses repeat fail-fast; batch_items without workdir isolates per-item."""
    from core.hpc.apps import HpcApp, HpcJobAccepted
    from core.tools.base import ToolExecutionContext
    from core.tools.builtin.hpc_tools import HpcSubmitTool
    from core.tools.paths import user_scope

    # 1) Restart-stateless fail-fast: 3 already-reported failures suppress repeat alert on #4.
    wake, handler, _, _, _ = _service(tmp_path)
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    for i in range(5):
        wake._job_index.record(  # noqa: SLF001
            scope,
            handle=JobHandle(service="mock", job_id=f"rf_{i}"),
            job_name=f"rf_{i}",
            state=JobState.FAILED.value if i < 3 else JobState.RUNNING.value,
            submitted_at="2026-12-11T00:00:00+00:00",
            kind="hpc",
            session_id=SESSION,
            user_id="u1",
            batch_id="batch_rf",
            wake_policy="barrier",
            collected=(i < 3),
            reported=(i < 3),
        )
    # _fail_fast_fired is empty (fresh process after restart) -> rf_3 must NOT re-trigger fail-fast!
    r3 = await wake.handle_completed(
        {
            "job_id": "rf_3",
            "state": "failed",
            "kind": "hpc",
            "session_id": SESSION,
            "user_id": "u1",
        }
    )
    assert r3 == {"ok": True, "woken": False, "barrier_waiting": True}
    assert handler.calls == []
    await wake.aclose()

    # 2) batch_items without explicit top-level workdir gets isolated per-item subdirectories!
    seen_out_dirs: list[str] = []

    class _DirCatalog:
        async def list_apps(self):
            return (HpcApp(id="Boltz-2", name="Boltz-2"),)

        async def get_app(self, app_id: str):
            return HpcApp(id="Boltz-2", name="Boltz-2") if app_id == "Boltz-2" else None

        async def submit_app(self, app, payload, ctx):
            del app, ctx
            out_dir = str(payload.get("output_dir") or "")
            seen_out_dirs.append(out_dir)
            idx = len(seen_out_dirs)
            return HpcJobAccepted(
                job_id=f"bz-{idx}",
                service="hub",
                app="Boltz-2",
                state=JobState.PENDING.value,
                output_dir=out_dir,
            )

    class _DirClient:
        name = "hub"
        app_catalog = _DirCatalog()

    ctx = ToolExecutionContext(
        session_id=SESSION,
        user_id="u1",
        username="u1",
        connection_id="c1",
        container_name="sb1",
        registry=SimpleNamespace(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        ports={
            "hpc_client": _DirClient(),
            "hpc_job_index": HpcJobIndexService(storage_root=str(tmp_path)),
        },
    )
    outs = [
        o
        async for o in HpcSubmitTool(client=_DirClient()).call(  # type: ignore[arg-type]
            {
                "app": "Boltz-2",
                "batch_id": "bz_noworkdir",
                "batch_items": [{"input": {"smiles": "CCO"}}, {"input": {"smiles": "CCC"}}],
            },
            ctx,
        )
    ]
    assert not outs[0].is_error
    assert sorted(seen_out_dirs) == [
        "/workspace/jobs/bz_noworkdir/item_001",
        "/workspace/jobs/bz_noworkdir/item_002",
    ]


@pytest.mark.asyncio
async def test_resume_all_open_jobs_falls_back_to_instance_hpc_client(tmp_path) -> None:
    """resume_all_open_jobs() re-attaches open HPC/GPU jobs using self._hpc_client when arg omitted."""
    from core.providers.hpc import JobStatus

    polled: list[str] = []

    class _ResumeClient:
        name = "mock"
        app_catalog = None

        def owns_service(self, service: str) -> bool:
            return service == "mock"

        async def poll(self, handle: JobHandle) -> JobStatus:
            polled.append(handle.job_id)
            return JobStatus(state=JobState.COMPLETED)

        async def poll_batch(self, handles):
            for h in handles:
                polled.append(h.job_id)
            return {h.job_id: JobStatus(state=JobState.COMPLETED) for h in handles}

    wake, handler, _, _, _ = _service(tmp_path, catalog=_CountingCatalog())
    wake._hpc_client = _ResumeClient()  # type: ignore[assignment]  # noqa: SLF001
    scope = conversation_scope(user_id="u1", session_id=SESSION)
    wake._job_index.record(  # noqa: SLF001
        scope,
        handle=JobHandle(service="mock", job_id="gpu_open_1"),
        job_name="gpu_open_1",
        state=JobState.RUNNING.value,
        submitted_at="2026-12-11T00:00:00+00:00",
        kind="hpc",
        session_id=SESSION,
        user_id="u1",
        collected=False,
        reported=False,
    )
    resumed = wake.resume_all_open_jobs(poll_s=0.05)
    assert resumed == 1
    assert wake.is_watching_hpc("gpu_open_1")
    for _ in range(40):
        if "gpu_open_1" in polled:
            break
        await asyncio.sleep(0.02)
    assert "gpu_open_1" in polled
    await wake.aclose()


@pytest.mark.asyncio
async def test_abandoned_collect_keeps_collected_false_and_hpc_status_can_pull_later(
    tmp_path,
) -> None:
    """When background collect fails/gives up, keep collected=False so hpc_status can pull later."""
    from core.hpc.apps import HpcJobOutcome
    from core.providers.hpc import JobStatus
    from core.tools.base import ToolExecutionContext
    from core.tools.builtin.hpc_tools import HpcStatusTool
    from core.tools.paths import user_scope

    catalog = _CountingCatalog()
    catalog.error = "ENOSPC: No space left on device"
    catalog.retryable = False
    wake, handler, _, _, _ = _service(tmp_path, catalog=catalog)
    snapshot = _open_gnina_job(wake, "gpu_enospc")

    # 1) Background collect hits fatal ENOSPC -> reports error, keeps collected=False, reported=True.
    await asyncio.wait_for(wake._follow_hpc(snapshot, _CompletedPoll()), 5)  # noqa: SLF001
    await asyncio.sleep(0)

    scope = conversation_scope(user_id="u1", session_id=SESSION)
    rec = wake._job_index.get(scope, "gpu_enospc")  # noqa: SLF001
    assert rec is not None
    assert rec.reported is True
    assert rec.collected is False
    assert "ENOSPC" in rec.message
    assert len(handler.calls) == 1 and "ENOSPC" in handler.calls[0]["content"]
    assert not wake.is_watching_hpc("gpu_enospc")

    # 2) Simulated restart must NOT re-poll or loop on the abandoned job.
    assert wake.resume_all_open_jobs() == 0

    # 3) Disk space freed -> Agent calls plain hpc_status(job_id) -> auto-pulls & sets collected=True!
    pull_calls = 0

    class _RecoveredCatalog:
        async def collect_app(self, pointer):
            nonlocal pull_calls
            pull_calls += 1
            return HpcJobOutcome(
                job_id=pointer["job_id"],
                app=pointer["app"],
                state="completed",
                output_dir=pointer["output_dir"],
                artifacts=("model.pdb",),
                exit_code=0,
            )

    class _RecoveredClient:
        name = "mock"
        app_catalog = _RecoveredCatalog()

        async def poll(self, handle: JobHandle) -> JobStatus:
            del handle
            return JobStatus(state=JobState.COMPLETED)

        async def fetch_log(self, handle: JobHandle, tail_bytes: int = 8192) -> str:
            del handle, tail_bytes
            return "ok"

        async def get_usage(self, handle: JobHandle):
            del handle
            return None

    ctx = ToolExecutionContext(
        session_id=SESSION,
        user_id="u1",
        username="u1",
        connection_id="c1",
        container_name="sb1",
        registry=SimpleNamespace(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        ports={
            "hpc_client": _RecoveredClient(),
            "hpc_job_index": wake._job_index,  # noqa: SLF001
            "hpc_job_is_watching": wake.is_watching_hpc,
        },
    )
    outs1 = [o async for o in HpcStatusTool().call({"job_id": "gpu_enospc"}, ctx)]
    assert not outs1[0].is_error
    assert '"model.pdb"' in outs1[0].details
    assert pull_calls == 1

    rec_after = wake._job_index.get(scope, "gpu_enospc")  # noqa: SLF001
    assert rec_after is not None and rec_after.collected is True and rec_after.reported is True

    # 4) Subsequent hpc_status does NOT re-download once collected=True!
    outs2 = [o async for o in HpcStatusTool().call({"job_id": "gpu_enospc"}, ctx)]
    assert not outs2[0].is_error
    assert pull_calls == 1
    await wake.aclose()
