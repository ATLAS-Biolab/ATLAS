"""Resource catalog and Composer mention models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from core.skills.models import SkillRequirement

ResourceKind = Literal[
    "mcp_server",
    "database",
    "http_api",
    "workspace_path",
    "skill",
    "plugin",
    "agent_profile",
    "team_profile",
    "cloud_service",
    "software_package",
    "compute_host",
]

MentionKind = Literal["workspace_path", "resource", "agent_profile", "team_profile"]
MentionIntent = Literal["cite", "invoke"]
ResourceOrigin = Literal["local", "system"]
ResourceUpdateStatus = Literal["unknown", "current", "update_available", "pinned"]


class ResourceScopeType(StrEnum):
    USER = "user"
    PUBLIC = "public"


class ResourceHealthStatus(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    DEGRADED = "degraded"
    ERROR = "error"


class ResourceScope(BaseModel):
    type: ResourceScopeType
    user_id: str | None = None

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def _validate_scope_ids(self) -> ResourceScope:
        if self.type == ResourceScopeType.USER and not self.user_id:
            raise ValueError("user scope requires user_id")
        if self.type != ResourceScopeType.USER and self.user_id:
            raise ValueError(f"{self.type.value} scope must not include user_id")
        return self


class ResourceBinding(BaseModel):
    id: str
    kind: ResourceKind
    name: str
    slug: str
    scope: ResourceScope
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    credentials_ref: str | None = None
    health_status: ResourceHealthStatus = ResourceHealthStatus.UNKNOWN
    health_message: str | None = None
    origin: ResourceOrigin = "local"
    source_ref: str | None = None
    pack_ref: str | None = None
    version: str | None = None
    latest_version: str | None = None
    update_status: ResourceUpdateStatus = "unknown"
    capabilities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    license: dict[str, Any] | None = None
    # 官方目录展示元数据（仅 origin=system 的官方模板携带，不入库）
    description: str | None = None
    category: str | None = None
    doc_url: str | None = None
    tool_source: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}


class ComposerMention(BaseModel):
    kind: MentionKind
    id: str
    label: str
    slug: str | None = None
    intent: MentionIntent = "cite"
    range: dict[str, int] | None = None
    # UI chip fallback (message bubble). Never copied into LLM injection.
    resource_kind: ResourceKind | None = None

    model_config = {"extra": "forbid"}


class ResolvedToolBinding(BaseModel):
    name: str
    description: str
    kind: ResourceKind
    parameters: dict[str, Any] = Field(default_factory=dict)
    readonly: bool = True
    side_effect: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    model_config = {"extra": "forbid"}


class ResolvedMention(BaseModel):
    mention: ComposerMention
    inject_system: str | None = None
    inject_user: str | None = None
    extra_tools: list[str] = Field(default_factory=list)
    tool_bindings: list[ResolvedToolBinding] = Field(default_factory=list)
    # Skill invoke only: `requires.resources[]` for the caller to activate (5.7f).
    # Resolution stays out of the resolver so mounting is owned by the session.
    skill_requirements: list[SkillRequirement] = Field(default_factory=list)
    # skill_id the requirements belong to (for hint lines); None when no skill.
    skill_id: str | None = None
    denied: bool = False
    deny_reason: str | None = None

    model_config = {"extra": "forbid"}
