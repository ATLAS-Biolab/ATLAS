"""Platform runtime config schema — strictly 23 writable DB-backed keys."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from core.config.models import MAX_QUOTA_BYTES, AtlasSettings

ValueType = Literal["bool", "int", "float", "string", "enum", "string_list"]
Category = Literal[
    "auth",
    "orchestration",
    "llm",
    "search",
    "email",
    "storage",
]

# secret 键对外展示的掩码；提交空串=不修改、null=清除、掩码=拒绝回写。
SECRET_MASK = "********"


@dataclass(frozen=True)
class PlatformKeySpec:
    key: str
    category: Category
    value_type: ValueType
    default: Any
    description: str
    hot_reload: bool = True
    enum_values: tuple[str, ...] = ()
    min_value: float | None = None
    max_value: float | None = None
    writable: bool = True
    secret: bool = False
    nullable: bool = False


def baselines_from_settings(settings: AtlasSettings) -> dict[str, Any]:
    """Map the 14 dataclass-backed platform keys from ``AtlasSettings``.

    In production ``load_settings()`` does not load these keys from YAML or env,
    so the baseline equals the built-in factory default in ``core/config/models.py``.
    Tests and headless callers may still inject an explicit ``AtlasSettings`` instance.
    """
    orch = settings.orchestration
    return {
        "auth.registration_mode": settings.auth.registration_mode,
        "llm.default_selection": settings.llm.default_selection,
        "llm.allow_user_keys": settings.llm.allow_user_keys,
        "search.provider": settings.search.provider,
        "storage.default_quota_bytes": settings.storage.default_quota_bytes,
        "orchestration.max_iterations": orch.max_iterations,
        "orchestration.subagent_max_iterations": orch.subagent_max_iterations,
        "orchestration.subagent_max_concurrency": orch.subagent_max_concurrency,
        "orchestration.subagent_timeout_seconds": orch.subagent_timeout_seconds,
        "orchestration.subagent_max_summary_chars": orch.subagent_max_summary_chars,
        "orchestration.compression.trigger_ratio": orch.compression.trigger_ratio,
        "orchestration.compression.target_ratio": orch.compression.target_ratio,
        "orchestration.compaction.retain_ratio": orch.compaction.retain_ratio,
        "orchestration.default_permission_level": orch.default_permission_level,
    }


# Single source of factory defaults for the 14 dataclass-backed keys in ``core/config/models.py``.
_FACTORY_DEFAULTS: dict[str, Any] = baselines_from_settings(AtlasSettings())

# Explicitly enumerated allowlist: 5 business + 9 agent runtime policy + 9 integration = 23 keys.
# Never generate specs dynamically from dataclass fields; internal fields stay unexposed.
PLATFORM_KEY_SPECS: tuple[PlatformKeySpec, ...] = (
    # ── 1. 五项平台业务决策 ─────────────────────────────────────────────
    PlatformKeySpec(
        key="auth.registration_mode",
        category="auth",
        value_type="enum",
        default=_FACTORY_DEFAULTS["auth.registration_mode"],
        description="注册准入：开放、仅邀请码或关闭",
        enum_values=("open", "invite_only", "closed"),
    ),
    PlatformKeySpec(
        key="llm.default_selection",
        category="llm",
        value_type="string",
        default=_FACTORY_DEFAULTS["llm.default_selection"],
        description="默认对话模型选择（auto 或可用对话模型 id）",
    ),
    PlatformKeySpec(
        key="llm.allow_user_keys",
        category="llm",
        value_type="bool",
        default=_FACTORY_DEFAULTS["llm.allow_user_keys"],
        description="是否允许账号配置个人模型凭证（BYOK）",
    ),
    PlatformKeySpec(
        key="search.provider",
        category="search",
        value_type="enum",
        default=_FACTORY_DEFAULTS["search.provider"],
        description="内置联网搜索后端：tavily / anysearch / doubao / duckduckgo",
        enum_values=("tavily", "anysearch", "doubao", "duckduckgo"),
    ),
    PlatformKeySpec(
        key="storage.default_quota_bytes",
        category="storage",
        value_type="int",
        default=_FACTORY_DEFAULTS["storage.default_quota_bytes"],
        description="平台默认每用户存储容量（字节；null=不限，0=禁止新增写入）",
        min_value=0,
        max_value=MAX_QUOTA_BYTES,
        nullable=True,
    ),
    # ── 2. 九项 Agent 运行策略 ───────────────────────────────────────────
    PlatformKeySpec(
        key="orchestration.max_iterations",
        category="orchestration",
        value_type="int",
        default=_FACTORY_DEFAULTS["orchestration.max_iterations"],
        description="主代理每次任务最大迭代轮数（0=不限；有限时保留最后一轮撤工具总结）",
        min_value=0,
    ),
    PlatformKeySpec(
        key="orchestration.subagent_max_iterations",
        category="orchestration",
        value_type="int",
        default=_FACTORY_DEFAULTS["orchestration.subagent_max_iterations"],
        description="单次子代理运行最大迭代轮数（0=不限）",
        min_value=0,
    ),
    PlatformKeySpec(
        key="orchestration.subagent_max_concurrency",
        category="orchestration",
        value_type="int",
        default=_FACTORY_DEFAULTS["orchestration.subagent_max_concurrency"],
        description="每个根会话同时运行的子代理最大并发数（1–16，超出排队）",
        min_value=1,
        max_value=16,
    ),
    PlatformKeySpec(
        key="orchestration.subagent_timeout_seconds",
        category="orchestration",
        value_type="int",
        default=_FACTORY_DEFAULTS["orchestration.subagent_timeout_seconds"],
        description="子代理无活动超时（秒，0=不限；保留活动续期与等待审批暂停计时）",
        min_value=0,
        max_value=3600,
    ),
    PlatformKeySpec(
        key="orchestration.subagent_max_summary_chars",
        category="orchestration",
        value_type="int",
        default=_FACTORY_DEFAULTS["orchestration.subagent_max_summary_chars"],
        description="子代理回传父代理的摘要字符上限（2000–200000，超出落盘）",
        min_value=2000,
        max_value=200_000,
    ),
    PlatformKeySpec(
        key="orchestration.compression.trigger_ratio",
        category="orchestration",
        value_type="float",
        default=_FACTORY_DEFAULTS["orchestration.compression.trigger_ratio"],
        description="自动压缩触发水位（占模型窗口比例，0.1–1.0）",
        min_value=0.1,
        max_value=1.0,
    ),
    PlatformKeySpec(
        key="orchestration.compression.target_ratio",
        category="orchestration",
        value_type="float",
        default=_FACTORY_DEFAULTS["orchestration.compression.target_ratio"],
        description="自动压缩后的期望占用比例（0.1–1.0，须严格小于触发水位）",
        min_value=0.1,
        max_value=1.0,
    ),
    PlatformKeySpec(
        key="orchestration.compaction.retain_ratio",
        category="orchestration",
        value_type="float",
        default=_FACTORY_DEFAULTS["orchestration.compaction.retain_ratio"],
        description="自动压缩期望保留的近期原文占模型窗口比例（0–0.5，受有效预算与工具边界收紧）",
        min_value=0.0,
        max_value=0.5,
    ),
    PlatformKeySpec(
        key="orchestration.default_permission_level",
        category="orchestration",
        value_type="enum",
        default=_FACTORY_DEFAULTS["orchestration.default_permission_level"],
        description="默认审批模式（auto=自动执行，confirm=高风险确认；用户个人偏好优先）",
        enum_values=("auto", "confirm"),
    ),
    # ── 3. 九项服务接入（邮件 4 + 对象存储 5，models.py 无对应配置数据类）─
    PlatformKeySpec(
        key="email.smtp",
        category="email",
        value_type="string",
        default="",
        description="SMTP 服务器地址；空=未配置，邮件降级写日志",
    ),
    PlatformKeySpec(
        key="email.port",
        category="email",
        value_type="int",
        default=587,
        description="SMTP 端口（465=SSL，其余 STARTTLS）",
        min_value=1,
        max_value=65535,
    ),
    PlatformKeySpec(
        key="email.from",
        category="email",
        value_type="string",
        default="",
        description="发件人邮箱，同时作为 SMTP 登录用户名；空=未配置",
    ),
    PlatformKeySpec(
        key="email.password",
        category="email",
        value_type="string",
        default="",
        description="SMTP 密码或授权码；留空提交=不修改，null=清除",
        secret=True,
    ),
    PlatformKeySpec(
        key="storage.endpoint",
        category="storage",
        value_type="string",
        default="",
        description="S3 兼容 Endpoint；空=未配置，回退本地存储",
    ),
    PlatformKeySpec(
        key="storage.region",
        category="storage",
        value_type="string",
        default="",
        description="对象存储 Region；空=未配置",
    ),
    PlatformKeySpec(
        key="storage.bucket",
        category="storage",
        value_type="string",
        default="",
        description="对象存储 Bucket；空=未配置",
    ),
    PlatformKeySpec(
        key="storage.access_key_id",
        category="storage",
        value_type="string",
        default="",
        description="对象存储 Access Key ID；留空提交=不修改，null=清除",
        secret=True,
    ),
    PlatformKeySpec(
        key="storage.secret_access_key",
        category="storage",
        value_type="string",
        default="",
        description="对象存储 Secret Access Key；留空提交=不修改，null=清除",
        secret=True,
    ),
)

PLATFORM_KEYS_BY_NAME: dict[str, PlatformKeySpec] = {spec.key: spec for spec in PLATFORM_KEY_SPECS}

AGENT_POLICY_KEYS: tuple[str, ...] = (
    "orchestration.max_iterations",
    "orchestration.subagent_max_iterations",
    "orchestration.subagent_max_concurrency",
    "orchestration.subagent_timeout_seconds",
    "orchestration.subagent_max_summary_chars",
    "orchestration.compression.trigger_ratio",
    "orchestration.compression.target_ratio",
    "orchestration.compaction.retain_ratio",
    "orchestration.default_permission_level",
)

COMPRESSION_RATIO_KEYS: tuple[str, ...] = (
    "orchestration.compression.trigger_ratio",
    "orchestration.compression.target_ratio",
    "orchestration.compaction.retain_ratio",
)

EMAIL_INTEGRATION_KEYS: tuple[str, ...] = (
    "email.smtp",
    "email.port",
    "email.from",
    "email.password",
)

STORAGE_INTEGRATION_KEYS: tuple[str, ...] = (
    "storage.endpoint",
    "storage.region",
    "storage.bucket",
    "storage.access_key_id",
    "storage.secret_access_key",
)

_NON_SECRET_INTEGRATION_STRING_KEYS: frozenset[str] = frozenset(
    {
        "email.smtp",
        "email.from",
        "storage.endpoint",
        "storage.region",
        "storage.bucket",
    }
)

CONFIG_GROUP_KEYS: dict[str, frozenset[str]] = {
    "agent_policy": frozenset(AGENT_POLICY_KEYS),
    "email": frozenset(EMAIL_INTEGRATION_KEYS),
    "storage": frozenset(STORAGE_INTEGRATION_KEYS),
}


def validate_platform_value(spec: PlatformKeySpec, value: Any) -> Any:
    if not spec.writable:
        raise ValueError(f"{spec.key} is read-only")
    # secret string 键允许 None：语义=清除，统一落库为空串；禁止把掩码当真实密钥回写
    if spec.secret and spec.value_type == "string":
        if value is None:
            return ""
        if value == SECRET_MASK:
            raise ValueError(f"{spec.key} must not be set to the masked placeholder")
    if value is None:
        if spec.nullable:
            return None
        raise ValueError(f"{spec.key} cannot be null")
    if spec.value_type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{spec.key} expects bool")
        return value
    if spec.value_type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{spec.key} expects int")
        if spec.min_value is not None and value < spec.min_value:
            raise ValueError(f"{spec.key} must be >= {int(spec.min_value)}")
        if spec.max_value is not None and value > int(spec.max_value):
            raise ValueError(f"{spec.key} must be <= {int(spec.max_value)}")
        return value
    if spec.value_type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{spec.key} expects number")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"{spec.key} must be a finite number")
        _check_range(spec, number)
        return number
    if spec.value_type == "string":
        if not isinstance(value, str):
            raise ValueError(f"{spec.key} expects string")
        if spec.key == "llm.default_selection":
            cleaned = value.strip()
            if not cleaned:
                raise ValueError("llm.default_selection must not be empty")
            if cleaned.startswith("personal:"):
                raise ValueError("llm.default_selection cannot reference a personal BYOK model")
            return cleaned
        if spec.secret:
            if "\r" in value or "\n" in value:
                raise ValueError(f"{spec.key} must not contain newline characters")
            if spec.key in ("storage.access_key_id", "storage.secret_access_key"):
                return value.strip()
            return value
        if spec.key in _NON_SECRET_INTEGRATION_STRING_KEYS:
            if "\r" in value or "\n" in value:
                raise ValueError(f"{spec.key} must not contain newline characters")
            return value.strip()
        return value
    if spec.value_type == "enum":
        if not isinstance(value, str) or value not in spec.enum_values:
            raise ValueError(f"{spec.key} expects one of {list(spec.enum_values)}")
        return value
    if spec.value_type == "string_list":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{spec.key} expects string list")
        return list(value)
    raise ValueError(f"unsupported type {spec.value_type}")


def validate_platform_bundle(
    merged: Mapping[str, Any],
    touched: Collection[str] | None = None,
    *,
    previous_effective: Mapping[str, Any] | None = None,
    cleared_or_updated_secrets: Collection[str] = (),
) -> None:
    """Validate cross-field invariants against the merged final platform config state.

    When ``touched`` is ``None``, only the compression/compaction ratio invariant is checked.
    """
    if touched is None:
        _validate_compression_ratios(merged)
        return
    active = frozenset(touched)
    secret_changes = frozenset(cleared_or_updated_secrets)
    if active & frozenset(COMPRESSION_RATIO_KEYS):
        _validate_compression_ratios(merged)
    if active & frozenset(EMAIL_INTEGRATION_KEYS):
        _validate_email_bundle(merged, previous_effective, secret_changes)
    if active & frozenset(STORAGE_INTEGRATION_KEYS):
        _validate_storage_bundle(merged, previous_effective, secret_changes)


def _validate_compression_ratios(merged: Mapping[str, Any]) -> None:
    trigger = float(merged["orchestration.compression.trigger_ratio"])
    target = float(merged["orchestration.compression.target_ratio"])
    retain = float(merged["orchestration.compaction.retain_ratio"])
    if not (math.isfinite(trigger) and math.isfinite(target) and math.isfinite(retain)):
        raise ValueError("compression and compaction ratios must be finite numbers")
    if not (0.1 <= target < trigger <= 1.0):
        raise ValueError(
            "compression ratios must satisfy 0.1 <= target_ratio < trigger_ratio <= 1.0"
        )
    if not (0.0 <= retain <= 0.5):
        raise ValueError("orchestration.compaction.retain_ratio must be between 0.0 and 0.5")
    if retain >= trigger:
        raise ValueError(
            "orchestration.compaction.retain_ratio must be strictly less than "
            "orchestration.compression.trigger_ratio"
        )


def _validate_email_bundle(
    merged: Mapping[str, Any],
    previous_effective: Mapping[str, Any] | None,
    secret_changes: frozenset[str],
) -> None:
    host = str(merged.get("email.smtp") or "").strip()
    sender = str(merged.get("email.from") or "").strip()
    password = str(merged.get("email.password") or "")
    if bool(host) != bool(sender):
        raise ValueError("email.smtp and email.from must both be set or both be empty")
    if not (host and sender):
        if password:
            raise ValueError(
                "email.password cannot be set when email.smtp and email.from are empty"
            )
        return
    if previous_effective is None:
        return
    prev_host = str(previous_effective.get("email.smtp") or "").strip()
    prev_sender = str(previous_effective.get("email.from") or "").strip()
    prev_pw = str(previous_effective.get("email.password") or "")
    if (
        prev_pw
        and (host != prev_host or sender != prev_sender)
        and "email.password" not in secret_changes
    ):
        raise ValueError(
            "changing email.smtp or email.from while a password is stored requires "
            "explicitly updating or clearing email.password"
        )


def _validate_storage_bundle(
    merged: Mapping[str, Any],
    previous_effective: Mapping[str, Any] | None,
    secret_changes: frozenset[str],
) -> None:
    values = {key: str(merged.get(key) or "").strip() for key in STORAGE_INTEGRATION_KEYS}
    if any(values.values()) and not all(values.values()):
        raise ValueError(
            "all five storage fields (endpoint, region, bucket, access_key_id, "
            "secret_access_key) must be set together or all cleared"
        )
    if previous_effective is None or not all(values.values()):
        return
    prev_values = {
        key: str(previous_effective.get(key) or "").strip() for key in STORAGE_INTEGRATION_KEYS
    }
    had_prev_creds = bool(
        prev_values["storage.access_key_id"] or prev_values["storage.secret_access_key"]
    )
    if (
        had_prev_creds
        and values["storage.endpoint"] != prev_values["storage.endpoint"]
        and not ({"storage.access_key_id", "storage.secret_access_key"} <= secret_changes)
    ):
        raise ValueError(
            "changing storage.endpoint while credentials are stored requires "
            "explicitly updating or clearing storage.access_key_id and "
            "storage.secret_access_key"
        )


def redact_secrets(text: str, secrets: Collection[str], *, max_len: int | None = None) -> str:
    """Redact secret variants BEFORE newline normalization and optional truncation."""
    redacted = str(text or "")
    variants: list[str] = []
    for raw in secrets:
        if not raw:
            continue
        for candidate in (
            raw,
            raw.strip(),
            repr(raw)[1:-1],
            raw.replace("\r", " ").replace("\n", " "),
        ):
            if candidate and candidate not in variants:
                variants.append(candidate)
    # Replace longer variants first so a stripped/inner substring does not leave fragments.
    variants.sort(key=len, reverse=True)
    for variant in variants:
        redacted = redacted.replace(variant, "[REDACTED]")
    redacted = redacted.replace("\r", " ").replace("\n", " ").strip()
    if max_len is not None:
        return redacted[:max_len]
    return redacted


def _check_range(spec: PlatformKeySpec, value: float) -> None:
    if spec.min_value is not None and value < spec.min_value:
        raise ValueError(f"{spec.key} must be >= {spec.min_value}")
    if spec.max_value is not None and value > spec.max_value:
        raise ValueError(f"{spec.key} must be <= {spec.max_value}")


def schema_payload() -> list[dict[str, Any]]:
    return [
        {
            "key": spec.key,
            "category": spec.category,
            "type": spec.value_type,
            "default": spec.default,
            "description": spec.description,
            "hot_reload": spec.hot_reload,
            "writable": spec.writable,
            "secret": spec.secret,
            "nullable": spec.nullable,
            "enum_values": list(spec.enum_values),
            "min_value": spec.min_value,
            "max_value": spec.max_value,
        }
        for spec in PLATFORM_KEY_SPECS
    ]
