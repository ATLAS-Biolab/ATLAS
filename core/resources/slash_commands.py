"""Slash command registry for Composer / commands."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SlashCommandSpec:
    """Specification for a registered slash command."""

    name: str  # command name without leading /
    description: str
    args_schema: dict | None = None  # JSON Schema for arguments, if any
    handler: str = ""  # internal handler identifier
    scope: Literal["query", "session", "ui"] = "query"
    hidden: bool = False  # True → registered but omitted from Composer `/` menu


@dataclass(frozen=True)
class SlashCommandInvocation:
    name: str
    args: list[str]
    raw: str
    spec: SlashCommandSpec
    arg_values: dict[str, str]


class SlashCommandError(ValueError):
    def __init__(self, message: str, *, code: str = "slash_command_error") -> None:
        super().__init__(message)
        self.code = code


class SlashCommandRegistry:
    """Registry of available slash commands."""

    def __init__(self) -> None:
        self._commands: dict[str, SlashCommandSpec] = {}

    def register(self, spec: SlashCommandSpec) -> None:
        """Register a slash command."""
        self._commands[spec.name] = spec

    def get(self, name: str) -> SlashCommandSpec | None:
        """Get a command spec by name."""
        return self._commands.get(name)

    def list_all(self) -> list[SlashCommandSpec]:
        """Return all registered commands."""
        return list(self._commands.values())

    def list_visible(self, *, is_admin: bool = False) -> list[SlashCommandSpec]:
        """Return commands shown in Composer `/` (hidden specs stay callable)."""
        del is_admin
        return [spec for spec in self.list_all() if not spec.hidden]

    def parse(self, raw: str) -> SlashCommandInvocation:
        """Parse `/name args...` input into a validated invocation."""
        text = raw.strip()
        if not text.startswith("/"):
            raise SlashCommandError("slash command must start with /", code="invalid_slash_command")
        tokens = _tokenize(text[1:])
        if not tokens:
            raise SlashCommandError("slash command name missing", code="invalid_slash_command")
        name, *args = tokens
        return self.validate_invocation({"name": name, "args": args, "raw": text})

    def validate_invocation(self, payload: dict) -> SlashCommandInvocation:
        name = str(payload.get("name") or "").strip().lstrip("/")
        if not name:
            raise SlashCommandError("slash command name missing", code="invalid_slash_command")
        spec = self.get(name)
        if spec is None:
            raise SlashCommandError(f"unknown slash command: /{name}", code="unknown_slash_command")
        args = [str(item) for item in payload.get("args") or []]
        raw = str(payload.get("raw") or f"/{name} {' '.join(args)}").strip()
        arg_values = _map_args(spec, args)
        return SlashCommandInvocation(
            name=name,
            args=args,
            raw=raw,
            spec=spec,
            arg_values=arg_values,
        )


def build_default_registry() -> SlashCommandRegistry:
    """Create a registry with built-in slash commands."""
    registry = SlashCommandRegistry()
    registry.register(
        SlashCommandSpec(
            name="skill",
            description="Load a skill by ID and inject its context",
            args_schema={
                "type": "object",
                "properties": {"skill_id": {"type": "string"}},
                "required": ["skill_id"],
            },
            handler="skill_inject",
            scope="query",
        )
    )
    # Composer `/` 菜单不再展示 /mcp：用户用 @ 选 MCP 即可挂载。
    # 仍注册 handler，供测试与旧客户端的 /mcp off；Composer 不再发卸载 chip。
    registry.register(
        SlashCommandSpec(
            name="mcp",
            description=(
                "Mount an MCP server's tools for the rest of this session: "
                "/mcp <slug>; /mcp off <slug> unmounts; /mcp list shows what is mounted"
            ),
            args_schema={
                "type": "object",
                # Positional: `target` is a slug, or the verb `off` / `list`.
                "properties": {"target": {"type": "string"}, "slug": {"type": "string"}},
                "required": ["target"],
            },
            handler="mcp_mount",
            scope="session",
            hidden=True,
        )
    )
    registry.register(
        SlashCommandSpec(
            name="model",
            description="Switch the LLM model for the current session",
            args_schema={
                "type": "object",
                "properties": {"model_id": {"type": "string"}},
                "required": ["model_id"],
            },
            handler="set_model",
            scope="session",
        )
    )
    registry.register(
        SlashCommandSpec(
            name="agent",
            description="Direct this turn to a specific sub-agent (/agent <profile_id> <task>)",
            args_schema={
                "type": "object",
                "properties": {"profile_id": {"type": "string"}},
                "required": ["profile_id"],
            },
            handler="delegate_agent",
            scope="query",
        )
    )
    registry.register(
        SlashCommandSpec(
            name="compact",
            description="Compact semantic session history into a checkpoint summary",
            handler="compact_session",
            scope="session",
        )
    )
    registry.register(
        SlashCommandSpec(
            name="help",
            description="Show available slash commands",
            handler="show_help",
            scope="ui",
        )
    )
    registry.register(
        SlashCommandSpec(
            name="clear",
            description="Clear the Composer input",
            handler="clear_composer",
            scope="ui",
        )
    )
    return registry


def _tokenize(input_text: str) -> list[str]:
    out: list[str] = []
    current: list[str] = []
    quote: str | None = None
    escaped = False
    for char in input_text:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            else:
                current.append(char)
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char.isspace():
            if current:
                out.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        out.append("".join(current))
    return out


def _map_args(spec: SlashCommandSpec, args: list[str]) -> dict[str, str]:
    schema = spec.args_schema or {}
    required = [str(item) for item in schema.get("required") or []]
    if len(args) < len(required):
        missing = ", ".join(required[len(args) :])
        raise SlashCommandError(
            f"/{spec.name} missing required argument(s): {missing}",
            code="invalid_slash_command_args",
        )
    return {field: args[index] for index, field in enumerate(required)}
