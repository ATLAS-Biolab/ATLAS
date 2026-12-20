#!/usr/bin/env python3
"""Initialize a new Atlas skill workspace directory from a clean template.

Usage:
    python init_skill.py <slug> --path /workspace/skills [--name "技能名称"] \
        [--resources scripts,references,assets] [--force]

Creates a workspace authoring folder (e.g. ``/workspace/skills/<slug>/``) with a
starter ``SKILL.md`` and optional companion subdirectories. After editing and
testing in place, run ``validate_skill.py`` and publish once via ``skill_publish``.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LEN = 64
_ALLOWED_RESOURCES = ("scripts", "references", "assets", "templates", "examples")
_FUZZY_SLUGS = frozenset(
    {"helper", "helpers", "utils", "util", "misc", "temp", "tmp", "test", "foo", "bar", "skill"}
)

_SKILL_MD_TEMPLATE = """---
name: {display_name}
description: >-
  TODO: 用第三人称概括本技能做什么（WHAT）与交付什么；前 200 字放核心动词。
  Use when TODO: 写明具体触发场景与关键词（WHEN），以及不适用边界。
tags:
  - TODO
version: 0.1.0
---

# {display_name}

## 目标

TODO: 用一两句话说明本技能解决什么问题、最终交付哪些产物（默认写入 `/workspace/results/{slug}/`）。

## 何时使用 / 何时不用

- **适用**：TODO: 列出具体任务特征、输入格式或用户常见表达。
- **不适用**：TODO: 列出容易混淆的相邻任务，若已有兄弟技能则注明 `skill_get("<skill_id>")`。

## 输入与前提

- TODO: 列出输入文件/schema/参数要求；缺失时通过 `ask_user` 一次性问清。
- 若依赖预装 Python 包，执行前先用 `package_list` 确认；禁止 `pip` / `conda`。

## 执行步骤

### 步骤 1 · 确认输入

- 用 `ls` / `file_read` 确认输入位于 `/workspace/...`。

### 步骤 2 · 核心处理

- TODO: 写明每步使用的真实 Atlas 工具与验收标准；脚本在 `cd` 到 `skill_root` 后用相对路径执行。
{companion_section}
### 步骤 3 · 验收与交付

- 将主要结果文件（Markdown / 图 / 表）写入 `/workspace/results/{slug}/`，并在回复中引用路径。
- 缺文件、缺库或数据异常时明确停止并汇报原因，不静默兜底。
"""

_EXAMPLE_SCRIPT = '''#!/usr/bin/env python3
"""Starter companion script for skill '{slug}'.

Locate files inside the skill package via ``SKILL_ROOT = Path(__file__).resolve().parent.parent``
so the script works identically in ``/workspace/skills/{slug}`` and ``/skills/user/<id>``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TODO: describe what this script computes.")
    parser.add_argument("--input", required=True, help="Input file path under /workspace/...")
    parser.add_argument(
        "--out", required=True, help="Output directory under /workspace/results/..."
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    input_path = Path(args.input)
    if not input_path.is_file():
        print(f"Error: input file not found: {{input_path}}", file=sys.stderr)
        return 1
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    # TODO: replace with real deterministic logic.
    print(f"TODO: implement processing for {{input_path}} -> {{out_dir}}")
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main())
'''


def _normalize_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", str(raw or "").strip().lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    return cleaned


def _title_from_slug(slug: str) -> str:
    return " ".join(word.capitalize() for word in slug.split("-") if word)


def _parse_resources(raw: str) -> list[str]:
    if not raw.strip():
        return []
    out: list[str] = []
    for item in raw.split(","):
        name = item.strip().lower()
        if not name:
            continue
        if name not in _ALLOWED_RESOURCES:
            allowed = ", ".join(_ALLOWED_RESOURCES)
            raise ValueError(f"Unsupported resource directory '{name}'. Allowed: {allowed}")
        if name not in out:
            out.append(name)
    return out


def init_skill(
    slug: str,
    base_dir: Path,
    *,
    display_name: str | None = None,
    resources: list[str] | None = None,
    with_examples: bool = False,
    force: bool = False,
) -> Path:
    normalized = _normalize_slug(slug)
    if not normalized or not _SLUG_RE.match(normalized):
        raise ValueError(f"Invalid slug '{slug}': must be lowercase kebab-case [a-z0-9-].")
    if len(normalized) > _MAX_SLUG_LEN:
        raise ValueError(f"Slug too long ({len(normalized)} > {_MAX_SLUG_LEN}): {normalized}")
    if normalized in _FUZZY_SLUGS:
        raise ValueError(
            f"Slug '{normalized}' is too generic; choose a specific domain/workflow slug."
        )

    skill_dir = base_dir / normalized
    if skill_dir.exists():
        if not force:
            raise FileExistsError(
                f"Directory already exists: {skill_dir} (pass --force to overwrite)"
            )
        shutil.rmtree(skill_dir)

    skill_dir.mkdir(parents=True, exist_ok=True)
    chosen_resources = list(resources or [])
    for res in chosen_resources:
        (skill_dir / res).mkdir(parents=True, exist_ok=True)

    companion_lines: list[str] = []
    if chosen_resources:
        companion_lines.append("")
        companion_lines.append("## 伴生文件")
        companion_lines.append("")
        for res in chosen_resources:
            companion_lines.append(f"- `{res}/`: TODO: 写明具体文件名与用途（保持一层引用）。")
    companion_section = "\n".join(companion_lines) + ("\n" if companion_lines else "")

    title = (display_name or "").strip() or _title_from_slug(normalized)
    skill_md = _SKILL_MD_TEMPLATE.format(
        display_name=title,
        slug=normalized,
        companion_section=companion_section,
    )
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

    if with_examples and "scripts" in chosen_resources:
        script_path = skill_dir / "scripts" / "run.py"
        script_path.write_text(_EXAMPLE_SCRIPT.format(slug=normalized), encoding="utf-8")
        script_path.chmod(0o755)

    return skill_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a new Atlas skill workspace folder.")
    parser.add_argument("slug", help="Lowercase kebab-case folder name (e.g. motif-scanner)")
    parser.add_argument(
        "--path",
        default="/workspace/skills",
        help="Parent directory where <slug>/ will be created (default: /workspace/skills)",
    )
    parser.add_argument(
        "--name",
        default="",
        help="Human-readable skill display name written to frontmatter name",
    )
    parser.add_argument(
        "--resources",
        default="",
        help=f"Comma-separated subdirs to create ({', '.join(_ALLOWED_RESOURCES)})",
    )
    parser.add_argument(
        "--examples",
        action="store_true",
        help="Also create a starter script under scripts/run.py when scripts is requested",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing target directory if it already exists",
    )
    args = parser.parse_args(argv)

    try:
        resources = _parse_resources(args.resources)
        skill_dir = init_skill(
            args.slug,
            Path(args.path),
            display_name=args.name or None,
            resources=resources,
            with_examples=args.examples,
            force=args.force,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(f"[OK] Initialized skill workspace: {skill_dir}")
    print("Next steps:")
    print(f"  1. Replace all TODO markers in {skill_dir / 'SKILL.md'}")
    print(f"  2. Write & test any scripts/references inside {skill_dir}")
    print(f"  3. Run validate_skill.py {skill_dir}")
    print(f"  4. Publish once with skill_publish(source_dir='{skill_dir}')")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
