"""Locale overlays for resource kind forms and the official catalog.

Source of truth stays `zh-CN` in :mod:`core.resources.kind_forms` /
:mod:`core.resources.official_catalog`; this module only carries per-locale
overrides for user-visible text (`label` / `description` / `hint` /
`placeholder`). Identifiers (`name`, `kind`, option values) stay English.

Unknown locales fall back to `zh-CN`.
"""

from __future__ import annotations

from typing import Any

DEFAULT_LOCALE = "zh-CN"
SUPPORTED_LOCALES = ("zh-CN", "en-US")


def normalize_locale(raw: str | None) -> str:
    """把 `Accept-Language` 头或裸 tag 归一到受支持 locale，未知回落默认。"""
    value = (raw or "").strip()
    if not value:
        return DEFAULT_LOCALE
    for part in value.split(","):
        tag = part.split(";")[0].strip().lower()
        if not tag:
            continue
        if tag.startswith("zh"):
            return "zh-CN"
        if tag.startswith("en"):
            return "en-US"
    return DEFAULT_LOCALE


# kind → {"label", "description", "fields": {field_name: {"label"/"hint"/"placeholder"}}}
_EN_FORMS: dict[str, dict[str, Any]] = {
    "mcp_server": {
        "label": "MCP server",
        "description": "Connect a Model Context Protocol server and expose its tools to agents.",
        "fields": {
            "transport": {
                "label": "Transport",
                "hint": "stdio runs a local process; http/sse call a remote URL.",
            },
            "command": {
                "label": "Launch command",
                "hint": (
                    "Required for stdio transport, e.g. "
                    "npx -y @modelcontextprotocol/server-filesystem"
                ),
            },
            "url": {"label": "Server URL", "hint": "Required for http/sse transport."},
            "env": {
                "label": "Environment variables",
                "hint": (
                    "Environment for stdio MCP processes; reference platform secrets as "
                    "${VAR} instead of pasting plaintext."
                ),
            },
            "headers": {
                "label": "Request headers",
                "hint": "Headers for http/sse transport; put auth values as ${VAR} references.",
            },
            "tool_filter": {
                "label": "Tool allowlist",
                "hint": "Leave empty to allow every tool.",
            },
            "timeout_ms": {
                "label": "Call timeout (ms)",
                "hint": (
                    "Per tools/call timeout. Long jobs (evidence Q&A) often need 600000; "
                    "leave empty to use the built-in default timeout (30000 ms)."
                ),
            },
        },
    },
    "database": {
        "label": "Database",
        "description": "Read-only database connection queried by agents via restricted SQL.",
        "fields": {
            "dialect": {"label": "Database type"},
            "host": {"label": "Host"},
            "port": {"label": "Port"},
            "database": {"label": "Database name"},
            "read_only": {
                "label": "Read only",
                "hint": "Keep this on so only SELECT statements are allowed.",
            },
            "username": {"label": "Username", "hint": "Encrypted at rest; never returned."},
            "password": {"label": "Password", "hint": "Encrypted at rest; never returned."},
        },
    },
    "http_api": {
        "label": "HTTP API",
        "description": "Call an external REST API, optionally with auth headers.",
        "fields": {
            "base_url": {"label": "Base URL"},
            "openapi_url": {
                "label": "OpenAPI document URL",
                "hint": "Optional; lets agents discover the available endpoints.",
            },
            "read_only": {"label": "Read only"},
            "default_headers": {
                "label": "Default headers",
                "hint": "Fixed non-secret request headers.",
            },
            "api_key": {
                "label": "API key",
                "hint": "Encrypted at rest; injected as Bearer/Authorization.",
            },
            "authorize_url": {
                "label": "OAuth authorize URL",
                "hint": "Only needed for the OAuth connection method.",
            },
            "token_url": {
                "label": "OAuth token URL",
                "hint": "Only needed for the OAuth connection method.",
            },
            "client_id": {
                "label": "Client ID",
                "hint": "Only needed for the OAuth connection method.",
            },
            "scopes": {"label": "OAuth scopes", "hint": "List of authorization scopes."},
            "client_secret": {
                "label": "Client secret",
                "hint": "OAuth client secret, encrypted at rest.",
            },
        },
    },
    "workspace_path": {
        "label": "Workspace path",
        "description": "Pin a workspace directory or file as a referenceable resource.",
        "fields": {
            "path": {
                "label": "Path",
                "hint": (
                    "Must start with /workspace/ or /public/; "
                    'use "Browse" to pick from the workspace.'
                ),
            },
        },
    },
    "skill": {
        "label": "Skill",
        "description": (
            "Atlas SKILL.md capability pack — install from a URL or file, or have Atlas create one."
        ),
        "fields": {
            "skill_id": {
                "label": "Skill ID",
                "hint": "Filled in automatically after install or creation.",
            },
            "body_mode": {"label": "Injection mode"},
        },
    },
    "plugin": {
        "label": "Plugin",
        "description": (
            "Official plugin packs are managed in Plugin Services; connect custom extensions "
            "as MCP servers or skills."
        ),
        "fields": {
            "plugin_id": {
                "label": "Plugin ID",
                "hint": "Managed by official plugin packs.",
            },
        },
    },
    "agent_profile": {
        "label": "Agent profile",
        "description": (
            "Read-only projection: create and configure agents in Agent Management (/api/agents)."
        ),
        "fields": {
            "instructions": {
                "label": "System prompt",
                "hint": "Defines the agent's role, goals and behavioural constraints.",
                "placeholder": "You are …, responsible for …. When answering, …",
            },
            "model": {
                "label": "Model",
                "hint": "Optional; overrides the default model id.",
                "placeholder": "Leave empty to use auto-routing",
            },
            "skills": {
                "label": "Skills",
                "hint": "Read-only display; configure explicit skill bindings in Agent Management.",
            },
            "tools": {
                "label": "Available tools",
                "hint": (
                    "Read-only display; in composed mode empty means zero tools, "
                    "while inherit mode inherits and narrows caller tools."
                ),
            },
        },
    },
    "team_profile": {
        "label": "Team profile",
        "description": "Multi-agent collaboration formation.",
        "fields": {
            "source_template_id": {
                "label": "Built-in template",
                "hint": (
                    "Pick a collaboration paradigm; members and coordination can be "
                    "overridden on top of it."
                ),
            },
            "agent_profile_ids": {
                "label": "Member agents",
                "hint": (
                    "Agents taking part in this formation (multi-select); "
                    "the template suggests a role mapping."
                ),
            },
            "goal_hint": {
                "label": "Default goal hint",
                "hint": "Optional. Pre-fills the goal summary when starting a team run.",
                "placeholder": "e.g. Compare the trade-offs of the two approaches",
            },
            "mode": {"label": "Collaboration mode"},
            "coordination": {
                "label": "Coordination override (JSON)",
                "hint": (
                    "Optional. Empty inherits the selected template's coordination; "
                    "advanced users can override topology / scheduling / stopping."
                ),
            },
        },
    },
    "cloud_service": {
        "label": "Cloud service",
        "description": "External cloud service (inference, storage, HPC gateway …).",
        "fields": {
            "service_type": {"label": "Service type"},
            "base_url": {"label": "Service URL"},
            "requires_permission": {"label": "Confirm before calling"},
            "api_key": {"label": "API key", "hint": "Encrypted at rest."},
            "authorize_url": {
                "label": "OAuth authorize URL",
                "hint": "Only needed for the OAuth connection method.",
            },
            "token_url": {
                "label": "OAuth token URL",
                "hint": "Only needed for the OAuth connection method.",
            },
            "client_id": {
                "label": "Client ID",
                "hint": "Only needed for the OAuth connection method.",
            },
            "scopes": {"label": "OAuth scopes"},
            "client_secret": {"label": "Client secret", "hint": "Encrypted at rest."},
        },
    },
    "software_package": {
        "label": "Software package",
        "description": "Scientific computing package executed in a container or on HPC.",
        "fields": {
            "package": {"label": "Package name"},
            "runtime": {"label": "Runtime"},
            "image": {"label": "Image"},
            "requires_permission": {"label": "Confirm before running"},
        },
    },
    "compute_host": {
        "label": "SSH compute host",
        "description": (
            "Connect your own Linux/GPU server or Slurm cluster via SSH for remote computation."
        ),
        "fields": {
            "host": {"label": "Host address"},
            "port": {"label": "SSH port"},
            "username": {"label": "SSH username"},
            "auth_type": {
                "label": "Authentication",
                "hint": (
                    "generated_key: generate a dedicated keypair and add its public key to "
                    "the host; private_key: paste an existing private key; password: "
                    "username + password."
                ),
            },
            "private_key": {
                "label": "SSH private key (PEM)",
                "hint": (
                    "For auth_type=private_key only. Encrypted at rest; never echoed or "
                    "exposed to sandboxes."
                ),
            },
            "passphrase": {
                "label": "Key passphrase",
                "hint": "Optional passphrase if your private key is encrypted.",
            },
            "password": {
                "label": "SSH password",
                "hint": (
                    "For auth_type=password only. Encrypted at rest; can be upgraded to "
                    "key auth after connecting."
                ),
            },
            "workdir": {
                "label": "Default working directory",
                "hint": (
                    "Default remote workspace/scratch directory; created automatically if missing."
                ),
            },
            "scheduler": {
                "label": "Job scheduler",
                "hint": (
                    "auto uses Slurm (sbatch) when detected, otherwise detached Linux "
                    "background jobs."
                ),
            },
            "notes": {
                "label": "Host notes",
                "hint": "Optional hints for the agent (e.g. preferred GPU, shared dataset paths).",
            },
        },
    },
}

_TEXT_KEYS = ("label", "hint", "placeholder", "description")


def localize_form(data: dict[str, Any], locale: str) -> dict[str, Any]:
    """Apply the locale overlay to one `KindForm.to_dict()` payload."""
    if locale == DEFAULT_LOCALE:
        return data
    overlay = _EN_FORMS.get(str(data.get("kind")))
    if overlay is None:
        return data
    localized = dict(data)
    for key in ("label", "description"):
        if overlay.get(key):
            localized[key] = overlay[key]
    field_overlays = overlay.get("fields") or {}
    localized["fields"] = [
        _localize_field(item, field_overlays.get(str(item.get("name")))) for item in data["fields"]
    ]
    return localized


def _localize_field(item: dict[str, Any], overlay: dict[str, str] | None) -> dict[str, Any]:
    if not overlay:
        return item
    merged = dict(item)
    for key in _TEXT_KEYS:
        if overlay.get(key):
            merged[key] = overlay[key]
    return merged


# template ref → {"name", "description"}；只覆盖中文条目，英文条目原样透出。
_EN_CATALOG: dict[str, dict[str, str]] = {
    "atlas-core/skill-creator": {
        "name": "Skill creator",
        "description": (
            "Guides the agent through authoring, testing, validating, and publishing "
            "a reusable personal skill."
        ),
    },
}


def localize_catalog_entry(data: dict[str, Any], locale: str) -> dict[str, Any]:
    """Apply the locale overlay to one official-catalog binding payload.

    Keyed by `source_ref` (the template ref) so DB-backed public resources are untouched.
    """
    if locale == DEFAULT_LOCALE:
        return data
    overlay = _EN_CATALOG.get(str(data.get("source_ref") or ""))
    if overlay is None:
        return data
    localized = dict(data)
    for key in ("name", "description"):
        if overlay.get(key):
            localized[key] = overlay[key]
    config = localized.get("config")
    # config.description 与目录描述同源，一起替换以免 UI 出现混排语言。
    if isinstance(config, dict) and "description" in config and overlay.get("description"):
        merged = dict(config)
        merged["description"] = overlay["description"]
        localized["config"] = merged
    return localized
