"""Cross-provider Tool JSON Schema sanitization (Gemini / OpenAI / Anthropic).

External MCP servers and Pydantic/Zod schema generators routinely emit JSON
Schema Draft 2020-12 constructs (``$schema``, ``$defs``/``$ref``, ``const``,
nullable ``type: ["string", "null"]``, ``anyOf: [T, null]``, unsupported
``format`` values, missing ``items`` on arrays, or ``additionalProperties``)
that cause HTTP 400 rejections on Google Gemini, OpenAI Responses, or
Anthropic Messages. Sanitize without mutating caller-owned schemas.
"""

from __future__ import annotations

from typing import Any

# Pure JSON Schema metadata keys rejected or unnecessary across tool APIs.
_METADATA_KEYS = frozenset({"$schema", "$id", "$comment", "$vocabulary", "$defs", "definitions"})

# Additional keywords rejected by Google Gemini's OpenAPI 3.0 Schema subset.
_GEMINI_UNSUPPORTED_KEYS = frozenset(
    {
        "additionalProperties",
        "patternProperties",
        "propertyNames",
        "dependentRequired",
        "dependentSchemas",
        "unevaluatedProperties",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "uniqueItems",
        "default",
        "examples",
    }
)
# Gemini only accepts `date-time` and `enum` for string `format`.
_GEMINI_ALLOWED_FORMATS = frozenset({"date-time", "enum"})
_MAX_DEPTH = 24


def sanitize_parameters_schema(schema: Any, *, gemini: bool = False) -> dict[str, Any]:
    """Return a provider-safe top-level object JSON Schema for a tool."""
    if not isinstance(schema, dict) or not schema:
        return {"type": "object", "properties": {}}
    defs = _collect_defs(schema)
    cleaned = _sanitize_node(schema, defs=defs, gemini=gemini, seen_refs=frozenset(), depth=0)
    if not isinstance(cleaned, dict):
        return {"type": "object", "properties": {}}
    if cleaned.get("type") != "object":
        cleaned["type"] = "object"
    if not isinstance(cleaned.get("properties"), dict):
        cleaned["properties"] = {}
    _prune_required(cleaned, drop_empty=gemini)
    return cleaned


def sanitize_openai_tools(
    tools: list[dict[str, Any]],
    *,
    gemini: bool = False,
) -> list[dict[str, Any]]:
    """Sanitize OpenAI Chat Completions tool definitions without mutating input."""
    out: list[dict[str, Any]] = []
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        if entry.get("type") != "function" or not isinstance(entry.get("function"), dict):
            out.append(entry)
            continue
        fn = entry["function"]
        params = sanitize_parameters_schema(fn.get("parameters"), gemini=gemini)
        out.append({**entry, "function": {**fn, "parameters": params}})
    return out


def sanitize_responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert and sanitize tool definitions for OpenAI Responses API."""
    out: list[dict[str, Any]] = []
    for entry in tools:
        if not isinstance(entry, dict) or entry.get("type") != "function":
            continue
        fn = entry.get("function")
        if not isinstance(fn, dict):
            continue
        out.append(
            {
                **fn,
                "type": "function",
                "strict": False,
                "parameters": sanitize_parameters_schema(fn.get("parameters"), gemini=False),
            }
        )
    return out


def sanitize_anthropic_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert and sanitize tool definitions for Anthropic Messages API."""
    out: list[dict[str, Any]] = []
    for entry in tools:
        if not isinstance(entry, dict) or entry.get("type") != "function":
            continue
        fn = entry.get("function")
        if not isinstance(fn, dict):
            continue
        out.append(
            {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "input_schema": sanitize_parameters_schema(fn.get("parameters"), gemini=False),
            }
        )
    return out


def _collect_defs(schema: dict[str, Any]) -> dict[str, Any]:
    defs: dict[str, Any] = {}
    for container_key in ("$defs", "definitions"):
        raw = schema.get(container_key)
        if isinstance(raw, dict):
            defs.update(raw)
    return defs


def _resolve_local_ref(ref: str, defs: dict[str, Any]) -> dict[str, Any] | None:
    for prefix in ("#/$defs/", "#/definitions/"):
        if ref.startswith(prefix):
            target = defs.get(ref[len(prefix) :])
            return target if isinstance(target, dict) else None
    return None


def _sanitize_node(
    node: Any,
    *,
    defs: dict[str, Any],
    gemini: bool,
    seen_refs: frozenset[str],
    depth: int,
) -> Any:
    if depth >= _MAX_DEPTH:
        return {"type": "string"}
    if not isinstance(node, dict):
        return node

    # Dereference local #/$defs/... or #/definitions/... with cycle protection.
    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref in seen_refs:
            return {"type": "object"}
        target = _resolve_local_ref(ref, defs)
        if target is not None:
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return _sanitize_node(
                merged,
                defs=defs,
                gemini=gemini,
                seen_refs=seen_refs | {ref},
                depth=depth + 1,
            )

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _METADATA_KEYS or key == "$ref":
            continue
        if gemini and key in _GEMINI_UNSUPPORTED_KEYS:
            continue
        if key == "const" and gemini:
            out["enum"] = [value]
            continue
        if key == "format" and gemini:
            if isinstance(value, str) and value in _GEMINI_ALLOWED_FORMATS:
                out["format"] = value
            continue
        if key == "properties" and isinstance(value, dict):
            out["properties"] = {
                str(prop): _sanitize_node(
                    sub, defs=defs, gemini=gemini, seen_refs=seen_refs, depth=depth + 1
                )
                for prop, sub in value.items()
            }
            continue
        if key == "items":
            if isinstance(value, dict):
                out["items"] = _sanitize_node(
                    value, defs=defs, gemini=gemini, seen_refs=seen_refs, depth=depth + 1
                )
            elif isinstance(value, list) and value:
                out["items"] = _sanitize_node(
                    value[0], defs=defs, gemini=gemini, seen_refs=seen_refs, depth=depth + 1
                )
            continue
        if key in {"anyOf", "oneOf", "allOf"} and isinstance(value, list):
            out[key] = [
                _sanitize_node(sub, defs=defs, gemini=gemini, seen_refs=seen_refs, depth=depth + 1)
                for sub in value
                if isinstance(sub, dict)
            ]
            continue
        if key == "additionalProperties" and isinstance(value, dict):
            out[key] = _sanitize_node(
                value, defs=defs, gemini=gemini, seen_refs=seen_refs, depth=depth + 1
            )
            continue
        out[key] = value

    if gemini:
        _simplify_gemini_unions(out)
        _simplify_gemini_nullable_type(out)

    # OpenAI & Gemini reject arrays without `items`.
    if out.get("type") == "array" and "items" not in out:
        out["items"] = {"type": "string"}
    # Never inject `properties: {}` into nested free-form `type: "object"` fields
    # (e.g. `hpc_submit.input`, `tool_call.arguments`). Only prune
    # invalid `required` names when `properties` is explicitly declared.
    if out.get("type") == "object":
        _prune_required(out, drop_empty=gemini)
    return out


def _simplify_gemini_nullable_type(node: dict[str, Any]) -> None:
    raw_type = node.get("type")
    if not isinstance(raw_type, list):
        return
    non_null = [t for t in raw_type if isinstance(t, str) and t != "null"]
    node["type"] = non_null[0] if non_null else "string"


def _simplify_gemini_unions(node: dict[str, Any]) -> None:
    """Flatten Pydantic/Zod Optional unions ``anyOf: [T, {"type": "null"}]`` for Gemini."""
    for union_key in ("anyOf", "oneOf"):
        variants = node.get(union_key)
        if not isinstance(variants, list):
            continue
        non_null = [
            v
            for v in variants
            if isinstance(v, dict) and v != {"type": "null"} and v.get("type") != "null"
        ]
        if len(non_null) == 1:
            sole = non_null[0]
            node.pop(union_key, None)
            for k, v in sole.items():
                if k not in node:
                    node[k] = v
        elif len(non_null) == 0:
            node.pop(union_key, None)
            node.setdefault("type", "string")
        elif union_key == "oneOf":
            # Gemini accepts anyOf more consistently than oneOf.
            node["anyOf"] = non_null
            node.pop("oneOf", None)
        else:
            node[union_key] = non_null


def _prune_required(node: dict[str, Any], *, drop_empty: bool = False) -> None:
    required = node.get("required")
    if not isinstance(required, list):
        return
    props = node.get("properties")
    if isinstance(props, dict):
        filtered = [k for k in required if isinstance(k, str) and k in props]
        if filtered:
            node["required"] = filtered
        elif drop_empty or required:
            node.pop("required", None)
    elif drop_empty and not required:
        node.pop("required", None)
