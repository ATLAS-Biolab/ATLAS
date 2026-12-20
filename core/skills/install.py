"""Install, update, and delete SKILL.md documents in a user's private skill space."""

from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
import unicodedata
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import uuid4

import yaml

from core.skills.ids import generate_skill_id, is_valid_skill_id, normalize_skill_id
from core.skills.loader import _split_frontmatter, load_skill_file, parse_skill_document
from core.skills.models import DEFAULT_SKILL_VERSION, SkillDocument
from core.skills.package_digest import (
    SkillPackageDigestError,
    is_ignored_package_path,
    iter_package_files,
)
from core.skills.package_write import (
    SkillPackageWriteResult,
    atomic_replace_skill_package,
)
from core.skills.paths import (
    locate_platform_skill_dir,
    platform_disabled_skills_root,
    platform_skill_lock_key,
    platform_skills_root,
    skill_revisions_root,
    skills_tmp_root,
)
from core.skills.validator import has_errors, validate_skill_document
from core.tools.paths import user_scope, workspace_root

# 按技能包整体限制资源消耗，允许科研技能附带较大的辅助文件。
# - 压缩包上传上限 100 MB
# - 技能包展开总大小上限 200 MB（同时作为 zip-bomb / OOM 熔断线）
# - 压缩包内文件数上限 2000（仅防 inode 炸弹）
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED_BYTES = MAX_PACKAGE_BYTES
MAX_ZIP_FILES = 2000
# 详情页内联文本预览上限（仅保护浏览器渲染，对齐工作区文本预览 10 MB，不影响上传/安装/执行）。
MAX_COMPANION_PREVIEW_BYTES = 10 * 1024 * 1024
_ZIP_SKIP_SUFFIXES = (".pyc", ".pyo", ".class")
_COMPANION_SKIP_DIRS = frozenset({"versions", "__pycache__", ".git", ".memory"})
_COMPANION_SKIP_FILES = frozenset({".DS_Store", "Thumbs.db"})


class SkillInstallError(ValueError):
    pass


class SkillNameConflictError(SkillInstallError):
    """Another active skill in the same scope already uses this readable name."""


def normalize_companion_rel_path(rel_path: str) -> str:
    """Normalize and validate a skill-package-relative companion path (NFC, POSIX)."""
    raw = str(rel_path or "").strip()
    if not raw or "\x00" in raw:
        raise SkillInstallError("无效的伴生文件路径")
    cleaned = unicodedata.normalize("NFC", raw.replace("\\", "/")).lstrip("/")
    pure = PurePosixPath(cleaned)
    if not cleaned or pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise SkillInstallError("无效的伴生文件路径")
    normalized = pure.as_posix()
    if normalized in {"", "."}:
        raise SkillInstallError("无效的伴生文件路径")
    parts = pure.parts
    if is_ignored_package_path(parts):
        raise SkillInstallError("伴生文件路径包含保留目录或隐藏文件")
    if normalized == "SKILL.md":
        raise SkillInstallError("请使用技能更新接口修改 SKILL.md")
    return normalized


def _read_zip_member_bounded(
    zf: zipfile.ZipFile,
    member: str,
    *,
    max_bytes: int,
    label: str,
) -> bytes:
    """Stream-decompress one zip entry up to *max_bytes* (never trusting header size alone)."""
    info = zf.getinfo(member)
    if info.file_size > max_bytes:
        raise SkillInstallError(f"{label}解压后总大小超出限制（上限 {max_bytes} 字节）")
    with zf.open(info, "r") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise SkillInstallError(f"{label}解压后总大小超出限制（上限 {max_bytes} 字节）")
    return raw


def extract_skill_zip_payload(
    data: bytes,
    *,
    max_zip_bytes: int | None = None,
    max_uncompressed_bytes: int | None = None,
    max_files: int | None = None,
) -> tuple[str, list[tuple[str, bytes]]]:
    """Validate and safely extract ``SKILL.md`` + companions with overall package bounds."""
    zip_cap = MAX_ZIP_BYTES if max_zip_bytes is None else max_zip_bytes
    uncompressed_cap = (
        MAX_PACKAGE_BYTES if max_uncompressed_bytes is None else max_uncompressed_bytes
    )
    files_cap = MAX_ZIP_FILES if max_files is None else max_files
    if len(data) > zip_cap:
        raise SkillInstallError(f"压缩包过大：{len(data)} 字节（上限 {zip_cap} 字节）")
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SkillInstallError("无效的 ZIP 压缩包") from exc

    def _is_safe(name: str) -> bool:
        if "\x00" in name or name.startswith("/") or name.endswith("/"):
            return False
        parts = name.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            return False
        if is_ignored_package_path(parts):
            return False
        return not any(parts[-1].lower().endswith(s) for s in _ZIP_SKIP_SUFFIXES)

    with zf_ctx as zf:
        safe_files = [n for n in zf.namelist() if _is_safe(n)]
        if len(safe_files) > files_cap:
            raise SkillInstallError(f"压缩包文件数过多：{len(safe_files)}（上限 {files_cap}）")
        skill_md_path = resolve_archive_skill_md(safe_files)
        skill_md_data = _read_zip_member_bounded(
            zf, skill_md_path, max_bytes=uncompressed_cap, label="技能包"
        )
        total_uncompressed = len(skill_md_data)
        content = skill_md_data.decode("utf-8", errors="replace")
        base_dir = skill_md_path.rsplit("/", 1)[0] + "/" if "/" in skill_md_path else ""
        companions: list[tuple[str, bytes]] = []
        for member in safe_files:
            if member == skill_md_path:
                continue
            if base_dir and not member.startswith(base_dir):
                continue
            rel = member[len(base_dir) :] if base_dir else member
            remaining = uncompressed_cap - total_uncompressed
            if remaining <= 0:
                raise SkillInstallError(f"压缩包解压总大小超出限制（上限 {uncompressed_cap} 字节）")
            info = zf.getinfo(member)
            if info.file_size > remaining:
                raise SkillInstallError(f"压缩包解压总大小超出限制（上限 {uncompressed_cap} 字节）")
            payload = _read_zip_member_bounded(zf, member, max_bytes=remaining, label="压缩包")
            total_uncompressed += len(payload)
            companions.append((rel, payload))
    return content, companions


def assert_package_size(total_bytes: int, *, limit: int | None = None) -> None:
    """Reject a skill package whose total uncompressed byte length exceeds *limit*."""
    cap = MAX_PACKAGE_BYTES if limit is None else limit
    if total_bytes <= cap:
        return
    raise SkillInstallError(f"技能包总大小超出限制：{total_bytes} 字节（上限 {cap} 字节）")


def _dir_package_bytes(skill_dir: Path, *, exclude_rel: str | None = None) -> int:
    """Return total byte size of active package files under *skill_dir*."""
    total = 0
    try:
        files = list(iter_package_files(skill_dir))
    except SkillPackageDigestError as exc:
        raise SkillInstallError(str(exc)) from exc
    for rel, path in files:
        if exclude_rel is not None and rel == exclude_rel:
            continue
        with contextlib.suppress(OSError):
            total += path.stat().st_size
    return total


def write_user_skill_companion(
    storage_root: str,
    user_id: str,
    skill_id: str,
    rel_path: str,
    content: bytes,
    *,
    overwrite: bool = True,
) -> Path:
    """Write a companion file under a user-layer skill package."""
    if not is_valid_skill_id(skill_id):
        raise SkillInstallError(f"无效的技能 ID：{skill_id}")
    from core.skills.versioning import user_skill_dir

    skill_dir = user_skill_dir(storage_root, user_id, skill_id)
    if not (skill_dir / "SKILL.md").is_file():
        raise SkillInstallError(f"技能不存在或非个人层：{skill_id}")
    normalized = normalize_companion_rel_path(rel_path)
    assert_package_size(_dir_package_bytes(skill_dir, exclude_rel=normalized) + len(content))
    target = (skill_dir / normalized).resolve()
    if not target.is_relative_to(skill_dir.resolve()):
        raise SkillInstallError("无效的伴生文件路径")
    if target.exists() and not overwrite:
        raise SkillInstallError(f"伴生文件已存在：{normalized}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


def copy_skill_companions(source_dir: Path, dest_dir: Path) -> list[str]:
    """Copy L3 companions from *source_dir* into *dest_dir*.

    Skips ``SKILL.md``, ``versions/``, and other reserved names. Used by fork so
    the user-layer package is a full copy, not just the skill body.
    """
    copied: list[str] = []
    if not source_dir.is_dir() or not dest_dir.is_dir():
        return copied
    dest_resolved = dest_dir.resolve()
    source_resolved = source_dir.resolve()
    if dest_resolved == source_resolved:
        return copied
    for path in sorted(source_dir.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(source_dir).as_posix()
        try:
            normalized = normalize_companion_rel_path(rel)
        except SkillInstallError:
            continue
        target = (dest_dir / normalized).resolve()
        if not target.is_relative_to(dest_resolved):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(normalized)
    return copied


def validate_skill_or_raise(
    normalized: str,
    target_file: Path,
    *,
    require_description: bool = True,
) -> None:
    """Block install/update when the parsed skill has blocking (error) issues."""
    doc = parse_skill_document(normalized, path=target_file)
    issues = validate_skill_document(doc, require_description=require_description)
    if has_errors(issues):
        detail = "；".join(issue.message for issue in issues if issue.level == "error")
        raise SkillInstallError(f"技能校验未通过：{detail}")


_validate_or_raise = validate_skill_or_raise


def normalize_skill_companions(
    normalized_skill_md: str,
    companions: Sequence[tuple[str, bytes]],
) -> list[tuple[str, bytes]]:
    """Validate companion relative paths, reject duplicates, and enforce total package size."""
    normalized_companions: list[tuple[str, bytes]] = []
    seen_paths: set[str] = set()
    total_bytes = len(normalized_skill_md.encode("utf-8"))
    for rel, payload in companions:
        safe_rel = normalize_companion_rel_path(rel)
        if safe_rel in seen_paths:
            raise SkillInstallError(f"伴生文件路径重复：{safe_rel}")
        seen_paths.add(safe_rel)
        total_bytes += len(payload)
        assert_package_size(total_bytes)
        normalized_companions.append((safe_rel, payload))
    return normalized_companions


def stage_and_replace_skill_package(
    *,
    skill_id: str,
    normalized_skill_md: str,
    companions: Sequence[tuple[str, bytes]],
    target_dir: Path,
    staging_parent: Path,
    overwrite: bool,
    lock_key: str,
    expected_runtime_digest: str | None = None,
    revision_path: Path | None = None,
    previous_active: Path | None = None,
) -> SkillPackageWriteResult:
    """Stage ``SKILL.md`` + companions in a temp dir and atomically swap into *target_dir*."""
    staging_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{skill_id}-", dir=staging_parent) as temp_dir:
        source = Path(temp_dir) / skill_id
        source.mkdir()
        (source / "SKILL.md").write_text(normalized_skill_md, encoding="utf-8")
        for rel, payload in companions:
            dest = source / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
        return atomic_replace_skill_package(
            source,
            target_dir,
            overwrite=overwrite,
            expected_runtime_digest=expected_runtime_digest,
            revision_path=revision_path,
            staging_dir=staging_parent,
            lock_key=lock_key,
            previous_active=previous_active,
        )


def user_skill_root(storage_root: str, user_id: str) -> Path:
    return workspace_root(storage_root, user_scope(user_id)) / "skills"


def _safe_skill_id(value: str) -> str:
    return normalize_skill_id(value)


def resolve_archive_skill_md(entry_names: list[str]) -> str:
    """Pick the top-level ``SKILL.md`` entry from a skill archive listing.

    Only archive root (``SKILL.md``) or a single top-level folder
    (``<skill>/SKILL.md``) is treated as the skill entry point. Nested
    ``SKILL.md`` files inside subdirectories (for example
    ``<skill>/notes/SKILL.md``) are kept as companion documents rather than
    competing skill roots. Ambiguity at the top level (zero or multiple
    top-level ``SKILL.md`` entries) is rejected.
    """
    root_matches = [name for name in entry_names if name == "SKILL.md"]
    if root_matches:
        return root_matches[0]
    top_dir_matches = [
        name
        for name in entry_names
        if name.count("/") == 1 and name.rsplit("/", 1)[-1] == "SKILL.md"
    ]
    if not top_dir_matches:
        raise SkillInstallError("压缩包根目录（或顶层技能目录）缺少 SKILL.md")
    if len(top_dir_matches) > 1:
        raise SkillInstallError(
            f"压缩包必须恰好包含一个 SKILL.md，当前找到 {len(top_dir_matches)} 个"
        )
    return top_dir_matches[0]


def clear_skill_workspace(skill_dir: Path) -> None:
    """Remove live skill files except ``versions/`` (keeps history snapshots)."""
    if not skill_dir.is_dir():
        return
    for child in skill_dir.iterdir():
        if child.name == "versions":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def clear_skill_companions(skill_dir: Path) -> None:
    """Remove live companions; keep ``SKILL.md`` and ``versions/``.

    Used when a zip overwrite replaces the whole package. Plain text / ``.md``
    overwrite only rewrites ``SKILL.md``.
    """
    if not skill_dir.is_dir():
        return
    for child in skill_dir.iterdir():
        if child.name in {"SKILL.md", "versions"}:
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def platform_skill_revisions_root(storage_root: str) -> Path:
    """Full-package platform revision archives: ``{skills_root}/revisions``."""
    return skill_revisions_root(storage_root)


@dataclass(frozen=True, slots=True)
class PlatformSkillInstallResult:
    skill: SkillDocument
    write_result: SkillPackageWriteResult
    revision_id: str | None
    unchanged: bool = False


def extract_skill_frontmatter_identity(content: str) -> tuple[str | None, str]:
    """Extract ``(raw_id, readable_name)`` from SKILL.md content without mutating it."""
    text = (content or "").strip()
    if not text:
        raise SkillInstallError("技能内容为空")
    try:
        frontmatter, _body = _split_frontmatter(
            text if text.startswith("---") else f"---\n---\n{text}"
        )
    except yaml.YAMLError as exc:
        raise SkillInstallError(f"技能 frontmatter YAML 格式无效：{exc}") from exc
    raw_id = str(frontmatter.get("id") or "").strip() or None
    name = str(frontmatter.get("name") or raw_id or "").strip()
    if not name and not raw_id:
        raise SkillInstallError("技能 frontmatter 必须包含 `name` 或 `id`")
    return raw_id, name


def _parse_install_payload(
    content: str,
    *,
    target_skill_id: str | None = None,
    auto_generate_id: bool = False,
) -> tuple[str, str]:
    """Return ``(skill_id, normalized_text)`` after basic validation."""
    text = content.strip()
    if not text:
        raise SkillInstallError("技能内容为空")
    assert_package_size(len(text.encode("utf-8")))
    try:
        frontmatter, body = _split_frontmatter(
            text if text.startswith("---") else f"---\n---\n{text}"
        )
    except yaml.YAMLError as exc:
        raise SkillInstallError(f"技能 frontmatter YAML 格式无效：{exc}") from exc
    if not body.strip():
        raise SkillInstallError("技能正文为空")
    raw_id = str(frontmatter.get("id") or "").strip()
    raw_name = str(frontmatter.get("name") or "").strip()
    if not raw_id and not raw_name:
        raise SkillInstallError("技能 frontmatter 必须包含 `name` 或 `id`")

    if target_skill_id is not None:
        skill_id = target_skill_id.strip()
        if not is_valid_skill_id(skill_id):
            raise SkillInstallError(f"无效的技能 ID：{target_skill_id}")
    elif auto_generate_id:
        skill_id = generate_skill_id()
    elif raw_id:
        skill_id = _safe_skill_id(raw_id)
        if not skill_id or not is_valid_skill_id(skill_id):
            raise SkillInstallError("无效的技能 ID")
    else:
        # Compatible with agentskills.io packs (name only, including non-ASCII Chinese names).
        skill_id = generate_skill_id()
    return skill_id, _ensure_id_frontmatter(text, skill_id)


def _write_skill_package(
    target_dir: Path,
    normalized: str,
    *,
    overwrite: bool,
    bump_on_overwrite: bool,
) -> SkillDocument:
    target_file = target_dir / "SKILL.md"
    existing = target_file.exists()
    skill_id = target_dir.name
    if existing and not overwrite:
        raise SkillInstallError(f"技能已存在：{skill_id}（勾选覆盖可重新安装）")
    if existing and overwrite and bump_on_overwrite:
        from core.skills.sync import valid_semver_core, version_from_skill_text
        from core.skills.versioning import (
            SkillVersionError,
            bump_version,
            parse_semver,
            set_frontmatter_fields,
        )

        current = load_skill_file(target_file)
        current_raw = target_file.read_text(encoding="utf-8", errors="replace")
        current_cmp = set_frontmatter_fields(
            _ensure_id_frontmatter(current_raw.strip(), skill_id),
            {"id": skill_id, "version": current.version},
        )
        incoming_cmp = set_frontmatter_fields(
            normalized,
            {"id": skill_id, "version": current.version},
        )
        if current_cmp == incoming_cmp:
            return current
        try:
            bumped = bump_version(current.version, "patch")
        except SkillVersionError:
            bumped = bump_version(DEFAULT_SKILL_VERSION, "patch")
        uploaded_core = valid_semver_core(version_from_skill_text(normalized))
        if uploaded_core is not None and parse_semver(uploaded_core) > parse_semver(bumped):
            new_version = uploaded_core
        else:
            new_version = bumped
        normalized = set_frontmatter_fields(normalized, {"version": new_version})
    _validate_or_raise(normalized, target_file)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_file.write_text(normalized, encoding="utf-8")
    return load_skill_file(target_file)


def install_skill_from_text(
    storage_root: str,
    user_id: str,
    content: str,
    *,
    overwrite: bool = False,
    target_skill_id: str | None = None,
    auto_generate_id: bool = False,
) -> SkillDocument:
    """Validate a SKILL.md payload and write it to the user's private skill root.

    Overwrite replaces ``SKILL.md`` (and bumps patch) but keeps ``scripts/``,
    ``references/``, ``assets/`` and other companions. Zip install overwrite
    clears companions separately before extracting the new archive.
    """
    skill_id, normalized = _parse_install_payload(
        content,
        target_skill_id=target_skill_id,
        auto_generate_id=auto_generate_id,
    )
    target_dir = user_skill_root(storage_root, user_id) / skill_id
    if overwrite and target_dir.is_dir():
        assert_package_size(
            _dir_package_bytes(target_dir, exclude_rel="SKILL.md") + len(normalized.encode("utf-8"))
        )
    skill = _write_skill_package(
        target_dir, normalized, overwrite=overwrite, bump_on_overwrite=True
    )
    # 用户层技能留版本快照：versions/<v>/SKILL.md。
    from core.skills.versioning import snapshot_user_skill

    snapshot_user_skill(storage_root, user_id, skill_id)
    return skill


def _platform_target_dir(
    storage_root: str,
    skill_id: str,
    existing_dir: Path | None,
) -> Path:
    """Keep disabled platform skills inside ``platform-disabled/`` on overwrite."""
    if existing_dir is not None:
        disabled_root = platform_disabled_skills_root(storage_root).resolve()
        if existing_dir.resolve().parent == disabled_root:
            return platform_disabled_skills_root(storage_root) / skill_id
    return platform_skills_root(storage_root) / skill_id


def install_platform_skill_package(
    storage_root: str,
    content: str,
    *,
    companions: list[tuple[str, bytes]],
    overwrite: bool = False,
    expected_runtime_digest: str | None = None,
    target_skill_id: str | None = None,
    auto_generate_id: bool = False,
    skip_if_unchanged: bool = False,
) -> PlatformSkillInstallResult:
    """Validate and atomically install one complete platform skill package."""
    from core.skills.package_digest import (
        build_package_manifest,
        build_package_manifest_from_bytes,
    )

    skill_id, normalized = _parse_install_payload(
        content,
        target_skill_id=target_skill_id,
        auto_generate_id=auto_generate_id,
    )
    existing_dir = locate_platform_skill_dir(storage_root, skill_id, include_disabled=True)
    existing = existing_dir is not None
    if existing and not overwrite:
        raise SkillInstallError(f"技能已存在：{skill_id}（勾选覆盖可重新安装）")

    normalized_companions = normalize_skill_companions(normalized, companions)
    staging_parent = skills_tmp_root(storage_root)

    # Detect byte-identical overwrite BEFORE bumping version so repeated uploads do not
    # churn version numbers or create redundant revision snapshots.
    if existing and existing_dir is not None and overwrite:
        from core.skills.sync import (
            resolve_platform_publish_version,
            valid_semver_core,
            version_from_skill_text,
        )
        from core.skills.versioning import parse_semver, set_frontmatter_fields

        current = load_skill_file(existing_dir / "SKILL.md")
        uploaded_ver = version_from_skill_text(normalized)
        uploaded_core = valid_semver_core(uploaded_ver)
        current_ver = valid_semver_core(current.version) or DEFAULT_SKILL_VERSION
        if skip_if_unchanged and (
            uploaded_core is None or parse_semver(uploaded_core) <= parse_semver(current_ver)
        ):
            compare_text = (
                set_frontmatter_fields(normalized, {"version": current.version})
                if uploaded_ver != current.version
                else normalized
            )
            try:
                cur_manifest = build_package_manifest(existing_dir)
            except SkillPackageDigestError:
                cur_manifest = None
            try:
                cmp_manifest = build_package_manifest_from_bytes(
                    [("SKILL.md", compare_text.encode("utf-8")), *normalized_companions]
                )
            except SkillPackageDigestError as exc:
                raise SkillInstallError(str(exc)) from exc
            if (
                cur_manifest is not None
                and cur_manifest.package_digest == cmp_manifest.package_digest
            ):
                return PlatformSkillInstallResult(
                    skill=current,
                    write_result=SkillPackageWriteResult(
                        previous_manifest=cur_manifest,
                        active_manifest=cur_manifest,
                        revision_path=None,
                    ),
                    revision_id=None,
                    unchanged=True,
                )
        new_version = resolve_platform_publish_version(uploaded_ver, current.version)
        normalized = set_frontmatter_fields(normalized, {"version": new_version})

    target_dir = _platform_target_dir(storage_root, skill_id, existing_dir)
    _validate_or_raise(normalized, target_dir / "SKILL.md")

    revision_id = uuid4().hex if existing else None
    revision_path = (
        platform_skill_revisions_root(storage_root) / skill_id / f"{revision_id}.zip"
        if revision_id is not None
        else None
    )
    write_result = stage_and_replace_skill_package(
        skill_id=skill_id,
        normalized_skill_md=normalized,
        companions=normalized_companions,
        target_dir=target_dir,
        staging_parent=staging_parent,
        overwrite=overwrite,
        expected_runtime_digest=expected_runtime_digest,
        revision_path=revision_path,
        lock_key=platform_skill_lock_key(storage_root, skill_id),
        previous_active=existing_dir,
    )
    return PlatformSkillInstallResult(
        skill=load_skill_file(target_dir / "SKILL.md"),
        write_result=write_result,
        revision_id=revision_id if write_result.revision_path is not None else None,
        unchanged=False,
    )


def replace_platform_skill_content(
    storage_root: str,
    skill_id: str,
    content: str,
    *,
    expected_runtime_digest: str | None = None,
) -> PlatformSkillInstallResult:
    """Atomically replace SKILL.md while preserving the active package companions."""
    if not is_valid_skill_id(skill_id):
        raise SkillInstallError(f"无效的技能 ID：{skill_id}")
    existing_dir = locate_platform_skill_dir(storage_root, skill_id, include_disabled=True)
    if existing_dir is None:
        raise SkillInstallError(f"平台技能不存在：{skill_id}")
    text = content.strip()
    assert_package_size(
        _dir_package_bytes(existing_dir, exclude_rel="SKILL.md") + len(text.encode("utf-8"))
    )
    normalized = _ensure_id_frontmatter(text, skill_id)
    target_dir = _platform_target_dir(storage_root, skill_id, existing_dir)
    target_file = target_dir / "SKILL.md"
    _validate_or_raise(
        normalized,
        target_file,
        require_description=False,
    )

    staging_parent = skills_tmp_root(storage_root)
    staging_parent.mkdir(parents=True, exist_ok=True)
    revision_id = uuid4().hex
    revision_path = platform_skill_revisions_root(storage_root) / skill_id / f"{revision_id}.zip"
    with tempfile.TemporaryDirectory(prefix=f"{skill_id}-", dir=staging_parent) as temp_dir:
        source = Path(temp_dir) / skill_id
        source.mkdir()
        (source / "SKILL.md").write_text(normalized, encoding="utf-8")
        for canonical_path, active_file in iter_package_files(existing_dir):
            if canonical_path == "SKILL.md":
                continue
            companion = source / canonical_path
            companion.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(active_file, companion)
        write_result = atomic_replace_skill_package(
            source,
            target_dir,
            expected_runtime_digest=expected_runtime_digest,
            revision_path=revision_path,
            staging_dir=staging_parent,
            lock_key=platform_skill_lock_key(storage_root, skill_id),
            previous_active=existing_dir,
        )
    return PlatformSkillInstallResult(
        skill=load_skill_file(target_file),
        write_result=write_result,
        revision_id=revision_id,
    )


def _ensure_id_frontmatter(text: str, skill_id: str) -> str:
    """Ensure frontmatter ``id`` equals *skill_id* while preserving readable ``name``."""
    from core.skills.versioning import set_frontmatter_fields

    if not text.startswith("---"):
        return set_frontmatter_fields(
            f"---\nname: {skill_id}\n---\n\n{text}",
            {"id": skill_id},
        )
    try:
        frontmatter, _body = _split_frontmatter(text)
    except yaml.YAMLError as exc:
        raise SkillInstallError(f"技能 frontmatter YAML 格式无效：{exc}") from exc
    raw_id = str(frontmatter.get("id") or "").strip()
    raw_name = str(frontmatter.get("name") or "").strip()
    updates: dict[str, object] = {}
    if not raw_name and raw_id and raw_id != skill_id:
        # Preserve original readable id as name before replacing id with sk_<12>.
        updates["name"] = raw_id
    if raw_id != skill_id:
        updates["id"] = skill_id
    if not updates:
        return text
    return set_frontmatter_fields(text, updates)


# -- delete -------------------------------------------------------------------


def delete_user_skill(
    storage_root: str,
    user_id: str,
    skill_id: str,
) -> None:
    """Remove a user-layer skill directory (including version snapshots)."""
    if not is_valid_skill_id(skill_id):
        raise SkillInstallError(f"无效的技能 ID：{skill_id}")
    from core.skills.versioning import user_skill_dir

    skill_dir = user_skill_dir(storage_root, user_id, skill_id)
    if not skill_dir.exists():
        raise SkillInstallError(f"skill not found: {skill_id}")
    shutil.rmtree(skill_dir)
