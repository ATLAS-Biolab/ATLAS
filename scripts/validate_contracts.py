#!/usr/bin/env python3
"""Validate contracts/ JSON Schemas and sample payloads."""

from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    import jsonschema
except ImportError as exc:  # pragma: no cover
    raise SystemExit("jsonschema is required: pip install jsonschema") from exc

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts"
_SCHEMA_STORE: dict[str, dict] | None = None


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema_store() -> dict[str, dict]:
    global _SCHEMA_STORE
    if _SCHEMA_STORE is not None:
        return _SCHEMA_STORE
    store: dict[str, dict] = {}
    for path in CONTRACTS.rglob("*.schema.json"):
        data = _load(path)
        rel = path.relative_to(CONTRACTS).as_posix()
        store[rel] = data
        store[f"https://atlas.local/contracts/{rel}"] = data
    _SCHEMA_STORE = store
    return store


def _resolver_for(schema_path: Path) -> jsonschema.RefResolver:
    rel = schema_path.relative_to(CONTRACTS).as_posix()
    schema = _load(schema_path)
    return jsonschema.RefResolver(
        base_uri=f"https://atlas.local/contracts/{rel}",
        referrer=schema,
        store=_schema_store(),
    )


def _validate_instance(instance: dict, schema_path: Path, label: str) -> str | None:
    schema = _load(schema_path)
    try:
        jsonschema.validate(
            instance=instance,
            schema=schema,
            resolver=_resolver_for(schema_path),
        )
    except jsonschema.ValidationError as exc:
        return f"{label}: {exc.message}"
    return None


def validate_schema_documents() -> list[str]:
    errors: list[str] = []
    for path in sorted(CONTRACTS.rglob("*.schema.json")):
        schema = _load(path)
        try:
            jsonschema.Draft202012Validator(
                schema,
                resolver=_resolver_for(path),
            ).check_schema(schema)
        except jsonschema.SchemaError as exc:
            errors.append(f"{path.relative_to(ROOT)}: invalid schema: {exc.message}")
    return errors


def validate_samples() -> list[str]:
    errors: list[str] = []
    stream_envelope_schema = CONTRACTS / "stream" / "envelope.schema.json"
    stream_snapshot_schema = CONTRACTS / "stream" / "types" / "stream_snapshot.schema.json"
    item_started_schema = CONTRACTS / "stream" / "types" / "item_started.schema.json"
    item_delta_schema = CONTRACTS / "stream" / "types" / "item_delta.schema.json"
    item_completed_schema = CONTRACTS / "stream" / "types" / "item_completed.schema.json"
    run_state_schema = CONTRACTS / "stream" / "types" / "run_state.schema.json"
    turn_replaced_schema = CONTRACTS / "stream" / "types" / "turn_replaced.schema.json"
    session_updated_schema = CONTRACTS / "stream" / "types" / "session_updated.schema.json"
    notice_schema = CONTRACTS / "stream" / "types" / "notice.schema.json"
    permission_updated_schema = CONTRACTS / "stream" / "types" / "permission_updated.schema.json"
    activity_seen_schema = CONTRACTS / "stream" / "types" / "activity_seen.schema.json"
    auth_revoked_schema = CONTRACTS / "stream" / "types" / "auth_revoked.schema.json"
    feedback_form_schema = _load(CONTRACTS / "ui" / "feedback_form.schema.json")
    molecule_schema = _load(CONTRACTS / "ui" / "molecule.schema.json")

    deepseek_resolved = {
        "model_id": "deepseek-v4-flash",
        "provider_id": "openai",
        "route_reason": "user_explicit",
        "was_auto": False,
        "selection_source": "query_override",
    }

    samples: list[tuple[dict, dict | Path, str]] = [
        (
            {
                "seq": 1,
                "event_id": "evt_abc123456789",
                "type": "item.delta",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "session_id": "web_abc123456789",
                "root_session_id": "web_abc123456789",
                "run_id": "run_abc123456789",
                "parent_tool_call_id": None,
                "payload": {
                    "item_id": "msg_abc123456789",
                    "channel": "text",
                    "delta": "Hello",
                },
            },
            stream_envelope_schema,
            "stream envelope item.delta",
        ),
        (
            {
                "seq": 2,
                "event_id": "evt_sub123456789",
                "type": "run.state",
                "timestamp": "2026-01-01T00:00:00+00:00",
                "session_id": "web_sub_run123456",
                "root_session_id": "web_abc123456789",
                "run_id": "run_sub123456",
                "parent_tool_call_id": "call_delegate_1",
                "payload": {
                    "state": "running",
                    "agent_id": "research",
                    "agent_name": "Research",
                    "parent_run_id": "run_abc123456789",
                },
            },
            stream_envelope_schema,
            "stream envelope subagent run.state",
        ),
        (
            {
                "snapshot_seq": 42,
                "messages": [
                    {
                        "id": "msg_abc123456789",
                        "session_id": "web_abc123456789",
                        "message_type": "user_input",
                        "display_content": "hi",
                        "message_index": 0,
                    }
                ],
                "streaming_items": [
                    {
                        "item_id": "msg_def123456789",
                        "message_type": "assistant_response",
                        "text": "working...",
                        "reasoning": "plan...",
                        "reasoning_done": False,
                    }
                ],
                "active_runs": [
                    {
                        "run_id": "run_abc123456789",
                        "session_id": "web_abc123456789",
                        "state": "running",
                        "phase": "thinking",
                        "iteration": 1,
                    }
                ],
                "pending_permissions": [],
                "has_more": False,
                "oldest_index": 0,
                "total": 1,
                "querying": True,
            },
            stream_snapshot_schema,
            "stream.snapshot payload",
        ),
        (
            {
                "item_id": "msg_abc123456789",
                "message_type": "assistant_response",
            },
            item_started_schema,
            "item.started assistant payload",
        ),
        (
            {
                "item_id": "msg_tc123456789",
                "message_type": "tool_call",
                "display_content": "read_file",
                "display_style": "tool_call",
                "tool_name": "read_file",
                "tool_call_id": "call_1",
            },
            item_started_schema,
            "item.started tool_call payload",
        ),
        (
            {"item_id": "msg_abc123456789", "channel": "text", "delta": "Hello"},
            item_delta_schema,
            "item.delta text payload",
        ),
        (
            {
                "item_id": "msg_abc123456789",
                "channel": "reasoning",
                "delta": "plan…",
                "done": False,
            },
            item_delta_schema,
            "item.delta reasoning payload",
        ),
        (
            {
                "item": {
                    "id": "msg_abc123456789",
                    "session_id": "web_abc123456789",
                    "message_type": "assistant_response",
                    "display_content": "Hello",
                    "message_index": 1,
                }
            },
            item_completed_schema,
            "item.completed payload",
        ),
        (
            {
                "state": "accepted",
                "phase": "accepted",
            },
            run_state_schema,
            "run.state accepted payload",
        ),
        (
            {
                "state": "running",
                "phase": "tools",
                "iteration": 1,
                "tool_name": "url_fetch",
                "resolved_model": deepseek_resolved,
            },
            run_state_schema,
            "run.state running payload",
        ),
        (
            {
                "state": "done",
                "ended_at": "2026-01-01T00:01:00+00:00",
                "resolved_model": deepseek_resolved,
            },
            run_state_schema,
            "run.state done payload",
        ),
        (
            {
                "message_id": "msg_abc123456789",
                "replaces_message_id": "msg_def123456789",
                "user_message": {
                    "id": "msg_abc123456789",
                    "session_id": "web_abc123456789",
                    "message_type": "user_input",
                    "display_content": "再说详细一点",
                    "message_index": 0,
                },
                "removed_message_ids": ["msg_def123456789"],
                "cancelled_jobs": [{"job_id": "bash_1", "kind": "sandbox"}],
                "cancel_failures": [],
            },
            turn_replaced_schema,
            "turn.replaced payload",
        ),
        (
            {
                "selection": "auto",
                "route_reason": "auto:fast",
                "resolved_model": {
                    "model_id": "deepseek-v4-flash",
                    "provider_id": "openai",
                    "was_auto": True,
                },
            },
            session_updated_schema,
            "session.updated payload",
        ),
        (
            {"title": "蛋白质构象分析"},
            session_updated_schema,
            "session.updated title payload",
        ),
        (
            {
                "job": {
                    "job_id": "job_001",
                    "service": "hpc",
                    "kind": "hpc",
                    "state": "running",
                    "queue": "gpu",
                },
                "workspace_paths": ["/workspace/out/job.log"],
            },
            session_updated_schema,
            "session.updated background job & workspace paths payload",
        ),
        (
            {"level": "warning", "code": "mention_denied", "message": "Resource unavailable"},
            notice_schema,
            "notice warning payload",
        ),
        (
            {
                "status": "pending",
                "request_id": "perm_abc123",
                "request": {
                    "request_id": "perm_abc123",
                    "tool_name": "bash",
                    "operation": "execute",
                    "parameters": {"command": "echo hi"},
                    "timeout_seconds": 60.0,
                    "default_decision": False,
                    "allow_remember": True,
                },
            },
            permission_updated_schema,
            "permission.updated pending payload",
        ),
        (
            {
                "status": "pending",
                "request_id": "perm_explicit1",
                "request": {
                    "request_id": "perm_explicit1",
                    "tool_name": "project_dispatch",
                    "operation": "execute",
                    "parameters": {"instruction": "Review the project notes"},
                    "timeout_seconds": None,
                    "default_decision": False,
                },
            },
            permission_updated_schema,
            "permission.updated explicit choice payload",
        ),
        (
            {"status": "resolved", "request_id": "perm_abc123", "decision": True},
            permission_updated_schema,
            "permission.updated resolved payload",
        ),
        (
            {
                "status": "timed_out",
                "request_id": "perm_abc123",
                "decision": False,
                "default": True,
            },
            permission_updated_schema,
            "permission.updated timed_out payload",
        ),
        (
            {"session_id": "web_abc123456789", "run_id": "run_abc123456789"},
            activity_seen_schema,
            "activity.seen payload",
        ),
        (
            {"reason": "logged_in_elsewhere"},
            auth_revoked_schema,
            "auth.revoked payload",
        ),
        (
            {
                "content": "对比 @sales-db 与 @docs/CHANGELOG.md",
                "message_id": "msg_turn001",
                "project_id": "proj_001",
                "language": "zh-CN",
                "input_origin": "composer",
                "attachments": [
                    {
                        "path": "/workspace/attachments/gel.png",
                        "name": "gel.png",
                        "mime_type": "image/png",
                        "size": 420192,
                    },
                    {
                        "path": "/workspace/attachments/data.csv",
                        "name": "data.csv",
                        "mime_type": "text/csv",
                        "size": 12800,
                    },
                ],
                "context": {},
                "composer_context": {
                    "mentions": [
                        {
                            "kind": "resource",
                            "id": "res_a1b2c3d4e5f6",
                            "label": "sales-db",
                            "slug": "sales-db",
                        },
                        {
                            "kind": "workspace_path",
                            "id": "/workspace/docs/CHANGELOG.md",
                            "label": "CHANGELOG.md",
                        },
                    ],
                    "slash_command": None,
                },
            },
            CONTRACTS / "rest" / "sessions" / "turn.request.schema.json",
            "POST /turns request with composer_context and attachments",
        ),
        (
            {"content": "再说详细一点"},
            CONTRACTS / "rest" / "sessions" / "replace_turn.request.schema.json",
            "POST /turns/{id}/replace request",
        ),
        (
            {"content": "顺便补一下表格"},
            CONTRACTS / "rest" / "sessions" / "queue_update.request.schema.json",
            "PATCH /queue/{id} request",
        ),
        (
            {
                "queued_messages": [
                    {
                        "id": "msg_001122334455",
                        "content": "接着总结一下结论",
                        "created_at": "2026-12-17T14:00:00+00:00",
                    }
                ]
            },
            session_updated_schema,
            "session.updated with queued_messages",
        ),
        (
            {
                "snapshot_seq": 5,
                "messages": [],
                "streaming_items": [],
                "active_runs": [],
                "pending_permissions": [],
                "queued_messages": [
                    {
                        "id": "msg_001122334455",
                        "content": "接着总结一下结论",
                        "created_at": "2026-12-17T14:00:00+00:00",
                    }
                ],
            },
            stream_snapshot_schema,
            "stream.snapshot with queued_messages",
        ),
        (
            {"decision": True, "remember": "session"},
            CONTRACTS / "rest" / "sessions" / "permission_response.request.schema.json",
            "POST /permissions/{id} request",
        ),
        (
            {
                "language": "en-US",
                "selection": "deepseek-v4-pro",
                "thinking_enabled": True,
                "thinking_effort": "high",
            },
            CONTRACTS / "rest" / "sessions" / "preferences.request.schema.json",
            "PATCH /preferences request",
        ),
        (
            {
                "prompt": "确认分析参数",
                "questions": [
                    {
                        "label": "研究形态",
                        "type": "single_select",
                        "options": ["综述", "计算发现"],
                        "default": "综述",
                        "required": True,
                    },
                    {"label": "补充约束", "type": "text", "placeholder": "可选"},
                ],
                "submit_label": "开始",
            },
            feedback_form_schema,
            "ask_user feedback.form",
        ),
        (
            {
                "smiles": "CCO",
                "svg": '<svg xmlns="http://www.w3.org/2000/svg"><circle r="2"/></svg>',
                "artifact_path": "/workspace/compounds/ethanol.svg",
            },
            molecule_schema,
            "smiles_draw molecule",
        ),
        (
            {
                "mentions": [
                    {
                        "kind": "resource",
                        "id": "res_a1b2c3d4e5f6",
                        "label": "Atlas Onboarding",
                        "slug": "onboarding",
                    }
                ],
                "slash_command": {
                    "name": "skill",
                    "args": ["onboarding"],
                    "raw": "/skill onboarding",
                },
            },
            CONTRACTS / "composer" / "composer_context.schema.json",
            "composer_context payload",
        ),
        (
            {
                "id": "res_a1b2c3d4e5f6",
                "kind": "mcp_server",
                "name": "Sales MCP",
                "slug": "sales-mcp",
                "scope": {"type": "user", "user_id": "usr_abc123456789"},
                "enabled": True,
                "config": {
                    "transport": "stdio",
                    "command": ["npx", "-y", "@example/mcp-server"],
                    "tool_filter": [],
                },
                "credentials_ref": "cred_abc123456789",
                "health_status": "ok",
                "health_message": None,
                "origin": "system",
                "source_ref": "atlas/example-mcp",
                "version": "1.0.0",
                "latest_version": "1.0.0",
                "update_status": "current",
                "capabilities": ["docs.search"],
                "tags": ["docs"],
                "license": {"name": "Apache-2.0"},
                "created_at": "2026-07-05T00:00:00+00:00",
                "updated_at": "2026-07-05T00:00:00+00:00",
            },
            CONTRACTS / "resources" / "resource_binding.schema.json",
            "resource_binding payload",
        ),
        (
            {
                "kind": "mcp_server",
                "name": "Sales MCP",
                "slug": "sales-mcp",
                "scope": {"type": "user", "user_id": "usr_abc123456789"},
                "enabled": True,
                "config": {
                    "transport": "sse",
                    "url": "https://mcp.example.com/sse",
                },
                "credentials": {"token": "secret-token"},
            },
            CONTRACTS / "resources" / "resource_binding_create.schema.json",
            "resource_binding_create payload",
        ),
        (
            {
                "transport": "http",
                "url": "https://mcp.example.com/mcp",
                "headers": {"Authorization": "Bearer ${EXAMPLE_MCP_TOKEN}"},
                "tool_filter": ["search", "get_page"],
                "timeout_ms": 20000,
            },
            CONTRACTS / "resources" / "resource_binding_config.schema.json",
            "mcp_server platform config with secret placeholder",
        ),
        (
            {
                "remote_name": "search",
                "registry_name": "mcp__docs__search",
                "title": None,
                "description": "Search documentation",
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                "read_only": True,
                "destructive": None,
                "enabled": True,
                "discovered_at": "2026-09-09T00:00:00+00:00",
            },
            CONTRACTS / "resources" / "mcp_tool_descriptor.schema.json",
            "mcp_tool_descriptor payload",
        ),
        (
            {
                "kind": "http_api",
                "label": "HTTP API",
                "icon": "🌐",
                "description": "Call an external REST API.",
                "acquisitions": ["manual", "oauth"],
                "fields": [
                    {"name": "base_url", "label": "Base URL", "required": True},
                    {"name": "api_key", "label": "API Key", "secret": True},
                    {
                        "name": "tools",
                        "label": "Tools",
                        "type": "multiselect",
                        "options_source": "tools",
                    },
                ],
            },
            CONTRACTS / "resources" / "resource_kind_form.schema.json",
            "resource_kind_form payload",
        ),
        (
            {
                "schema_version": 2,
                "id": "examplehub",
                "name": "ExampleHub",
                "version": "0.1.0",
                "description": "Search a research collection.",
                "mcp": "./mcp.json",
                "skills": "./skills/",
                "retired_skill_ids": ["examplehub-mcp"],
                "icon": "./icon.svg",
                "config": [
                    {
                        "key": "api_key",
                        "label": "API Key",
                        "secret": True,
                        "required": True,
                    }
                ],
                "auth": {"scope": "platform", "method": "api_key"},
            },
            CONTRACTS / "plugins" / "mcp_skill_pack.plugin.schema.json",
            "mcp skill pack plugin.json",
        ),
        (
            {
                "mcpServers": {
                    "examplehub": {
                        "type": "http",
                        "url": "https://hub.example.org/api/v2/agent/mcp",
                        "headers": {"X-API-Key": "${api_key}"},
                        "timeout": 600000,
                    }
                }
            },
            CONTRACTS / "plugins" / "mcp_json.schema.json",
            "mcp skill pack mcp.json",
        ),
        (
            {
                "id": "examplehub",
                "name": "ExampleHub",
                "version": "0.1.0",
                "enabled": True,
                "user_enabled": False,
                "has_credentials": False,
                "has_user_credentials": False,
                "platform_configured": False,
                "oauth_status": "none",
                "needs_config": True,
                "auth_scope": "platform",
                "auth_method": "api_key",
                "health_status": "unknown",
                "icon_url": "/api/resources/plugin-packs/examplehub/icon?v=0.1.0",
                "skill_count": 1,
                "has_mcp": True,
                "has_skills": True,
                "has_egress_credentials": False,
            },
            CONTRACTS / "plugins" / "plugin_pack_summary.schema.json",
            "plugin pack summary",
        ),
        (
            {
                "schema_version": 2,
                "id": "example-oauth",
                "name": "Example OAuth",
                "version": "0.1.0",
                "description": "Example remote MCP pack for cloud docs and wiki.",
                "mcp": "./mcp.json",
                "skills": "./skills/",
                "icon": "./icon.svg",
                "auth": {"scope": "user", "method": "oauth"},
                "oauth": {
                    "authorize_url": "https://auth.example.org/oauth/v1/authorize",
                    "token_url": "https://api.example.org/oauth/v2/token",
                    "scopes": ["offline_access", "search:docs:read", "docx:document"],
                    "token_request_format": "json",
                    "pkce": True,
                    "client_scope": "user",
                },
                "config": [
                    {"key": "client_id", "label": "App ID", "secret": False, "required": True},
                    {
                        "key": "client_secret",
                        "label": "App Secret",
                        "secret": True,
                        "required": True,
                    },
                ],
            },
            CONTRACTS / "plugins" / "mcp_skill_pack.plugin.schema.json",
            "oauth mcp skill pack plugin.json",
        ),
        (
            {
                "schema_version": 2,
                "id": "example-oauth",
                "name": "Example OAuth",
                "version": "0.2.0",
                "description": "Example OpenAPI skill pack with OAuth user_access_token.",
                "skills": "./skills/",
                "icon": "./icon.png",
                "auth": {"scope": "user", "method": "oauth"},
                "oauth": {
                    "authorize_url": "https://auth.example.org/oauth/v1/authorize",
                    "token_url": "https://api.example.org/oauth/v2/token",
                    "scopes": ["offline_access", "drive:drive:readonly", "docx:document"],
                    "response_envelope": {
                        "code_field": "code",
                        "ok_code": 0,
                        "message_field": "msg",
                        "data_field": "data",
                    },
                    "reauth_error_codes": [20003, 20026],
                    "token_request_format": "json",
                    "pkce": True,
                    "client_scope": "user",
                },
                "config": [
                    {"key": "client_id", "label": "App ID", "secret": False, "required": True},
                    {
                        "key": "client_secret",
                        "label": "App Secret",
                        "secret": True,
                        "required": True,
                    },
                ],
                "credential_bindings": [
                    {
                        "key": "access_token",
                        "env": "EXAMPLE_ACCESS_TOKEN",
                        "hosts": ["api.example.org", "api-alt.example.org"],
                        "headers": ["authorization"],
                    }
                ],
            },
            CONTRACTS / "plugins" / "mcp_skill_pack.plugin.schema.json",
            "oauth skill pack plugin.json",
        ),
        (
            {
                "schema_version": 2,
                "id": "example-oauth",
                "name": "Example OAuth",
                "version": "0.3.0",
                "description": "Example OpenAPI skill pack with RFC 8628 device authorization.",
                "skills": "./skills/",
                "icon": "./icon.png",
                "auth": {"scope": "user", "method": "oauth"},
                "oauth": {
                    "flow": "device_code",
                    "device_authorization_url": "https://auth.example.org/oauth/v1/device_authorization",
                    "token_url": "https://api.example.org/oauth/v2/token",
                    "scopes": ["offline_access"],
                    "token_request_format": "json",
                    "client_auth_method": "body",
                    "client_scope": "user",
                },
                "config": [
                    {"key": "client_id", "label": "App ID", "secret": False, "required": True},
                    {
                        "key": "client_secret",
                        "label": "App Secret",
                        "secret": True,
                        "required": True,
                    },
                ],
                "credential_bindings": [
                    {
                        "key": "access_token",
                        "env": "EXAMPLE_ACCESS_TOKEN",
                        "hosts": ["api.example.org", "api-alt.example.org"],
                        "headers": ["authorization"],
                    }
                ],
            },
            CONTRACTS / "plugins" / "mcp_skill_pack.plugin.schema.json",
            "device_code oauth skill pack plugin.json",
        ),
        (
            {
                "id": "example-oauth",
                "name": "Example OAuth",
                "version": "0.1.0",
                "enabled": True,
                "user_enabled": True,
                "has_credentials": True,
                "has_user_credentials": True,
                "platform_configured": True,
                "oauth_status": "authorized",
                "oauth_client_scope": "user",
                "needs_config": False,
                "auth_scope": "user",
                "auth_method": "oauth",
                "health_status": "ok",
                "icon_url": "/api/resources/plugin-packs/example-oauth/icon?v=0.1.0",
                "skill_count": 1,
                "has_mcp": False,
                "has_skills": True,
                "has_egress_credentials": True,
            },
            CONTRACTS / "plugins" / "plugin_pack_summary.schema.json",
            "oauth plugin pack summary",
        ),
        (
            {
                "content": "revised question",
                "expected_history_revision": 42,
                "expected_turn_generation": 1,
            },
            CONTRACTS / "rest" / "sessions" / "replace_turn.request.schema.json",
            "replace_turn version-pinned request",
        ),
        (
            {
                "target_message_id": "msg_abc123456789",
                "history_revision": 42,
                "turn_generation": 1,
                "has_active_tasks": True,
                "active_query": True,
                "active_jobs": [{"job_id": "bash_1", "kind": "sandbox"}],
            },
            CONTRACTS / "rest" / "sessions" / "replace_turn_preview.response.schema.json",
            "replace_turn preview response",
        ),
        (
            {"insight": None},
            CONTRACTS / "rest" / "assistant" / "insight.response.schema.json",
            "assistant dream insight empty response",
        ),
        (
            {
                "insight": {
                    "id": "ins_0123456789ab",
                    "category": "pitfall_overlap",
                    "title": "骨架与代谢项目淘汰系列高度重合",
                    "body": (
                        "Kinase 项目最新筛选的候选分子与 Metabolism 项目因 CYP3A4 抑制淘汰的"
                        "系列相似，建议进入 MD 前复核。"
                    ),
                    "evidence_links": [
                        {
                            "label": "Kinase / 筛选记录",
                            "href": "/agent?project=proj_001&session=web_0123456789ab",
                        }
                    ],
                    "loop_id": "loop_0123456789ab",
                    "state": "pending",
                    "created_at": "2026-11-21T01:00:00+00:00",
                    "expires_at": "2026-11-28T01:00:00+00:00",
                }
            },
            CONTRACTS / "rest" / "assistant" / "insight.response.schema.json",
            "assistant dream insight populated response",
        ),
        (
            {
                "values": {
                    "orchestration.compression.trigger_ratio": 0.85,
                    "orchestration.compression.target_ratio": 0.70,
                    "orchestration.compaction.retain_ratio": 0.16,
                },
                "group": "agent_policy",
            },
            CONTRACTS / "rest" / "admin" / "config.patch_batch.request.schema.json",
            "admin config batch patch request",
        ),
        (
            {"keys": ["orchestration.max_iterations", "orchestration.subagent_max_concurrency"]},
            CONTRACTS / "rest" / "admin" / "config.reset.request.schema.json",
            "admin config reset request",
        ),
        (
            {"mode": "inherit", "quota_bytes": None},
            CONTRACTS / "rest" / "admin" / "storage_quota.put.request.schema.json",
            "admin storage quota put inherit",
        ),
        (
            {"mode": "custom", "quota_bytes": 5368709120},
            CONTRACTS / "rest" / "admin" / "storage_quota.put.request.schema.json",
            "admin storage quota put custom",
        ),
        (
            {"mode": "unlimited", "quota_bytes": None},
            CONTRACTS / "rest" / "admin" / "storage_quota.put.request.schema.json",
            "admin storage quota put unlimited",
        ),
        (
            {
                "used_bytes": 1024,
                "quota_bytes": 5368709120,
                "quota_source": "custom",
                "file_count": 3,
                "scanned_at": "2026-12-17T00:00:00+00:00",
                "pending": False,
                "quota_mode": "custom",
                "custom_quota_bytes": 5368709120,
            },
            CONTRACTS / "rest" / "admin" / "storage_quota.response.schema.json",
            "admin storage quota response",
        ),
        (
            {
                "used_bytes": 0,
                "quota_bytes": None,
                "quota_source": "default",
                "file_count": 0,
                "scanned_at": None,
                "pending": False,
            },
            CONTRACTS / "rest" / "admin" / "storage_quota.response.schema.json",
            "user storage quota response",
        ),
    ]

    for instance, schema_or_path, label in samples:
        if isinstance(schema_or_path, Path):
            err = _validate_instance(instance, schema_or_path, label)
            if err:
                errors.append(err)
            continue
        try:
            jsonschema.validate(instance=instance, schema=schema_or_path)
        except jsonschema.ValidationError as exc:
            errors.append(f"{label}: {exc.message}")
    return errors


def main() -> int:
    errors = validate_schema_documents() + validate_samples()
    if errors:
        for item in errors:
            print(item, file=sys.stderr)
        return 1
    print(f"contracts OK ({len(list(CONTRACTS.rglob('*.schema.json')))} schemas)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
