#!/usr/bin/env python3
"""Deterministic local validator for an Atlas skill package directory.

Usage:
    python validate_skill.py /workspace/skills/<slug> [--json]

Exits 0 when there are no errors (warnings are allowed and printed), or 1 when
any blocking error is found. Run this before calling ``skill_publish``.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is installed in Atlas runtime
    yaml = None  # type: ignore[assignment]

MAX_FILES = 2000
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
DESC_WARN_CHARS = 500
DESC_MAX_CHARS = 1024
BODY_WARN_LINES = 500

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][\w.]+)?$")
_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---(?:\r?\n|$)", re.DOTALL)
_FUZZY_NAMES = frozenset(
    {"helper", "helpers", "utils", "util", "misc", "temp", "tmp", "test", "foo", "bar", "skill"}
)
_FOREIGN_FRONTMATTER_KEYS = frozenset(
    {
        "allowed-tools",
        "allowed_tools",
        "context",
        "hooks",
        "disable-model-invocation",
        "user-invocable",
        "argument-hint",
        "model",
        "effort",
        "paths",
        "globs",
    }
)
_COMPANION_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])((?:scripts|references|assets|templates|examples)/[A-Za-z0-9._/\-]+)"
)
_WINDOWS_COMPANION_RE = re.compile(
    r"(?:scripts|references|assets|templates|examples)\\[A-Za-z0-9._\\-]+"
)
_HOST_PATH_RE = re.compile(
    r"(?:/[U]sers/[A-Za-z0-9._-]+/|/[h]ome/[A-Za-z0-9._-]+/|/[m]nt/results\b|"
    r"~/[.]claude\b|[.]codex/skills\b|[.]cursor/skills\b|[A-Za-z]:\\[U]sers\\)"
)
_PLACEHOLDER_RE = re.compile(r"\b(?:TODO|FIXME)\s*[:：]|\bPLACEHOLDER\b|<TODO\b|\[TODO\b")
_FIRST_PERSON_RE = re.compile(r"^(?:我可以|我能|我会|帮你|I can |I will |I help )", re.IGNORECASE)
_PIP_CONDA_CMD_RE = re.compile(
    r"\b(?:pip3?\s+install|conda\s+install|mamba\s+install|uv\s+(?:pip\s+install|add))\b",
    re.IGNORECASE,
)
_PROHIBITION_HINT_RE = re.compile(
    r"(?:禁止|不要|不得|严禁|切勿|不运行|不使用|不执行|"
    r"never|do\s+not|don't|forbid|avoid|prohibit|no\s+pip|无\s*`?pip)",
    re.IGNORECASE,
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("OpenAI/API secret token", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("GitHub personal access token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("AWS access key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("remote pipe-to-shell", re.compile(r"\b(?:curl|wget)\b[^\n|]{0,160}\|\s*(?:sh|bash|zsh)\b")),
)
_EXTRANEOUS_DOCS = frozenset(
    {"README.md", "CHANGELOG.md", "INSTALLATION_GUIDE.md", "QUICK_REFERENCE.md"}
)
_IGNORED_DIRS = frozenset(
    {
        "versions",
        "__pycache__",
        "__macosx",
        "node_modules",
        ".git",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
    }
)
_IGNORED_FILES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})


@dataclass
class Issue:
    level: str  # "error" | "warning"
    code: str
    path: str
    message: str


def _parse_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return None, text, "SKILL.md 缺少合法的 YAML frontmatter（必须以 --- 开头并闭合）"
    raw_yaml = match.group(1)
    body = text[match.end() :]
    if yaml is None:
        return None, body, "PyYAML 未安装，无法解析 YAML frontmatter"
    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        return None, body, f"YAML frontmatter 解析失败：{exc}"
    if not isinstance(parsed, dict):
        return None, body, "YAML frontmatter 必须为键值映射（mapping）"
    return parsed, body, None


def _clean_ref_token(raw: str) -> str:
    return raw.rstrip(".,;:!?)'\"`>]}）】，。；：")


def _is_mostly_ascii(text: str) -> bool:
    if not text:
        return True
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return ascii_chars / max(1, len(text)) >= 0.85


def _check_frontmatter(fm: dict[str, Any], issues: list[Issue]) -> None:
    name = str(fm.get("name") or "").strip()
    if not name:
        issues.append(Issue("error", "missing_name", "SKILL.md", "frontmatter 缺少必填字段 `name`"))
    elif name.lower() in _FUZZY_NAMES:
        issues.append(
            Issue(
                "warning",
                "fuzzy_name",
                "SKILL.md",
                f"技能名称 '{name}' 过于宽泛，请使用具体的领域/工作流名称",
            )
        )
    elif _PLACEHOLDER_RE.search(name):
        issues.append(Issue("error", "placeholder_name", "SKILL.md", "name 包含未替换的占位符"))

    desc = str(fm.get("description") or "").strip()
    if not desc:
        issues.append(
            Issue(
                "error", "missing_description", "SKILL.md", "frontmatter 缺少必填字段 `description`"
            )
        )
    else:
        if _PLACEHOLDER_RE.search(desc):
            issues.append(
                Issue(
                    "error", "placeholder_description", "SKILL.md", "description 包含未替换的占位符"
                )
            )
        if len(desc) > DESC_MAX_CHARS:
            issues.append(
                Issue(
                    "error",
                    "description_too_long",
                    "SKILL.md",
                    f"description 长度 {len(desc)} 超过硬上限 {DESC_MAX_CHARS} 字符",
                )
            )
        elif len(desc) > DESC_WARN_CHARS:
            issues.append(
                Issue(
                    "warning",
                    "description_long",
                    "SKILL.md",
                    f"description 长度 {len(desc)} 超过建议预算 {DESC_WARN_CHARS} 字符"
                    "（Catalog 可能截断）",
                )
            )
        if _FIRST_PERSON_RE.search(desc):
            issues.append(
                Issue(
                    "warning",
                    "description_first_person",
                    "SKILL.md",
                    "description 应使用第三人称（避免「我可以/帮你/I can」开头）",
                )
            )
        if _is_mostly_ascii(desc) and "use when" not in desc.casefold():
            issues.append(
                Issue(
                    "warning",
                    "description_missing_when",
                    "SKILL.md",
                    "英文 description 建议包含 'Use when ...' 说明触发场景",
                )
            )

    version = fm.get("version")
    if version is not None and str(version).strip():
        ver_str = str(version).strip()
        if not _SEMVER_RE.match(ver_str):
            issues.append(
                Issue(
                    "warning",
                    "non_semver_version",
                    "SKILL.md",
                    f"version '{ver_str}' 不符合 semver（推荐 x.y.z，如 0.1.0）",
                )
            )

    visibility = fm.get("visibility")
    if visibility is not None and str(visibility).strip() != "public":
        issues.append(
            Issue(
                "error",
                "invalid_visibility",
                "SKILL.md",
                f"visibility 必须为 'public'（当前：{visibility!r}）",
            )
        )

    tags = fm.get("tags")
    if isinstance(tags, list) and any(
        str(t).strip().upper() == "TODO" or _PLACEHOLDER_RE.search(str(t)) for t in tags
    ):
        issues.append(
            Issue("error", "placeholder_tags", "SKILL.md", "tags 包含未替换的 TODO 占位符")
        )

    for key in sorted(fm):
        if str(key) in _FOREIGN_FRONTMATTER_KEYS:
            issues.append(
                Issue(
                    "error",
                    "foreign_frontmatter_key",
                    "SKILL.md",
                    f"包含 Atlas 不执行的外平台字段 `{key}`，请删除并将其语义改写进正文",
                )
            )


def _check_text_rules(rel_path: str, text: str, issues: list[Issue], *, is_skill_md: bool) -> None:
    for lineno, line in enumerate(text.splitlines(), start=1):
        prohibited_hint = bool(_PROHIBITION_HINT_RE.search(line))
        if _WINDOWS_COMPANION_RE.search(line) and not prohibited_hint:
            issues.append(
                Issue(
                    "error",
                    "windows_path",
                    f"{rel_path}:{lineno}",
                    "发现 Windows 反斜杠伴生路径（请改用 POSIX 斜杠 /）",
                )
            )
        if _HOST_PATH_RE.search(line) and not prohibited_hint:
            issues.append(
                Issue(
                    "error",
                    "host_path_leak",
                    f"{rel_path}:{lineno}",
                    "发现宿主机或外平台绝对路径，请改用 /workspace/... 或 Path(__file__)",
                )
            )
        if _PIP_CONDA_CMD_RE.search(line) and not prohibited_hint:
            issues.append(
                Issue(
                    "error",
                    "forbidden_package_install",
                    f"{rel_path}:{lineno}",
                    "禁止在技能或脚本中执行 pip/conda/uv 安装命令（运行期无公网且依赖预装包）",
                )
            )
        for label, pattern in _SECRET_PATTERNS:
            if label == "remote pipe-to-shell" and is_skill_md and prohibited_hint:
                continue
            if pattern.search(line):
                issues.append(
                    Issue(
                        "error",
                        "security_pattern",
                        f"{rel_path}:{lineno}",
                        f"检测到高风险安全模式：{label}",
                    )
                )
        if is_skill_md and _PLACEHOLDER_RE.search(line):
            issues.append(
                Issue(
                    "error",
                    "unresolved_placeholder",
                    f"{rel_path}:{lineno}",
                    "发现未完成的 TODO / PLACEHOLDER 占位符",
                )
            )


def validate_skill_dir(skill_dir: Path) -> list[Issue]:
    issues: list[Issue] = []
    root = Path(skill_dir)
    if not root.exists():
        return [Issue("error", "missing_dir", str(root), f"目录不存在：{root}")]
    if not root.is_dir():
        return [Issue("error", "not_dir", str(root), f"目标不是目录：{root}")]

    skill_md = root / "SKILL.md"
    if not skill_md.is_file():
        return [Issue("error", "missing_skill_md", "SKILL.md", "目录根缺少 SKILL.md")]

    package_files: set[str] = set()
    py_files: list[tuple[str, Path]] = []
    total_files = 0
    total_bytes = 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        rel_dir = current.relative_to(root)
        kept: list[str] = []
        for dname in sorted(dirnames):
            if dname.lower() in _IGNORED_DIRS or dname.startswith("."):
                issues.append(
                    Issue(
                        "warning",
                        "ignored_dir",
                        (rel_dir / dname).as_posix(),
                        f"发现临时/隐藏目录 `{dname}`（skill_publish 会自动跳过）",
                    )
                )
                continue
            child = current / dname
            if child.is_symlink():
                issues.append(
                    Issue(
                        "error",
                        "symlink_forbidden",
                        (rel_dir / dname).as_posix(),
                        "技能包不得包含符号链接",
                    )
                )
                continue
            kept.append(dname)
        dirnames[:] = kept

        for fname in sorted(filenames):
            rel = (rel_dir / fname).as_posix()
            fpath = current / fname
            if fname in _IGNORED_FILES or fname.startswith(".") or fname.endswith((".pyc", ".pyo")):
                continue
            if fpath.is_symlink():
                issues.append(Issue("error", "symlink_forbidden", rel, "技能包不得包含符号链接"))
                continue
            if not fpath.is_file():
                continue
            if rel in _EXTRANEOUS_DOCS:
                issues.append(
                    Issue(
                        "warning",
                        "extraneous_doc",
                        rel,
                        f"建议移除 `{rel}`：技能包应仅保留 SKILL.md 及必要伴生文件，"
                        "不放独立 README/CHANGELOG",
                    )
                )
            total_files += 1
            total_bytes += fpath.stat().st_size
            package_files.add(rel)
            if fname.endswith(".py"):
                py_files.append((rel, fpath))

    if total_files > MAX_FILES:
        issues.append(
            Issue(
                "error",
                "too_many_files",
                ".",
                f"文件数 {total_files} 超出上限 {MAX_FILES}",
            )
        )
    if total_bytes > MAX_PACKAGE_BYTES:
        issues.append(
            Issue(
                "error",
                "package_too_large",
                ".",
                f"技能包总大小 {total_bytes} 字节超出上限 {MAX_PACKAGE_BYTES}",
            )
        )

    try:
        raw_md = skill_md.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        issues.append(Issue("error", "invalid_utf8", "SKILL.md", f"SKILL.md 非 UTF-8 编码：{exc}"))
        return issues

    fm, body, fm_err = _parse_frontmatter(raw_md)
    if fm_err is not None or fm is None:
        issues.append(
            Issue("error", "invalid_frontmatter", "SKILL.md", fm_err or "frontmatter 无效")
        )
    else:
        _check_frontmatter(fm, issues)

    if not body.strip():
        issues.append(Issue("error", "empty_body", "SKILL.md", "SKILL.md 正文不能为空"))
    else:
        body_lines = len(body.splitlines())
        if body_lines > BODY_WARN_LINES:
            issues.append(
                Issue(
                    "warning",
                    "body_too_long",
                    "SKILL.md",
                    f"SKILL.md 正文 {body_lines} 行，建议控制在 {BODY_WARN_LINES} 行以内"
                    "并将细节迁入 references/",
                )
            )

    _check_text_rules("SKILL.md", body, issues, is_skill_md=True)

    # Verify every concrete 1-hop companion file referenced in SKILL.md actually exists.
    checked_refs: set[str] = set()
    for match in _COMPANION_REF_RE.finditer(body):
        ref = _clean_ref_token(match.group(1))
        if (
            not ref
            or ref.endswith("/")
            or any(ch in ref for ch in "*?<>[]{}$")
            or "..." in ref
            or ref in checked_refs
        ):
            continue
        checked_refs.add(ref)
        if ref not in package_files and not (root / ref).exists():
            issues.append(
                Issue(
                    "error",
                    "missing_companion_ref",
                    "SKILL.md",
                    f"正文引用了伴生文件 `{ref}`，但目录中不存在该文件",
                )
            )

    # Syntax-check and hygiene-check every Python companion script.
    for rel, py_path in py_files:
        try:
            src = py_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            issues.append(Issue("error", "invalid_utf8", rel, f"Python 脚本非 UTF-8 编码：{exc}"))
            continue
        try:
            ast.parse(src, filename=rel)
        except SyntaxError as exc:
            issues.append(
                Issue(
                    "error",
                    "python_syntax_error",
                    f"{rel}:{exc.lineno or 1}",
                    f"Python 语法错误：{exc.msg}",
                )
            )
        _check_text_rules(rel, src, issues, is_skill_md=False)

    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate an Atlas skill directory before publish."
    )
    parser.add_argument(
        "skill_dir", help="Path to the skill directory (e.g. /workspace/skills/foo)"
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON report")
    args = parser.parse_args(argv)

    target = Path(args.skill_dir)
    issues = validate_skill_dir(target)
    errors = [item for item in issues if item.level == "error"]
    warnings = [item for item in issues if item.level == "warning"]

    if args.json:
        print(
            json.dumps(
                {
                    "ok": len(errors) == 0,
                    "skill_dir": str(target),
                    "error_count": len(errors),
                    "warning_count": len(warnings),
                    "issues": [asdict(item) for item in issues],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for item in errors:
            print(f"[ERROR] ({item.code}) {item.path}: {item.message}")
        for item in warnings:
            print(f"[WARN]  ({item.code}) {item.path}: {item.message}")
        if not errors:
            print(f"[OK] Skill validation passed ({len(warnings)} warning(s)): {target}")
        else:
            print(
                f"[FAIL] Skill validation failed with {len(errors)} error(s), "
                f"{len(warnings)} warning(s): {target}"
            )
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
