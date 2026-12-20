"""Lint Mermaid fences in Agent-written Markdown / .mmd (no rewrite).

Frontend preview still runs ``repairMermaidSource``. This module only detects
likely-broken diagrams and formats actionable tool errors for the Agent.
A private preview-repair pass mirrors the frontend so post-repair failures can
be reported — results are never written back to disk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

_MD_SUFFIXES = frozenset({".md", ".markdown", ".mdx"})
_MMD_SUFFIXES = frozenset({".mmd", ".mermaid"})

_DIAGRAM_HEADERS = (
    "flowchart",
    "graph",
    "sequenceDiagram",
    "classDiagram",
    "stateDiagram",
    "erDiagram",
    "journey",
    "gantt",
    "pie",
    "mindmap",
    "timeline",
    "gitGraph",
    "requirementDiagram",
    "C4Context",
    "C4Container",
    "C4Component",
    "C4Dynamic",
    "C4Deployment",
    "quadrantChart",
    "sankey-beta",
    "xychart-beta",
    "block-beta",
    "packet-beta",
    "kanban",
    "architecture-beta",
)

_CURLY_DELIM_SQUARE = re.compile(r"\[[“”]([^\]\n]*)[“”]\]")
_CURLY_DELIM_PAREN = re.compile(r"\([“”]([^)\n]*)[“”]\)")
_CURLY_DELIM_CURLY = re.compile(r"\{[“”]([^}\n]*)[“”]\}")
_CURLY_QUOTES = re.compile(r"[“”]")
_CLOSE_QUOTED_LABEL = re.compile(r'\["((?:[^"\\]|\\.)*)"(?!\])')
# Bare `->` only — do not treat dotted `-.->` or solid `-->` as broken.
_BARE_ARROW = re.compile(r"(?<![.\-])->(?!>)")
_LABEL_BRACKET = re.compile(r"\[((?:[^\[\]\\]|\\.)*)\]")
_MISSING_CLOSE_BRACKET = re.compile(r'\["(?:[^"\\]|\\.)*"\s*$')


@dataclass(frozen=True)
class MermaidIssue:
    block_index: int
    start_line: int
    message: str
    snippet: str
    hint: str = ""


def _path_suffix(path: str) -> str:
    name = str(path or "").replace("\\", "/").rstrip("/")
    return PurePosixPath(name).suffix.lower()


def should_lint_path(path: str) -> bool:
    return _path_suffix(path) in _MD_SUFFIXES | _MMD_SUFFIXES


def _preview_repair(source: str) -> str:
    """Mirror web/repairMermaidSource.ts — lint-only, never persisted."""
    text = str(source or "").strip()
    if not text:
        return text
    text = _CURLY_DELIM_SQUARE.sub(r'["\1"]', text)
    text = _CURLY_DELIM_PAREN.sub(r'("\1")', text)
    text = _CURLY_DELIM_CURLY.sub(r'{"\1"}', text)
    text = _CURLY_QUOTES.sub("", text)
    text = text.replace("【", "[").replace("】", "]")
    text = _BARE_ARROW.sub("-->", text)
    return _CLOSE_QUOTED_LABEL.sub(r'["\1"]', text)


def _diagram_kind(source: str) -> str:
    """Return diagram header keyword, skipping YAML frontmatter / init lines."""
    lines = str(source or "").splitlines()
    i = 0
    # Optional Mermaid frontmatter: --- ... ---
    if i < len(lines) and lines[i].strip() == "---":
        i += 1
        while i < len(lines) and lines[i].strip() != "---":
            i += 1
        if i < len(lines) and lines[i].strip() == "---":
            i += 1
    for line in lines[i:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("%%"):
            continue
        for header in _DIAGRAM_HEADERS:
            if stripped.startswith(header):
                return header
        return ""
    return ""


def _is_flowchart_family(kind: str) -> bool:
    return kind in {"flowchart", "graph"}


def _snippet(source: str, max_lines: int = 4) -> str:
    lines = [ln for ln in source.splitlines() if ln.strip()]
    return "\n".join(lines[:max_lines])


def lint_mermaid_source(
    source: str,
    *,
    block_index: int = 1,
    start_line: int = 1,
) -> list[MermaidIssue]:
    """Lint one Mermaid diagram body (no fence markers)."""
    text = str(source or "")
    issues: list[MermaidIssue] = []
    if not text.strip():
        return [
            MermaidIssue(
                block_index=block_index,
                start_line=start_line,
                message="empty mermaid block",
                snippet="",
                hint="Add a diagram header such as `flowchart TD` and at least one node.",
            )
        ]

    kind = _diagram_kind(text)
    if not kind:
        issues.append(
            MermaidIssue(
                block_index=block_index,
                start_line=start_line,
                message="missing or unknown diagram header",
                snippet=_snippet(text),
                hint="Start with flowchart/graph/sequenceDiagram/…",
            )
        )

    if _CURLY_QUOTES.search(text):
        issues.append(
            MermaidIssue(
                block_index=block_index,
                start_line=start_line,
                message="curly/smart quotes “” found in diagram",
                snippet=_snippet(text),
                hint=(
                    'Use ASCII " only as label delimiters; do not put “…” inside '
                    '["..."]. Example: subgraph S1["算 - 计算设计"]'
                ),
            )
        )

    # `->` is valid in sequenceDiagram; only flowchart/graph need `-->`.
    if _is_flowchart_family(kind) and _BARE_ARROW.search(text):
        issues.append(
            MermaidIssue(
                block_index=block_index,
                start_line=start_line,
                message="bare arrow `->` (flowchart needs `-->`)",
                snippet=_snippet(text),
                hint="Replace `A -> B` with `A --> B`.",
            )
        )

    for line_no, line in enumerate(text.splitlines(), start=start_line):
        stripped = line.rstrip()
        if _MISSING_CLOSE_BRACKET.search(stripped) and not stripped.endswith("]"):
            issues.append(
                MermaidIssue(
                    block_index=block_index,
                    start_line=line_no,
                    message="quoted node label missing closing ]",
                    snippet=stripped.strip(),
                    hint='Close labels as A["label text"]',
                )
            )

    # `end` is also used by sequenceDiagram alt/loop/opt — only pair with subgraph
    # in flowchart/graph.
    if _is_flowchart_family(kind):
        subgraph_open = len(re.findall(r"^\s*subgraph\b", text, flags=re.MULTILINE | re.IGNORECASE))
        end_count = len(re.findall(r"^\s*end\s*$", text, flags=re.MULTILINE | re.IGNORECASE))
        if subgraph_open != end_count:
            issues.append(
                MermaidIssue(
                    block_index=block_index,
                    start_line=start_line,
                    message=f"subgraph/end mismatch: subgraph={subgraph_open}, end={end_count}",
                    snippet=_snippet(text),
                    hint="Each `subgraph` needs a matching `end`.",
                )
            )

    repaired = _preview_repair(text)
    if _has_damaged_nested_quotes(repaired):
        issues.append(
            MermaidIssue(
                block_index=block_index,
                start_line=start_line,
                message='nested double quotes inside ["..."] after preview normalization',
                snippet=_snippet(repaired),
                hint='Avoid quotes inside labels; write S1["算 - 计算设计"] not S1[""算""].',
            )
        )

    return issues


def _has_damaged_nested_quotes(source: str) -> bool:
    """Detect `""` inside a quoted [...] label (curly-quote damage), not `\\\"`."""
    for match in _LABEL_BRACKET.finditer(source):
        inner = match.group(1)
        if (
            len(inner) >= 2
            and inner[0] == '"'
            and inner[-1] == '"'
            and re.search(r'(?<!\\)""', inner)
        ):
            return True
    return False


def extract_mermaid_blocks(content: str) -> list[tuple[int, int, str]]:
    """Return (block_index, body_start_line_1based, body) for each mermaid fence."""
    lines = str(content or "").split("\n")
    blocks: list[tuple[int, int, str]] = []
    i = 0
    block_index = 0
    while i < len(lines):
        stripped = lines[i].strip()
        fence_open = ""
        fence_lang = ""
        if stripped.startswith("```"):
            fence_open = "```"
            fence_lang = stripped[3:].strip().lower()
        elif stripped.startswith("~~~"):
            fence_open = "~~~"
            fence_lang = stripped[3:].strip().lower()
        if fence_open and fence_lang.startswith("mermaid"):
            body_start = i + 2  # 1-based line of first body line
            i += 1
            body_lines: list[str] = []
            while i < len(lines) and lines[i].strip() != fence_open:
                body_lines.append(lines[i])
                i += 1
            block_index += 1
            blocks.append((block_index, body_start, "\n".join(body_lines)))
            if i < len(lines):
                i += 1
            continue
        i += 1
    return blocks


def lint_file_content(path: str, content: str) -> list[MermaidIssue]:
    """Lint Markdown fences or a standalone .mmd body. No-op for other paths."""
    if not should_lint_path(path):
        return []
    suffix = _path_suffix(path)
    if suffix in _MMD_SUFFIXES:
        return lint_mermaid_source(content, block_index=1, start_line=1)
    if "```mermaid" not in content.lower() and "~~~mermaid" not in content.lower():
        return []
    issues: list[MermaidIssue] = []
    for block_index, start_line, body in extract_mermaid_blocks(content):
        issues.extend(lint_mermaid_source(body, block_index=block_index, start_line=start_line))
    return issues


def format_lint_report(path: str, issues: list[MermaidIssue]) -> str:
    """Agent-readable tool details."""
    lines = [
        f"Mermaid lint failed for {path} ({len(issues)} issue(s)).",
        "File was written; fix the diagram(s) with file_edit and retry.",
        "",
    ]
    for issue in issues:
        lines.append(f"- block #{issue.block_index} (line {issue.start_line}): {issue.message}")
        if issue.hint:
            lines.append(f"  hint: {issue.hint}")
        if issue.snippet:
            for snip in issue.snippet.splitlines()[:4]:
                lines.append(f"  | {snip}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
