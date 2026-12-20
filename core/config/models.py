"""Configuration models — layered defaults."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from core.config.exec_timeouts import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS

ToolCallingMode = Literal["generic", "openai", "anthropic"]

# 固定单层委派上限（主代理 → 一级子代理；子代理不可再委派，不可外部配置）。
MAX_SUBAGENT_DEPTH = 1
DEFAULT_AVATAR_PREFIX = "avatars"
MAX_QUOTA_BYTES = (1 << 63) - 1

# 内置共享/快照与技能目录默认策略（唯一真相源，不经后台/YAML/env 覆盖）。
DEFAULT_PROJECT_INVITE_TTL_DAYS = 7
DEFAULT_SNAPSHOT_MAX_FILES = 100
DEFAULT_SNAPSHOT_MAX_TOTAL_MB = 200
DEFAULT_SHARED_ASSET_MAX_FILES = 100
DEFAULT_SHARED_ASSET_MAX_TOTAL_MB = 200
DEFAULT_SKILLS_CATALOG_MAX_ENTRIES = 150
DEFAULT_SKILLS_CATALOG_CONTEXT_PERCENT = 0.02
DEFAULT_SKILLS_CATALOG_DEFAULT_CHARS = 16_000


@dataclass(frozen=True)
class CompressionConfig:
    # 窗口是输入压力预算：输出上限只作为 wire 参数下发（ResolvedModel），不进预算。
    context_window: int = 8192
    trigger_ratio: float = 0.85
    target_ratio: float = 0.70
    # Write-time unified tool output budget (single gate + workspace spill).
    # Single results over ``tool_result_max_tokens`` (or 2,000 lines / max_chars) spill to
    # /workspace/.jobs/tool-outputs/; rounds over ``tool_result_round_max_tokens`` spill
    # largest-first. Small BYOK windows clamp to 15% single / 30% round automatically.
    tool_result_max_tokens: int = 15_000
    tool_result_round_max_tokens: int = 50_000
    # Fallback wire-only collapse (for restricted agents without workspace read tools).
    # Aligned to 64,000 chars so valid <=15,000-token ASCII results never double-collapse.
    tool_result_max_chars: int = 64_000
    tool_result_preview_chars: int = 2_000
    tool_result_round_max_chars: int = 256_000
    # expand_tool_result retrieval window (bounded). A single call
    # returns at most ``expand_max_chars`` / ``expand_max_tokens`` and pages the
    # rest via offset/limit, so retrieval can never blow the context window.
    expand_max_chars: int = 262_144
    expand_max_tokens: int = 25_000


@dataclass(frozen=True)
class CompactionConfig:
    """Context reduction strategy (single always-on semantic engine with deterministic fallback).

    Writes LLM semantic summaries as COMPACTION_SUMMARY and degrades to eager
    tool-result collapse + O(N) trimming whenever summarization is unavailable,
    fails, or overflows. Trigger/target ratios come from CompressionConfig (SSOT).
    Summarization follows the active turn's resolved model (preserving BYOK isolation).
    """

    # Auto-compact keeps this fraction of the model window as a verbatim tail.
    # Manual and overflow compaction use retain_tokens=0.
    retain_ratio: float = 0.16
    # 内置连续摘要失败熔断次数（不经外部配置）。
    max_consecutive_failures: int = 3
    # 摘要调用的输出封顶（非预算项）。handoff 足够短，不复用对话模型 65k 级上限，
    # 避免满窗读取时被上游按 input+output 合计窗拒绝。
    summarize_max_output_tokens: int = 32_768


@dataclass(frozen=True)
class LlmRetryConfig:
    """同模型重试。

    对付上游容量抖动（DeepSeek/Kimi 高峰期的 503、429、连接超时）：同一模型退避
    重试通常即可恢复，不改变模型身份也不需要用户感知。仅在首个 token 之前生效。

    下面的默认值就是唯一真相源——失败处置属于内部策略而非部署差异，刻意不开
    yaml/env 口子。要调整改这里。
    """

    # 含首次尝试；1 = 关闭重试（对所有错误类生效）。
    max_attempts: int = 3
    base_delay_ms: int = 400
    max_delay_ms: int = 8_000
    # 单次 LLM 调用花在重试等待上的总时长上限，防止拖死一轮对话。
    total_budget_ms: int = 20_000
    # 429 限速（TPM/RPM 按分钟级补充）：单独给秒级窗口与等抖动，避免百毫秒内放弃。
    rate_limit_max_attempts: int = 5
    rate_limit_base_delay_ms: int = 2_000
    rate_limit_max_delay_ms: int = 16_000
    rate_limit_total_budget_ms: int = 45_000
    respect_retry_after: bool = True
    # 服务端 Retry-After 超过此值则不再等待（直接失败），绝不缩短服务端给的下界。
    max_retry_after_ms: int = 30_000


@dataclass(frozen=True)
class LlmCircuitConfig:
    """按模型熔断。

    重试解决不了的持续故障：把该模型短暂移出候选池，避免每轮迭代都白等一遍退避
    时间。键是 ``model_id@credential_scope`` 而非 provider_id —— flash 异常时不能
    误杀健康的 pro，某个 key 的配额耗尽也不能连坐其他 key。
    """

    enabled: bool = True
    # 滑动窗口内累计多少次可重试失败即熔断。
    allowed_fails: int = 3
    window_seconds: float = 60.0
    cooldown_seconds: float = 45.0
    # 冷却结束后允许并发通过的探针数，防止恢复瞬间被排队请求打垮。
    half_open_probes: int = 1
    # 多实例间同步熔断状态的 tick 间隔（仅 Redis 模式生效）。相对冷却窗口足够小，
    # 让一个实例学到的故障 1~2s 内就能让其他实例受益。
    sync_interval_seconds: float = 1.0


@dataclass(frozen=True)
class LlmFallbackConfig:
    """调用失败后的换模策略。"""

    enabled: bool = True
    # 单轮 query 最多换几次模型。
    max_switches: int = 2
    # True：先试同 provider 的其他模型，再跨 provider（保留延迟与成本特征）。
    prefer_same_provider: bool = True


@dataclass(frozen=True)
class ToolPolicyConfig:
    readonly_tools: frozenset[str] = frozenset()
    side_effect_tools: frozenset[str] = frozenset()
    max_readonly_per_iteration: int = 8


@dataclass(frozen=True)
class DatabaseConfig:
    url: str = "sqlite+aiosqlite:///./data/atlas.db"
    pool_min_size: int = 2
    pool_max_size: int = 25


DEFAULT_PBKDF2_ITERATIONS = 600_000


@dataclass(frozen=True)
class AuthConfig:
    # 以下密码/会话/限流基线为内置策略默认值（不经后台/YAML/env 覆盖，测试可显式注入）。
    pbkdf2_iterations: int = DEFAULT_PBKDF2_ITERATIONS
    session_ttl_hours: int = 168
    password_attempts_per_hour: int = 30
    email_requests_per_hour: int = 10
    email_verification_max_attempts: int = 5
    signup_ticket_ttl_seconds: int = 600
    csrf_secret: str = "atlas-dev-csrf-secret"
    cookie_secure: bool = False
    # 部署/安全边界（YAML / ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS，禁 DB 覆盖）：允许免登录公开快照。
    allow_public_snapshots: bool = True
    absolute_session_ttl_hours: int = 720
    # 平台业务键 auth.registration_mode 的内置默认值（仅后台 app_config 可覆盖）。
    registration_mode: Literal["open", "invite_only", "closed"] = "open"
    reauth_ttl_seconds: int = 300
    bootstrap_token: str = field(default="", repr=False)
    bootstrap_ttl_seconds: int = 1800

    def __post_init__(self) -> None:
        if self.bootstrap_token and len(self.bootstrap_token) < 32:
            raise ValueError("bootstrap token requires 32+ random characters")
        if self.bootstrap_token and self.bootstrap_token == self.csrf_secret:
            raise ValueError("authentication secrets must be independent")
        if not 60 <= self.bootstrap_ttl_seconds <= 3600:
            raise ValueError("invalid bootstrap lifetime")
        if self.registration_mode not in {"open", "invite_only", "closed"}:
            raise ValueError("invalid auth.registration_mode")
        if self.cookie_secure and len(self.csrf_secret) < 32:
            raise ValueError("Secure authentication requires a 32+ character CSRF secret")
        if not 30 <= self.reauth_ttl_seconds <= 600:
            raise ValueError("invalid account verification lifetime")


@dataclass(frozen=True)
class AccountDataConfig:
    export_ttl_seconds: int = 3600
    export_max_bytes: int = 128 * 1024 * 1024
    export_max_file_bytes: int = 16 * 1024 * 1024
    export_max_files: int = 5000
    export_timeout_seconds: int = 120
    cleanup_interval_seconds: int = 60
    cleanup_lease_seconds: int = 300

    def __post_init__(self) -> None:
        if not (
            60 <= self.export_ttl_seconds <= 86400
            and 1024 <= self.export_max_file_bytes <= self.export_max_bytes <= 1024**3
            and 1 <= self.export_max_files <= 100000
            and 5 <= self.export_timeout_seconds <= 600
            and 10 <= self.cleanup_interval_seconds <= 3600
            and 60 <= self.cleanup_lease_seconds <= 3600
        ):
            raise ValueError("invalid account data limits")


@dataclass(frozen=True)
class DraftEnhancementConfig:
    """内置草稿完善限制（功能始终提供，不经后台/YAML/env 覆盖；测试可显式注入）。"""

    # 与 OpenAI 兼容客户端的完成超时对齐。
    timeout_seconds: float = 120.0
    max_draft_chars: int = 12000
    max_context_chars: int = 6000
    max_excerpt_chars: int = 2000
    history_messages: int = 6
    max_parts: int = 128
    max_output_tokens: int = 4096

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if getattr(self, name) <= 0:
                raise ValueError(f"draft_enhancement.{name} must be positive")


@dataclass(frozen=True)
class LlmConfig:
    default_selection: str = "auto"
    allow_user_keys: bool = True
    encryption_key: str = field(default="", repr=False)
    catalog_path: str = "config/llm.catalog.yaml"
    # Local HTTP proxy for official OpenAI, Anthropic, and Google hosts. Empty = direct.
    egress_proxy: str = ""


@dataclass(frozen=True)
class ResourcesConfig:
    catalog_path: str = "config/resources.catalog.yaml"


@dataclass(frozen=True)
class McpConfig:
    """External MCP servers. v1: platform credentials only.

    ``mcp_server`` bindings live in the resource catalog; this block holds the
    platform-wide knobs that must not be scattered as literals (R6).
    """

    # Master switch: when False the client port is not injected and every
    # ``mcp.*`` tool reports a visible ``degraded`` result instead of a fake success.
    enabled: bool = True
    # stdio spawns a local process — off by default in multi-user deployments.
    allow_stdio: bool = False
    # Executable names (argv[0] basename) permitted for stdio when allow_stdio=True.
    # Empty tuple with allow_stdio=True means "any command" (dev only).
    stdio_allowlist: tuple[str, ...] = ()
    # SSRF guard for http/sse servers: reject loopback / private / link-local /
    # metadata hosts unless the operator opts in (self-hosted internal MCP).
    allow_private_urls: bool = False
    # Hard timeout for one tools/call round-trip.
    call_timeout_ms: int = 30_000
    # Pooled session recycled after this long without a call.
    idle_ttl_seconds: int = 600
    # tools/list results reused for this long before re-discovery.
    discovery_cache_ttl_seconds: int = 3_600
    # Cap on tools exposed per server after tool_filter (context budget guard).
    max_tools_per_server: int = 40
    # Cap on servers mounted sticky in one chat session.
    max_sticky_servers: int = 5
    # Optional public origin (e.g. https://atlas.example.com) for plugin OAuth callbacks
    # behind reverse proxies; empty falls back to request host/url_for.
    oauth_public_base_url: str = ""


@dataclass(frozen=True)
class CommunityConfig:
    star_write_max_requests: int = 30
    write_window_seconds: float = 60.0


@dataclass(frozen=True)
class AuxiliaryVisionConfig:
    """辅助视觉模型。

    主模型明确不支持图片时，由这里选出的模型看图并产出自由文本分析。选型**不走**
    `ModelRouter` 的 Auto：Auto 可能再选到一个不支持视觉的模型，也会被
    ``has_multimodal`` 规则二次触发。出厂关闭（见 ``atlas.default.yaml``）：文本
    主模型不看图，也不再自动降级。
    """

    enabled: bool = False
    selection: str | None = None
    fallback_chain: tuple[str, ...] = ()
    timeout_seconds: float = 60.0
    max_output_tokens: int = 4096
    prompt_version: str = "v1"


@dataclass(frozen=True)
class MultimodalConfig:
    """工作区附件与视觉读图配置。"""

    enabled: bool = True
    # 单条用户消息最多附带的上传文件数。
    max_attachments_per_query: int = 20
    # 兼容保留字段；旧 yaml 仍可解析。
    max_images_per_query: int = 8
    # 单张图片的原始字节软上限（仅作旧配置兼容；上传本身走工作区分片上限）。
    max_image_bytes: int = 10 * 1024 * 1024
    # 单边像素上限（对齐 Anthropic 多图 2000px 硬限）。
    max_image_dimension_px: int = 2000
    # 单张图片经 base64 编码后的字节上限（4.5 MiB，为 5 MiB 厂商硬限留余量）。
    max_image_base64_bytes: int = 4_718_592
    # 单张图片的解码前像素总数上限；挡解压炸弹同时兼容高分科研图。
    max_image_pixels: int = 100_000_000
    # 单次请求内所有图片编码后的安全熔断上限（50 MiB，对齐主流厂商上限）。
    # 日常多图不触发滑动裁剪，由准确视觉 token 估算与 85% 语义压缩自然消化；
    # 上游网关若仍报 413/超张数，由编排层被动触发剥图压缩恢复。
    max_request_image_bytes: int = 50 * 1024 * 1024
    # 进程内归一化图像 LRU 缓存上限（默认 256 MiB），保热会话 Prompt Cache。
    image_cache_max_bytes: int = 256 * 1024 * 1024
    auxiliary_vision: AuxiliaryVisionConfig = field(default_factory=AuxiliaryVisionConfig)


@dataclass(frozen=True)
class OrchestrationConfig:
    # 单次 process_query 迭代预算（0=不限制）；设上限时最后一轮撤工具收尾。
    max_iterations: int = 1024
    # 后台作业自动唤醒护栏：链深度 + 总唤醒阀 + 合批窗 + 长尾超时兜底。
    job_wake_max_chain_depth: int = 5
    job_wake_max_total_per_turn: int = 20
    job_wake_coalesce_seconds: float = 2.0
    job_wake_barrier_stall_seconds: float = 300.0
    job_wake_barrier_max_hold_seconds: float = 900.0
    # 子代理（delegate）会话的默认预算与护栏；深度固定单层 MAX_SUBAGENT_DEPTH = 1。
    subagent_max_iterations: int = 512
    subagent_max_concurrency: int = 4
    subagent_timeout_seconds: int = 600
    subagent_max_summary_chars: int = 24_000
    tool_calling_mode: ToolCallingMode = "generic"
    tool_call_repair_max_attempts: int = 3
    llm_retry: LlmRetryConfig = field(default_factory=LlmRetryConfig)
    llm_circuit: LlmCircuitConfig = field(default_factory=LlmCircuitConfig)
    llm_fallback: LlmFallbackConfig = field(default_factory=LlmFallbackConfig)
    compression: CompressionConfig = field(default_factory=CompressionConfig)
    compaction: CompactionConfig = field(default_factory=CompactionConfig)
    tool_policy: ToolPolicyConfig = field(default_factory=ToolPolicyConfig)
    multimodal: MultimodalConfig = field(default_factory=MultimodalConfig)
    # 用户 Agent 审批默认模式：auto（默认直接执行） / confirm（外部高风险需确认）
    default_permission_level: str = "auto"
    # 工具权限确认超时（秒，内置默认，超时固定拒绝，不经外部配置）。
    permission_timeout_seconds: float = 60.0
    # Agent 墙钟时区（IANA）；None = 跟进程本地时区
    timezone: str | None = None


@dataclass(frozen=True)
class StorageConfig:
    root: str = "./data/workspace"
    # Folder zip download caps.
    zip_max_files: int = 5000
    zip_max_bytes: int = 2 * 1024 * 1024 * 1024
    # Chunked upload: per-file / per-chunk caps checked at init.
    upload_max_file_bytes: int = 20 * 1024 * 1024 * 1024
    upload_max_chunk_bytes: int = 64 * 1024 * 1024
    # Abandoned staging sessions (no chunk written for this long) are swept.
    upload_staging_ttl_seconds: int = 24 * 3600
    upload_staging_sweep_interval_seconds: int = 3600
    # Per-user default storage quota in bytes; None = unlimited.
    # Managed solely via admin platform key ``storage.default_quota_bytes``.
    default_quota_bytes: int | None = None
    quota_scan_poll_seconds: int = 5
    # 8 fills NAS latency on small workspace dirs. The default thread pool is
    # shared with uploads and listings (about 32 threads), so a higher cap
    # queues behind the same workers instead of finishing sooner.
    quota_scan_concurrency: int = 8
    quota_full_rescan_interval_seconds: int = 24 * 3600


@dataclass(frozen=True)
class MemoryConfig:
    """Personal memory: total budget for both sections, headings included."""

    max_tokens: int = 2500


@dataclass(frozen=True)
class AssistantConfig:
    """Personal assistant read tools."""

    turn_list_limit: int = 20
    turn_preview_chars: int = 400
    # 一页必须低于 compression.tool_result_max_chars，否则整页被折叠成预览（loader 会夹住）。
    turn_read_page_chars: int = 40_000
    overview_list_limit: int = 20
    file_read_max_bytes: int = 5 * 1024 * 1024


@dataclass(frozen=True)
class DreamConfig:
    """Personal assistant background Dream consolidation & emergent insights."""

    enabled: bool = True
    model: str | None = None
    max_iterations: int = 256
    scan_interval_seconds: int = 600
    max_concurrency: int = 4
    cooldown_hours: int = 24
    dismiss_backoff_hours: int = 72
    dismiss_backoff_threshold: int = 3
    min_new_assistant_turns: int = 3
    min_new_project_turns: int = 3
    max_input_turns_per_run: int = 30
    max_open_loops: int = 10
    open_loop_ttl_days: int = 14
    insight_ttl_days: int = 7
    insight_cooldown_hours: int = 24
    max_memory_backups: int = 3
    max_memory_adds_per_run: int = 1
    max_profile_delete_ratio: float = 0.5


@dataclass(frozen=True)
class HpcBackendConfig:
    """A named HPC backend. ``client_type`` selects the adapter (built-in ``mock``
    or a plugin-registered type); ``client_config`` holds its endpoint/credentials."""

    id: str
    client_type: str = "mock"
    client_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HpcConfig:
    enabled: bool = False
    client_type: str = "mock"
    backends: tuple[HpcBackendConfig, ...] = ()


@dataclass(frozen=True)
class RemoteComputeConfig:
    """User-managed remote SSH compute hosts (built-in BYO compute)."""

    enabled: bool = True
    # SSRF guard: reject loopback / RFC1918 / link-local / metadata IPs unless opted in.
    allow_private_hosts: bool = False
    # Explicit CIDR allowlist for self-hosted deployments reaching internal lab clusters.
    allowed_cidrs: tuple[str, ...] = ()
    # Fail closed unless ATLAS_ENCRYPTION_KEY is set (>=16 chars) before storing SSH secrets.
    allow_dev_encryption_key: bool = False
    connect_timeout_seconds: float = 15.0
    exec_default_timeout_seconds: float = 120.0
    exec_max_timeout_seconds: float = 600.0
    max_output_bytes: int = 200_000
    max_sync_file_bytes: int = 2 * 1024 * 1024 * 1024
    max_connections_per_user: int = 4
    idle_ttl_seconds: int = 300
    job_poll_seconds: float = 10.0


@dataclass(frozen=True)
class EgressProxyConfig:
    """Unified streaming egress proxy for ordinary networked sandbox traffic."""

    mode: Literal["legacy_bridge", "proxy"] = "proxy"
    listen_host: str = "0.0.0.0"
    port: int = 8767
    advertised_host: str = "egress-proxy"
    network: str = "atlas-sandbox-proxy"
    allow_cidrs: tuple[str, ...] = ()
    allowed_domains: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()
    # Proxy-side upstream DNS servers (empty = inherit host/cluster resolver).
    upstream_dns: tuple[str, ...] = ()
    max_connections: int = 256
    max_connections_per_client: int = 32
    max_header_bytes: int = 65536
    request_timeout_seconds: float = 300.0
    connect_timeout_seconds: float = 30.0

    @property
    def url(self) -> str:
        return f"http://{self.advertised_host}:{self.port}"


@dataclass(frozen=True)
class SecretEgressConfig:
    enabled: bool = True
    listen_host: str = "0.0.0.0"
    # 0 = auto (8766 inside Docker container; ephemeral free port on bare host).
    port: int = 0
    # Empty = auto ("sandbox-runner" inside Docker container; "host.docker.internal" on bare host).
    advertised_host: str = ""
    network: str = "atlas-secret-egress"
    # Empty = strict global public IPs only (optional CIDR allowlist for local dev Fake-IP).
    allow_cidrs: tuple[str, ...] = ()
    max_grants: int = 128
    max_connections: int = 128
    max_header_bytes: int = 65536
    max_request_bytes: int = 16 * 1024 * 1024
    max_response_bytes: int = 16 * 1024 * 1024
    request_timeout_seconds: float = 300.0


DEFAULT_EXEC_MAX_OUTPUT_BYTES = 262_144
DEFAULT_EXEC_MAX_SPILL_BYTES = 64 * 1024 * 1024


_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_MEMORY_LIMIT_RE = re.compile(r"^(?:[1-9]\d*(?:\.\d+)?[mMgG][bB]?|[1-9]\d*)$")


@dataclass(frozen=True)
class SandboxProfileConfig:
    """Server-side whitelisted sandbox environment profile (never raw client image)."""

    id: str
    image: str
    cpu_limit: float | None = None
    memory_limit: str | None = None
    pids_limit: int | None = None
    network_mode: str | None = None

    def __post_init__(self) -> None:
        if not self.id or not _PROFILE_ID_RE.fullmatch(self.id):
            raise ValueError(f"invalid sandbox profile id: {self.id!r}")
        if not self.image or self.image.startswith("-") or any(ch.isspace() for ch in self.image):
            raise ValueError(f"invalid sandbox profile image: {self.image!r}")
        if self.cpu_limit is not None and self.cpu_limit <= 0:
            raise ValueError(f"invalid sandbox profile cpu_limit: {self.cpu_limit}")
        if self.memory_limit is not None and not _MEMORY_LIMIT_RE.fullmatch(
            self.memory_limit.strip()
        ):
            raise ValueError(f"invalid sandbox profile memory_limit: {self.memory_limit!r}")
        if self.pids_limit is not None and self.pids_limit < 16:
            raise ValueError(f"invalid sandbox profile pids_limit: {self.pids_limit}")


@dataclass(frozen=True)
class ContainerConfig:
    runtime: Literal["sandbox", "host", "docker", "disabled", "local_restricted"] = "sandbox"
    default_image: str = "atlas-sandbox:latest"
    profiles: tuple[SandboxProfileConfig, ...] = ()
    sandbox_url: str = "http://127.0.0.1:8010"
    sandbox_token: str = ""
    # Reachable *from the sandbox-runner* so detached jobs can POST completion.
    callback_base_url: str = "http://127.0.0.1:8000"
    shared_conda_root: str = "./data/sandbox/conda"
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_timeout_seconds: float = MAX_TIMEOUT_SECONDS
    memory_limit: str = "1g"
    cpu_limit: float = 1.0
    pids_limit: int = 256
    shm_size: str = "512m"
    tmpfs_size: str = "512m"
    nofile_limit: int = 4096
    # Foreground exec per-stream in-memory cap (256 KiB); overflow spills to
    # /workspace/.jobs/tool-outputs/ (capped at exec_max_spill_bytes, default 64 MiB).
    exec_max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES
    exec_max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES
    # Docker network for exec containers. `bridge` = default host-routed bridge (dev);
    # named bridge (e.g. `atlas-sandbox-egress` with enable_icc=false + host DOCKER-USER
    # firewall) = isolated public internet without container-to-container or VPC/metadata access;
    # `none` = fully isolated (also denies protected executions). Credential-bearing runs
    # use secret_egress.network so they can reach the trusted proxy.
    network_mode: str = "bridge"
    # Optional OCI runtime for sandbox containers (e.g. `runsc` for gVisor).
    # Empty uses Docker's default runtime (`runc`).
    oci_runtime: str = ""
    # Optional DNS servers for legacy_bridge gVisor resolv.conf (empty = built-in defaults).
    gvisor_dns_servers: tuple[str, ...] = ()
    # Guarded warm container lease pool (reused only for ordinary interactive exec & filesystem;
    # secret_egress and background jobs always run in dedicated containers).
    warm_pool_enabled: bool = True
    warm_pool_idle_ttl_seconds: float = 300.0
    warm_pool_max_containers: int = 32
    warm_pool_max_age_seconds: float = 3600.0
    egress_proxy: EgressProxyConfig = field(default_factory=EgressProxyConfig)
    secret_egress: SecretEgressConfig = field(default_factory=SecretEgressConfig)

    def profile_map(
        self, *, default_image_override: str | None = None
    ) -> dict[str, SandboxProfileConfig]:
        """Return whitelisted profile_id -> SandboxProfileConfig including implicit ``default``."""
        mapping = {item.id: item for item in self.profiles}
        effective_default = (default_image_override or self.default_image).strip()
        if "default" not in mapping:
            mapping["default"] = SandboxProfileConfig(id="default", image=effective_default)
        elif default_image_override:
            base = mapping["default"]
            mapping["default"] = SandboxProfileConfig(
                id="default",
                image=effective_default,
                cpu_limit=base.cpu_limit,
                memory_limit=base.memory_limit,
                pids_limit=base.pids_limit,
                network_mode=base.network_mode,
            )
        return mapping

    def resolve_profile(
        self, profile_id: str | None, *, default_image_override: str | None = None
    ) -> SandboxProfileConfig:
        """Resolve a requested profile_id against the server whitelist; unknown ids fail closed."""
        key = (profile_id or "default").strip() or "default"
        mapping = self.profile_map(default_image_override=default_image_override)
        profile = mapping.get(key)
        if profile is None:
            raise ValueError(f"unknown sandbox profile: {key!r}")
        return profile


@dataclass(frozen=True)
class NotificationsConfig:
    sms_provider: Literal["log"] = "log"
    verification_ttl_seconds: int = 180
    min_send_interval_seconds: int = 60


SearchProvider = Literal["duckduckgo", "tavily", "anysearch", "doubao"]


@dataclass(frozen=True)
class SearchConfig:
    """Builtin ``web_search`` backend selection and API keys (R6)."""

    provider: SearchProvider = "tavily"
    tavily_api_key: str = ""
    anysearch_api_key: str = ""
    doubao_api_key: str = ""


@dataclass(frozen=True)
class MonitoringConfig:
    log_level: str = "INFO"
    metrics_enabled: bool = True
    tracing_enabled: bool = False
    otel_service_name: str = "atlas"


@dataclass(frozen=True)
class RedisConfig:
    enabled: bool = False
    url: str = "redis://127.0.0.1:6379/0"
    # Per-connection socket timeouts (seconds) for the shared command pool.
    socket_timeout: float = 5.0
    socket_connect_timeout: float = 5.0
    # Upper bound on connections in the shared command pool.
    max_connections: int = 32
    # Auto-retry attempts on transient ConnectionError/TimeoutError.
    retry_attempts: int = 2
    # Dedicated WS fan-out (pub/sub) pool: publish is high-frequency and
    # best-effort, so it gets a more lenient write timeout and its own pool
    # to avoid starving latency-sensitive lock/lease/counter commands.
    fanout_socket_timeout: float = 15.0
    fanout_max_connections: int = 16


@dataclass(frozen=True)
class RuntimeObservabilityConfig:
    """Runtime presence / agent-run index knobs."""

    # Deployment topology (decoupled from Redis reachability): True for single-instance
    # deployments (in-memory or single Redis); set False only for multi-instance clusters.
    single_instance: bool = True
    # How often each instance republishes its snapshot of running agent runs.
    presence_heartbeat_seconds: float = 5.0
    # Snapshot TTL: an instance that stops heartbeating drops out of the
    # aggregate after this long. Must stay comfortably above the heartbeat.
    presence_ttl_seconds: int = 15
    # Startup & periodic reclaim: runs whose heartbeat is older than this are declared
    # interrupted, so a killed process cannot leave the UI spinning forever.
    run_stale_after_seconds: int = 60


@dataclass(frozen=True)
class ProviderExtensionsConfig:
    """Opt-in assembly policy for third-party ``atlas.providers`` entry points (R6)."""

    enabled: bool = False
    allowlist: tuple[str, ...] | None = None
    denylist: tuple[str, ...] = ()
    on_conflict: Literal["skip", "override", "raise"] = "skip"
    on_error: Literal["skip", "raise"] = "skip"


@dataclass(frozen=True)
class PluginsConfig:
    """Deployment capability packs & opt-in provider entry-point assembly."""

    seed_dir: str = "plugins/official-connectors"
    providers: ProviderExtensionsConfig = field(default_factory=ProviderExtensionsConfig)


@dataclass(frozen=True)
class EditionConfig:
    """发行版能力开关。不影响业务分支，仅用于配置与打包。"""

    product: Literal["community", "platform", "enterprise"] = "community"
    org_model: Literal["off", "single", "multi"] = "single"


@dataclass(frozen=True)
class AtlasSettings:
    """Runtime settings snapshot after merge: default → yaml → env."""

    app_name: str = "atlas"
    debug: bool = False
    cors_allow_origins: tuple[str, ...] = ()
    config_path: Path | None = None
    orchestration: OrchestrationConfig = field(default_factory=OrchestrationConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    account_data: AccountDataConfig = field(default_factory=AccountDataConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    draft_enhancement: DraftEnhancementConfig = field(default_factory=DraftEnhancementConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    assistant: AssistantConfig = field(default_factory=AssistantConfig)
    dream: DreamConfig = field(default_factory=DreamConfig)
    hpc: HpcConfig = field(default_factory=HpcConfig)
    remote_compute: RemoteComputeConfig = field(default_factory=RemoteComputeConfig)
    container: ContainerConfig = field(default_factory=ContainerConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    monitoring: MonitoringConfig = field(default_factory=MonitoringConfig)
    runtime: RuntimeObservabilityConfig = field(default_factory=RuntimeObservabilityConfig)
    redis: RedisConfig = field(default_factory=RedisConfig)
    resources: ResourcesConfig = field(default_factory=ResourcesConfig)
    plugins: PluginsConfig = field(default_factory=PluginsConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    community: CommunityConfig = field(default_factory=CommunityConfig)
    edition: EditionConfig = field(default_factory=EditionConfig)
    db_overrides_enabled: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
