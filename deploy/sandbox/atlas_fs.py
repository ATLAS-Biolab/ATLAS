#!/usr/bin/env python3
"""Fixed filesystem RPC helper executed inside atlas-sandbox."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

WORKSPACE = Path("/workspace").resolve()
DATA = Path("/data").resolve()
SKILLS = Path("/skills").resolve()
PUBLIC = Path("/public").resolve()
# 项目会话才挂载 /shared（只读）；其他会话里该目录不存在，访问时自然报不存在。
SHARED = Path("/shared").resolve()
_READONLY_ROOTS = {"shared": SHARED, "public": PUBLIC, "skills": SKILLS}
_WRITABLE_ROOTS = {"workspace": WORKSPACE, "data": DATA}

# Platform control-plane metadata directories blocked as defense-in-depth.
# Note: ``.jobs`` is intentionally NOT blocked so agents can inspect spilled
# command outputs and background job logs via ``file_read`` / ``grep``.
CONTROL_INTERNAL_DIRS = frozenset(
    {
        ".atlas",
        ".memory",
        ".artifacts",
        ".todos",
        ".plans",
        ".team_reports",
        ".team_kb",
        ".hpc",
        ".locks",
        ".tmp",
        ".skill-upload-staging",
        ".skill-change-staging",
    }
)

# Extensions extracted to plain text instead of read verbatim. Mirrors
# core/tools/builtin/document_extract.py so sandbox reads behave the same.
DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".pptx", ".xlsx"})

# Per-read bounds aligned with the unified 15K-token tool budget.
MAX_READ_OUTPUT_BYTES = 50 * 1024
MAX_READ_SKIP_BYTES = 200 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024
MAX_READ_LIMIT = 2_000
MAX_LINE_DRAIN_BYTES = 1024 * 1024
MAX_EDIT_FILE_BYTES = 10 * 1024 * 1024
MAX_WRITE_BYTES = 10 * 1024 * 1024
MAX_RPC_STDIN_BYTES = 16 * 1024 * 1024
MAX_DOCUMENT_FILE_BYTES = 50 * 1024 * 1024
MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_DOCUMENT_ZIP_ENTRIES = 10_000
MAX_DOCUMENT_TEXT_CHARS = 4 * 1024 * 1024
MAX_XLSX_SCANNED_ROWS = 100_000
MAX_GREP_FILE_BYTES = 20 * 1024 * 1024
MAX_GREP_SCAN_BYTES = 100 * 1024 * 1024
MAX_GREP_FILES = 5_000
MAX_LS_ENTRIES = 1_000
MAX_TREE_DEPTH = 8
MAX_TREE_ENTRIES = 2_000
MAX_GLOB_WALK_ENTRIES = 20_000
MAX_GLOB_MATCHES = 200
_HIDDEN_SYSTEM_FILES = frozenset({".atlas_sandbox_owner"})
_READONLY_INTERNAL_DIRS = frozenset({".jobs"})


def _contains_control_internal_dir(parts: tuple[str, ...]) -> bool:
    return any(part in CONTROL_INTERNAL_DIRS for part in parts)


def _check_office_zip_safe(path: Path) -> None:
    """Reject Office zip-bombs before opening them in python-docx/pptx/openpyxl."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCUMENT_ZIP_ENTRIES:
                raise ValueError(
                    "document archive has too many entries "
                    f"({len(infos)} > {MAX_DOCUMENT_ZIP_ENTRIES})"
                )
            uncompressed = sum(max(0, int(info.file_size)) for info in infos)
            if uncompressed > MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES:
                mb = uncompressed / (1024 * 1024)
                cap_mb = MAX_DOCUMENT_ZIP_UNCOMPRESSED_BYTES / (1024 * 1024)
                raise ValueError(
                    "document uncompressed payload is too large "
                    f"({mb:.1f} MiB > {cap_mb:.0f} MiB limit)"
                )
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid or corrupt office archive: {exc}") from exc


def _extract_document(path: Path) -> str:
    size = path.stat().st_size
    if size > MAX_DOCUMENT_FILE_BYTES:
        size_mb = size / (1024 * 1024)
        cap_mb = MAX_DOCUMENT_FILE_BYTES / (1024 * 1024)
        raise ValueError(
            f"document is too large for file_read ({size_mb:.1f} MiB > {cap_mb:.0f} MiB limit); "
            "inspect it with a streaming Python script instead."
        )
    suffix = path.suffix.lower()
    if suffix in {".docx", ".pptx", ".xlsx"}:
        _check_office_zip_safe(path)
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        parts: list[str] = []
        total = 0
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            block = f"--- page {index} ---\n{text or '(no extractable text)'}"
            parts.append(block)
            total += len(block)
            if total >= MAX_DOCUMENT_TEXT_CHARS:
                parts.append("... [document text truncated due to size limit]")
                break
        return "\n\n".join(parts)
    if suffix == ".docx":
        import docx  # python-docx

        document = docx.Document(str(path))
        lines: list[str] = []
        total = 0
        for paragraph in document.paragraphs:
            lines.append(paragraph.text)
            total += len(paragraph.text)
            if total >= MAX_DOCUMENT_TEXT_CHARS:
                lines.append("... [document text truncated due to size limit]")
                return "\n".join(lines)
        for table in document.tables:
            for row in table.rows:
                line = "\t".join(cell.text.strip() for cell in row.cells)
                lines.append(line)
                total += len(line)
                if total >= MAX_DOCUMENT_TEXT_CHARS:
                    lines.append("... [document text truncated due to size limit]")
                    return "\n".join(lines)
        return "\n".join(lines)
    if suffix == ".pptx":
        from pptx import Presentation

        presentation = Presentation(str(path))
        parts = []
        total = 0
        for index, slide in enumerate(presentation.slides, start=1):
            chunks = []
            for shape in slide.shapes:
                if not shape.has_text_frame:
                    continue
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs)
                    if text.strip():
                        chunks.append(text)
            block = f"--- slide {index} ---\n" + ("\n".join(chunks) or "(no text)")
            parts.append(block)
            total += len(block)
            if total >= MAX_DOCUMENT_TEXT_CHARS:
                parts.append("... [document text truncated due to size limit]")
                break
        return "\n\n".join(parts)
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(str(path), read_only=True, data_only=True)
        try:
            parts = []
            total = 0
            truncated = False
            scanned_rows = 0
            for worksheet in workbook.worksheets:
                rows = []
                for row in worksheet.iter_rows(values_only=True):
                    scanned_rows += 1
                    if scanned_rows > MAX_XLSX_SCANNED_ROWS:
                        rows.append("... [spreadsheet truncated due to row scan limit]")
                        truncated = True
                        break
                    cells = ["" if value is None else str(value) for value in row]
                    if any(cell != "" for cell in cells):
                        line = "\t".join(cells)
                        rows.append(line)
                        total += len(line)
                        if total >= MAX_DOCUMENT_TEXT_CHARS:
                            rows.append("... [document text truncated due to size limit]")
                            truncated = True
                            break
                parts.append(f"--- sheet: {worksheet.title} ---\n" + "\n".join(rows))
                if truncated:
                    break
            return "\n\n".join(parts)
        finally:
            workbook.close()
    raise ValueError(f"unsupported document type: {suffix or '(none)'}")


def _path(raw: Any, *, default: str = "/workspace", writable: bool = False) -> Path:
    value = str(raw or default).replace("\\", "/")
    raw_segments = tuple(seg for seg in value.split("/") if seg)
    if _contains_control_internal_dir(raw_segments):
        raise ValueError(f"path is internal and not accessible: {value}")
    if writable and any(seg in _READONLY_INTERNAL_DIRS for seg in raw_segments):
        raise ValueError(f"path is read-only internal metadata: {value}")
    for name, root in _READONLY_ROOTS.items():
        if value != f"/{name}" and not value.startswith(f"/{name}/"):
            continue
        if writable:
            raise ValueError(f"{name} mounts are read-only")
        if ".." in value.split("/"):
            raise ValueError(f"path must stay under /{name}")
        target = (root / value[len(name) + 1 :].lstrip("/")).resolve()
        try:
            rel = target.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"path must stay under /{name}") from exc
        if _contains_control_internal_dir(rel.parts):
            raise ValueError(f"path is internal and not accessible: {value}")
        return target
    for name, root in _WRITABLE_ROOTS.items():
        if value != f"/{name}" and not value.startswith(f"/{name}/"):
            continue
        if ".." in value.split("/"):
            raise ValueError(f"path must stay under /{name}")
        target = (root / value[len(name) + 1 :].lstrip("/")).resolve()
        try:
            rel = target.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"path must stay under /{name}") from exc
        if _contains_control_internal_dir(rel.parts):
            raise ValueError(f"path is internal and not accessible: {value}")
        if writable and any(seg in _READONLY_INTERNAL_DIRS for seg in rel.parts):
            raise ValueError(f"path is read-only internal metadata: {value}")
        return target
    raise ValueError("path must start with /workspace, /data, /shared, /public, or /skills")


def _display(path: Path) -> str:
    for name, root in {**_WRITABLE_ROOTS, **_READONLY_ROOTS}.items():
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        return f"/{name}" if rel in {"", "."} else f"/{name}/{rel}"
    return path.as_posix()


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(8192)
    except OSError:
        return True


def _format_text_slice(
    text: str, *, offset: int, limit: int, max_output_bytes: int
) -> tuple[list[str], bool]:
    lines = text.splitlines()
    selected = lines[offset : offset + limit]
    out: list[str] = []
    emitted_bytes = 0
    truncated = False
    for index, line in enumerate(selected):
        formatted = f"{offset + index + 1}|{line}"
        encoded_len = len(formatted.encode("utf-8", errors="replace")) + (1 if out else 0)
        if out and emitted_bytes + encoded_len > max_output_bytes:
            truncated = True
            break
        if encoded_len > max_output_bytes:
            budget = max(max_output_bytes - 64, 64)
            clipped = formatted.encode("utf-8", errors="replace")[:budget].decode(
                "utf-8", errors="ignore"
            )
            out.append(f"{clipped} ... [truncated at {max_output_bytes} bytes]")
            truncated = True
            break
        out.append(formatted)
        emitted_bytes += encoded_len
    return out, truncated


def _read_lines_streaming(
    path: Path,
    *,
    offset: int,
    limit: int,
    max_output_bytes: int = MAX_READ_OUTPUT_BYTES,
    max_line_bytes: int = MAX_LINE_BYTES,
) -> tuple[list[str], bool]:
    """Stream lines with O(1) memory, capping both line length and total output bytes."""
    if limit <= 0:
        return [], False
    out: list[str] = []
    emitted_bytes = 0
    skipped_bytes = 0
    truncated = False
    line_index = 0
    with path.open("rb") as handle:
        while len(out) < limit:
            raw = handle.readline(max_line_bytes + 1)
            if not raw:
                break
            overlong = len(raw) > max_line_bytes and not raw.endswith(b"\n")
            raw_line = raw[:max_line_bytes] if overlong else raw
            if line_index < offset:
                skipped_bytes += len(raw)
                if skipped_bytes > MAX_READ_SKIP_BYTES:
                    truncated = True
                    break
            else:
                text = (
                    raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace").replace("\x00", "")
                )
                if overlong:
                    text = f"{text} ... [line truncated at {max_line_bytes} bytes]"
                    truncated = True
                formatted = f"{line_index + 1}|{text}"
                encoded_len = len(formatted.encode("utf-8", errors="replace")) + (1 if out else 0)
                if out and emitted_bytes + encoded_len > max_output_bytes:
                    truncated = True
                    break
                if encoded_len > max_output_bytes:
                    budget = max(max_output_bytes - 64, 64)
                    clipped = formatted.encode("utf-8", errors="replace")[:budget].decode(
                        "utf-8", errors="ignore"
                    )
                    out.append(f"{clipped} ... [truncated at {max_output_bytes} bytes]")
                    truncated = True
                    break
                out.append(formatted)
                emitted_bytes += encoded_len
                if len(out) >= limit:
                    break
            if overlong:
                # Drain remainder of the overlong line in bounded chunks; bail early
                # on pathological multi-GB single-line files so latency stays O(1).
                drained = 0
                found_newline = False
                while drained < MAX_LINE_DRAIN_BYTES:
                    chunk = handle.readline(65536)
                    if not chunk:
                        found_newline = True
                        break
                    drained += len(chunk)
                    if chunk.endswith(b"\n"):
                        found_newline = True
                        break
                if not found_newline:
                    truncated = True
                    break
            line_index += 1
    return out, truncated


def _read(params: dict[str, Any]) -> dict[str, Any]:
    target = _path(params.get("path"))
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {params.get('path')}")
    offset = max(int(params.get("offset") or 1), 1) - 1
    limit = min(max(int(params.get("limit") or 500), 0), MAX_READ_LIMIT)
    if target.suffix.lower() in DOCUMENT_EXTENSIONS:
        text = _extract_document(target)
        chunk, truncated = _format_text_slice(
            text, offset=offset, limit=limit, max_output_bytes=MAX_READ_OUTPUT_BYTES
        )
    elif _looks_binary(target):
        size_kb = target.stat().st_size / 1024
        raise ValueError(
            f"{params.get('path')} is a binary file ({size_kb:.1f} KiB), cannot be read as text."
        )
    else:
        chunk, truncated = _read_lines_streaming(
            target,
            offset=offset,
            limit=limit,
            max_output_bytes=MAX_READ_OUTPUT_BYTES,
            max_line_bytes=MAX_LINE_BYTES,
        )
    details = "\n".join(chunk)
    if truncated:
        hint = (
            f"offset scan exceeded {MAX_READ_SKIP_BYTES // (1024 * 1024)} MiB; "
            "inspect deep file offsets with a Python/shell command"
            if not details and offset > 0
            else (
                f"output bounded at {MAX_READ_OUTPUT_BYTES // 1024} KiB; "
                f"continue with offset={offset + len(chunk) + 1} or use grep/python"
            )
        )
        details = f"{details}\n... [{hint}]" if details else f"[{hint}]"
    summary = f"Read {len(chunk)} lines from {params.get('path')}"
    if truncated:
        summary += " (truncated)"
    return {"summary": summary, "details": details}


def _write(params: dict[str, Any]) -> dict[str, Any]:
    target = _path(params.get("path"), writable=True)
    content = str(params.get("content") or "")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_WRITE_BYTES:
        raise ValueError(
            f"write payload exceeds {MAX_WRITE_BYTES // (1024 * 1024)} MiB limit; "
            "write large files via a Python/shell script instead."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(encoded)
    return {
        "summary": f"Wrote {len(encoded)} bytes to {params.get('path')}",
        "details": f"Wrote {len(encoded)} bytes",
    }


def _assert_editable_size(target: Path, display: str) -> None:
    size = target.stat().st_size
    if size > MAX_EDIT_FILE_BYTES:
        size_mb = size / (1024 * 1024)
        cap_mb = MAX_EDIT_FILE_BYTES / (1024 * 1024)
        raise ValueError(
            f"{display} is too large for in-memory edit ({size_mb:.1f} MiB > {cap_mb:.0f} MiB "
            "limit); edit it with a streaming Python/shell script instead."
        )


def _edit(params: dict[str, Any]) -> dict[str, Any]:
    target = _path(params.get("path"), writable=True)
    if not target.is_file():
        raise FileNotFoundError("File not found")
    _assert_editable_size(target, str(params.get("path") or target.name))
    old = str(params.get("old_string") or "")
    text = target.read_text(encoding="utf-8", errors="replace")
    if not old or old not in text:
        raise ValueError("old_string not found")
    updated = text.replace(old, str(params.get("new_string") or ""), 1)
    if len(updated.encode("utf-8")) > MAX_WRITE_BYTES:
        raise ValueError(f"edited file exceeds {MAX_WRITE_BYTES // (1024 * 1024)} MiB limit")
    target.write_text(updated, encoding="utf-8")
    return {"summary": f"Edited {params.get('path')}", "details": "Replacement applied"}


def _multi_edit(params: dict[str, Any]) -> dict[str, Any]:
    target = _path(params.get("path"), writable=True)
    if not target.is_file():
        raise FileNotFoundError("File not found")
    _assert_editable_size(target, str(params.get("path") or target.name))
    text = target.read_text(encoding="utf-8", errors="replace")
    applied = 0
    for item in params.get("edits") or []:
        if not isinstance(item, dict):
            continue
        old = str(item.get("old_string") or "")
        if old and old in text:
            text = text.replace(old, str(item.get("new_string") or ""), 1)
            if len(text.encode("utf-8")) > MAX_WRITE_BYTES:
                raise ValueError(
                    f"edited file exceeds {MAX_WRITE_BYTES // (1024 * 1024)} MiB limit"
                )
            applied += 1
    target.write_text(text, encoding="utf-8")
    return {"summary": f"Applied {applied} edits", "details": f"{applied} edits applied"}


def _ls_line(path: Path) -> str:
    """``name/`` for directories; ``name  <size>  <mtime>`` for files (never follows symlinks)."""
    try:
        st = path.lstat()
    except OSError:
        return path.name
    if stat.S_ISLNK(st.st_mode):
        return f"{path.name}@"
    if stat.S_ISDIR(st.st_mode):
        return f"{path.name}/"
    size = float(st.st_size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    shown = f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
    mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    return f"{path.name}  {shown}  {mtime}"


def _ls(params: dict[str, Any]) -> dict[str, Any]:
    target = _path(params.get("path"))
    if not target.is_dir():
        raise NotADirectoryError(str(params.get("path") or "/workspace"))
    items: list[tuple[bool, str, Path]] = []
    truncated = False
    for item in target.iterdir():
        if item.name in CONTROL_INTERNAL_DIRS or item.name in _HIDDEN_SYSTEM_FILES:
            continue
        if len(items) >= MAX_LS_ENTRIES:
            truncated = True
            break
        try:
            is_dir = stat.S_ISDIR(item.lstat().st_mode)
        except OSError:
            is_dir = False
        items.append((not is_dir, item.name.lower(), item))
    items.sort(key=lambda row: (row[0], row[1]))
    lines = [_ls_line(row[2]) for row in items]
    if truncated:
        lines.append(f"... [directory listing bounded at {MAX_LS_ENTRIES} entries]")
    summary = f"{len(items)} entries" + (" (truncated)" if truncated else "")
    return {"summary": summary, "details": "\n".join(lines) or "(empty)"}


def _tree(params: dict[str, Any]) -> dict[str, Any]:
    root = _path(params.get("path"))
    if not root.is_dir():
        raise NotADirectoryError(str(params.get("path") or "/workspace"))
    max_depth = min(max(int(params.get("max_depth") or 3), 0), MAX_TREE_DEPTH)
    emitted = 0
    truncated = False

    def walk(path: Path, prefix: str, depth: int) -> list[str]:
        nonlocal emitted, truncated
        if depth > max_depth or emitted >= MAX_TREE_ENTRIES:
            return []
        children = sorted(
            (
                item
                for item in path.iterdir()
                if item.name not in CONTROL_INTERNAL_DIRS and item.name not in _HIDDEN_SYSTEM_FILES
            ),
            key=lambda item: item.name.lower(),
        )
        lines: list[str] = []
        for index, child in enumerate(children):
            if emitted >= MAX_TREE_ENTRIES:
                truncated = True
                break
            emitted += 1
            last = index == len(children) - 1
            lines.append(f"{prefix}{'└── ' if last else '├── '}{child.name}")
            if not child.is_symlink() and child.is_dir():
                lines.extend(walk(child, prefix + ("    " if last else "│   "), depth + 1))
        return lines

    tree_lines = walk(root, "", 1)
    if truncated:
        tree_lines.append(f"... [tree bounded at {MAX_TREE_ENTRIES} entries]")
    body = root.name + ("\n" + "\n".join(tree_lines) if tree_lines else "")
    return {"summary": f"Tree depth {max_depth}", "details": body}


def _iter_grep_files(root: Path) -> Any:
    if root.is_file():
        yield root
        return
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in CONTROL_INTERNAL_DIRS and not (Path(current) / d).is_symlink()
        )
        for name in sorted(files):
            candidate = Path(current) / name
            if not candidate.is_symlink():
                yield candidate


def _grep(params: dict[str, Any]) -> dict[str, Any]:
    root = _path(params.get("path"))
    regex = re.compile(str(params.get("pattern") or ""))
    glob_pattern = str(params.get("glob") or "*")
    matches: list[str] = []
    scanned_files = 0
    scanned_bytes = 0
    skipped_large = 0
    budget_hit = False
    for file_path in _iter_grep_files(root):
        if not fnmatch.fnmatch(file_path.name, glob_pattern):
            continue
        scanned_files += 1
        if scanned_files > MAX_GREP_FILES:
            budget_hit = True
            break
        try:
            st = file_path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if st.st_size > MAX_GREP_FILE_BYTES:
            skipped_large += 1
            continue
        if _looks_binary(file_path):
            continue
        try:
            with file_path.open("rb") as handle:
                line_no = 0
                while True:
                    raw = handle.readline(MAX_LINE_BYTES + 1)
                    if not raw:
                        break
                    line_no += 1
                    scanned_bytes += len(raw)
                    overlong = len(raw) > MAX_LINE_BYTES and not raw.endswith(b"\n")
                    line = raw[:MAX_LINE_BYTES].rstrip(b"\r\n").decode("utf-8", errors="replace")
                    if regex.search(line):
                        matches.append(f"{_display(file_path)}:{line_no}:{line[:200]}")
                        if len(matches) >= 100:
                            return {"summary": "100 matches", "details": "\n".join(matches)}
                    if overlong:
                        # Skip remainder of overlong line in bounded chunks.
                        drained = 0
                        while drained < MAX_LINE_DRAIN_BYTES:
                            chunk = handle.readline(65536)
                            if not chunk or chunk.endswith(b"\n"):
                                break
                            drained += len(chunk)
                            scanned_bytes += len(chunk)
                        else:
                            break
                    if scanned_bytes >= MAX_GREP_SCAN_BYTES:
                        budget_hit = True
                        break
        except OSError:
            continue
        if budget_hit:
            break
    notes: list[str] = []
    if skipped_large:
        notes.append(
            f"skipped {skipped_large} file(s) > {MAX_GREP_FILE_BYTES // (1024 * 1024)} MiB"
        )
    if budget_hit:
        notes.append("scan budget reached")
    summary = f"{len(matches)} matches" + (f" ({'; '.join(notes)})" if notes else "")
    return {"summary": summary, "details": "\n".join(matches) or "No matches"}


def _glob_matches_rel(rel_posix: str, pattern: str) -> bool:
    pat_parts = [part for part in pattern.split("/") if part and part != "."]
    rel_parts = [part for part in rel_posix.split("/") if part and part != "."]

    def _match(pi: int, ri: int) -> bool:
        while pi < len(pat_parts):
            pat = pat_parts[pi]
            if pat == "**":
                while pi + 1 < len(pat_parts) and pat_parts[pi + 1] == "**":
                    pi += 1
                if pi == len(pat_parts) - 1:
                    return True
                return any(_match(pi + 1, next_ri) for next_ri in range(ri, len(rel_parts) + 1))
            if ri >= len(rel_parts) or not fnmatch.fnmatchcase(rel_parts[ri], pat):
                return False
            pi += 1
            ri += 1
        return ri == len(rel_parts)

    return _match(0, 0)


def _glob(params: dict[str, Any]) -> dict[str, Any]:
    root = _path(params.get("path"))
    pattern = str(params.get("pattern") or "").replace("\\", "/").strip()
    if not pattern:
        raise ValueError("glob pattern is required")
    if pattern.startswith("/") or ".." in pattern.split("/"):
        raise ValueError(f"glob pattern cannot traverse outside target directory: {pattern}")
    resolved_root = root.resolve()
    matches: list[Path] = []
    visited = 0
    for current, dirs, files in os.walk(resolved_root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in CONTROL_INTERNAL_DIRS and not (Path(current) / d).is_symlink()
        )
        cur_path = Path(current)
        for name in sorted((*dirs, *files)):
            visited += 1
            if visited > MAX_GLOB_WALK_ENTRIES:
                break
            if name in _HIDDEN_SYSTEM_FILES or name in CONTROL_INTERNAL_DIRS:
                continue
            candidate = cur_path / name
            if candidate.is_symlink():
                continue
            try:
                rel = candidate.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            if _glob_matches_rel(rel, pattern):
                matches.append(candidate)
                if len(matches) >= MAX_GLOB_MATCHES:
                    break
        if visited > MAX_GLOB_WALK_ENTRIES or len(matches) >= MAX_GLOB_MATCHES:
            break
    lines = [_display(path) for path in sorted(matches)]
    return {"summary": f"{len(lines)} files", "details": "\n".join(lines) or "No files"}


OPERATIONS = {
    "read": _read,
    "write": _write,
    "edit": _edit,
    "multi_edit": _multi_edit,
    "ls": _ls,
    "tree": _tree,
    "grep": _grep,
    "glob": _glob,
}


def main() -> int:
    try:
        raw_stdin = sys.stdin.buffer.read(MAX_RPC_STDIN_BYTES + 1)
        if len(raw_stdin) > MAX_RPC_STDIN_BYTES:
            raise ValueError(
                f"filesystem RPC payload exceeds {MAX_RPC_STDIN_BYTES // (1024 * 1024)} MiB limit"
            )
        request = json.loads(raw_stdin.decode("utf-8"))
        operation = str(request.get("operation") or "")
        handler = OPERATIONS.get(operation)
        if handler is None:
            raise ValueError(f"unknown filesystem operation: {operation}")
        result = handler(dict(request.get("parameters") or {}))
        print(json.dumps({"ok": True, **result}, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001 - process boundary
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
