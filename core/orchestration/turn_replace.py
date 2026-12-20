"""Replace the latest visible user turn and retire its transcript rows."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from core.hpc.jobs import HpcJobIndexService, HpcJobRecord
from core.media.attachments import WorkspaceAttachment, format_attachments_block
from core.messages.models import (
    FORK_CONTEXT_META,
    DisplayMessage,
    MessageType,
    UnifiedMessage,
    is_superseded,
    is_user_visible,
    turn_generation,
)
from core.messages.store import HistoryRevisionConflictError, MessageStore
from core.orchestration.query_session import QuerySession
from core.providers.container import SandboxRuntime, SandboxWorkspace
from core.providers.hpc import HpcClient, JobState
from core.providers.remote_compute import RemoteComputeProvider
from core.remote_compute.spec import resolve_remote_ssh_job_target
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore
from core.tools.paths import WorkspaceScope, conversation_scope

logger = logging.getLogger(__name__)


class ReplaceTurnError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class JobRef:
    job_id: str
    kind: str
    message: str = ""


@dataclass
class ReplaceTarget:
    content: str
    attachments: list[WorkspaceAttachment]
    mentions: list[dict[str, Any]]
    target_message_id: str = ""
    turn_generation: int = 1
    history_revision: int | None = None


@dataclass
class ReplaceTurnPlan:
    new_message_id: str
    replaces_message_id: str
    removed_message_ids: list[str]
    content: str
    attachments: list[WorkspaceAttachment]
    mentions: list[dict[str, Any]]
    replace_metadata: dict[str, Any]
    cancelled_jobs: list[JobRef] = field(default_factory=list)
    cancel_failures: list[JobRef] = field(default_factory=list)
    replaced_was_only_user: bool = False
    previous_display: str = ""
    committed_message: UnifiedMessage | None = None
    run_id: str | None = None


def callback_matches_origin(record: HpcJobRecord, origin: UnifiedMessage | None) -> bool:
    """False when a finished job belongs to a turn the user already replaced."""
    if not record.origin_message_id:
        return True
    if origin is None or is_superseded(origin):
        return False
    return not record.origin_generation or record.origin_generation == turn_generation(origin)


def job_belongs_to_turn(job: HpcJobRecord, message: UnifiedMessage) -> bool:
    if job.is_terminal:
        return False
    generation = turn_generation(message)
    if job.origin_message_id:
        return job.origin_message_id == message.id and job.origin_generation == generation
    return job.submitted_at >= _created_key(message)


@runtime_checkable
class TurnJobController(Protocol):
    """Narrow Port decoupling turn replacement from external HPC/SSH/sandbox backends."""

    def list_active_jobs(self, scope: WorkspaceScope, message: UnifiedMessage) -> list[JobRef]: ...

    async def cancel_turn_jobs(
        self,
        scope: WorkspaceScope,
        message: UnifiedMessage,
        *,
        user_id: str,
        project_id: str | None = None,
    ) -> tuple[list[JobRef], list[JobRef]]: ...


class DefaultTurnJobController:
    """Default adapter cancelling session-indexed HPC, sandbox, and remote-SSH jobs."""

    def __init__(
        self,
        *,
        job_index: HpcJobIndexService | None = None,
        hpc_client: HpcClient | None = None,
        sandbox: SandboxRuntime | None = None,
        remote_compute: RemoteComputeProvider | None = None,
        resources: ResourceRepository | None = None,
        resource_secrets: ResourceSecretStore | None = None,
    ) -> None:
        self._jobs = job_index
        self._hpc = hpc_client
        self._sandbox = sandbox
        self._remote_compute = remote_compute
        self._resources = resources
        self._resource_secrets = resource_secrets

    def list_active_jobs(self, scope: WorkspaceScope, message: UnifiedMessage) -> list[JobRef]:
        if self._jobs is None:
            return []
        return [
            JobRef(job_id=job.job_id, kind=job.kind or "hpc")
            for job in self._jobs.list(scope)
            if job_belongs_to_turn(job, message)
        ]

    async def cancel_turn_jobs(
        self,
        scope: WorkspaceScope,
        message: UnifiedMessage,
        *,
        user_id: str,
        project_id: str | None = None,
    ) -> tuple[list[JobRef], list[JobRef]]:
        if self._jobs is None:
            return [], []
        cancelled: list[JobRef] = []
        failures: list[JobRef] = []
        for job in self._jobs.list(scope):
            if not job_belongs_to_turn(job, message):
                continue
            _stamp_origin(self._jobs, scope, job, message)
            ref = JobRef(job_id=job.job_id, kind=job.kind or "hpc")
            try:
                await _cancel_job(
                    job,
                    hpc=self._hpc,
                    sandbox=self._sandbox,
                    remote_compute=self._remote_compute,
                    resources=self._resources,
                    resource_secrets=self._resource_secrets,
                    user_id=user_id,
                    project_id=project_id,
                )
            except Exception as exc:  # noqa: BLE001 — replacement still starts
                ref.message = str(exc) or type(exc).__name__
                failures.append(ref)
                continue
            self._jobs.update(
                scope,
                job.job_id,
                state=JobState.CANCELLED.value,
                message="cancelled by turn replace",
                collected=True,
                reported=True,
            )
            cancelled.append(ref)
        return cancelled, failures


async def resolve_active_turn_jobs(
    *,
    store: MessageStore,
    job_index: HpcJobIndexService | None = None,
    job_controller: TurnJobController | None = None,
    session_id: str,
    message_id: str,
    user_id: str,
    allow_latest_fallback: bool = True,
) -> tuple[UnifiedMessage, list[JobRef]]:
    """Resolve the replaceable latest user turn and its active (non-terminal) jobs.

    Optimistic client ID fallback is permitted ONLY during preview resolution so
    confirm/apply can bind strictly to the concrete persisted ``target.id``.
    """
    messages = await store.list_for_session(session_id)
    target = _require_latest_user(
        messages,
        message_id,
        allow_latest_fallback=allow_latest_fallback,
    )
    scope = conversation_scope(user_id=user_id, session_id=session_id)
    if job_controller is not None:
        return target, job_controller.list_active_jobs(scope, target)
    if job_index is None:
        return target, []
    jobs = [
        JobRef(job_id=job.job_id, kind=job.kind or "hpc")
        for job in job_index.list(scope)
        if job_belongs_to_turn(job, target)
    ]
    return target, jobs


async def list_active_turn_jobs(
    *,
    store: MessageStore,
    job_index: HpcJobIndexService | None,
    session_id: str,
    message_id: str,
    user_id: str,
) -> list[JobRef]:
    """Return active (non-terminal) jobs belonging to the replaceable latest user turn."""
    _, jobs = await resolve_active_turn_jobs(
        store=store,
        job_index=job_index,
        session_id=session_id,
        message_id=message_id,
        user_id=user_id,
    )
    return jobs


class TurnReplacer:
    def __init__(
        self,
        *,
        store: MessageStore,
        query_session: QuerySession,
        job_index: HpcJobIndexService | None = None,
        hpc_client: HpcClient | None = None,
        sandbox: SandboxRuntime | None = None,
        remote_compute: RemoteComputeProvider | None = None,
        resources: ResourceRepository | None = None,
        resource_secrets: ResourceSecretStore | None = None,
        job_controller: TurnJobController | None = None,
    ) -> None:
        self._store = store
        self._session = query_session
        self._jobs = job_index
        self._job_controller: TurnJobController = (
            job_controller
            if job_controller is not None
            else DefaultTurnJobController(
                job_index=job_index,
                hpc_client=hpc_client,
                sandbox=sandbox,
                remote_compute=remote_compute,
                resources=resources,
                resource_secrets=resource_secrets,
            )
        )

    async def preview(
        self,
        *,
        session_id: str,
        message_id: str,
        content: str,
        allow_latest_fallback: bool = False,
        expected_history_revision: int | None = None,
        expected_turn_generation: int | None = None,
    ) -> ReplaceTarget:
        current_revision: int | None = None
        if hasattr(self._store, "history_revision"):
            current_revision = await self._store.history_revision(session_id)
        if expected_history_revision is not None and current_revision != expected_history_revision:
            raise ReplaceTurnError("source_changed")
        messages = await self._store.list_for_session(session_id)
        target = _require_latest_user(
            messages,
            message_id,
            allow_latest_fallback=allow_latest_fallback,
            expected_turn_generation=expected_turn_generation,
            strict_version_conflict=(
                expected_history_revision is not None or expected_turn_generation is not None
            ),
        )
        text = content.strip()
        mentions = _mentions(target)
        attachments = _attachments(target)
        if not text and not mentions and not attachments:
            raise ReplaceTurnError("empty_content")
        return ReplaceTarget(
            content=text,
            attachments=attachments,
            mentions=mentions,
            target_message_id=target.id,
            turn_generation=turn_generation(target),
            history_revision=current_revision,
        )

    async def active_jobs(
        self,
        *,
        session_id: str,
        message_id: str,
        user_id: str,
        allow_latest_fallback: bool = True,
    ) -> list[JobRef]:
        """Return active (non-terminal) jobs belonging to the replaceable latest user turn."""
        _, jobs = await resolve_active_turn_jobs(
            store=self._store,
            job_controller=self._job_controller,
            session_id=session_id,
            message_id=message_id,
            user_id=user_id,
            allow_latest_fallback=allow_latest_fallback,
        )
        return jobs

    async def apply(
        self,
        *,
        session_id: str,
        message_id: str,
        content: str,
        user_id: str,
        project_id: str | None = None,
        expected_history_revision: int | None = None,
        expected_turn_generation: int | None = None,
        accepted_run_id: str | None = None,
        instance_id: str = "",
        occupancy_id: str = "",
        ownership_generation: int = 0,
    ) -> ReplaceTurnPlan:
        current_revision: int | None = None
        if hasattr(self._store, "history_revision"):
            current_revision = await self._store.history_revision(session_id)
        if expected_history_revision is not None and current_revision != expected_history_revision:
            raise ReplaceTurnError("source_changed")
        commit_revision = (
            expected_history_revision if expected_history_revision is not None else current_revision
        )
        messages = await self._store.list_for_session(session_id)
        target = _require_latest_user(
            messages,
            message_id,
            allow_latest_fallback=False,
            expected_turn_generation=expected_turn_generation,
            strict_version_conflict=(
                expected_history_revision is not None or expected_turn_generation is not None
            ),
        )
        text = content.strip()
        mentions = _mentions(target)
        attachments = _attachments(target)
        if not text and not mentions and not attachments:
            raise ReplaceTurnError("empty_content")
        visible_users = [
            item
            for item in messages
            if item.message_type == MessageType.USER_INPUT and is_user_visible(item)
        ]
        new_id = f"msg_{uuid4().hex[:12]}"
        target_gen = turn_generation(target)
        generation = target_gen + 1
        replace_metadata: dict[str, Any] = {
            "replaces": {"message_id": target.id, "generation": target_gen},
            "turn_generation": generation,
            **_input_origin_metadata(target),
        }
        removed, stamp = _build_retire_spec(messages, target, new_id)
        replacement_message = _build_replacement_message(
            session_id=session_id,
            message_id=new_id,
            text=text,
            attachments=attachments,
            mentions=mentions,
            replace_metadata=replace_metadata,
        )
        scope = conversation_scope(user_id=user_id, session_id=session_id)
        prelisted_jobs: list[JobRef] = []
        try:
            prelisted_jobs = self._job_controller.list_active_jobs(scope, target)
        except Exception:  # noqa: BLE001 — job listing must never block transactional intent
            logger.warning(
                "turn_replace.list_active_jobs_failed session=%s target=%s",
                session_id,
                target.id,
                exc_info=True,
            )
        accepted_run_payload: dict[str, Any] | None = None
        if accepted_run_id:
            accepted_run_payload = {
                "run_id": accepted_run_id,
                "session_id": session_id,
                "user_id": user_id,
                "project_id": project_id,
                "state": "accepted",
                "trigger_source": "replace_turn",
                "instance_id": instance_id,
                "occupancy_id": occupancy_id,
                "generation": ownership_generation,
                "user_message_id": new_id,
                "pending_ops": {
                    "kind": "replace_turn",
                    "replaces_message_id": target.id,
                    "cancel_job_ids": [item.job_id for item in prelisted_jobs],
                },
            }
        committed_message = await _commit_replacement(
            self._store,
            session_id=session_id,
            expected_revision=commit_revision,
            retire_message_ids=removed,
            retire_patch=stamp,
            replacement_message=replacement_message,
            expected_target_message_id=target.id,
            expected_turn_generation=target_gen,
            accepted_run=accepted_run_payload,
        )
        # Post-commit side effects: context invalidation & external job cancellation run only
        # after old-superseded + new-message + accepted-run have durably committed.
        self._session.invalidate_context(session_id)
        try:
            cancelled, failures = await self._cancel_turn_jobs(
                scope, target, user_id=user_id, project_id=project_id
            )
        except Exception as exc:  # noqa: BLE001 — post-commit cancel error must never orphan accepted run
            logger.warning(
                "turn_replace.cancel_turn_jobs_failed session=%s target=%s",
                session_id,
                target.id,
                exc_info=True,
            )
            err_msg = str(exc) or type(exc).__name__
            cancelled = []
            failures = (
                [JobRef(job_id=j.job_id, kind=j.kind, message=err_msg) for j in prelisted_jobs]
                if prelisted_jobs
                else [JobRef(job_id="turn_jobs", kind="controller", message=err_msg)]
            )
        return ReplaceTurnPlan(
            new_message_id=new_id,
            replaces_message_id=target.id,
            removed_message_ids=removed,
            content=text,
            attachments=attachments,
            mentions=mentions,
            replace_metadata=replace_metadata,
            cancelled_jobs=cancelled,
            cancel_failures=failures,
            replaced_was_only_user=len(visible_users) == 1,
            previous_display=(
                target.display_content
                if (attachments or mentions)
                else (target.display_content or target.content)
            ),
            committed_message=committed_message,
            run_id=accepted_run_id,
        )

    async def _cancel_turn_jobs(
        self,
        scope: WorkspaceScope,
        message: UnifiedMessage,
        *,
        user_id: str,
        project_id: str | None = None,
    ) -> tuple[list[JobRef], list[JobRef]]:
        return await self._job_controller.cancel_turn_jobs(
            scope,
            message,
            user_id=user_id,
            project_id=project_id,
        )


def _require_latest_user(
    messages: list[UnifiedMessage],
    message_id: str,
    *,
    allow_latest_fallback: bool = False,
    expected_turn_generation: int | None = None,
    strict_version_conflict: bool = False,
) -> UnifiedMessage:
    latest = _latest_visible_user(messages)
    if latest is None:
        raise ReplaceTurnError("message_not_found")
    target = next((item for item in messages if item.id == message_id), None)
    if target is None:
        if allow_latest_fallback:
            # 仅预览阶段兼容乐观气泡 id：解析到最后一条可见 user_input，供确认阶段严格绑定。
            target = latest
        else:
            raise ReplaceTurnError(
                "source_changed" if strict_version_conflict else "message_not_found"
            )
    if (
        target.id != latest.id
        or target.message_type != MessageType.USER_INPUT
        or not is_user_visible(target)
    ):
        raise ReplaceTurnError(
            "source_changed" if strict_version_conflict else "not_latest_user_message"
        )
    if expected_turn_generation is not None and turn_generation(target) != expected_turn_generation:
        raise ReplaceTurnError("source_changed")
    return target


def _latest_visible_user(messages: list[UnifiedMessage]) -> UnifiedMessage | None:
    for item in reversed(messages):
        if item.message_type == MessageType.USER_INPUT and is_user_visible(item):
            return item
    return None


def _input_origin_metadata(message: UnifiedMessage) -> dict[str, Any]:
    data = message.metadata.get("data")
    origin = data.get("input_origin") if isinstance(data, dict) else None
    if origin in ("composer", "ui"):
        return {"data": {"input_origin": origin}}
    return {}


def _mentions(message: UnifiedMessage) -> list[dict[str, Any]]:
    data = message.metadata.get("data")
    raw = data.get("composer_mentions") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict)]


def _attachments(message: UnifiedMessage) -> list[WorkspaceAttachment]:
    data = message.metadata.get("data")
    raw = data.get("attachments") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    items: list[WorkspaceAttachment] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        try:
            items.append(WorkspaceAttachment.model_validate(item))
        except ValueError:
            continue
    return items


def _build_retire_spec(
    messages: list[UnifiedMessage],
    target: UnifiedMessage,
    new_id: str,
) -> tuple[list[str], dict[str, Any]]:
    watermark = max((item.message_index for item in messages), default=target.message_index)
    stamp: dict[str, Any] = {
        "superseded": {
            "generation": turn_generation(target),
            "replaced_by": new_id,
            "at": datetime.now(UTC).isoformat(),
        }
    }
    removed: list[str] = []
    for item in messages:
        if item.message_index < target.message_index or item.message_index > watermark:
            continue
        if is_superseded(item) or item.metadata.get(FORK_CONTEXT_META):
            continue
        removed.append(item.id)
    return removed, stamp


def _build_replacement_message(
    *,
    session_id: str,
    message_id: str,
    text: str,
    attachments: list[WorkspaceAttachment],
    mentions: list[dict[str, Any]],
    replace_metadata: dict[str, Any],
) -> UnifiedMessage:
    effective_content = text
    if attachments:
        block = format_attachments_block(attachments)
        effective_content = f"{effective_content}\n\n{block}" if effective_content else block
    metadata: dict[str, Any] = dict(replace_metadata)
    nested = dict(metadata.get("data") or {})
    if mentions:
        nested["composer_mentions"] = list(mentions)
    if attachments:
        nested["attachments"] = [item.to_payload() for item in attachments]
    if nested:
        metadata["data"] = nested
    return UnifiedMessage(
        id=message_id,
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        content=effective_content,
        display_content=text,
        metadata=metadata,
        message_index=0,
    )


async def _commit_replacement(
    store: MessageStore,
    *,
    session_id: str,
    expected_revision: int | None,
    retire_message_ids: list[str],
    retire_patch: dict[str, Any],
    replacement_message: UnifiedMessage,
    expected_target_message_id: str | None = None,
    expected_turn_generation: int | None = None,
    accepted_run: dict[str, Any] | None = None,
) -> UnifiedMessage:
    if hasattr(store, "replace_messages_atomic"):
        try:
            return await store.replace_messages_atomic(
                session_id,
                expected_revision=expected_revision,
                retire_message_ids=retire_message_ids,
                retire_patch=retire_patch,
                replacement_message=replacement_message,
                expected_target_message_id=expected_target_message_id,
                expected_turn_generation=expected_turn_generation,
                accepted_run=accepted_run,
            )
        except HistoryRevisionConflictError as exc:
            raise ReplaceTurnError("source_changed") from exc
    await store.merge_metadata_many(session_id, retire_message_ids, retire_patch)
    replacement_message.message_index = await store.next_index(session_id)
    await store.append(replacement_message)
    return replacement_message


def _stamp_origin(
    index: HpcJobIndexService,
    scope: WorkspaceScope,
    job: HpcJobRecord,
    message: UnifiedMessage,
) -> None:
    if job.origin_message_id:
        return
    index.update(
        scope,
        job.job_id,
        origin_message_id=message.id,
        origin_generation=turn_generation(message),
    )


async def _cancel_job(
    job: HpcJobRecord,
    *,
    hpc: HpcClient | None,
    sandbox: SandboxRuntime | None,
    remote_compute: RemoteComputeProvider | None = None,
    resources: ResourceRepository | None = None,
    resource_secrets: ResourceSecretStore | None = None,
    user_id: str | None = None,
    project_id: str | None = None,
) -> None:
    if job.is_sandbox:
        if sandbox is None:
            raise RuntimeError("sandbox runtime unavailable")
        owner = user_id or job.user_id or ""
        job_ws: SandboxWorkspace | None = None
        if project_id and owner:
            job_ws = SandboxWorkspace(kind="member", id=f"{project_id}/{owner}", user_id=owner)
        elif owner and job.session_id:
            job_ws = SandboxWorkspace(kind="session", id=f"{owner}/{job.session_id}", user_id=owner)
        elif (
            job.workspace_kind in {"user", "session", "member"}
            and job.workspace_id
            and (not owner or owner in job.workspace_id.split("/"))
        ):
            job_ws = SandboxWorkspace(
                kind=job.workspace_kind,
                id=job.workspace_id,
                user_id=owner or None,
            )
        try:
            await sandbox.cancel_job(job.job_id, workspace=job_ws)
        except TypeError:
            await sandbox.cancel_job(job.job_id)
        return
    if job.is_remote_ssh:
        if remote_compute is None:
            raise RuntimeError("remote SSH compute unavailable")
        spec, creds, handle = await resolve_remote_ssh_job_target(
            job,
            resources=resources,
            resource_secrets=resource_secrets,
            user_id=user_id,
        )
        await remote_compute.cancel_job(spec, creds, handle)
        return
    if hpc is None:
        raise RuntimeError("hpc client unavailable")
    await hpc.cancel(job.handle())


def user_message_payload(plan: ReplaceTurnPlan, session_id: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if plan.mentions:
        data["composer_mentions"] = plan.mentions
    if plan.attachments:
        data["attachments"] = [item.to_payload() for item in plan.attachments]
    return DisplayMessage(
        id=plan.new_message_id,
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        display_content=plan.content,
        data=data,
    ).model_dump(mode="json")


def _created_key(message: UnifiedMessage) -> str:
    created = message.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return created.astimezone(UTC).isoformat(timespec="seconds")
