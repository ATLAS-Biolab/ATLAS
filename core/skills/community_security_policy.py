"""Versioned, first-principles static hygiene policy for community Skill snapshots.

Only checks objective, context-free redlines that have near-zero false positives
on benign skills (native executables, extension spoofing, nested archives, leaked
private keys/API tokens, Bidi Trojan-Source control chars, and package size/path
bounds). Semantic judgment of normal script capabilities (env vars, subprocess,
HTTP APIs, vendor bundles) is delegated to the AI reviewer and human admin.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from core.skills.install import MAX_PACKAGE_BYTES, MAX_ZIP_FILES

SCANNER_ID = "atlas_static"
SCANNER_VERSION = "2.0.0"
POLICY_ID = "atlas_community_policy"
POLICY_VERSION = "2.0.0"
# 与平台层/个人层共享同一套整包上限（不再对单文件设细碎硬卡控）。
MAX_SCAN_PACKAGE_BYTES = MAX_PACKAGE_BYTES
MAX_SCAN_FILES = MAX_ZIP_FILES
MAX_FINDINGS = 200
MAX_PATH_DEPTH = 12

ARCHIVE_SUFFIXES = (
    ".zip",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".gz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".whl",
    ".jar",
)
EXECUTABLE_SUFFIXES = (".exe", ".dll", ".so", ".dylib", ".bin", ".com")
BINARY_DOCUMENT_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf")
# 仅保留真正用于双向文本伪装（Trojan Source）的 Bidi 反转控制符，
# 不再把复制粘贴 Markdown 时常见的零宽空格（U+200B~U+200D / U+2060）当成阻断。
HIDDEN_UNICODE = frozenset(
    {
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)


@dataclass(frozen=True, slots=True)
class PatternRule:
    rule_id: str
    pattern: str
    severity: str
    confidence: str
    remediation: str
    evidence: str | None = None

    def compiled(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


# 仅保留客观、高置信度的凭据防误泄规则（保护提交者避免把自己的真实私钥/Token 公开上架）。
PATTERN_RULES = (
    PatternRule(
        "ATLAS.SECRET.002",
        r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
        "critical",
        "high",
        "删除私钥并立即轮换；报告中不得回显秘密值。",
        "private key material detected [REDACTED]",
    ),
    PatternRule(
        "ATLAS.SECRET.003",
        r"\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}\b|"
        r"\bsk-[A-Za-z0-9_-]{20,}\b",
        "critical",
        "high",
        "删除硬编码 token 并立即轮换；改用受控凭据或用户自有配置。",
        "high-confidence token pattern detected [REDACTED]",
    ),
)

BLOCKER_RULES = frozenset(
    {
        "ATLAS.ARCHIVE.001",
        "ATLAS.FILE.001",
        "ATLAS.FILE.002",
        "ATLAS.PACKAGE.001",
        "ATLAS.PATH.001",
        "ATLAS.SECRET.002",
        "ATLAS.SECRET.003",
        "ATLAS.OBFUSCATE.002",
    }
)
NO_CONTEXT_DOWNGRADE = frozenset(
    {
        "ATLAS.ARCHIVE.001",
        "ATLAS.FILE.001",
        "ATLAS.FILE.002",
        "ATLAS.PACKAGE.001",
        "ATLAS.PATH.001",
        "ATLAS.OBFUSCATE.002",
    }
)


def scanner_versions() -> dict[str, str]:
    return {SCANNER_ID: SCANNER_VERSION, POLICY_ID: POLICY_VERSION}


def security_policy_digest() -> str:
    payload = {
        "versions": scanner_versions(),
        "limits": {
            "max_package_bytes": MAX_SCAN_PACKAGE_BYTES,
            "max_files": MAX_SCAN_FILES,
            "max_findings": MAX_FINDINGS,
            "max_path_depth": MAX_PATH_DEPTH,
        },
        "archive_suffixes": ARCHIVE_SUFFIXES,
        "executable_suffixes": EXECUTABLE_SUFFIXES,
        "binary_document_suffixes": BINARY_DOCUMENT_SUFFIXES,
        "hidden_unicode": sorted(ord(item) for item in HIDDEN_UNICODE),
        "blocker_rules": sorted(BLOCKER_RULES),
        "no_context_downgrade": sorted(NO_CONTEXT_DOWNGRADE),
        "special_rules": [
            "ATLAS.ARCHIVE.001",
            "ATLAS.FILE.001",
            "ATLAS.FILE.002",
            "ATLAS.PACKAGE.001",
            "ATLAS.PATH.001",
            "ATLAS.OBFUSCATE.002",
            "ATLAS.COVERAGE.001",
            "ATLAS.SCAN.001",
        ],
        "rules": [
            {
                "rule_id": item.rule_id,
                "pattern": item.pattern,
                "severity": item.severity,
                "confidence": item.confidence,
                "remediation": item.remediation,
            }
            for item in PATTERN_RULES
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()
