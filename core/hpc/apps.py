"""HPC scientific-app catalog contract (instance-bound, zero global state).

A facility plugin that supports cataloged apps implements ``HpcAppCatalogPort``
and exposes it either via ``client.app_catalog`` or directly on the ``HpcClient``
instance. Core never holds a module-global catalog singleton and never imports a
concrete plugin.

``hpc_submit`` is fire-and-forget: ``submit_app`` stages + enqueues and returns
``HpcJobAccepted``. Atlas follows the job by polling ``HpcClient`` until
terminal, then calls ``collect_app`` and wakes the agent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

from core.providers.hpc import HpcClient
from core.tools.base import ToolExecutionContext


@dataclass(frozen=True)
class HpcApp:
    """Wire contract for one scientific app. Plugins fill this from their catalog."""

    id: str
    name: str
    description: str = ""
    runner: str = ""
    job_name: str = ""
    tags: tuple[str, ...] = ()
    resources: dict[str, Any] = field(default_factory=dict)
    input_schema: dict[str, Any] = field(default_factory=dict)
    input: dict[str, Any] = field(default_factory=dict)
    outputs: tuple[Any, ...] = ()
    files: tuple[tuple[str, str], ...] = ()
    defaults: dict[str, Any] = field(default_factory=dict)
    example: dict[str, Any] = field(default_factory=dict)
    example_workdir: str = ""
    example_note: str = ""
    # 平台插件透传的扩展契约块（如命令模式说明等），core 不解释其语义。
    extra: dict[str, Any] = field(default_factory=dict)
    # 平台插件透传的列表摘要扩展字段（如能力标记等），core 不解释其语义。
    summary_extra: dict[str, Any] = field(default_factory=dict)
    wait_s: float = 1800.0
    poll_s: float = 10.0

    def summary(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
        }
        if self.summary_extra:
            payload.update(self.summary_extra)
        return payload

    def detail(self) -> dict[str, Any]:
        fields = dict(self.input) or _fields_from_schema(self.input_schema)
        has_standard = bool(fields or self.outputs or self.example or self.defaults)
        if not has_standard and self.extra:
            return {
                **self.summary(),
                **dict(self.extra),
            }
        example_input = dict(self.example) if self.example else dict(self.defaults)
        example = {"app": self.id, "input": example_input}
        if self.example_workdir:
            example["workdir"] = self.example_workdir
        payload: dict[str, Any] = {**self.summary(), **dict(self.extra)}
        payload["outputs"] = _output_items(self.outputs)
        payload["input"] = fields
        payload["example"] = example
        payload["example_note"] = self.example_note
        return payload


@dataclass(frozen=True)
class HpcJobAccepted:
    """Returned immediately from ``submit_app`` — job is queued, not finished."""

    job_id: str
    service: str
    app: str
    state: str
    output_dir: str
    run_id: str = ""
    log_path: str = ""
    stage_dir: str = ""
    poll_s: float = 10.0
    note: str = ""
    display_input: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.pop("display_input", None)
        return payload


@dataclass(frozen=True)
class HpcJobOutcome:
    """Plugin ``collect_app`` result after the scheduler is terminal."""

    job_id: str
    app: str
    state: str
    output_dir: str
    artifacts: tuple[str, ...] = ()
    exit_code: int | None = None
    error: str = ""
    log_tail: str = ""
    log_path: str = ""
    message: str = ""
    # 本次取回让工作区净增的字节（落盘后大小减取回前同名文件大小），供配额精确记账。
    bytes_written: int = 0
    # ``error`` 非空时才有意义：再取一次能否补齐。False 表示服务端明确拒绝
    # （如 HTTP 400），重试只会得到同样的结果，调用方应直接汇报缺失的产物。
    retryable: bool = True

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["artifacts"] = list(self.artifacts)
        return payload


@runtime_checkable
class HpcAppCatalogPort(Protocol):
    """Pure-async app catalog contract implemented by catalog-capable HPC backends."""

    async def list_apps(self) -> Sequence[HpcApp]: ...

    async def get_app(self, app_id: str) -> HpcApp | None: ...

    async def submit_app(
        self, app: HpcApp, payload: dict[str, Any], ctx: ToolExecutionContext
    ) -> HpcJobAccepted: ...

    async def collect_app(self, pointer: dict[str, Any]) -> HpcJobOutcome: ...


# Concise alias for plugin authors.
HpcAppCatalog = HpcAppCatalogPort


class HpcAppFailed(RuntimeError):
    """Submit-time validation or collect I/O failed before a job was queued."""

    def __init__(self, message: str, *, payload: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.payload = payload or {"error": message}


def resolve_hpc_app_catalog(client: HpcClient | None) -> HpcAppCatalogPort | None:
    """Return the ``HpcAppCatalogPort`` attached to *client*, or ``None``."""
    if client is None:
        return None
    attached = getattr(client, "app_catalog", None)
    if attached is not None:
        return attached
    if isinstance(client, HpcAppCatalogPort):
        return client
    return None


def attach_hpc_catalog_tools(registry: Any, client: HpcClient | None) -> None:
    """Let an app catalog optionally register extra backend-specific tools."""
    catalog = resolve_hpc_app_catalog(client)
    hook = getattr(catalog, "register_tools", None) if catalog is not None else None
    if callable(hook):
        hook(registry)


def hpc_submit_schema_properties(client: HpcClient | None) -> dict[str, Any]:
    """Optional backend-specific submit schema properties contributed by *client*'s catalog."""
    catalog = resolve_hpc_app_catalog(client)
    if catalog is None:
        return {}
    hook = getattr(catalog, "submit_schema_properties", None)
    if not callable(hook):
        return {}
    props = hook()
    return dict(props) if isinstance(props, dict) else {}


def hpc_submit_description(client: HpcClient | None) -> str:
    """Optional backend-specific submit tool description contributed by *client*'s catalog."""
    catalog = resolve_hpc_app_catalog(client)
    if catalog is None:
        return ""
    hook = getattr(catalog, "submit_description", None)
    if not callable(hook):
        return ""
    text = hook()
    return str(text).strip() if text else ""


def hpc_canonical_app_id(client: HpcClient | None, app_id: str) -> str:
    """Normalize a legacy app slug via *client*'s catalog if supported."""
    ident = str(app_id or "").strip()
    if not ident:
        return ""
    catalog = resolve_hpc_app_catalog(client)
    hook = getattr(catalog, "canonical_app_id", None) if catalog is not None else None
    if callable(hook):
        resolved = hook(ident)
        if isinstance(resolved, str) and resolved.strip():
            return resolved.strip()
    return ident


def _output_items(outputs: tuple[Any, ...]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for item in outputs:
        if isinstance(item, dict) and item.get("name"):
            items.append(
                {
                    "name": str(item["name"]),
                    "description": str(item.get("description") or ""),
                }
            )
        elif item:
            items.append({"name": str(item), "description": ""})
    return items


def _fields_from_schema(schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties")
    if not isinstance(props, dict):
        return {}
    required = set(schema.get("required") or ())
    fields: dict[str, Any] = {}
    for key, spec in props.items():
        if key == "cpu" or not isinstance(spec, dict):
            continue
        field: dict[str, Any] = {
            "type": spec.get("type") or "string",
            "required": key in required,
        }
        if spec.get("description"):
            field["description"] = spec["description"]
        if "default" in spec:
            field["default"] = spec["default"]
        if spec.get("enum"):
            field["type"] = "enum"
            field["enum"] = list(spec["enum"])
        fields[key] = field
    return fields
