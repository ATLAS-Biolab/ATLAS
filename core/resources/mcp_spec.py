"""Pure helpers bridging ``mcp_server`` bindings and the ``McpClientPort``.

No IO here: secrets are resolved through an injected lookup, so the composition
root decides whether ``${VAR}`` comes from the process environment, the
encrypted ``ResourceSecretStore`` or a test stub.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from core.config.models import McpConfig
from core.providers.mcp import McpClientError, McpServerSpec, McpToolDescriptor
from core.resources.models import ResolvedToolBinding, ResourceBinding, ResourceScopeType

_FORBIDDEN_STDIO_ENV_KEYS = frozenset(
    {"PATH", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "NODE_OPTIONS", "BASH_ENV", "ENV"}
)
_FORBIDDEN_STDIO_ENV_PREFIXES = ("LD_", "DYLD_")

MCP_TOOL_PREFIX = "mcp"
# Function-calling name limit shared by the major providers.
MAX_TOOL_NAME_LEN = 64

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")

SecretLookup = Callable[[str], str | None]


def placeholder_names(*values: str) -> set[str]:
    """Return every ``${NAME}`` captured across the given strings."""
    found: set[str] = set()
    for value in values:
        found.update(_PLACEHOLDER.findall(value))
    return found


def interpolate_secrets(value: str, lookup: SecretLookup) -> str:
    """Replace every ``${NAME}`` with ``lookup(NAME)``; unknown names raise."""

    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        resolved = lookup(name)
        if resolved is None:
            raise McpClientError("invalid_spec", f"unresolved secret placeholder ${{{name}}}")
        return resolved

    return _PLACEHOLDER.sub(_sub, value)


def compose_secret_lookup(
    payload: dict[str, Any] | None,
    *,
    env_lookup: SecretLookup | None = None,
    allow_env: bool = True,
) -> SecretLookup:
    """Resolve ``${key}`` from a credentials payload, optionally falling back to env.

    Official MCP packs (``pack_ref`` set) pass ``allow_env=False`` so keys never
    leak in from the process environment.
    """
    values = {str(key): str(value) for key, value in (payload or {}).items() if value is not None}

    def lookup(name: str) -> str | None:
        if name in values:
            return values[name]
        if allow_env and env_lookup is not None:
            return env_lookup(name)
        return None

    return lookup


def _string_map(raw: Any, lookup: SecretLookup) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): interpolate_secrets(str(v), lookup) for k, v in raw.items() if v is not None}


def _argv(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(item) for item in raw if str(item).strip())
    if isinstance(raw, str) and raw.strip():
        return tuple(shlex.split(raw))
    return ()


def validate_allowed_url(
    url: str,
    allowed_hosts: Iterable[str],
    *,
    slug: str | None = None,
) -> str:
    """Ensure a user-supplied MCP URL is strict HTTPS on an allowlisted hostname."""
    allowed = tuple(str(item).strip().lower() for item in allowed_hosts if str(item).strip())
    cleaned = url.strip()
    if not allowed:
        return cleaned
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise McpClientError("invalid_spec", "MCP URL is malformed", slug=slug) from exc
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or any(ch.isspace() or not ch.isprintable() or ch == "\\" for ch in cleaned)
        or host not in allowed
    ):
        allowed_text = ", ".join(allowed)
        raise McpClientError(
            "invalid_spec",
            f"MCP URL must be an https URL on an allowed host ({allowed_text})",
            slug=slug,
        )
    return cleaned


def resolve_mcp_binding(binding: ResourceBinding) -> ResourceBinding | None:
    """Project an ``mcp_server`` or MCP-capable ``plugin`` binding into an MCP view."""
    if binding.kind == "mcp_server":
        return binding
    if binding.kind == "plugin":
        mcp_cfg = (binding.config or {}).get("mcp")
        if isinstance(mcp_cfg, dict) and mcp_cfg:
            return binding.model_copy(update={"kind": "mcp_server", "config": dict(mcp_cfg)})
    return None


def build_server_spec(
    binding: ResourceBinding,
    config: McpConfig,
    *,
    secret_lookup: SecretLookup,
) -> McpServerSpec:
    """Validate a binding against platform policy and produce a connectable spec.

    Raises ``McpClientError`` with a structured code so callers can surface a
    precise, secret-free message.
    """
    resolved = resolve_mcp_binding(binding)
    if resolved is None:
        raise McpClientError("invalid_spec", f"binding {binding.slug} is not an mcp_server")
    binding = resolved
    cfg = binding.config or {}
    transport = str(cfg.get("transport") or "").strip().lower()
    if transport not in {"stdio", "http", "sse"}:
        raise McpClientError("invalid_spec", "transport must be stdio/http/sse", slug=binding.slug)
    tool_filter = tuple(
        str(item).strip() for item in (cfg.get("tool_filter") or []) if str(item).strip()
    )
    timeout_ms = int(cfg.get("timeout_ms") or config.call_timeout_ms)

    if transport == "stdio":
        if not config.allow_stdio:
            raise McpClientError(
                "transport_disabled",
                "stdio MCP servers are disabled on this deployment (mcp.allow_stdio=false)",
                slug=binding.slug,
            )
        if binding.scope.type != ResourceScopeType.PUBLIC:
            raise McpClientError(
                "transport_disabled",
                "stdio MCP servers are restricted to platform-managed public bindings",
                slug=binding.slug,
            )
        command = _argv(cfg.get("command"))
        if not command:
            raise McpClientError("invalid_spec", "stdio command missing", slug=binding.slug)
        if config.stdio_allowlist and not command_allowed(command, config.stdio_allowlist):
            raise McpClientError(
                "command_not_allowed",
                f"command '{command[0]}' is not in mcp.stdio_allowlist",
                slug=binding.slug,
            )
        env = _string_map(cfg.get("env"), secret_lookup)
        for key in env:
            upper = key.upper()
            if upper in _FORBIDDEN_STDIO_ENV_KEYS or upper.startswith(
                _FORBIDDEN_STDIO_ENV_PREFIXES
            ):
                raise McpClientError(
                    "invalid_spec",
                    f"forbidden stdio environment variable '{key}'",
                    slug=binding.slug,
                )
        return McpServerSpec(
            slug=binding.slug,
            transport="stdio",
            command=command,
            env=env,
            tool_filter=tool_filter,
            timeout_ms=timeout_ms,
        )

    url = str(cfg.get("url") or "").strip()
    if not url:
        raise McpClientError("invalid_spec", "remote MCP url missing", slug=binding.slug)
    headers = _string_map(cfg.get("headers"), secret_lookup)
    for name, value in headers.items():
        if any(ch in "\r\n\x00" for ch in name) or any(ch in "\r\n\x00" for ch in value):
            raise McpClientError(
                "invalid_spec",
                f"header {name!r} contains forbidden control characters",
                slug=binding.slug,
            )
        if value.isascii():
            continue
        raise McpClientError(
            "invalid_spec",
            f"header {name} is not ASCII. The saved credential contains non-ASCII text "
            "and cannot be sent as an HTTP header. Re-enter the API key.",
            slug=binding.slug,
        )
    resolved_url = interpolate_secrets(url, secret_lookup).strip()
    allowed_hosts = cfg.get("allowed_url_hosts") or ()
    if allowed_hosts:
        resolved_url = validate_allowed_url(resolved_url, allowed_hosts, slug=binding.slug)
    return McpServerSpec(
        slug=binding.slug,
        transport=transport,  # type: ignore[arg-type]
        url=resolved_url,
        headers=headers,
        tool_filter=tool_filter,
        timeout_ms=timeout_ms,
    )


def command_allowed(command: tuple[str, ...], allowlist: Iterable[str]) -> bool:
    """Match argv[0] (full path or basename) against the configured allowlist."""
    if not command:
        return False
    head = command[0]
    base = PurePosixPath(head).name
    allowed = {item.strip() for item in allowlist if item.strip()}
    return head in allowed or base in allowed


def mcp_tool_name(slug: str, remote_name: str, *, max_len: int = MAX_TOOL_NAME_LEN) -> str:
    """``mcp__{slug}__{tool}`` — provider-safe function name (no dots).

    OpenAI / DeepSeek / Anthropic require ``^[a-zA-Z0-9_-]+$``. Dots used to
    be separators and DeepSeek 400'd the whole turn (``tools[n].function.name``).
    ``__`` keeps slug and remote name from collapsing into each other.
    Over-long names are truncated and suffixed with a short hash so two remote
    tools never share a registry name.
    """
    safe_slug = _UNSAFE.sub("_", slug.strip()) or "server"
    safe_tool = _UNSAFE.sub("_", remote_name.strip()) or "call"
    full = f"{MCP_TOOL_PREFIX}__{safe_slug}__{safe_tool}"
    if len(full) <= max_len:
        return full
    digest = hashlib.blake2s(f"{slug}\x00{remote_name}".encode(), digest_size=3).hexdigest()
    prefix = f"{MCP_TOOL_PREFIX}__{safe_slug}__"
    budget = max_len - len(prefix) - len(digest) - 1
    if budget < 4:
        # Slug itself is huge: keep the prefix recognizable, hash the rest.
        return (prefix + digest)[:max_len]
    return f"{prefix}{safe_tool[:budget]}_{digest}"


def descriptor_to_tool_binding(
    descriptor: McpToolDescriptor,
    *,
    slug: str,
    resource_name: str,
) -> ResolvedToolBinding:
    """Project a discovered tool into the registry-facing binding.

    Permission policy: only an explicit ``readOnlyHint=true`` makes
    a tool read-only and batchable; anything else is side-effecting and goes
    through the permission prompt.
    """
    read_only = descriptor.read_only is True and descriptor.destructive is not True
    schema = dict(descriptor.input_schema) if isinstance(descriptor.input_schema, dict) else {}
    schema.setdefault("type", "object")
    if schema.get("type") == "object":
        schema.setdefault("properties", {})
    description = descriptor.description.strip() or (
        f"MCP tool {descriptor.remote_name} on {resource_name}"
    )
    return ResolvedToolBinding(
        name=mcp_tool_name(slug, descriptor.remote_name),
        description=description,
        kind="mcp_server",
        parameters=schema,
        readonly=read_only,
        side_effect=not read_only,
        metadata={
            "slug": slug,
            "resource_name": resource_name,
            "remote_tool": descriptor.remote_name,
            "read_only_hint": descriptor.read_only,
            "destructive_hint": descriptor.destructive,
        },
    )


def select_tools(
    descriptors: Iterable[McpToolDescriptor],
    *,
    tool_filter: Iterable[str] = (),
    max_tools: int | None = None,
) -> list[McpToolDescriptor]:
    """Apply the binding's allowlist then the platform cap, preserving server order."""
    allowed = {item.strip() for item in tool_filter if item.strip()}
    picked = [d for d in descriptors if not allowed or d.remote_name in allowed]
    if max_tools is not None and max_tools >= 0:
        picked = picked[:max_tools]
    return picked
