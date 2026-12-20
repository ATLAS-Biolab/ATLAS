"""Unified deferred tool pool for on-demand discovery and invocation.

Holds tools that should NOT be flattened into the top-level LLM ``tools[]``
array (MCP connectors, future extended tool packs, OpenAPI connectors, etc.),
preserving prompt-cache prefix stability while supporting scalable search,
compact schema inspection, and local JSON-Schema argument validation.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import jsonschema

from core.tools.base import Tool, tool_metadata

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_MAX_DESC_CHARS = 400
_MAX_DETAILED_DESC_CHARS = 600
_MAX_SUMMARY_CHARS = 120
_MAX_PROP_DESC_CHARS = 240
_MAX_DETAILED_PROP_DESC_CHARS = 480
_MAX_VALIDATION_ERRORS = 5


@dataclass(frozen=True, slots=True)
class DeferredGroupInfo:
    """Metadata describing one logical group/connector in the deferred pool."""

    group: str
    display_name: str = ""
    description: str = ""
    source: str = "mcp"
    error: str | None = None


@dataclass(frozen=True, slots=True)
class DeferredToolEntry:
    """One deferred tool registered under a group with canonical & alias names."""

    canonical_name: str
    group: str
    short_name: str
    tool: Tool
    aliases: tuple[str, ...] = ()
    source: str = "mcp"


def _tokenize(text: str) -> list[str]:
    """Tokenize English identifiers (camelCase/snake_case/kebab) and CJK text."""
    if not text:
        return []
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(text):
        if "\u4e00" <= match[0] <= "\u9fff":
            # Emit individual CJK chars plus bigrams for robust Chinese matching.
            for ch in match:
                tokens.append(ch)
            for idx in range(len(match) - 1):
                tokens.append(match[idx : idx + 2])
        else:
            for part in _CAMEL_SPLIT_RE.split(match):
                low = part.lower()
                if low:
                    tokens.append(low)
    return tokens


def _one_line(text: str, max_chars: int) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def _compact_schema(node: Any, *, depth: int = 0, detailed: bool = False) -> Any:
    """Trim noisy JSON Schema metadata while keeping all structural constraints."""
    if depth > 6:
        return node
    if isinstance(node, list):
        return [_compact_schema(item, depth=depth + 1, detailed=detailed) for item in node]
    if not isinstance(node, dict):
        return node
    max_prop_desc = _MAX_DETAILED_PROP_DESC_CHARS if detailed else _MAX_PROP_DESC_CHARS
    out: dict[str, Any] = {}
    for key, val in node.items():
        if key in {"$schema", "$id", "title"}:
            continue
        if key == "examples":
            if detailed and isinstance(val, list) and val:
                out[key] = [val[0]]
            continue
        if key == "additionalProperties" and val is True:
            continue
        if key == "description" and isinstance(val, str):
            trimmed = _one_line(val, max_prop_desc)
            if trimmed:
                out[key] = trimmed
            continue
        if key in {"properties", "$defs", "definitions"} and isinstance(val, dict):
            out[key] = {
                str(pname): _compact_schema(pspec, depth=depth + 1, detailed=detailed)
                for pname, pspec in val.items()
            }
            continue
        if key in {"items", "additionalProperties"} and isinstance(val, dict):
            out[key] = _compact_schema(val, depth=depth + 1, detailed=detailed)
            continue
        if key in {"anyOf", "oneOf", "allOf"} and isinstance(val, list):
            out[key] = [
                _compact_schema(branch, depth=depth + 1, detailed=detailed) for branch in val
            ]
            continue
        out[key] = val
    return out


def compact_tool_spec(entry: DeferredToolEntry, *, detailed: bool = False) -> dict[str, Any]:
    """Return the compact, full-parameter specification shown by search/get."""
    meta = tool_metadata(entry.tool)
    max_desc = _MAX_DETAILED_DESC_CHARS if detailed else _MAX_DESC_CHARS
    return {
        "name": entry.canonical_name,
        "group": entry.group,
        "mode": "readonly" if meta.read_only else "side_effect",
        "description": _one_line(entry.tool.description, max_desc),
        "parameters": _compact_schema(entry.tool.get_schema(), detailed=detailed),
    }


_INT_STRING_RE = re.compile(r"^[+-]?\d+$")


def _schema_allows_null(spec: dict[str, Any]) -> bool:
    declared = spec.get("type")
    if declared == "null" or (isinstance(declared, list) and "null" in declared):
        return True
    for union_key in ("anyOf", "oneOf"):
        branches = spec.get(union_key)
        if isinstance(branches, list) and any(
            isinstance(branch, dict) and branch.get("type") == "null" for branch in branches
        ):
            return True
    return False


def _coerce_top_level_primitives(
    schema: dict[str, Any],
    arguments: dict[str, Any],
    *,
    effective_required: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Safely normalize weak-model quirks: stringified bool/int/number and optional nulls."""
    props = schema.get("properties")
    if not isinstance(props, dict) or not arguments:
        return arguments
    coerced: dict[str, Any] | None = None
    for key, value in arguments.items():
        spec = props.get(key)
        if value is None:
            if (
                key not in effective_required
                and isinstance(spec, dict)
                and not _schema_allows_null(spec)
            ):
                if coerced is None:
                    coerced = dict(arguments)
                coerced.pop(key, None)
            continue
        if not isinstance(value, str):
            continue
        if not isinstance(spec, dict):
            continue
        declared = spec.get("type")
        replacement: Any = value
        if declared == "boolean":
            lowered = value.strip().lower()
            if lowered == "true":
                replacement = True
            elif lowered == "false":
                replacement = False
        elif declared == "integer":
            stripped = value.strip()
            if _INT_STRING_RE.fullmatch(stripped):
                replacement = int(stripped)
        elif declared == "number":
            stripped = value.strip()
            try:
                parsed = float(stripped)
            except ValueError:
                parsed = None
            if (
                parsed is not None
                and parsed == parsed
                and parsed not in (float("inf"), float("-inf"))
            ):
                replacement = parsed
        if replacement is not value:
            if coerced is None:
                coerced = dict(arguments)
            coerced[key] = replacement
    return coerced if coerced is not None else arguments


def validate_schema_arguments(
    schema: Any,
    arguments: dict[str, Any],
    *,
    ignore_required: frozenset[str] = frozenset(),
    coerce_primitives: bool = False,
) -> tuple[dict[str, Any], str | None]:
    """Coerce (optional) and validate *arguments* against a JSON Schema.

    Returns ``(normalized_arguments, error_message_or_none)``. Invalid or
    unresolvable schemas fail open rather than crashing valid tool calls.
    """
    if not isinstance(schema, dict) or not schema:
        return arguments, None
    effective_schema = schema
    raw_required = schema.get("required")
    if isinstance(raw_required, list):
        filtered_req = (
            [item for item in raw_required if item not in ignore_required]
            if ignore_required
            else list(raw_required)
        )
        if len(filtered_req) != len(raw_required):
            effective_schema = {**schema, "required": filtered_req}
        effective_required = frozenset(str(item) for item in filtered_req)
    else:
        effective_required = frozenset()
    normalized = (
        _coerce_top_level_primitives(
            effective_schema, arguments, effective_required=effective_required
        )
        if coerce_primitives
        else arguments
    )
    try:
        validator_cls = jsonschema.validators.validator_for(effective_schema)
        validator_cls.check_schema(effective_schema)
        validator = validator_cls(effective_schema)
        errors = sorted(
            validator.iter_errors(normalized),
            key=lambda err: [str(part) for part in err.path],
        )
    except Exception:
        return normalized, None

    if not errors:
        return normalized, None
    lines: list[str] = []
    for err in errors[:_MAX_VALIDATION_ERRORS]:
        loc = ".".join(str(part) for part in err.path) or "(root)"
        lines.append(f"- {loc}: {err.message}")
    if len(errors) > _MAX_VALIDATION_ERRORS:
        lines.append(f"- (+{len(errors) - _MAX_VALIDATION_ERRORS} more validation errors)")
    return normalized, "\n".join(lines)


def validate_tool_arguments(entry: DeferredToolEntry, arguments: dict[str, Any]) -> str | None:
    """Validate *arguments* against the tool's JSON Schema before remote execution.

    Returns ``None`` on success or a concise, actionable error message on failure.
    Invalid or unresolvable upstream schemas fail open rather than crashing valid tool calls.
    """
    _normalized, err = validate_schema_arguments(entry.tool.get_schema(), arguments)
    return err


def _derive_entry(group: str, tool: Tool, *, source: str) -> DeferredToolEntry:
    """Derive canonical ``<group>:<short_name>`` and aliases for a deferred tool."""
    binding = getattr(tool, "_binding", None)
    binding_meta = getattr(binding, "metadata", None) or {}
    remote_name = str(binding_meta.get("remote_tool") or "").strip()
    raw_name = str(tool.name or "").strip()

    if remote_name:
        short_name = remote_name
    elif raw_name.startswith(f"{group}:"):
        short_name = raw_name[len(group) + 1 :]
    elif raw_name.startswith(f"mcp__{group}__"):
        short_name = raw_name[len(f"mcp__{group}__") :]
    else:
        short_name = raw_name

    canonical = f"{group}:{short_name}" if group else short_name
    aliases: list[str] = []
    if raw_name and raw_name != canonical:
        aliases.append(raw_name)
    return DeferredToolEntry(
        canonical_name=canonical,
        group=group,
        short_name=short_name,
        tool=tool,
        aliases=tuple(aliases),
        source=source,
    )


class DeferredToolPool:
    """Extensible session/turn catalog of deferred tools grouped by source slug."""

    def __init__(self) -> None:
        self._groups: dict[str, DeferredGroupInfo] = {}
        self._group_entries: dict[str, list[DeferredToolEntry]] = {}
        self._by_canonical: dict[str, DeferredToolEntry] = {}
        self._by_alias: dict[str, DeferredToolEntry] = {}

    @property
    def is_empty(self) -> bool:
        return not self._groups and not self._by_canonical

    def __len__(self) -> int:
        return len(self._by_canonical)

    def register_group(
        self,
        group: str,
        tools: Sequence[Tool],
        *,
        display_name: str = "",
        description: str = "",
        source: str = "mcp",
        error: str | None = None,
    ) -> None:
        """Replace all deferred tools belonging to *group* atomically."""
        slug = str(group or "").strip()
        if not slug:
            raise ValueError("deferred tool group name cannot be empty")
        self.remove_group(slug)
        self._groups[slug] = DeferredGroupInfo(
            group=slug,
            display_name=display_name or slug,
            description=description,
            source=source,
            error=error,
        )
        deduped: dict[str, DeferredToolEntry] = {}
        for tool in tools:
            entry = _derive_entry(slug, tool, source=source)
            prev = deduped.get(entry.canonical_name)
            if prev is not None:
                for alias in prev.aliases:
                    if self._by_alias.get(alias) is prev:
                        self._by_alias.pop(alias, None)
            deduped[entry.canonical_name] = entry
            self._by_canonical[entry.canonical_name] = entry
            for alias in entry.aliases:
                self._by_alias[alias] = entry
        entries = sorted(deduped.values(), key=lambda e: e.canonical_name)
        self._group_entries[slug] = entries

    def remove_group(self, group: str) -> bool:
        """Remove *group* and all of its entries from the pool."""
        existed = group in self._groups or group in self._group_entries
        self._groups.pop(group, None)
        old_entries = self._group_entries.pop(group, [])
        for entry in old_entries:
            self._by_canonical.pop(entry.canonical_name, None)
            for alias in entry.aliases:
                if self._by_alias.get(alias) is entry:
                    self._by_alias.pop(alias, None)
        return existed

    def clone(self) -> DeferredToolPool:
        copied = DeferredToolPool()
        for slug, info in self._groups.items():
            entries = self._group_entries.get(slug, [])
            copied.register_group(
                slug,
                [entry.tool for entry in entries],
                display_name=info.display_name,
                description=info.description,
                source=info.source,
                error=info.error,
            )
        return copied

    def filter(
        self,
        predicate: Callable[[DeferredToolEntry], bool],
        *,
        group_predicate: Callable[[DeferredGroupInfo], bool] | None = None,
    ) -> DeferredToolPool:
        """Return a new pool retaining only entries (and groups) that satisfy predicates."""
        filtered = DeferredToolPool()
        for slug, info in self._groups.items():
            if group_predicate is not None and not group_predicate(info):
                continue
            kept = [e.tool for e in self._group_entries.get(slug, []) if predicate(e)]
            if kept or info.error:
                filtered.register_group(
                    slug,
                    kept,
                    display_name=info.display_name,
                    description=info.description,
                    source=info.source,
                    error=info.error,
                )
        return filtered

    def entries(self, *, group: str | None = None) -> list[DeferredToolEntry]:
        if group is not None:
            return list(self._group_entries.get(group, ()))
        out: list[DeferredToolEntry] = []
        for slug in sorted(self._group_entries):
            out.extend(self._group_entries[slug])
        return out

    def group_names(self) -> list[str]:
        return sorted(self._groups)

    def groups(self) -> list[dict[str, Any]]:
        """Return compact summaries of every group registered in the pool."""
        result: list[dict[str, Any]] = []
        for slug in sorted(self._groups):
            info = self._groups[slug]
            entries = self._group_entries.get(slug, [])
            readonly_count = sum(1 for e in entries if tool_metadata(e.tool).read_only)
            item: dict[str, Any] = {
                "group": slug,
                "name": info.display_name,
                "tool_count": len(entries),
                "readonly_count": readonly_count,
                "status": "unavailable" if (info.error and not entries) else "ready",
            }
            if info.description:
                item["description"] = _one_line(info.description, _MAX_SUMMARY_CHARS)
            if info.error:
                item["error"] = info.error
            result.append(item)
        return result

    def list_group(self, group: str, *, limit: int = 30) -> tuple[list[dict[str, Any]], int]:
        """Return compact name+summary items (no parameter schemas) for *group*."""
        entries = self._group_entries.get(group, [])
        items = [
            {
                "name": e.canonical_name,
                "summary": _one_line(e.tool.description, _MAX_SUMMARY_CHARS),
                "mode": "readonly" if tool_metadata(e.tool).read_only else "side_effect",
            }
            for e in entries[:limit]
        ]
        return items, len(entries)

    def resolve(
        self,
        name: str,
        *,
        group: str | None = None,
    ) -> tuple[DeferredToolEntry | None, str | None]:
        """Resolve a tool by canonical name, alias, or unambiguous short name."""
        key = str(name or "").strip()
        if not key:
            return None, "Tool name is required."
        if group:
            scoped = f"{group}:{key}" if ":" not in key else key
            hit = self._by_canonical.get(scoped)
            if hit is not None and hit.group == group:
                return hit, None
            alias_hit = self._by_alias.get(key)
            if alias_hit is not None and alias_hit.group == group:
                return alias_hit, None
        else:
            hit = self._by_canonical.get(key) or self._by_alias.get(key)
            if hit is not None:
                return hit, None

        # Case-insensitive exact match on canonical or alias
        low = key.lower()
        for entry in self._by_canonical.values():
            if (
                entry.canonical_name.lower() == low or any(a.lower() == low for a in entry.aliases)
            ) and (group is None or entry.group == group):
                return entry, None

        # Unambiguous short_name match
        candidates = [
            entry
            for entry in self._by_canonical.values()
            if entry.short_name.lower() == low and (group is None or entry.group == group)
        ]
        if len(candidates) == 1:
            return candidates[0], None
        if len(candidates) > 1:
            options = ", ".join(sorted(c.canonical_name for c in candidates))
            return None, f"Ambiguous tool name '{key}'; specify one of: {options}"
        return None, f"Unknown deferred tool '{key}'. Use tool_search to discover available tools."

    def get(
        self,
        names: Iterable[str],
        *,
        group: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return full compact specs for explicit tool names plus any errors."""
        specs: list[dict[str, Any]] = []
        errors: list[str] = []
        seen: set[str] = set()
        for raw in names:
            entry, err = self.resolve(str(raw), group=group)
            if err is not None or entry is None:
                errors.append(err or f"Unknown tool: {raw}")
                continue
            if entry.canonical_name in seen:
                continue
            seen.add(entry.canonical_name)
            specs.append(compact_tool_spec(entry, detailed=True))
        return specs, errors

    def search(
        self,
        query: str,
        *,
        group: str | None = None,
        limit: int = 5,
    ) -> tuple[list[dict[str, Any]], int]:
        """Rank deferred tools by exact match > substring > weighted BM25."""
        pool = self.entries(group=group)
        if not pool:
            return [], 0
        raw_q = str(query or "").strip()
        if not raw_q:
            specs = [compact_tool_spec(e) for e in pool[:limit]]
            return specs, len(pool)

        low_q = raw_q.lower()
        q_tokens = _tokenize(raw_q)
        q_token_set = set(q_tokens)

        docs: list[tuple[DeferredToolEntry, dict[str, list[str]], list[str]]] = []
        df: dict[str, int] = {}
        total_len = 0
        for entry in pool:
            schema = entry.tool.get_schema()
            props = schema.get("properties") if isinstance(schema, dict) else None
            param_text = " ".join(str(k) for k in props) if isinstance(props, dict) else ""
            ginfo = self._groups.get(entry.group)
            group_label = f"{entry.group} {ginfo.display_name}" if ginfo else entry.group
            group_desc = ginfo.description if ginfo else ""
            fields = {
                "name": _tokenize(f"{entry.canonical_name} {entry.short_name}"),
                "group": _tokenize(group_label),
                "params": _tokenize(param_text),
                "desc": _tokenize(entry.tool.description),
                "group_desc": _tokenize(group_desc),
            }
            all_toks = (
                fields["name"]
                + fields["group"]
                + fields["params"]
                + fields["desc"]
                + fields["group_desc"]
            )
            total_len += len(all_toks)
            for tok in set(all_toks):
                df[tok] = df.get(tok, 0) + 1
            docs.append((entry, fields, all_toks))

        n_docs = len(docs)
        avgdl = max(1.0, total_len / n_docs)
        k1 = 1.5
        b = 0.75
        weights = {"name": 3.0, "group": 2.0, "params": 1.5, "desc": 1.0, "group_desc": 0.8}

        scored: list[tuple[float, str, DeferredToolEntry]] = []
        for entry, fields, all_toks in docs:
            score = 0.0
            canon_low = entry.canonical_name.lower()
            short_low = entry.short_name.lower()
            if low_q in (canon_low, short_low) or any(low_q == a.lower() for a in entry.aliases):
                score += 1000.0
            elif low_q in canon_low or low_q in short_low:
                score += 100.0

            doc_len = max(1, len(all_toks))
            for tok in q_token_set:
                weighted_tf = 0.0
                for fname, fweight in weights.items():
                    cnt = fields[fname].count(tok)
                    if cnt:
                        weighted_tf += cnt * fweight
                if weighted_tf <= 0.0:
                    continue
                doc_freq = df.get(tok, 0)
                idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
                tf_norm = (weighted_tf * (k1 + 1.0)) / (
                    weighted_tf + k1 * (1.0 - b + b * (doc_len / avgdl))
                )
                score += idf * tf_norm

            if score > 0.0:
                scored.append((score, entry.canonical_name, entry))

        scored.sort(key=lambda item: (-item[0], item[1]))
        top = [compact_tool_spec(entry) for _, _, entry in scored[:limit]]
        return top, len(scored)
