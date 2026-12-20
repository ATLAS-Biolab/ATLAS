#!/usr/bin/env python3
"""i18n gate (I18N-1 / I18N-2 / I18N-4).

Checks, in order:

1. **I18N-1** dictionary parity: `zh-CN` and `en-US` key sets are identical, no
   value is empty, and no `en-US` value still contains CJK. Every literal key passed
   to `t()` / `tEnum()` in `web/src` must exist (template-built keys are not checked).
2. **I18N-2** no literal user-facing CJK in `web/src` outside `locales/`
   (comments and test files are stripped/skipped; Chinese comments are allowed
   for non-obvious business or architecture notes).
3. **I18N-4** no direct `toLocale*` / `localeCompare` in components — locale
   formatting must go through `lib/formatTime` / `lib/formatNumber`.

Pure stdlib so it can run in the `quality` CI job without Node.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_SRC = ROOT / "web" / "src"
LOCALES = WEB_SRC / "locales"

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

# 允许保留裸 locale API 的收口模块（唯一真相源）。
FORMAT_ALLOWLIST = {
    WEB_SRC / "lib" / "formatTime.ts",
    WEB_SRC / "lib" / "formatNumber.ts",
    WEB_SRC / "i18n" / "index.ts",
}
LOCALE_API = re.compile(r"\btoLocale(?:String|DateString|TimeString)\b|\blocaleCompare\b")
KEY_CALL = re.compile(r"""\b(?:t|tEnum|\$t)\(\s*["']([A-Za-z]\w*(?:\.\w+)+)["']""")

# 语言名按各自语言书写（`简体中文` / `English`），刻意不进字典。
LITERAL_ALLOWLIST = {WEB_SRC / "i18n" / "index.ts"}
# 备案号是主管机关签发的原文，英文界面也必须原样展示，不能译成 ASCII。
EN_CJK_ALLOWLIST = {"portal.home.icpRecord", "portal.home.policeRecord"}


def _flatten(data: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(_flatten(value, path))
        else:
            out[path] = value
    return out


def check_dictionaries() -> list[str]:
    errors: list[str] = []
    zh_path = LOCALES / "zh-CN.json"
    en_path = LOCALES / "en-US.json"
    for path in (zh_path, en_path):
        if not path.exists():
            return [f"missing locale file: {path.relative_to(ROOT)}"]
    zh = _flatten(json.loads(zh_path.read_text(encoding="utf-8")))
    en = _flatten(json.loads(en_path.read_text(encoding="utf-8")))
    for key in sorted(set(zh) - set(en)):
        errors.append(f"en-US missing key: {key}")
    for key in sorted(set(en) - set(zh)):
        errors.append(f"en-US has extra key: {key}")
    for name, table in (("zh-CN", zh), ("en-US", en)):
        for key, value in sorted(table.items()):
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{name}: empty value for {key}")
    for key, value in sorted(en.items()):
        if isinstance(value, str) and CJK.search(value) and key not in EN_CJK_ALLOWLIST:
            errors.append(f"en-US value still contains CJK: {key}")
    return errors


def check_referenced_keys() -> list[str]:
    known = _flatten(json.loads((LOCALES / "zh-CN.json").read_text(encoding="utf-8")))
    prefixes = {key.rsplit(".", n)[0] for key in known for n in range(1, key.count(".") + 1)}
    errors: list[str] = []
    for path in _iter_source_files():
        text = _strip_comments_and_strings_meta(path.read_text(encoding="utf-8"))
        for lineno, line in enumerate(text.splitlines(), start=1):
            for key in KEY_CALL.findall(line):
                # tEnum 等按前缀取整组枚举，前缀本身也算已定义。
                if key not in known and key not in prefixes:
                    rel = path.relative_to(ROOT)
                    errors.append(f"{rel}:{lineno}: unknown i18n key: {key}")
    return errors


def _strip_comments_and_strings_meta(text: str) -> str:
    """Drop comment bodies so Chinese code comments do not trip the scan."""
    # 顺序敏感：先块注释（含 JSDoc），再 HTML 注释，最后行注释。
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    text = re.sub(r"(?<![:/\w])//[^\n\"'`]*$", "", text, flags=re.M)
    return text


def _iter_source_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(WEB_SRC.rglob("*")):
        if path.is_dir() or path.suffix not in {".ts", ".vue"}:
            continue
        if LOCALES in path.parents:
            continue
        if path.name.endswith(".test.ts") or path.name.endswith(".spec.ts"):
            continue
        files.append(path)
    return files


def check_literal_text() -> list[str]:
    errors: list[str] = []
    for path in _iter_source_files():
        if path in LITERAL_ALLOWLIST:
            continue
        stripped = _strip_comments_and_strings_meta(path.read_text(encoding="utf-8"))
        for lineno, line in enumerate(stripped.splitlines(), start=1):
            if CJK.search(line):
                rel = path.relative_to(ROOT)
                errors.append(f"{rel}:{lineno}: literal CJK text: {line.strip()[:80]}")
    return errors


def check_format_helpers() -> list[str]:
    errors: list[str] = []
    for path in _iter_source_files():
        if path in FORMAT_ALLOWLIST:
            continue
        stripped = _strip_comments_and_strings_meta(path.read_text(encoding="utf-8"))
        for lineno, line in enumerate(stripped.splitlines(), start=1):
            if LOCALE_API.search(line):
                rel = path.relative_to(ROOT)
                errors.append(
                    f"{rel}:{lineno}: use lib/formatTime or lib/formatNumber instead of "
                    f"{line.strip()[:60]}"
                )
    return errors


def main() -> int:
    groups = (
        ("I18N-1 dictionary parity", check_dictionaries()),
        ("I18N-1 referenced keys exist", check_referenced_keys()),
        ("I18N-2 no literal user-facing CJK", check_literal_text()),
        ("I18N-4 locale formatting funnelled", check_format_helpers()),
    )
    failed = False
    for label, errors in groups:
        if errors:
            failed = True
            print(f"{label}: {len(errors)} problem(s)")
            for message in errors:
                print(f"  - {message}")
        else:
            print(f"{label}: OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
