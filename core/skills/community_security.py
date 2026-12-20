"""Deterministic, read-only package hygiene scanning for community Skill snapshots.

Focuses strictly on objective, zero-false-positive checks:
- package size / file count / path safety bounds
- native binary executables (ELF / PE / Mach-O or executable extensions)
- file extension spoofing (binary header vs extension mismatch)
- nested archives
- leaked private keys / high-confidence API tokens
- Bidi Trojan-Source hidden control characters

Ordinary non-text assets (images, audio, fonts, PDFs, datasets) have their magic
bytes and SHA-256 verified and count as checked assets (`binary_asset`) without
triggering false warnings or incomplete-coverage blocks.
"""

from __future__ import annotations

import codecs
import hashlib
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from core.skills.community_security_policy import (
    ARCHIVE_SUFFIXES as _ARCHIVE_SUFFIXES,
)
from core.skills.community_security_policy import (
    BINARY_DOCUMENT_SUFFIXES as _BINARY_DOCUMENT_SUFFIXES,
)
from core.skills.community_security_policy import (
    BLOCKER_RULES as _BLOCKER_RULES,
)
from core.skills.community_security_policy import (
    EXECUTABLE_SUFFIXES as _EXECUTABLE_SUFFIXES,
)
from core.skills.community_security_policy import (
    HIDDEN_UNICODE as _HIDDEN_UNICODE,
)
from core.skills.community_security_policy import (
    MAX_FINDINGS,
    MAX_PATH_DEPTH,
    MAX_SCAN_FILES,
    MAX_SCAN_PACKAGE_BYTES,
)
from core.skills.community_security_policy import (
    NO_CONTEXT_DOWNGRADE as _NO_CONTEXT_DOWNGRADE,
)
from core.skills.community_security_policy import (
    PATTERN_RULES as _PATTERN_RULES,
)
from core.skills.package_digest import SkillPackageManifest, build_package_manifest

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_SCAN_CHUNK_BYTES = 1024 * 1024
_SCAN_OVERLAP_CHARS = 1024
_MARKDOWN_MAX_INLINE_ITEMS = 15
_HIDDEN_UNICODE_RE = re.compile(
    "[" + "".join(re.escape(ch) for ch in sorted(_HIDDEN_UNICODE)) + "]"
)
_MAGIC_EXPECTED_SUFFIXES: dict[str, frozenset[str]] = {
    "png": frozenset({".png"}),
    "jpeg": frozenset({".jpg", ".jpeg"}),
    "gif": frozenset({".gif"}),
    "webp": frozenset({".webp"}),
    "pdf": frozenset({".pdf"}),
}


@dataclass(frozen=True, slots=True)
class SecurityFinding:
    rule_id: str
    severity: str
    confidence: str
    file: str
    line_start: int
    line_end: int
    evidence_redacted: str
    remediation: str
    execution_tier: str

    def to_dict(self) -> dict[str, str | int]:
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "confidence": self.confidence,
            "file": self.file,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "evidence_redacted": self.evidence_redacted,
            "remediation": self.remediation,
            "execution_tier": self.execution_tier,
        }


@dataclass(frozen=True, slots=True)
class SecurityFileAnalysis:
    path: str
    size: int
    sha256: str
    media_type: str
    analysis_status: str
    reason: str | None = None

    def to_dict(self) -> dict[str, str | int | None]:
        return {
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "media_type": self.media_type,
            "analysis_status": self.analysis_status,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class SecurityScanReport:
    package_digest: str
    status: str
    coverage_complete: bool
    policy_verdict: str
    findings: tuple[SecurityFinding, ...]
    files: tuple[SecurityFileAnalysis, ...]
    unanalyzed_files: tuple[dict[str, Any], ...]
    files_total: int
    files_analyzed: int
    bytes_total: int
    bytes_analyzed: int
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_digest": self.package_digest,
            "status": self.status,
            "coverage_complete": self.coverage_complete,
            "policy_verdict": self.policy_verdict,
            "findings": [item.to_dict() for item in self.findings],
            "files": [item.to_dict() for item in self.files],
            "unanalyzed_files": list(self.unanalyzed_files),
            "summary": {
                "files_total": self.files_total,
                "files_analyzed": self.files_analyzed,
                "bytes_total": self.bytes_total,
                "bytes_analyzed": self.bytes_analyzed,
                "finding_count": len(self.findings),
            },
            "failure_reason": self.failure_reason,
        }


_SECRET_REDACTIONS = tuple(rule.compiled() for rule in _PATTERN_RULES)
_GENERIC_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|password|secret)\b"
    r"(\s*[:=]\s*)[\"'][^\"']+[\"']"
)


def _execution_tier(path: str) -> str:
    lower = path.lower()
    name = PurePosixPath(lower).name
    if name == "skill.md":
        return "on_invocation"
    if name == "package.json" or "hook" in PurePosixPath(lower).parts:
        return "auto_run"
    if lower.startswith(("scripts/", "src/", "bin/")):
        return "on_demand"
    return "static_text"


def _contextual_example(path: str) -> bool:
    lower = path.lower()
    parts = PurePosixPath(lower).parts
    return any(
        part in {"test", "tests", "references", "docs", "examples", "demos"} for part in parts
    ) or any(word in lower for word in ("security", "audit", "review"))


def _downgrade_confidence(confidence: str) -> str:
    return {"high": "medium", "medium": "low"}.get(confidence, "low")


def _redact_evidence(text: str) -> str:
    value = text.strip()
    for pattern in _SECRET_REDACTIONS:
        value = pattern.sub("[REDACTED]", value)
    value = _GENERIC_SECRET_ASSIGNMENT.sub(r"\1\2'[REDACTED]'", value)
    if len(value) > 240:
        value = value[:237] + "..."
    return value


def _finding(
    *,
    rule_id: str,
    severity: str,
    confidence: str,
    path: str,
    line: int,
    evidence: str,
    remediation: str,
) -> SecurityFinding:
    if _contextual_example(path) and rule_id not in _NO_CONTEXT_DOWNGRADE:
        confidence = _downgrade_confidence(confidence)
    return SecurityFinding(
        rule_id=rule_id,
        severity=severity,
        confidence=confidence,
        file=path,
        line_start=max(line, 1),
        line_end=max(line, 1),
        evidence_redacted=_redact_evidence(evidence),
        remediation=remediation,
        execution_tier=_execution_tier(path),
    )


def _magic_kind(data: bytes) -> str | None:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    signatures = (
        (b"\x7fELF", "executable"),
        (b"MZ", "executable"),
        (b"\xcf\xfa\xed\xfe", "executable"),
        (b"\xfe\xed\xfa\xcf", "executable"),
        (b"PK\x03\x04", "archive"),
        (b"\x1f\x8b", "archive"),
        (b"7z\xbc\xaf\x27\x1c", "archive"),
        (b"Rar!\x1a\x07", "archive"),
        (b"\x89PNG\r\n\x1a\n", "png"),
        (b"\xff\xd8\xff", "jpeg"),
        (b"GIF87a", "gif"),
        (b"GIF89a", "gif"),
        (b"%PDF-", "pdf"),
    )
    return next((kind for prefix, kind in signatures if data.startswith(prefix)), None)


def _media_type(path: str, magic: str | None, is_text: bool) -> str:
    if is_text:
        return "text/plain"
    if magic:
        return {
            "archive": "application/x-archive",
            "executable": "application/x-executable",
            "png": "image/png",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "webp": "image/webp",
            "pdf": "application/pdf",
        }[magic]
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def _extract_line(window: str, start: int, end: int) -> str:
    line_start = window.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = window.find("\n", end)
    if line_end == -1:
        line_end = len(window)
    return window[line_start:line_end].rstrip("\r")


@dataclass(slots=True)
class _StreamScanOutcome:
    bytes_read: int
    sha256: str
    magic: str | None
    archive: bool
    executable: bool
    is_text: bool
    status: str
    reason: str | None
    findings: list[SecurityFinding]


def _scan_text_window(
    path: str,
    window: str,
    *,
    base_line: int,
    matched_rules: dict[str, SecurityFinding],
    findings: list[SecurityFinding],
    state: dict[str, bool],
) -> None:
    for rule in _PATTERN_RULES:
        if rule.rule_id in matched_rules:
            continue
        match = rule.compiled().search(window)
        if match is None:
            continue
        line = base_line + window.count("\n", 0, match.start())
        source_line = _extract_line(window, match.start(), match.end())
        found = _finding(
            rule_id=rule.rule_id,
            severity=rule.severity,
            confidence=rule.confidence,
            path=path,
            line=line,
            evidence=rule.evidence or source_line,
            remediation=rule.remediation,
        )
        findings.append(found)
        matched_rules[rule.rule_id] = found

    if not state["hidden_unicode"]:
        h_match = _HIDDEN_UNICODE_RE.search(window)
        if h_match is not None:
            state["hidden_unicode"] = True
            findings.append(
                _finding(
                    rule_id="ATLAS.OBFUSCATE.002",
                    severity="critical",
                    confidence="high",
                    path=path,
                    line=base_line + window.count("\n", 0, h_match.start()),
                    evidence="hidden Bidi Unicode control character detected",
                    remediation="删除 bidi 反转控制字符并使用可见文本。",
                )
            )


def _stream_scan_file(
    disk_path: Path,
    path: str,
    *,
    chunk_bytes: int | None = None,
) -> _StreamScanOutcome:
    """Hash, inspect magic bytes, decode, and scan a file in bounded chunks (O(1) RAM)."""
    step = _SCAN_CHUNK_BYTES if chunk_bytes is None else max(1, int(chunk_bytes))
    lower = path.lower()
    hasher = hashlib.sha256()
    bytes_read = 0
    magic_head = bytearray()
    magic: str | None = None
    archive = lower.endswith(_ARCHIVE_SUFFIXES)
    executable = lower.endswith(_EXECUTABLE_SUFFIXES)
    decoder = codecs.getincrementaldecoder("utf-8")()
    text_ok = not archive and not executable
    status = "analyzed_text"
    reason: str | None = None
    findings: list[SecurityFinding] = []
    matched_rules: dict[str, SecurityFinding] = {}
    state = {"hidden_unicode": False}
    tail = ""
    tail_lines = 0
    total_lines = 0

    def _process_decoded(chunk_text: str) -> None:
        nonlocal tail, tail_lines, total_lines
        if not chunk_text:
            return
        window = tail + chunk_text
        base_line = total_lines - tail_lines + 1
        _scan_text_window(
            path,
            window,
            base_line=base_line,
            matched_rules=matched_rules,
            findings=findings,
            state=state,
        )
        total_lines += chunk_text.count("\n")
        tail = window[-_SCAN_OVERLAP_CHARS:]
        tail_lines = tail.count("\n")

    with disk_path.open("rb") as fh:
        while True:
            chunk = fh.read(step)
            if not chunk:
                break
            bytes_read += len(chunk)
            hasher.update(chunk)
            if len(magic_head) < 16:
                magic_head.extend(chunk[: 16 - len(magic_head)])
                if len(magic_head) >= 12 or len(chunk) < step:
                    magic = _magic_kind(bytes(magic_head))
                    if magic == "archive":
                        archive = True
                        text_ok = False
                    elif magic == "executable":
                        executable = True
                        text_ok = False
            if not text_ok:
                continue
            if b"\x00" in chunk:
                text_ok = False
                status = "binary_asset"
                reason = "binary_asset"
                continue
            try:
                decoded = decoder.decode(chunk, final=False)
            except UnicodeDecodeError:
                text_ok = False
                status = "binary_asset"
                reason = "binary_asset"
                continue
            _process_decoded(decoded)

    if magic is None and magic_head:
        magic = _magic_kind(bytes(magic_head))
        if magic == "archive":
            archive = True
            text_ok = False
        elif magic == "executable":
            executable = True
            text_ok = False

    if text_ok:
        try:
            final_text = decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            text_ok = False
            status = "binary_asset"
            reason = "binary_asset"
        else:
            _process_decoded(final_text)

    if archive:
        text_ok = False
        status = "blocked_archive"
        reason = "nested_archive"
        findings = [
            _finding(
                rule_id="ATLAS.ARCHIVE.001",
                severity="critical",
                confidence="high",
                path=path,
                line=1,
                evidence="nested archive detected",
                remediation="展开并直接提交可审阅文件；禁止嵌套压缩包。",
            )
        ]
    elif executable:
        text_ok = False
        status = "blocked_executable"
        reason = "executable_file"
        findings = [
            _finding(
                rule_id="ATLAS.FILE.002",
                severity="critical",
                confidence="high",
                path=path,
                line=1,
                evidence="native executable content detected",
                remediation="删除二进制可执行文件，改为可审阅源代码。",
            )
        ]
    elif not text_ok:
        findings = []

    return _StreamScanOutcome(
        bytes_read=bytes_read,
        sha256=hasher.hexdigest(),
        magic=magic,
        archive=archive,
        executable=executable,
        is_text=text_ok,
        status=status,
        reason=reason,
        findings=findings,
    )


def failed_security_scan_report(
    package_digest: str,
    reason: str,
) -> SecurityScanReport:
    finding = SecurityFinding(
        rule_id="ATLAS.SCAN.001",
        severity="critical",
        confidence="high",
        file="",
        line_start=1,
        line_end=1,
        evidence_redacted=_redact_evidence(reason),
        remediation="修复扫描失败后重新提交；扫描失败不得自动通过。",
        execution_tier="static_text",
    )
    return SecurityScanReport(
        package_digest=package_digest,
        status="failed",
        coverage_complete=False,
        policy_verdict="unavailable",
        findings=(finding,),
        files=(),
        unanalyzed_files=(),
        files_total=0,
        files_analyzed=0,
        bytes_total=0,
        bytes_analyzed=0,
        failure_reason=reason,
    )


def _policy_verdict(
    findings: list[SecurityFinding],
    *,
    hard_coverage_error: bool = False,
) -> str:
    if any(item.rule_id in _BLOCKER_RULES and item.confidence == "high" for item in findings):
        return "blocker"
    if hard_coverage_error:
        return "unavailable"
    return "warn" if findings else "ok"


def scan_community_skill_package(
    package_dir: Path,
    expected_manifest: SkillPackageManifest,
) -> SecurityScanReport:
    """Scan every manifest file without executing candidate content."""
    package_dir = Path(package_dir)
    current = build_package_manifest(package_dir)
    if current.package_digest != expected_manifest.package_digest:
        return failed_security_scan_report(
            expected_manifest.package_digest,
            "package digest changed before static scan",
        )

    findings: list[SecurityFinding] = []
    analyses: list[SecurityFileAnalysis] = []
    binary_assets: list[dict[str, Any]] = []
    bytes_total = sum(item.size for item in expected_manifest.files)
    bytes_analyzed = 0
    files_analyzed = 0
    hard_coverage_error = False
    findings_truncated = False
    scanned_bytes = 0
    casefold_paths: dict[str, str] = {}

    def add_finding(item: SecurityFinding) -> None:
        nonlocal findings_truncated
        if len(findings) >= MAX_FINDINGS - 1:
            findings_truncated = True
            return
        findings.append(item)

    if len(expected_manifest.files) > MAX_SCAN_FILES:
        add_finding(
            _finding(
                rule_id="ATLAS.PACKAGE.001",
                severity="critical",
                confidence="high",
                path="",
                line=1,
                evidence=f"package file count exceeds policy limit: {len(expected_manifest.files)}",
                remediation=f"将文件数减少到 {MAX_SCAN_FILES} 以内。",
            )
        )
        hard_coverage_error = True
    if bytes_total > MAX_SCAN_PACKAGE_BYTES:
        add_finding(
            _finding(
                rule_id="ATLAS.PACKAGE.001",
                severity="critical",
                confidence="high",
                path="",
                line=1,
                evidence=f"package bytes exceed policy limit: {bytes_total}",
                remediation=f"将完整包减少到 {MAX_SCAN_PACKAGE_BYTES} 字节以内。",
            )
        )
        hard_coverage_error = True

    for index, item in enumerate(expected_manifest.files):
        path = item.path
        disk_path = package_dir / path
        reason: str | None = None
        status = "analyzed_text"
        path_parts = PurePosixPath(path).parts
        casefolded = path.casefold()
        conflicting_path = casefold_paths.get(casefolded)
        if len(path_parts) > MAX_PATH_DEPTH or conflicting_path is not None:
            detail = (
                f"case-insensitive path collision with {conflicting_path}"
                if conflicting_path is not None
                else f"over-depth package path: {path}"
            )
            add_finding(
                _finding(
                    rule_id="ATLAS.PATH.001",
                    severity="critical",
                    confidence="high",
                    path=path,
                    line=1,
                    evidence=detail,
                    remediation="使用唯一且深度受限的相对路径。",
                )
            )
        casefold_paths.setdefault(casefolded, path)
        lower = path.lower()
        magic: str | None = None
        is_text = False
        file_findings: list[SecurityFinding] = []
        if index >= MAX_SCAN_FILES:
            reason = "file_count_limit"
            status = "not_analyzed"
        elif scanned_bytes + item.size > MAX_SCAN_PACKAGE_BYTES:
            reason = "package_size_limit"
            status = "not_analyzed"
        else:
            try:
                outcome = _stream_scan_file(disk_path, path)
            except OSError as exc:
                reason = f"read_error:{type(exc).__name__}"
                status = "read_error"
            else:
                scanned_bytes += outcome.bytes_read
                if outcome.bytes_read != item.size or outcome.sha256 != item.sha256:
                    return failed_security_scan_report(
                        expected_manifest.package_digest,
                        f"manifest mismatch while scanning {path}",
                    )
                magic = outcome.magic
                is_text = outcome.is_text
                status = outcome.status
                reason = outcome.reason
                file_findings = outcome.findings

        if status == "not_analyzed":
            if lower.endswith(_ARCHIVE_SUFFIXES):
                status = "blocked_archive"
                reason = "nested_archive"
                file_findings = [
                    _finding(
                        rule_id="ATLAS.ARCHIVE.001",
                        severity="critical",
                        confidence="high",
                        path=path,
                        line=1,
                        evidence="nested archive detected",
                        remediation="展开并直接提交可审阅文件；禁止嵌套压缩包。",
                    )
                ]
            elif lower.endswith(_EXECUTABLE_SUFFIXES):
                status = "blocked_executable"
                reason = "executable_file"
                file_findings = [
                    _finding(
                        rule_id="ATLAS.FILE.002",
                        severity="critical",
                        confidence="high",
                        path=path,
                        line=1,
                        evidence="native executable content detected",
                        remediation="删除二进制可执行文件，改为可审阅源代码。",
                    )
                ]

        suffix = PurePosixPath(lower).suffix
        expected_suffixes = _MAGIC_EXPECTED_SUFFIXES.get(magic or "")
        extension_spoofed = expected_suffixes is not None and suffix not in expected_suffixes
        if extension_spoofed:
            add_finding(
                _finding(
                    rule_id="ATLAS.FILE.001",
                    severity="critical",
                    confidence="high",
                    path=path,
                    line=1,
                    evidence=f"file extension does not match detected {magic} content",
                    remediation="使用与内容一致的扩展名并重新提交。",
                )
            )

        media_type = _media_type(path, magic, is_text)
        if is_text:
            if lower.endswith(_BINARY_DOCUMENT_SUFFIXES):
                add_finding(
                    _finding(
                        rule_id="ATLAS.FILE.001",
                        severity="critical",
                        confidence="high",
                        path=path,
                        line=1,
                        evidence="binary document extension contains UTF-8 text content",
                        remediation="修正文件扩展名并重新提交，禁止文件类型伪装。",
                    )
                )
            for finding in file_findings:
                add_finding(finding)
            files_analyzed += 1
            bytes_analyzed += item.size
        elif status in {"read_error", "not_analyzed"}:
            hard_coverage_error = True
            for finding in file_findings:
                add_finding(finding)
            binary_assets.append(
                {
                    "path": path,
                    "size": item.size,
                    "sha256": item.sha256,
                    "reason": reason or "not_analyzed",
                }
            )
        elif status in {"blocked_archive", "blocked_executable"}:
            for finding in file_findings:
                add_finding(finding)
            binary_assets.append(
                {
                    "path": path,
                    "size": item.size,
                    "sha256": item.sha256,
                    "reason": reason or status,
                }
            )
        else:
            # 普通非文本资源（图片/音频/字体/PDF/数据文件等）：已完成魔数与哈希检查，
            # 不作为异常或覆盖缺失处理，仅记录在清单中供管理员透明查看。
            for finding in file_findings:
                add_finding(finding)
            files_analyzed += 1
            bytes_analyzed += item.size
            binary_assets.append(
                {
                    "path": path,
                    "size": item.size,
                    "sha256": item.sha256,
                    "reason": media_type,
                }
            )
        analyses.append(
            SecurityFileAnalysis(
                path=path,
                size=item.size,
                sha256=item.sha256,
                media_type=media_type,
                analysis_status=status,
                reason=reason,
            )
        )

    if findings_truncated:
        hard_coverage_error = True
        findings.append(
            SecurityFinding(
                rule_id="ATLAS.COVERAGE.001",
                severity="critical",
                confidence="high",
                file="",
                line_start=1,
                line_end=1,
                evidence_redacted="finding output reached policy limit",
                remediation="减少重复风险内容并重新提交，确保所有 finding 可审阅。",
                execution_tier="static_text",
            )
        )

    after = build_package_manifest(package_dir)
    if after.package_digest != expected_manifest.package_digest:
        return failed_security_scan_report(
            expected_manifest.package_digest,
            "package digest changed during static scan",
        )
    findings.sort(
        key=lambda item: (
            _SEVERITY_ORDER[item.severity],
            item.file,
            item.line_start,
            item.rule_id,
        )
    )
    coverage_complete = not hard_coverage_error
    verdict = _policy_verdict(findings, hard_coverage_error=hard_coverage_error)
    return SecurityScanReport(
        package_digest=expected_manifest.package_digest,
        status="complete" if coverage_complete else "incomplete",
        coverage_complete=coverage_complete,
        policy_verdict=verdict,
        findings=tuple(findings),
        files=tuple(analyses),
        unanalyzed_files=tuple(binary_assets),
        files_total=len(expected_manifest.files),
        files_analyzed=files_analyzed,
        bytes_total=bytes_total,
        bytes_analyzed=bytes_analyzed,
    )


def security_report_markdown(report: SecurityScanReport) -> str:
    lines = [
        "## 确定性安全扫描",
        "",
        f"- policy verdict：**{report.policy_verdict}**",
        f"- coverage：{'complete' if report.coverage_complete else 'incomplete'}",
        f"- files：{report.files_analyzed}/{report.files_total}",
        f"- findings：{len(report.findings)}",
    ]
    if report.failure_reason:
        lines.append(f"- failure：{_redact_evidence(report.failure_reason)}")
    if not report.findings:
        lines.extend(["", "未发现当前基础红线风险。"])
    else:
        lines.extend(
            [
                "",
                "| level | rule | location | evidence | remediation |",
                "|---|---|---|---|---|",
            ]
        )
        for item in report.findings[:_MARKDOWN_MAX_INLINE_ITEMS]:
            location = item.file or "(package)"
            if item.file:
                location += f":{item.line_start}"
            location = _markdown_cell(location)
            evidence = _markdown_cell(item.evidence_redacted)
            remediation = _markdown_cell(item.remediation)
            lines.append(
                f"| {item.severity}/{item.confidence} | `{item.rule_id}` | "
                f"`{location}` | {evidence} | {remediation} |"
            )
        if len(report.findings) > _MARKDOWN_MAX_INLINE_ITEMS:
            remaining = len(report.findings) - _MARKDOWN_MAX_INLINE_ITEMS
            lines.append(f"\n… 其余 {remaining} 条发现请见「审阅概览」。")
    if report.unanalyzed_files:
        lines.extend(["", f"媒体与二进制文件（共 {len(report.unanalyzed_files)} 个）："])
        for item in report.unanalyzed_files[:_MARKDOWN_MAX_INLINE_ITEMS]:
            lines.append(f"- `{item['path']}` ({item['size']} bytes)：{item['reason']}")
        if len(report.unanalyzed_files) > _MARKDOWN_MAX_INLINE_ITEMS:
            remaining = len(report.unanalyzed_files) - _MARKDOWN_MAX_INLINE_ITEMS
            lines.append(f"- … 其余 {remaining} 个文件请见「包文件」。")
    return "\n".join(lines)


def _markdown_cell(value: str) -> str:
    flattened = value.replace("\n", " ").replace("\r", " ")
    escaped = flattened.replace("\\", "\\\\")
    for character in ("`", "*", "_", "[", "]", "(", ")", "!", "#", "<", ">", "|"):
        escaped = escaped.replace(character, "\\" + character)
    return escaped
