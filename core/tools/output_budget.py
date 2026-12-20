"""Unified write-time tool output budget, compact preview, and workspace spill.

Single source of truth for:
- Workspace spill directory: ``/workspace/.jobs/tool-outputs/<tool>_<ref>_<nonce>.<ext>``
- Per-result gate: ``15,000`` tokens OR ``2,000`` lines OR ``max_chars`` (64,000),
  clamped to ``15% / 30%`` on small BYOK context windows.
- Per-round fuse: ``50,000`` tokens enforced largest-first by whole-result spill.
- Simple character/line-bounded head/tail preview (~3,600 chars ≈ 1,000 tokens):
  40/60 head/tail for exec tools, 75/25 for others; single wide lines capped per side.
- Symlink-safe atomic workspace writes with ``O_NOFOLLOW`` + ``chown_sandbox``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.config.models import DEFAULT_EXEC_MAX_SPILL_BYTES
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.providers.tokens import count_text
from core.tools.paths import WorkspaceScope, workspace_root

TOOL_OUTPUTS_DIR_NAME = "tool-outputs"
TOOL_OUTPUTS_VIRTUAL_PREFIX = f"/workspace/.jobs/{TOOL_OUTPUTS_DIR_NAME}"

# Tools that read/page saved outputs directly are exempt from write-time spill.
# ``file_read`` enforces its own 50 KiB / 2,000-line ceiling.
EXEMPT_TOOL_NAMES = frozenset({"file_read", "expand_tool_result"})
HEAD_TAIL_EXEC_TOOLS = frozenset({"bash", "python", "ssh_exec"})

DEFAULT_TOOL_RESULT_MAX_TOKENS = 15_000
DEFAULT_TOOL_RESULT_MAX_LINES = 2_000
DEFAULT_TOOL_RESULT_ROUND_MAX_TOKENS = 50_000
DEFAULT_TOOL_RESULT_PREVIEW_CHARS = 3_600
DEFAULT_TOOL_RESULT_PREVIEW_TOKENS = 1_000

_SMALL_WINDOW_SINGLE_FRACTION = 0.15
_SMALL_WINDOW_ROUND_FRACTION = 0.30
_MIN_SINGLE_TOKENS = 2_000

_PREVIEW_MAX_LINE_CHARS = 1_200
_PREVIEW_MAX_LINES = 80
_SINGLE_LINE_JSON_MIN_CHARS = 4_096
_SINGLE_LINE_JSON_MAX_CHARS = 2 * 1024 * 1024
_SINGLE_LINE_JSON_MAX_NEWLINES = 4
_INFER_JSON_MAX_CHARS = 65_536
_GAP_MARKER = "\n\n... [omitted middle] ...\n\n"

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_-]+")
_EXEC_TRUNC_LINE_RE = re.compile(r"^\[(?:stdout|stderr) truncated:[^\n]*\]\n?", re.MULTILINE)
_FETCH_TRUNC_FOOTER_RE = re.compile(r"\n*\[Truncated: [^\n]*\]\s*$")


@dataclass(frozen=True)
class ExistingSpill:
    """Spill file already written upstream (streaming exec OOM cap, url_fetch, subagent)."""

    stream: str
    path: str
    total_bytes: int
    capped: bool = False


@dataclass(frozen=True)
class BudgetedOutput:
    """Outcome of applying the write-time tool output budget."""

    content: str
    tokens: int
    spilled: bool = False
    spill_path: str | None = None


def strip_ansi(text: str) -> str:
    """Remove ANSI CSI/OSC escape sequences (fast path when no ESC byte exists)."""
    if not text or "\x1b" not in text:
        return text
    return _ANSI_ESCAPE_RE.sub("", text)


def count_lines(text: str) -> int:
    """Count logical lines without allocating a split list."""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def effective_tool_budgets(
    *,
    max_tokens: int = DEFAULT_TOOL_RESULT_MAX_TOKENS,
    round_max_tokens: int = DEFAULT_TOOL_RESULT_ROUND_MAX_TOKENS,
    context_window: int | None = None,
) -> tuple[int, int]:
    """Resolve ``(single_cap, round_cap)`` with small-window BYOK safety clamping."""
    single = max(1_000, int(max_tokens))
    round_cap = max(single, int(round_max_tokens))
    if context_window and context_window > 0:
        single = max(
            _MIN_SINGLE_TOKENS,
            min(single, int(context_window * _SMALL_WINDOW_SINGLE_FRACTION)),
        )
        round_cap = max(
            single,
            min(round_cap, int(context_window * _SMALL_WINDOW_ROUND_FRACTION)),
        )
    return single, round_cap


def sanitize_spill_segment(raw: str, *, fallback: str = "tool", max_len: int = 36) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(raw or "")).strip("_-")
    if not cleaned:
        return fallback
    return cleaned[:max_len].rstrip("_-") or fallback


def build_spill_filename(
    tool_name: str,
    ref_id: str | None,
    ext: str = "txt",
    *,
    append_nonce: bool = True,
) -> str:
    """Build collision-free spill filename under ``/workspace/.jobs/tool-outputs/``."""
    tool_seg = sanitize_spill_segment(tool_name, fallback="tool", max_len=32)
    ext_seg = sanitize_spill_segment(ext.lstrip("."), fallback="txt", max_len=8)
    raw_ref = (ref_id or "").strip()
    if not append_nonce and raw_ref:
        ref_seg = sanitize_spill_segment(raw_ref, fallback=uuid4().hex[:8], max_len=32)
        return f"{tool_seg}_{ref_seg}.{ext_seg}"
    nonce = uuid4().hex[:8]
    if raw_ref:
        full_ref = _SAFE_SEGMENT_RE.sub("_", raw_ref).strip("_-")
        ref_tail = full_ref[-16:].lstrip("_-")
        if ref_tail:
            return f"{tool_seg}_{ref_tail}_{nonce}.{ext_seg}"
    return f"{tool_seg}_{nonce}.{ext_seg}"


def ensure_safe_spill_dir(ws_root: Path) -> Path | None:
    """Create and return ``ws_root/.jobs/tool-outputs`` while rejecting any symlink escape."""
    try:
        ws_resolved = ws_root.resolve()
        jobs_dir = ws_resolved / ".jobs"
        spill_dir = jobs_dir / TOOL_OUTPUTS_DIR_NAME
        if jobs_dir.is_symlink() or spill_dir.is_symlink():
            return None
        mkdir_sandbox(spill_dir)
        if jobs_dir.is_symlink() or spill_dir.is_symlink():
            return None
        resolved_spill = spill_dir.resolve()
        return resolved_spill if resolved_spill.is_relative_to(ws_resolved) else None
    except OSError:
        return None


def _resolve_ws_root(
    storage_root: str | Path,
    scope: WorkspaceScope,
    workspace_resolver: Any | None = None,
) -> Path:
    if workspace_resolver is not None:
        return Path(workspace_resolver.root_for(scope))
    return workspace_root(storage_root, scope)


def spill_paths(
    storage_root: str | Path,
    scope: WorkspaceScope,
    filename: str,
    *,
    workspace_resolver: Any | None = None,
) -> tuple[Path, str]:
    """Return ``(host_path, virtual_path)`` under ``/workspace/.jobs/tool-outputs/``."""
    ws = _resolve_ws_root(storage_root, scope, workspace_resolver)
    return (
        ws / ".jobs" / TOOL_OUTPUTS_DIR_NAME / filename,
        f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}",
    )


def relocate_exec_spill_path(
    storage_root: str | Path,
    scope: WorkspaceScope,
    *,
    stream_name: str,
    exec_spill_id: str,
    spill_path: str | None,
    spill_host_path: str | None,
    workspace_resolver: Any | None = None,
) -> str | None:
    """Ensure a runtime spill file lives safely under ``/workspace/.jobs/tool-outputs/``."""
    if not spill_host_path:
        return spill_path
    src = Path(spill_host_path)
    if src.is_symlink() or not src.is_file():
        return None
    root = _resolve_ws_root(storage_root, scope, workspace_resolver).resolve()
    jobs_root = root / ".jobs"
    if jobs_root.is_symlink():
        return None
    resolved_src = src.resolve()
    try:
        resolved_src.relative_to(jobs_root)
        if not resolved_src.is_relative_to(root):
            return None
        chown_sandbox(resolved_src)
        return f"/workspace/{resolved_src.relative_to(root).as_posix()}"
    except ValueError:
        pass
    target_dir = ensure_safe_spill_dir(root)
    if target_dir is None:
        return None
    filename = f"{exec_spill_id}_{stream_name}.log"
    target_path = target_dir / filename
    if target_path.is_symlink():
        return None
    try:
        shutil.move(str(resolved_src), str(target_path))
        chown_sandbox(target_path)
        with contextlib.suppress(OSError):
            resolved_src.parent.rmdir()
            if resolved_src.parent.parent.name == ".jobs":
                resolved_src.parent.parent.rmdir()
        return f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}"
    except OSError:
        return None


def _pretty_single_line_json(segment: str) -> str | None:
    if (
        len(segment) <= _SINGLE_LINE_JSON_MIN_CHARS
        or len(segment) > _SINGLE_LINE_JSON_MAX_CHARS
        or segment.count("\n") > _SINGLE_LINE_JSON_MAX_NEWLINES
    ):
        return None
    stripped = segment.lstrip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, (dict, list)):
            return json.dumps(parsed, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return None
    return None


def prepare_pageable_text(content: str) -> tuple[str, bool]:
    """Pretty-print oversized single-line JSON (<=2 MiB) so ``file_read``/``grep`` can page it."""
    if pretty := _pretty_single_line_json(content):
        return pretty, True
    if len(content) > _SINGLE_LINE_JSON_MAX_CHARS or content.count("\n") > 12:
        return content, False
    marker = "--- stdout ---\n"
    idx = content.find(marker)
    if idx == -1:
        return content, False
    body_start = idx + len(marker)
    stderr_idx = content.find("\n--- stderr ---", body_start)
    body_end = stderr_idx if stderr_idx != -1 else len(content)
    if pretty := _pretty_single_line_json(content[body_start:body_end]):
        return f"{content[:body_start]}{pretty}{content[body_end:]}", False
    return content, False


def infer_spill_extension(tool_name: str, content: str, *, is_json: bool = False) -> str:
    if is_json:
        return "json"
    if tool_name in HEAD_TAIL_EXEC_TOOLS:
        return "log"
    stripped = content.lstrip()
    if stripped.startswith(("{", "[")):
        if len(stripped) <= _INFER_JSON_MAX_CHARS:
            with contextlib.suppress(TypeError, ValueError):
                if isinstance(json.loads(stripped), (dict, list)):
                    return "json"
        else:
            tail = content.rstrip()
            if (stripped[0] == "{" and tail.endswith("}")) or (
                stripped[0] == "[" and tail.endswith("]")
            ):
                return "json"
    if tool_name in {"call_subagent", "call_agent", "delegate", "subagent"}:
        return "md"
    return "txt"


def _atomic_write_bytes(ws_root: Path, filename: str, data: bytes) -> bool:
    spill_dir = ensure_safe_spill_dir(ws_root)
    if spill_dir is None:
        return False
    host_path = spill_dir / filename
    if host_path.is_symlink():
        return False
    tmp_path = spill_dir / f".{filename}.{uuid4().hex[:8]}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(tmp_path), flags, 0o644)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        except Exception:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        if host_path.is_symlink():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
            return False
        chown_sandbox(tmp_path)
        tmp_path.replace(host_path)
        chown_sandbox(host_path)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        return False


def write_spill_bytes(
    storage_root: str | Path,
    scope: WorkspaceScope,
    *,
    tool_name: str,
    ref_id: str | None,
    data: bytes,
    ext: str,
    append_nonce: bool = True,
    max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    workspace_resolver: Any | None = None,
) -> str | None:
    """Atomically persist raw binary bytes to the unified tool-outputs spill dir."""
    filename = build_spill_filename(tool_name, ref_id, ext=ext, append_nonce=append_nonce)
    ws = _resolve_ws_root(storage_root, scope, workspace_resolver)
    payload = data[:max_spill_bytes] if max_spill_bytes > 0 else data
    if not _atomic_write_bytes(ws, filename, payload):
        return None
    return f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}"


def write_spill_text_bounded(
    storage_root: str | Path,
    scope: WorkspaceScope,
    *,
    tool_name: str,
    ref_id: str | None,
    content: str,
    ext: str | None = None,
    format_json: bool = True,
    append_nonce: bool = True,
    max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    workspace_resolver: Any | None = None,
) -> tuple[str | None, bool]:
    """Atomically persist text (capped at ``max_spill_bytes``); returns ``(path, capped)``."""
    to_write, pretty_json = prepare_pageable_text(content) if format_json else (content, False)
    resolved_ext = "json" if pretty_json else (ext or infer_spill_extension(tool_name, to_write))
    filename = build_spill_filename(tool_name, ref_id, ext=resolved_ext, append_nonce=append_nonce)
    ws = _resolve_ws_root(storage_root, scope, workspace_resolver)
    encoded = to_write.encode("utf-8", errors="replace")
    capped = max_spill_bytes > 0 and len(encoded) > max_spill_bytes
    if capped:
        cut = max_spill_bytes
        while cut > 0 and (encoded[cut] & 0xC0) == 0x80:
            cut -= 1
        payload = encoded[:cut]
    else:
        payload = encoded
    if not _atomic_write_bytes(ws, filename, payload):
        return None, False
    return f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}", capped


def write_spill_text(
    storage_root: str | Path,
    scope: WorkspaceScope,
    *,
    tool_name: str,
    ref_id: str | None,
    content: str,
    ext: str | None = None,
    format_json: bool = True,
    append_nonce: bool = True,
    max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    workspace_resolver: Any | None = None,
) -> str | None:
    """Atomically persist full text (pretty-printing single-line JSON) to the unified dir."""
    path, _ = write_spill_text_bounded(
        storage_root,
        scope,
        tool_name=tool_name,
        ref_id=ref_id,
        content=content,
        ext=ext,
        format_json=format_json,
        append_nonce=append_nonce,
        max_spill_bytes=max_spill_bytes,
        workspace_resolver=workspace_resolver,
    )
    return path


def _format_inspect_tools(tools: Sequence[str]) -> str:
    items = [str(t) for t in tools if t]
    if not items:
        return "file_read, grep, or python"
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} or {items[1]}"
    return ", ".join(items[:-1]) + f", or {items[-1]}"


def _format_spill_notice(
    tool_name: str,
    *,
    total_tokens: int,
    total_bytes: int,
    total_lines: int | None,
    spill_paths_desc: str | None,
    spill_capped: bool,
    inspect_tools: Sequence[str],
) -> str:
    parts = [f"{total_tokens:,} tokens", f"{total_bytes:,} bytes"]
    if total_lines is not None:
        parts.append(f"{total_lines:,} lines")
    stats = " / ".join(parts)
    if spill_paths_desc:
        cap_note = " (spill file capped at limit)" if spill_capped else ""
        how = _format_inspect_tools(inspect_tools)
        return (
            f"[{tool_name} output truncated: {stats}; full output saved at {spill_paths_desc}"
            f"{cap_note} — inspect with {how}.]"
        )
    return f"[{tool_name} output truncated: {stats} (full output could not be saved to workspace).]"


def _clip_line(line: str, limit: int, *, keep_tail: bool) -> str:
    if len(line) <= limit:
        return line
    omitted = len(line) - limit
    return (
        f"[{omitted:,} chars clipped] ...{line[-limit:]}"
        if keep_tail
        else f"{line[:limit]}... [{omitted:,} chars clipped]"
    )


def _slice_head(text: str, *, max_chars: int, max_lines: int) -> tuple[str, int]:
    """Take up to ``max_chars`` / ``max_lines`` from the start on line boundaries."""
    out: list[str] = []
    pos, used = 0, 0
    length = len(text)
    while pos < length and len(out) < max_lines:
        nl = text.find("\n", pos)
        end = length if nl == -1 else nl
        clipped = _clip_line(
            text[pos:end], min(_PREVIEW_MAX_LINE_CHARS, max_chars), keep_tail=False
        )
        add = len(clipped) + (1 if out else 0)
        if out and used + add > max_chars:
            break
        out.append(clipped[:max_chars] if not out and len(clipped) > max_chars else clipped)
        used += add
        pos = length if nl == -1 else nl + 1
    return "\n".join(out).rstrip(), pos


def _slice_tail(text: str, *, max_chars: int, max_lines: int) -> tuple[str, int]:
    """Take up to ``max_chars`` / ``max_lines`` from the end on line boundaries."""
    end = len(text) - (1 if text.endswith("\n") else 0)
    out: list[str] = []
    cur, used = end, 0
    start_pos = len(text)
    while cur >= 0 and len(out) < max_lines:
        nl = text.rfind("\n", 0, cur)
        line_start = nl + 1 if nl != -1 else 0
        clipped = _clip_line(
            text[line_start:cur], min(_PREVIEW_MAX_LINE_CHARS, max_chars), keep_tail=True
        )
        add = len(clipped) + (1 if out else 0)
        if out and used + add > max_chars:
            break
        out.append(clipped[-max_chars:] if not out and len(clipped) > max_chars else clipped)
        used += add
        start_pos = line_start
        if nl == -1:
            break
        cur = nl
    out.reverse()
    return "\n".join(out).lstrip(), start_pos


def build_spilled_preview(
    content: str,
    *,
    tool_name: str,
    preview_chars: int = DEFAULT_TOOL_RESULT_PREVIEW_CHARS,
    total_tokens: int | None = None,
    total_bytes: int | None = None,
    total_lines: int | None = None,
    include_line_count: bool = True,
    spill_paths_desc: str | None = None,
    spill_capped: bool = False,
    inspect_tools: Sequence[str] = ("file_read", "grep", "python"),
) -> str:
    """Build a simple char/line-bounded head/tail preview with notice header."""
    eff_tokens = total_tokens if total_tokens is not None else count_text(content)
    eff_bytes = (
        total_bytes if total_bytes is not None else len(content.encode("utf-8", errors="replace"))
    )
    eff_lines = (
        (total_lines if total_lines is not None else count_lines(content))
        if include_line_count
        else None
    )
    notice = _format_spill_notice(
        tool_name,
        total_tokens=eff_tokens,
        total_bytes=eff_bytes,
        total_lines=eff_lines,
        spill_paths_desc=spill_paths_desc,
        spill_capped=spill_capped,
        inspect_tools=inspect_tools,
    )
    body_chars = max(0, int(preview_chars) - len(notice) - len(_GAP_MARKER) - 2)
    if body_chars < 120:
        return notice

    head_ratio = 0.40 if tool_name in HEAD_TAIL_EXEC_TOOLS else 0.75
    head_chars = max(60, int(body_chars * head_ratio))
    tail_chars = max(60, body_chars - head_chars)
    head_lines = max(8, int(_PREVIEW_MAX_LINES * head_ratio))
    tail_lines = max(8, _PREVIEW_MAX_LINES - head_lines)

    if "\n" not in content and len(content) > body_chars:
        head = _clip_line(content[: len(content) // 2], head_chars, keep_tail=False)
        tail = _clip_line(content[len(content) // 2 :], tail_chars, keep_tail=True)
        return f"{notice}\n{head}{_GAP_MARKER}{tail}"

    head, head_end = _slice_head(content, max_chars=head_chars, max_lines=head_lines)
    tail, tail_start = _slice_tail(content, max_chars=tail_chars, max_lines=tail_lines)
    if head and tail and head_end < tail_start:
        return f"{notice}\n{head}{_GAP_MARKER}{tail}"
    kept = head or tail
    return f"{notice}\n{kept}" if kept else notice


def parse_existing_spills(extra_data: dict[str, Any] | None) -> tuple[ExistingSpill, ...]:
    """Extract upstream spill descriptors attached by exec/fetch/subagent tools."""
    if not isinstance(extra_data, dict):
        return ()
    raw = extra_data.get("_exec_spills")
    if not isinstance(raw, list):
        return ()
    return tuple(
        ExistingSpill(
            stream=str(e.get("stream") or "output"),
            path=str(e.get("path") or "").strip(),
            total_bytes=max(0, int(e.get("total_bytes") or 0)),
            capped=bool(e.get("capped")),
        )
        for e in raw
        if isinstance(e, dict) and str(e.get("path") or "").strip()
    )


def _strip_upstream_notices(text: str) -> str:
    cleaned = _FETCH_TRUNC_FOOTER_RE.sub("", _EXEC_TRUNC_LINE_RE.sub("", text))
    return cleaned.strip() or text


def apply_single_output_budget(
    content: str,
    *,
    tool_name: str,
    ref_id: str | None,
    single_cap: int = DEFAULT_TOOL_RESULT_MAX_TOKENS,
    max_lines: int = DEFAULT_TOOL_RESULT_MAX_LINES,
    max_chars: int | None = None,
    preview_chars: int = DEFAULT_TOOL_RESULT_PREVIEW_CHARS,
    can_spill: bool = True,
    storage_root: str | Path | None = None,
    scope: WorkspaceScope | None = None,
    inspect_tools: Sequence[str] = ("file_read", "grep", "python"),
    existing_spills: Sequence[ExistingSpill] = (),
    force_spill: bool = False,
    workspace_resolver: Any | None = None,
) -> BudgetedOutput:
    """Enforce the single-result token/line/char budget with unified workspace spill."""
    cleaned = strip_ansi(content)
    tokens = count_text(cleaned)
    if tool_name in EXEMPT_TOOL_NAMES:
        return BudgetedOutput(content=cleaned, tokens=tokens)

    lines = count_lines(cleaned)
    over_chars = max_chars is not None and max_chars > 0 and len(cleaned) > max_chars
    if not (force_spill or tokens > single_cap or lines > max_lines or over_chars):
        return BudgetedOutput(content=cleaned, tokens=tokens)
    if not can_spill or storage_root is None or scope is None:
        return BudgetedOutput(content=cleaned, tokens=tokens)

    if existing_spills:
        preview_source = _strip_upstream_notices(cleaned)
        total_bytes = max(
            sum(s.total_bytes for s in existing_spills),
            len(cleaned.encode("utf-8", errors="replace")),
        )
        paths_desc = (
            existing_spills[0].path
            if len(existing_spills) == 1
            else "; ".join(f"{s.stream}: {s.path}" for s in existing_spills)
        )
        preview = build_spilled_preview(
            preview_source,
            tool_name=tool_name,
            preview_chars=preview_chars,
            total_tokens=max(tokens, (total_bytes + 3) // 4),
            total_bytes=total_bytes,
            include_line_count=False,
            spill_paths_desc=paths_desc,
            spill_capped=any(s.capped for s in existing_spills),
            inspect_tools=inspect_tools,
        )
        return BudgetedOutput(
            content=preview,
            tokens=count_text(preview),
            spilled=True,
            spill_path=existing_spills[0].path,
        )

    spill_path, spill_capped = write_spill_text_bounded(
        storage_root,
        scope,
        tool_name=tool_name,
        ref_id=ref_id,
        content=cleaned,
        workspace_resolver=workspace_resolver,
    )
    preview = build_spilled_preview(
        cleaned,
        tool_name=tool_name,
        preview_chars=preview_chars,
        total_tokens=tokens,
        total_bytes=len(cleaned.encode("utf-8", errors="replace")),
        total_lines=lines,
        spill_paths_desc=spill_path,
        spill_capped=spill_capped,
        inspect_tools=inspect_tools,
    )
    return BudgetedOutput(
        content=preview,
        tokens=count_text(preview),
        spilled=True,
        spill_path=spill_path,
    )
