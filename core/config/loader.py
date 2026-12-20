"""Configuration loader — deployment-layer defaults → yaml → env (23 platform keys are DB-only)."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import yaml

from core.config.models import (
    AccountDataConfig,
    AssistantConfig,
    AtlasSettings,
    AuthConfig,
    AuxiliaryVisionConfig,
    CommunityConfig,
    CompactionConfig,
    CompressionConfig,
    ContainerConfig,
    DatabaseConfig,
    DraftEnhancementConfig,
    DreamConfig,
    EditionConfig,
    EgressProxyConfig,
    HpcBackendConfig,
    HpcConfig,
    LlmConfig,
    McpConfig,
    MemoryConfig,
    MonitoringConfig,
    MultimodalConfig,
    NotificationsConfig,
    OrchestrationConfig,
    PluginsConfig,
    ProviderExtensionsConfig,
    RedisConfig,
    RemoteComputeConfig,
    ResourcesConfig,
    RuntimeObservabilityConfig,
    SandboxProfileConfig,
    SearchConfig,
    SecretEgressConfig,
    StorageConfig,
    ToolPolicyConfig,
)
from core.paths import project_root

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "atlas.default.yaml"

_ENV_BOOL = {"1", "true", "yes", "on"}


def load_settings(*, config_path: Path | None = None) -> AtlasSettings:
    """Load settings; env overrides win over yaml over built-in defaults."""
    if os.getenv("ATLAS_LOAD_DOTENV", "1").lower() not in {"0", "false", "no"}:
        _load_dotenv()
    path = config_path or _env_path("ATLAS_CONFIG") or DEFAULT_CONFIG_PATH
    merged = _default_dict()
    if path.is_file():
        merged = _deep_merge(merged, _load_yaml(path))
    merged = _apply_env_overrides(merged)
    return _to_settings(merged, config_path=path)


def _default_dict() -> dict[str, Any]:
    return {
        "app": {"name": "atlas", "debug": False, "cors_allow_origins": []},
        "orchestration": {
            "job_wake_max_chain_depth": 5,
            "job_wake_max_total_per_turn": 20,
            "job_wake_coalesce_seconds": 2.0,
            "tool_calling_mode": "generic",
            # 重试/熔断/降级与 9 项 Agent 运行策略、压缩/工具内部阈值
            # 刻意不进 yaml/env：前者为内置默认值，9 项运行策略仅经后台 app_config 覆盖。
            "compression": {
                "context_window": 8192,
                "tool_result_max_tokens": 15_000,
                "tool_result_round_max_tokens": 50_000,
            },
            "compaction": {
                "summarize_max_output_tokens": 32768,
            },
            "tool_policy": {
                "readonly_tools": [],
                "side_effect_tools": [],
            },
            "timezone": None,
        },
        "database": {"url": "sqlite+aiosqlite:///./data/atlas.db"},
        "auth": {},
        "llm": {
            "catalog_path": "config/llm.catalog.yaml",
        },
        "storage": {"root": "./data/workspace"},
        "memory": {"max_tokens": 2500},
        "resources": {"catalog_path": "config/resources.catalog.yaml"},
        "plugins": {
            "seed_dir": "plugins/official-connectors",
            "providers": {
                "enabled": False,
                "allowlist": None,
                "denylist": [],
                "on_conflict": "skip",
                "on_error": "skip",
            },
        },
        "mcp": {
            "enabled": True,
            "allow_stdio": False,
            "stdio_allowlist": [],
            "allow_private_urls": False,
            "idle_ttl_seconds": 600,
            "oauth_public_base_url": "",
        },
        "community": {
            "star_write_max_requests": 30,
            "write_window_seconds": 60.0,
        },
        "hpc": {"enabled": False, "client_type": "mock"},
        "remote_compute": {
            "enabled": True,
            "allow_private_hosts": False,
            "allowed_cidrs": [],
            "allow_dev_encryption_key": False,
            "connect_timeout_seconds": 15.0,
            "exec_default_timeout_seconds": 120.0,
            "exec_max_timeout_seconds": 600.0,
            "max_output_bytes": 200_000,
            "max_sync_file_bytes": 2 * 1024 * 1024 * 1024,
            "max_connections_per_user": 4,
            "idle_ttl_seconds": 300,
            "job_poll_seconds": 10.0,
        },
        "container": {
            "runtime": "host",
            "default_image": "python:3.12-slim",
            "timeout_seconds": 900,
            "max_timeout_seconds": 3600,
            "callback_base_url": "http://127.0.0.1:8000",
            "exec_max_output_bytes": 262_144,
            "exec_max_spill_bytes": 64 * 1024 * 1024,
        },
        "notifications": {
            "sms_provider": "log",
        },
        "search": {
            "tavily_api_key": "",
            "anysearch_api_key": "",
            "doubao_api_key": "",
        },
        "monitoring": {
            "log_level": "INFO",
            "metrics_enabled": True,
            "tracing_enabled": False,
            "otel_service_name": "atlas",
        },
        "runtime": {
            "single_instance": True,
            "presence_heartbeat_seconds": 5.0,
            "presence_ttl_seconds": 15,
            "run_stale_after_seconds": 60,
        },
        "redis": {
            "enabled": False,
            "url": "redis://127.0.0.1:6379/0",
        },
        "edition": {
            "product": "community",
            "org_model": "single",
        },
        "db_overrides_enabled": False,
    }


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    return data if isinstance(data, dict) else {}


def _apply_env_overrides(data: dict[str, Any]) -> dict[str, Any]:
    result = _deep_merge({}, data)
    app = result.setdefault("app", {})
    orch = result.setdefault("orchestration", {})

    if raw := os.getenv("ATLAS_DEBUG"):
        app["debug"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_APP_NAME"):
        app["name"] = raw
    if (raw := os.getenv("ATLAS_CORS_ALLOW_ORIGINS")) is not None:
        app["cors_allow_origins"] = [
            cleaned for item in raw.split(",") if (cleaned := item.strip().rstrip("/"))
        ]
    if raw := os.getenv("ATLAS_TOOL_CALLING_MODE"):
        orch["tool_calling_mode"] = raw
    if raw := os.getenv("ATLAS_ORCHESTRATION_TIMEZONE"):
        orch["timezone"] = raw.strip() or None
    llm = result.setdefault("llm", {})
    if raw := (os.getenv("ATLAS_ENCRYPTION_KEY") or "").strip():
        llm["encryption_key"] = raw
    if (raw := os.getenv("ATLAS_LLM_EGRESS_PROXY")) is not None:
        llm["egress_proxy"] = raw
    # NOTE: Provider API keys and base URLs are consumed directly by
    # EnvCredentialStore (apps/web_api/adapters/llm_credentials.py);
    # they are intentionally not mapped into AtlasSettings here.
    auth = result.setdefault("auth", {})
    for key in ("bootstrap_token",):
        if raw := os.getenv(f"ATLAS_AUTH_{key.upper()}"):
            auth[key] = raw
    if raw := os.getenv("ATLAS_AUTH_CSRF_SECRET"):
        auth["csrf_secret"] = raw
    if raw := os.getenv("ATLAS_AUTH_COOKIE_SECURE"):
        auth["cookie_secure"] = raw.lower() in {"1", "true", "yes"}
    if (raw := os.getenv("ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS")) is not None and raw.strip():
        auth["allow_public_snapshots"] = raw.strip().lower() in _ENV_BOOL
    edition = result.setdefault("edition", {})
    if raw := os.getenv("ATLAS_EDITION_PRODUCT"):
        edition["product"] = raw
    if raw := os.getenv("ATLAS_EDITION_ORG_MODEL"):
        edition["org_model"] = raw
    hpc = result.setdefault("hpc", {})
    if raw := os.getenv("ATLAS_HPC_ENABLED"):
        hpc["enabled"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_HPC_CLIENT_TYPE"):
        hpc["client_type"] = raw
    if raw_backends := os.getenv("ATLAS_HPC_BACKENDS_JSON"):
        try:
            parsed_backends = json.loads(raw_backends)
        except ValueError as exc:
            raise ValueError(f"invalid ATLAS_HPC_BACKENDS_JSON: {exc}") from exc
        if not isinstance(parsed_backends, list):
            raise ValueError("ATLAS_HPC_BACKENDS_JSON must be a JSON array")
        hpc["backends"] = parsed_backends
    elif (
        str(hpc.get("client_type") or "mock") != "mock"
        and not hpc.get("backends")
        and os.getenv("ATLAS_COMPUTE_URL")
    ):
        client_config: dict[str, Any] = {
            "endpoint": os.getenv("ATLAS_COMPUTE_URL", ""),
            "public_url": os.getenv("ATLAS_COMPUTE_PUBLIC_URL", ""),
            "token": os.getenv("ATLAS_COMPUTE_TOKEN", ""),
            "stage_root": os.getenv("ATLAS_COMPUTE_STAGE_ROOT", ""),
            "timeout_s": _env_float("ATLAS_COMPUTE_TIMEOUT_S", 30.0),
            "download_timeout_s": _env_float("ATLAS_COMPUTE_DOWNLOAD_TIMEOUT_S", 900.0),
            "collect_concurrency": _env_int("ATLAS_COMPUTE_COLLECT_CONCURRENCY", 4),
        }
        if transfer_cfg := _compute_transfer_env():
            client_config["transfer"] = transfer_cfg
        hpc["backends"] = [
            {
                "id": os.getenv("ATLAS_COMPUTE_BACKEND_ID", "atlas-compute"),
                "client_type": str(hpc.get("client_type")),
                "client_config": client_config,
            }
        ]
    container = result.setdefault("container", {})
    if raw := os.getenv("ATLAS_CONTAINER_RUNTIME"):
        container["runtime"] = raw
    egress = container.setdefault("secret_egress", {})
    for field, env_name in {
        "enabled": "ATLAS_SECRET_EGRESS_ENABLED",
        "listen_host": "ATLAS_SECRET_EGRESS_LISTEN_HOST",
        "port": "ATLAS_SECRET_EGRESS_PORT",
        "network": "ATLAS_SECRET_EGRESS_NETWORK",
    }.items():
        if (value := os.getenv(env_name)) is not None and value.strip():
            egress[field] = (
                value.strip().lower() in _ENV_BOOL if field == "enabled" else value.strip()
            )
    if (value := os.getenv("ATLAS_SECRET_EGRESS_HOST")) is not None:
        egress["advertised_host"] = value.strip()
    if (value := os.getenv("ATLAS_SECRET_EGRESS_ALLOW_CIDRS")) is not None:
        egress["allow_cidrs"] = [item.strip() for item in value.split(",") if item.strip()]
    if raw := os.getenv("ATLAS_SANDBOX_URL"):
        container["sandbox_url"] = raw.strip()
    if raw := os.getenv("ATLAS_SANDBOX_TOKEN"):
        container["sandbox_token"] = raw.strip()
    if raw := os.getenv("ATLAS_CALLBACK_BASE_URL"):
        container["callback_base_url"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_IMAGE"):
        container["default_image"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_SHARED_CONDA_ROOT"):
        container["shared_conda_root"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_NETWORK_MODE"):
        container["network_mode"] = raw
    if (raw := os.getenv("ATLAS_SANDBOX_OCI_RUNTIME")) is not None:
        container["oci_runtime"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_MEMORY_LIMIT"):
        container["memory_limit"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_CPU_LIMIT"):
        container["cpu_limit"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_PIDS_LIMIT"):
        container["pids_limit"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_SHM_SIZE"):
        container["shm_size"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_TMPFS_SIZE"):
        container["tmpfs_size"] = raw
    if raw := os.getenv("ATLAS_SANDBOX_NOFILE_LIMIT"):
        container["nofile_limit"] = raw
    # Warm-pool limits and egress-proxy mode/port/listeners are internal defaults
    # in core/config/models.py (always on by default; no kill-switch env clutter).
    egress_proxy = container.setdefault("egress_proxy", {})
    for field, env_name in {
        "advertised_host": "ATLAS_EGRESS_PROXY_HOST",
        "network": "ATLAS_EGRESS_PROXY_NETWORK",
    }.items():
        if (value := os.getenv(env_name)) is not None and value.strip():
            egress_proxy[field] = value.strip()
    for field, env_name in {
        "allow_cidrs": "ATLAS_EGRESS_PROXY_ALLOW_CIDRS",
        "upstream_dns": "ATLAS_EGRESS_PROXY_UPSTREAM_DNS",
    }.items():
        if (value := os.getenv(env_name)) is not None and value.strip():
            egress_proxy[field] = [item.strip() for item in value.split(",") if item.strip()]
    redis = result.setdefault("redis", {})
    if raw := os.getenv("ATLAS_REDIS_ENABLED"):
        redis["enabled"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_REDIS_URL"):
        redis["url"] = raw
    if raw := os.getenv("ATLAS_REDIS_SOCKET_TIMEOUT"):
        redis["socket_timeout"] = raw
    if raw := os.getenv("ATLAS_REDIS_MAX_CONNECTIONS"):
        redis["max_connections"] = raw
    runtime = result.setdefault("runtime", {})
    if raw := os.getenv("ATLAS_RUNTIME_SINGLE_INSTANCE"):
        runtime["single_instance"] = raw.lower() in _ENV_BOOL
    database = result.setdefault("database", {})
    if raw := os.getenv("ATLAS_DATABASE_URL"):
        database["url"] = raw
    if raw := os.getenv("ATLAS_DB_POOL_MIN_SIZE"):
        database["pool_min_size"] = int(raw)
    if raw := os.getenv("ATLAS_DB_POOL_MAX_SIZE"):
        database["pool_max_size"] = int(raw)
    storage = result.setdefault("storage", {})
    if raw := os.getenv("ATLAS_STORAGE_ROOT"):
        storage["root"] = raw
    resources = result.setdefault("resources", {})
    if (raw := os.getenv("ATLAS_RESOURCES_CATALOG")) is not None:
        resources["catalog_path"] = raw.strip()
    plugins = result.setdefault("plugins", {})
    if (raw := os.getenv("ATLAS_PLUGINS_SEED_DIR")) is not None:
        plugins["seed_dir"] = raw.strip()
    plugin_providers = plugins.setdefault("providers", {})
    if raw := os.getenv("ATLAS_PROVIDER_EXTENSIONS_ENABLED"):
        plugin_providers["enabled"] = raw.lower() in _ENV_BOOL
    if (raw := os.getenv("ATLAS_PROVIDER_EXTENSIONS_ALLOWLIST")) is not None:
        plugin_providers["allowlist"] = [item.strip() for item in raw.split(",") if item.strip()]
    if (raw := os.getenv("ATLAS_PROVIDER_EXTENSIONS_DENYLIST")) is not None:
        plugin_providers["denylist"] = [item.strip() for item in raw.split(",") if item.strip()]
    if raw := os.getenv("ATLAS_PROVIDER_EXTENSIONS_ON_CONFLICT"):
        plugin_providers["on_conflict"] = raw.strip().lower()
    if raw := os.getenv("ATLAS_PROVIDER_EXTENSIONS_ON_ERROR"):
        plugin_providers["on_error"] = raw.strip().lower()
    mcp = result.setdefault("mcp", {})
    if raw := os.getenv("ATLAS_MCP_ENABLED"):
        mcp["enabled"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_MCP_ALLOW_STDIO"):
        mcp["allow_stdio"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_MCP_STDIO_ALLOWLIST"):
        mcp["stdio_allowlist"] = [item.strip() for item in raw.split(",") if item.strip()]
    if raw := os.getenv("ATLAS_MCP_ALLOW_PRIVATE_URLS"):
        mcp["allow_private_urls"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_MCP_OAUTH_PUBLIC_BASE_URL"):
        mcp["oauth_public_base_url"] = raw.strip().rstrip("/")
    remote_compute = result.setdefault("remote_compute", {})
    if raw := os.getenv("ATLAS_REMOTE_COMPUTE_ENABLED"):
        remote_compute["enabled"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_REMOTE_COMPUTE_ALLOW_PRIVATE_HOSTS"):
        remote_compute["allow_private_hosts"] = raw.lower() in _ENV_BOOL
    if raw := os.getenv("ATLAS_REMOTE_COMPUTE_ALLOWED_CIDRS"):
        remote_compute["allowed_cidrs"] = [item.strip() for item in raw.split(",") if item.strip()]
    if raw := os.getenv("ATLAS_REMOTE_COMPUTE_ALLOW_DEV_ENCRYPTION_KEY"):
        remote_compute["allow_dev_encryption_key"] = raw.lower() in _ENV_BOOL
    community = result.setdefault("community", {})
    if raw := os.getenv("ATLAS_COMMUNITY_STAR_WRITE_MAX_REQUESTS"):
        community["star_write_max_requests"] = int(raw)
    if raw := os.getenv("ATLAS_COMMUNITY_WRITE_WINDOW_SECONDS"):
        community["write_window_seconds"] = float(raw)
    search = result.setdefault("search", {})
    # Prefer ATLAS_* ; accept vendor env names used by MCP / upstream docs.
    # Provider uses built-in default + admin platform DB override (not yaml/env).
    if raw := os.getenv("ATLAS_SEARCH_TAVILY_API_KEY") or os.getenv("TAVILY_API_KEY"):
        search["tavily_api_key"] = raw
    if raw := os.getenv("ATLAS_SEARCH_ANYSEARCH_API_KEY") or os.getenv("ANYSEARCH_API_KEY"):
        search["anysearch_api_key"] = raw
    if raw := os.getenv("ATLAS_SEARCH_DOUBAO_API_KEY") or os.getenv("DOUBAO_SEARCH_API_KEY"):
        search["doubao_api_key"] = raw
    return result


def _resolve_storage_root(raw: str) -> str:
    # Relative roots anchor at the repo, not the cwd: every consumer (filesystem
    # API, memory, skills, avatars) must land on the same directory.
    return str((project_root() / Path(raw).expanduser()).resolve())


def _to_settings(data: dict[str, Any], *, config_path: Path) -> AtlasSettings:
    app = data.get("app", {})
    orch = data.get("orchestration", {})
    mode = str(orch.get("tool_calling_mode", "generic"))
    if mode not in {"generic", "openai", "anthropic"}:
        mode = "generic"
    compression_raw = orch.get("compression", {})
    policy_raw = orch.get("tool_policy", {})
    database_raw = data.get("database", {})
    auth_raw = data.get("auth", {})
    llm_raw = data.get("llm", {})
    storage_raw = data.get("storage", {})
    hpc_raw = data.get("hpc", {})
    remote_compute_raw = data.get("remote_compute", {})
    container_raw = data.get("container", {})
    container_runtime = str(container_raw.get("runtime", "sandbox")).strip()
    if container_runtime not in {"sandbox", "host", "docker", "disabled", "local_restricted"}:
        raise ValueError(
            f"invalid container.runtime: {container_runtime!r} (expected 'disabled' or 'sandbox')"
        )
    search_raw = data.get("search", {})
    monitoring_raw = data.get("monitoring", {})
    runtime_raw = data.get("runtime", {})
    redis_raw = data.get("redis", {})
    resources_raw = data.get("resources", {})
    mcp_raw = data.get("mcp", {})
    community_raw = data.get("community", {})
    edition_raw = data.get("edition", {})
    raw_cors = app.get("cors_allow_origins", ())
    if isinstance(raw_cors, str):
        cors_origins = tuple(
            cleaned for item in raw_cors.split(",") if (cleaned := item.strip().rstrip("/"))
        )
    elif isinstance(raw_cors, (list, tuple)):
        cors_origins = tuple(
            cleaned for item in raw_cors if (cleaned := str(item).strip().rstrip("/"))
        )
    else:
        cors_origins = ()
    edition_product = str(edition_raw.get("product", "community"))
    if edition_product not in {"community", "platform", "enterprise"}:
        edition_product = "community"
    edition_org_model = str(edition_raw.get("org_model", "single"))
    if edition_org_model not in {"off", "single", "multi"}:
        edition_org_model = "single"
    return AtlasSettings(
        app_name=str(app.get("name", "atlas")),
        debug=bool(app.get("debug", False)),
        cors_allow_origins=cors_origins,
        config_path=config_path,
        orchestration=OrchestrationConfig(
            job_wake_max_chain_depth=max(0, int(orch.get("job_wake_max_chain_depth", 5))),
            job_wake_max_total_per_turn=max(0, int(orch.get("job_wake_max_total_per_turn", 20))),
            job_wake_coalesce_seconds=max(0.0, float(orch.get("job_wake_coalesce_seconds", 2.0))),
            tool_calling_mode=mode,  # type: ignore[arg-type]
            compression=CompressionConfig(
                context_window=int(compression_raw.get("context_window", 8192)),
                tool_result_max_tokens=int(compression_raw.get("tool_result_max_tokens", 15_000)),
                tool_result_round_max_tokens=int(
                    compression_raw.get("tool_result_round_max_tokens", 50_000)
                ),
            ),
            compaction=CompactionConfig(
                summarize_max_output_tokens=int(
                    (orch.get("compaction") or {}).get("summarize_max_output_tokens", 32_768)
                ),
            ),
            multimodal=_parse_multimodal(orch.get("multimodal", {})),
            tool_policy=ToolPolicyConfig(
                readonly_tools=frozenset(policy_raw.get("readonly_tools", [])),
                side_effect_tools=frozenset(policy_raw.get("side_effect_tools", [])),
            ),
            timezone=(
                str(raw).strip() if (raw := orch.get("timezone")) not in (None, "") else None
            ),
        ),
        database=DatabaseConfig(
            url=str(database_raw.get("url", "sqlite+aiosqlite:///./data/atlas.db")),
            pool_min_size=max(1, int(database_raw.get("pool_min_size", 2))),
            pool_max_size=max(
                max(1, int(database_raw.get("pool_min_size", 2))),
                int(database_raw.get("pool_max_size", 25)),
            ),
        ),
        auth=AuthConfig(
            csrf_secret=str(auth_raw.get("csrf_secret", "atlas-dev-csrf-secret")),
            cookie_secure=bool(auth_raw.get("cookie_secure", False)),
            allow_public_snapshots=bool(auth_raw.get("allow_public_snapshots", True)),
            absolute_session_ttl_hours=int(auth_raw.get("absolute_session_ttl_hours", 720)),
            reauth_ttl_seconds=int(auth_raw.get("reauth_ttl_seconds", 300)),
            bootstrap_token=str(auth_raw.get("bootstrap_token", "")),
            bootstrap_ttl_seconds=int(auth_raw.get("bootstrap_ttl_seconds", 1800)),
        ),
        account_data=AccountDataConfig(**data.get("account_data", {})),
        llm=LlmConfig(
            encryption_key=str(llm_raw.get("encryption_key") or ""),
            catalog_path=str(llm_raw.get("catalog_path", "config/llm.catalog.yaml")),
            egress_proxy=_parse_llm_egress_proxy(llm_raw.get("egress_proxy", "")),
        ),
        draft_enhancement=DraftEnhancementConfig(),
        storage=StorageConfig(
            root=_resolve_storage_root(str(storage_raw.get("root", "./data/workspace"))),
            zip_max_files=int(storage_raw.get("zip_max_files", 5000)),
            zip_max_bytes=int(storage_raw.get("zip_max_bytes", 2 * 1024 * 1024 * 1024)),
            upload_max_file_bytes=int(
                storage_raw.get("upload_max_file_bytes", StorageConfig.upload_max_file_bytes)
            ),
            upload_max_chunk_bytes=int(
                storage_raw.get("upload_max_chunk_bytes", StorageConfig.upload_max_chunk_bytes)
            ),
            upload_staging_ttl_seconds=int(
                storage_raw.get(
                    "upload_staging_ttl_seconds", StorageConfig.upload_staging_ttl_seconds
                )
            ),
            upload_staging_sweep_interval_seconds=int(
                storage_raw.get(
                    "upload_staging_sweep_interval_seconds",
                    StorageConfig.upload_staging_sweep_interval_seconds,
                )
            ),
            quota_scan_poll_seconds=int(
                storage_raw.get("quota_scan_poll_seconds", StorageConfig.quota_scan_poll_seconds)
            ),
            quota_scan_concurrency=int(
                storage_raw.get("quota_scan_concurrency", StorageConfig.quota_scan_concurrency)
            ),
            quota_full_rescan_interval_seconds=int(
                storage_raw.get(
                    "quota_full_rescan_interval_seconds",
                    StorageConfig.quota_full_rescan_interval_seconds,
                )
            ),
        ),
        memory=MemoryConfig(
            max_tokens=max(1, int((data.get("memory") or {}).get("max_tokens", 2500))),
        ),
        assistant=_parse_assistant(data.get("assistant")),
        dream=_parse_dream(data.get("dream")),
        hpc=HpcConfig(
            enabled=bool(hpc_raw.get("enabled", False)),
            client_type=str(hpc_raw.get("client_type", "mock")),
            backends=tuple(
                HpcBackendConfig(
                    id=str(backend.get("id", "")),
                    client_type=str(backend.get("client_type", "mock")),
                    client_config=dict(backend.get("client_config", {}) or {}),
                )
                for backend in (hpc_raw.get("backends") or [])
                if isinstance(backend, dict) and backend.get("id")
            ),
        ),
        remote_compute=_parse_remote_compute(remote_compute_raw),
        container=ContainerConfig(
            secret_egress=_parse_secret_egress(container_raw.get("secret_egress", {})),
            egress_proxy=_parse_egress_proxy(container_raw.get("egress_proxy", {})),
            runtime=container_runtime,  # type: ignore[arg-type]
            default_image=str(container_raw.get("default_image", "atlas-sandbox:latest")),
            profiles=_parse_sandbox_profiles(container_raw.get("profiles")),
            sandbox_url=str(container_raw.get("sandbox_url", "http://127.0.0.1:8010")),
            sandbox_token=str(container_raw.get("sandbox_token", "")),
            callback_base_url=str(container_raw.get("callback_base_url", "http://127.0.0.1:8000")),
            shared_conda_root=str(container_raw.get("shared_conda_root", "./data/sandbox/conda")),
            timeout_seconds=float(container_raw.get("timeout_seconds", 900)),
            max_timeout_seconds=float(container_raw.get("max_timeout_seconds", 3600)),
            memory_limit=str(container_raw.get("memory_limit", "1g")),
            cpu_limit=float(container_raw.get("cpu_limit", 1)),
            pids_limit=int(container_raw.get("pids_limit", 256)),
            shm_size=str(container_raw.get("shm_size", "512m") or "512m").strip(),
            tmpfs_size=str(container_raw.get("tmpfs_size", "512m") or "512m").strip(),
            nofile_limit=max(256, int(container_raw.get("nofile_limit", 4096))),
            exec_max_output_bytes=int(container_raw.get("exec_max_output_bytes", 262_144)),
            exec_max_spill_bytes=int(container_raw.get("exec_max_spill_bytes", 64 * 1024 * 1024)),
            network_mode=_container_network_mode(container_raw.get("network_mode", "bridge")),
            oci_runtime=_container_oci_runtime(container_raw.get("oci_runtime", "")),
            gvisor_dns_servers=tuple(
                str(s).strip()
                for s in (container_raw.get("gvisor_dns_servers") or ())
                if str(s).strip()
            ),
            warm_pool_enabled=bool(container_raw.get("warm_pool_enabled", True)),
            warm_pool_idle_ttl_seconds=max(
                10.0, float(container_raw.get("warm_pool_idle_ttl_seconds", 300.0))
            ),
            warm_pool_max_containers=max(1, int(container_raw.get("warm_pool_max_containers", 32))),
            warm_pool_max_age_seconds=max(
                60.0, float(container_raw.get("warm_pool_max_age_seconds", 3600.0))
            ),
        ),
        notifications=NotificationsConfig(),
        search=SearchConfig(
            tavily_api_key=str(search_raw.get("tavily_api_key", "") or ""),
            anysearch_api_key=str(search_raw.get("anysearch_api_key", "") or ""),
            doubao_api_key=str(search_raw.get("doubao_api_key", "") or ""),
        ),
        monitoring=MonitoringConfig(
            log_level=str(monitoring_raw.get("log_level", "INFO")),
            metrics_enabled=bool(monitoring_raw.get("metrics_enabled", True)),
            tracing_enabled=bool(monitoring_raw.get("tracing_enabled", False)),
            otel_service_name=str(monitoring_raw.get("otel_service_name", "atlas")),
        ),
        runtime=RuntimeObservabilityConfig(
            single_instance=bool(runtime_raw.get("single_instance", True)),
            presence_heartbeat_seconds=float(
                runtime_raw.get("presence_heartbeat_seconds", 5.0),
            ),
            presence_ttl_seconds=int(runtime_raw.get("presence_ttl_seconds", 15)),
            run_stale_after_seconds=int(runtime_raw.get("run_stale_after_seconds", 60)),
        ),
        redis=RedisConfig(
            enabled=bool(redis_raw.get("enabled", False)),
            url=str(redis_raw.get("url", "redis://127.0.0.1:6379/0")),
            socket_timeout=float(redis_raw.get("socket_timeout", 5.0)),
            socket_connect_timeout=float(redis_raw.get("socket_connect_timeout", 5.0)),
            max_connections=int(redis_raw.get("max_connections", 32)),
            retry_attempts=int(redis_raw.get("retry_attempts", 2)),
            fanout_socket_timeout=float(redis_raw.get("fanout_socket_timeout", 15.0)),
            fanout_max_connections=int(redis_raw.get("fanout_max_connections", 16)),
        ),
        resources=ResourcesConfig(
            catalog_path=""
            if resources_raw.get("catalog_path", "config/resources.catalog.yaml") is None
            else str(resources_raw.get("catalog_path", "config/resources.catalog.yaml")).strip(),
        ),
        plugins=PluginsConfig(
            seed_dir=""
            if (data.get("plugins") or {}).get("seed_dir", "plugins/official-connectors") is None
            else str(
                (data.get("plugins") or {}).get("seed_dir", "plugins/official-connectors")
            ).strip(),
            providers=_parse_provider_extensions((data.get("plugins") or {}).get("providers")),
        ),
        mcp=_parse_mcp(mcp_raw),
        community=CommunityConfig(
            star_write_max_requests=max(
                1,
                int(community_raw.get("star_write_max_requests", 30)),
            ),
            write_window_seconds=max(
                1.0,
                float(community_raw.get("write_window_seconds", 60.0)),
            ),
        ),
        edition=EditionConfig(
            product=edition_product,  # type: ignore[arg-type]
            org_model=edition_org_model,  # type: ignore[arg-type]
        ),
        db_overrides_enabled=bool(data.get("db_overrides_enabled", False)),
        extra={
            k: v
            for k, v in data.items()
            if k
            not in {
                "app",
                "orchestration",
                "database",
                "auth",
                "llm",
                "draft_enhancement",
                "storage",
                "assistant",
                "dream",
                "billing",
                "hpc",
                "remote_compute",
                "container",
                "notifications",
                "search",
                "monitoring",
                "redis",
                "collab",
                "session",
                "resources",
                "plugins",
                "mcp",
                "community",
                "edition",
                "ui",
                "db_overrides_enabled",
            }
        },
    )


def _parse_provider_extensions(raw: Any) -> ProviderExtensionsConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = ProviderExtensionsConfig()
    allowlist_raw = data.get("allowlist", defaults.allowlist)
    if allowlist_raw is None:
        allowlist: tuple[str, ...] | None = None
    elif isinstance(allowlist_raw, str):
        allowlist = tuple(item.strip() for item in allowlist_raw.split(",") if item.strip())
    elif isinstance(allowlist_raw, (list, tuple)):
        allowlist = tuple(str(item).strip() for item in allowlist_raw if str(item).strip())
    else:
        allowlist = None

    denylist_raw = data.get("denylist", defaults.denylist)
    if isinstance(denylist_raw, str):
        denylist = tuple(item.strip() for item in denylist_raw.split(",") if item.strip())
    elif isinstance(denylist_raw, (list, tuple)):
        denylist = tuple(str(item).strip() for item in denylist_raw if str(item).strip())
    else:
        denylist = ()

    on_conflict = (
        str(data.get("on_conflict", defaults.on_conflict) or defaults.on_conflict).strip().lower()
    )
    if on_conflict not in {"skip", "override", "raise"}:
        raise ValueError(f"invalid plugins.providers.on_conflict: {on_conflict!r}")
    on_error = str(data.get("on_error", defaults.on_error) or defaults.on_error).strip().lower()
    if on_error not in {"skip", "raise"}:
        raise ValueError(f"invalid plugins.providers.on_error: {on_error!r}")

    return ProviderExtensionsConfig(
        enabled=bool(data.get("enabled", defaults.enabled)),
        allowlist=allowlist,
        denylist=denylist,
        on_conflict=on_conflict,  # type: ignore[arg-type]
        on_error=on_error,  # type: ignore[arg-type]
    )


def _parse_mcp(raw: Any) -> McpConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = McpConfig()
    allowlist_raw = data.get("stdio_allowlist", [])
    if isinstance(allowlist_raw, str):
        allowlist_raw = [item.strip() for item in allowlist_raw.split(",")]
    return McpConfig(
        enabled=bool(data.get("enabled", defaults.enabled)),
        allow_stdio=bool(data.get("allow_stdio", defaults.allow_stdio)),
        stdio_allowlist=tuple(
            str(item).strip() for item in (allowlist_raw or []) if str(item).strip()
        ),
        allow_private_urls=bool(data.get("allow_private_urls", defaults.allow_private_urls)),
        idle_ttl_seconds=max(0, int(data.get("idle_ttl_seconds", defaults.idle_ttl_seconds))),
        oauth_public_base_url=str(
            data.get("oauth_public_base_url", defaults.oauth_public_base_url) or ""
        )
        .strip()
        .rstrip("/"),
    )


def _parse_remote_compute(raw: Any) -> RemoteComputeConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = RemoteComputeConfig()
    cidrs_raw = data.get("allowed_cidrs") or ()
    cidrs = tuple(str(item).strip() for item in cidrs_raw if str(item).strip())
    default_timeout = max(
        1.0,
        float(data.get("exec_default_timeout_seconds", defaults.exec_default_timeout_seconds)),
    )
    max_timeout = max(
        default_timeout,
        float(data.get("exec_max_timeout_seconds", defaults.exec_max_timeout_seconds)),
    )
    return RemoteComputeConfig(
        enabled=bool(data.get("enabled", defaults.enabled)),
        allow_private_hosts=bool(data.get("allow_private_hosts", defaults.allow_private_hosts)),
        allowed_cidrs=cidrs,
        allow_dev_encryption_key=bool(
            data.get("allow_dev_encryption_key", defaults.allow_dev_encryption_key)
        ),
        connect_timeout_seconds=max(
            1.0,
            float(data.get("connect_timeout_seconds", defaults.connect_timeout_seconds)),
        ),
        exec_default_timeout_seconds=default_timeout,
        exec_max_timeout_seconds=max_timeout,
        max_output_bytes=max(1024, int(data.get("max_output_bytes", defaults.max_output_bytes))),
        max_sync_file_bytes=max(
            1024, int(data.get("max_sync_file_bytes", defaults.max_sync_file_bytes))
        ),
        max_connections_per_user=max(
            1, int(data.get("max_connections_per_user", defaults.max_connections_per_user))
        ),
        idle_ttl_seconds=max(10, int(data.get("idle_ttl_seconds", defaults.idle_ttl_seconds))),
        job_poll_seconds=max(1.0, float(data.get("job_poll_seconds", defaults.job_poll_seconds))),
    )


_DOCKER_NETWORK_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_OCI_RUNTIME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")


def _container_network_mode(raw: Any) -> str:
    value = str(raw or "bridge").strip()
    lowered = value.lower()
    if lowered in {"bridge", "none"}:
        return lowered
    if lowered in {"host", "default"} or not _DOCKER_NETWORK_RE.fullmatch(value):
        raise ValueError(f"invalid sandbox network_mode: {raw!r}")
    return value


def _container_oci_runtime(raw: Any) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    if not _OCI_RUNTIME_RE.fullmatch(value):
        raise ValueError(f"invalid sandbox oci_runtime: {raw!r}")
    return value


def _parse_assistant(raw: Any) -> AssistantConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = AssistantConfig()
    collapse_at = CompressionConfig.tool_result_max_chars
    page = int(data.get("turn_read_page_chars", defaults.turn_read_page_chars))
    return AssistantConfig(
        turn_list_limit=max(1, int(data.get("turn_list_limit", defaults.turn_list_limit))),
        turn_preview_chars=max(1, int(data.get("turn_preview_chars", defaults.turn_preview_chars))),
        turn_read_page_chars=max(1, min(page, collapse_at * 4 // 5)),
        overview_list_limit=max(
            1, int(data.get("overview_list_limit", defaults.overview_list_limit))
        ),
        file_read_max_bytes=max(
            1, int(data.get("file_read_max_bytes", defaults.file_read_max_bytes))
        ),
    )


def _parse_dream(raw: Any) -> DreamConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = DreamConfig()
    model_raw = data.get("model")
    model = str(model_raw).strip() if model_raw else None
    if model == "":
        model = None
    ratio = float(data.get("max_profile_delete_ratio", defaults.max_profile_delete_ratio))
    return DreamConfig(
        enabled=bool(data.get("enabled", defaults.enabled)),
        model=model,
        max_iterations=max(1, int(data.get("max_iterations", defaults.max_iterations))),
        scan_interval_seconds=max(
            5, int(data.get("scan_interval_seconds", defaults.scan_interval_seconds))
        ),
        max_concurrency=max(1, int(data.get("max_concurrency", defaults.max_concurrency))),
        cooldown_hours=max(0, int(data.get("cooldown_hours", defaults.cooldown_hours))),
        dismiss_backoff_hours=max(
            1, int(data.get("dismiss_backoff_hours", defaults.dismiss_backoff_hours))
        ),
        dismiss_backoff_threshold=max(
            1, int(data.get("dismiss_backoff_threshold", defaults.dismiss_backoff_threshold))
        ),
        min_new_assistant_turns=max(
            1, int(data.get("min_new_assistant_turns", defaults.min_new_assistant_turns))
        ),
        min_new_project_turns=max(
            1, int(data.get("min_new_project_turns", defaults.min_new_project_turns))
        ),
        max_input_turns_per_run=max(
            1, int(data.get("max_input_turns_per_run", defaults.max_input_turns_per_run))
        ),
        max_open_loops=max(1, int(data.get("max_open_loops", defaults.max_open_loops))),
        open_loop_ttl_days=max(1, int(data.get("open_loop_ttl_days", defaults.open_loop_ttl_days))),
        insight_ttl_days=max(1, int(data.get("insight_ttl_days", defaults.insight_ttl_days))),
        insight_cooldown_hours=max(
            0, int(data.get("insight_cooldown_hours", defaults.insight_cooldown_hours))
        ),
        max_memory_backups=max(1, int(data.get("max_memory_backups", defaults.max_memory_backups))),
        max_memory_adds_per_run=max(
            0, int(data.get("max_memory_adds_per_run", defaults.max_memory_adds_per_run))
        ),
        max_profile_delete_ratio=max(0.0, min(1.0, ratio)),
    )


def _parse_multimodal(raw: Any) -> MultimodalConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = MultimodalConfig()
    aux_raw = data.get("auxiliary_vision")
    aux_data = aux_raw if isinstance(aux_raw, dict) else {}
    aux_defaults = defaults.auxiliary_vision
    selection = aux_data.get("selection")
    return MultimodalConfig(
        enabled=bool(data.get("enabled", defaults.enabled)),
        max_attachments_per_query=int(
            data.get("max_attachments_per_query", defaults.max_attachments_per_query)
        ),
        max_images_per_query=int(data.get("max_images_per_query", defaults.max_images_per_query)),
        max_image_bytes=int(data.get("max_image_bytes", defaults.max_image_bytes)),
        max_image_dimension_px=int(
            data.get("max_image_dimension_px", defaults.max_image_dimension_px)
        ),
        max_image_base64_bytes=int(
            data.get("max_image_base64_bytes", defaults.max_image_base64_bytes)
        ),
        max_image_pixels=int(data.get("max_image_pixels", defaults.max_image_pixels)),
        max_request_image_bytes=int(
            data.get("max_request_image_bytes", defaults.max_request_image_bytes)
        ),
        image_cache_max_bytes=int(
            data.get("image_cache_max_bytes", defaults.image_cache_max_bytes)
        ),
        auxiliary_vision=AuxiliaryVisionConfig(
            enabled=bool(aux_data.get("enabled", aux_defaults.enabled)),
            selection=str(selection).strip() if selection else None,
            fallback_chain=tuple(
                str(item).strip()
                for item in aux_data.get("fallback_chain", [])
                if str(item).strip()
            ),
            timeout_seconds=float(aux_data.get("timeout_seconds", aux_defaults.timeout_seconds)),
            max_output_tokens=int(
                aux_data.get("max_output_tokens", aux_defaults.max_output_tokens)
            ),
            prompt_version=str(aux_data.get("prompt_version", aux_defaults.prompt_version)),
        ),
    )


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in overlay.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _env_path(key: str) -> Path | None:
    raw = os.getenv(key)
    return Path(raw) if raw else None


def _load_dotenv() -> None:
    """Load repo-root ``.env`` into os.environ (does not override existing vars).

    Supports standard ``KEY=value`` lines and a local-dev ``LLM:`` YAML section::

        LLM:
          deepseek: sk-xxx
          kimi: sk-yyy
          qwen: sk-zzz
          tencent: sk-xxx
          minimax: sk-xxx

    Each ``provider: key`` line inside the ``LLM:`` section is mapped to
    ``ATLAS_LLM_<PROVIDER_UPPER>_API_KEY`` so that ``EnvCredentialStore`` can
    consume them transparently.

    Production / Docker Compose must use flat ``ATLAS_LLM_*_API_KEY`` keys in
    ``.env.prod``: Compose ``env_file`` cannot parse YAML, and deploy sets
    ``ATLAS_LOAD_DOTENV=0`` so this helper does not run in the api container.
    """
    root = Path(__file__).resolve().parents[2]
    env_path = root / ".env"
    if not env_path.is_file():
        return
    lines = env_path.read_text(encoding="utf-8").splitlines()
    _parse_dotenv_lines(lines)


def _parse_dotenv_lines(lines: list[str]) -> None:
    """Parse ``.env`` lines — supports flat KEY=value and LLM: YAML section."""
    in_llm_section = False
    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        # --- blank / comment ---
        if not stripped or stripped.startswith("#"):
            continue

        # --- LLM: YAML section ---
        if not line[0].isspace() and stripped.endswith(":") and ":" not in stripped[:-1]:
            section = stripped[:-1].strip().lower()
            in_llm_section = section == "llm"
            continue

        if in_llm_section and line[0].isspace():
            _parse_llm_yaml_entry(stripped)
            continue

        # Exited the indented block → resume normal parsing
        in_llm_section = False

        # --- standard KEY=value ---
        entry = stripped
        if entry.startswith("export "):
            entry = entry[7:].strip()
        if "=" not in entry:
            continue
        key, _, value = entry.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_llm_yaml_entry(stripped: str) -> None:
    """Parse ``provider: api_key`` inside the LLM: section."""
    if ":" not in stripped:
        return
    provider, _, api_key = stripped.partition(":")
    provider = provider.strip().lower()
    api_key = api_key.strip()
    if len(api_key) >= 2 and api_key[0] == api_key[-1] and api_key[0] in "\"'":
        api_key = api_key[1:-1]
    if not provider or not api_key:
        return
    env_key = f"ATLAS_LLM_{provider.upper().replace('-', '_')}_API_KEY"
    if env_key not in os.environ:
        os.environ[env_key] = api_key


def _parse_llm_egress_proxy(raw: Any) -> str:
    """Accept an empty value or an ``http(s)`` URL on a loopback/private IP."""
    import ipaddress
    from urllib.parse import urlsplit

    if not isinstance(raw, str):
        raise ValueError("invalid llm egress proxy")
    value = raw.strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or not host
        or parsed.port is None
        or not 1 <= parsed.port <= 65535
    ):
        raise ValueError("invalid llm egress proxy")
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("invalid llm egress proxy") from exc
    blocked = (
        address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )
    if blocked or not (address.is_loopback or address.is_private):
        raise ValueError("invalid llm egress proxy")
    return value


def _parse_sandbox_profiles(raw: Any) -> tuple[SandboxProfileConfig, ...]:
    if not raw:
        return ()
    profiles: list[SandboxProfileConfig] = []
    if isinstance(raw, dict):
        items = [
            {"id": key, **(val if isinstance(val, dict) else {"image": val})}
            for key, val in raw.items()
        ]
    elif isinstance(raw, list):
        items = [item for item in raw if isinstance(item, dict)]
    else:
        return ()
    for item in items:
        pid = str(item.get("id") or "").strip()
        image = str(item.get("image") or "").strip()
        if not pid or not image:
            raise ValueError(f"sandbox profile entry requires non-empty id and image: {item!r}")
        cpu = float(item["cpu_limit"]) if item.get("cpu_limit") is not None else None
        mem = str(item["memory_limit"]).strip() if item.get("memory_limit") else None
        pids = int(item["pids_limit"]) if item.get("pids_limit") is not None else None
        net = _container_network_mode(item["network_mode"]) if item.get("network_mode") else None
        profiles.append(
            SandboxProfileConfig(
                id=pid,
                image=image,
                cpu_limit=cpu,
                memory_limit=mem,
                pids_limit=pids,
                network_mode=net,
            )
        )
    return tuple(profiles)


def _parse_egress_proxy(raw: Any) -> EgressProxyConfig:
    data = raw if isinstance(raw, dict) else {}
    defaults = EgressProxyConfig()
    mode = str(data.get("mode", defaults.mode)).strip().lower()
    if mode not in {"legacy_bridge", "proxy"}:
        raise ValueError(f"invalid container.egress_proxy.mode: {mode!r}")
    port = int(data.get("port", defaults.port))
    advertised_host = str(data.get("advertised_host", defaults.advertised_host)).strip()
    network = str(data.get("network", defaults.network)).strip()
    if (
        not 1 <= port <= 65535
        or not advertised_host
        or any(ch in advertised_host for ch in "/:@?#\\")
    ):
        raise ValueError("invalid container.egress_proxy port or advertised_host")
    if network.lower() in {"bridge", "none", "host", "default"} or not _DOCKER_NETWORK_RE.fullmatch(
        network
    ):
        raise ValueError(f"invalid container.egress_proxy.network: {network!r}")
    return EgressProxyConfig(
        mode=mode,  # type: ignore[arg-type]
        listen_host=str(data.get("listen_host", defaults.listen_host)),
        port=port,
        advertised_host=advertised_host,
        network=network,
        allow_cidrs=tuple(
            str(c).strip() for c in (data.get("allow_cidrs") or ()) if str(c).strip()
        ),
        allowed_domains=tuple(
            str(d).strip().lower() for d in (data.get("allowed_domains") or ()) if str(d).strip()
        ),
        blocked_domains=tuple(
            str(d).strip().lower() for d in (data.get("blocked_domains") or ()) if str(d).strip()
        ),
        upstream_dns=tuple(
            str(s).strip() for s in (data.get("upstream_dns") or ()) if str(s).strip()
        ),
        max_connections=max(1, int(data.get("max_connections", defaults.max_connections))),
        max_connections_per_client=max(
            1,
            int(data.get("max_connections_per_client", defaults.max_connections_per_client)),
        ),
        max_header_bytes=max(4096, int(data.get("max_header_bytes", defaults.max_header_bytes))),
        request_timeout_seconds=max(
            1.0, float(data.get("request_timeout_seconds", defaults.request_timeout_seconds))
        ),
        connect_timeout_seconds=max(
            1.0, float(data.get("connect_timeout_seconds", defaults.connect_timeout_seconds))
        ),
    )


def _parse_secret_egress(raw: Any) -> SecretEgressConfig:
    import ipaddress
    from dataclasses import fields

    data = raw if isinstance(raw, dict) else {}
    defaults = SecretEgressConfig()
    values: dict[str, Any] = {}
    for field in fields(defaults):
        default = getattr(defaults, field.name)
        value = data.get(field.name, default)
        if field.name == "allow_cidrs":
            items = value.split(",") if isinstance(value, str) else (value or ())
            cidrs = tuple(str(c).strip() for c in items if str(c).strip())
            for cidr in cidrs:
                ipaddress.ip_network(cidr, strict=False)
            values[field.name] = cidrs
        elif field.name == "advertised_host":
            values[field.name] = str(value or "").strip()
        elif isinstance(default, bool):
            values[field.name] = bool(value)
        else:
            values[field.name] = type(default)(value)
    config = SecretEgressConfig(**values)
    if not 0 <= config.port <= 65535 or any(
        character in config.advertised_host for character in "/:@?#\\"
    ):
        raise ValueError("invalid secret egress address")
    if (
        min(
            config.max_grants,
            config.max_connections,
            config.max_header_bytes,
            config.max_request_bytes,
            config.max_response_bytes,
            config.request_timeout_seconds,
        )
        <= 0
    ):
        raise ValueError("secret egress limits must be positive")
    return config


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"invalid integer for {name}: {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"invalid number for {name}: {raw!r}") from exc


def _compute_transfer_env() -> dict[str, Any] | None:
    """Build explicit ``client_config.transfer`` from ``ATLAS_COMPUTE_TRANSFER_TYPE``."""
    kind = str(os.getenv("ATLAS_COMPUTE_TRANSFER_TYPE") or "").strip().lower()
    if not kind:
        return None
    cfg: dict[str, Any] = {"type": kind}
    if (os.getenv("ATLAS_COMPUTE_TRANSFER_CONCURRENCY") or "").strip():
        cfg["concurrency"] = _env_int("ATLAS_COMPUTE_TRANSFER_CONCURRENCY", 4)
    elif (os.getenv("ATLAS_COMPUTE_COLLECT_CONCURRENCY") or "").strip():
        cfg["concurrency"] = _env_int("ATLAS_COMPUTE_COLLECT_CONCURRENCY", 4)
    if kind == "shared":
        cfg["root"] = str(os.getenv("ATLAS_COMPUTE_STAGE_ROOT") or "").strip()
    elif kind == "presigned":
        if (os.getenv("ATLAS_COMPUTE_PRESIGN_EXPIRES_S") or "").strip():
            cfg["expires_s"] = _env_int("ATLAS_COMPUTE_PRESIGN_EXPIRES_S", 3600)
    elif kind == "s3":
        raw_prefix = os.getenv("ATLAS_COMPUTE_S3_PREFIX")
        cfg.update(
            {
                "endpoint": str(os.getenv("ATLAS_COMPUTE_S3_ENDPOINT") or "").strip(),
                "region": str(os.getenv("ATLAS_COMPUTE_S3_REGION") or "").strip(),
                "bucket": str(os.getenv("ATLAS_COMPUTE_S3_BUCKET") or "").strip(),
                "prefix": "atlas-compute" if raw_prefix is None else raw_prefix.strip(),
                "access_key": str(os.getenv("ATLAS_COMPUTE_S3_ACCESS_KEY") or "").strip(),
                "secret_key": str(os.getenv("ATLAS_COMPUTE_S3_SECRET_KEY") or "").strip(),
                "addressing_style": str(
                    os.getenv("ATLAS_COMPUTE_S3_ADDRESSING_STYLE") or "auto"
                ).strip(),
            }
        )
    return cfg
