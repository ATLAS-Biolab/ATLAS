"""Skill versioning, snapshots, SkillRef resolution and forking.

- 用户层技能每次写入都在 `versions/<v>/SKILL.md` 留快照，根 `SKILL.md` 为 latest；
  平台层（运行时 ``skills/platform/``）依赖平台修订归档，不重复写个人快照。
- `SkillRef`（`id@constraint`）在 run 开始时解析并锁定版本，单次执行内不漂移。
- Fork：复制 public 技能包（SKILL.md + scripts/references/assets）到用户层，
  `id`/`name` 加 `-copy`，并写 `forked_from: public/<id>@<version>`。平台原包仍
  可加载；个人副本是独立 skill_id，不再同 id 覆盖。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from core.skills.ids import generate_skill_id, with_copy_name_suffix
from core.skills.loader import (
    _split_frontmatter,
    load_skill_file,
    load_skills,
    parse_skill_document,
)
from core.skills.models import (
    DEFAULT_SKILL_VERSION,
    SkillDocument,
    SkillSummary,
)
from core.tools.paths import user_scope, workspace_root

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class SkillVersionError(ValueError):
    pass


# -- semver ---------------------------------------------------------------------


def parse_semver(version: str) -> tuple[int, int, int]:
    match = _SEMVER_RE.match(str(version or "").strip())
    if not match:
        raise SkillVersionError(f"invalid semver: {version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def bump_version(version: str, part: str = "patch") -> str:
    major, minor, patch = parse_semver(version)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


# -- 用户层快照 -------------------------------------------------------------------


def user_skill_dir(storage_root: str, user_id: str, skill_id: str) -> Path:
    return workspace_root(storage_root, user_scope(user_id)) / "skills" / skill_id


def snapshot_user_skill(storage_root: str, user_id: str, skill_id: str) -> Path | None:
    """Snapshot the current root SKILL.md into `versions/<v>/SKILL.md` (idempotent)."""
    root_file = user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md"
    if not root_file.is_file():
        return None
    skill = load_skill_file(root_file)
    snapshot = root_file.parent / "versions" / skill.version / "SKILL.md"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(root_file.read_text(encoding="utf-8"), encoding="utf-8")
    return snapshot


def write_user_skill(storage_root: str, user_id: str, skill_id: str, text: str) -> SkillDocument:
    """Write a user-layer SKILL.md (latest) and record its version snapshot."""
    target = user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md"
    candidate = parse_skill_document(text, path=target)
    if candidate.visibility != "public":
        from core.skills.install import SkillInstallError

        raise SkillInstallError("visibility must be 'public'")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    snapshot_user_skill(storage_root, user_id, skill_id)
    return load_skill_file(target)


def list_user_skill_versions(storage_root: str, user_id: str, skill_id: str) -> list[str]:
    versions_dir = user_skill_dir(storage_root, user_id, skill_id) / "versions"
    if not versions_dir.is_dir():
        return []
    found: list[tuple[tuple[int, int, int], str]] = []
    for child in versions_dir.iterdir():
        if not (child / "SKILL.md").is_file():
            continue
        try:
            found.append((parse_semver(child.name), child.name))
        except SkillVersionError:
            continue
    return [name for _, name in sorted(found)]


def _assert_safe_version(version: str) -> str:
    text = str(version or "").strip()
    if not text or "/" in text or "\\" in text or ".." in text:
        raise SkillVersionError(f"invalid version: {version!r}")
    parse_semver(text)  # reject non-semver labels used as path segments
    return text


def read_user_skill_version(
    storage_root: str,
    user_id: str,
    skill_id: str,
    version: str,
) -> tuple[str, SkillDocument]:
    """Return ``(raw_text, parsed)`` for a user-layer snapshot version."""
    safe_version = _assert_safe_version(version)
    path = user_skill_dir(storage_root, user_id, skill_id) / "versions" / safe_version / "SKILL.md"
    if not path.is_file():
        raise SkillVersionError(f"version not found: {safe_version}")
    text = path.read_text(encoding="utf-8")
    return text, load_skill_file(path)


@dataclass(frozen=True)
class UserSkillVersionView:
    skill_id: str
    version: str
    current_version: str
    is_current: bool
    content: str
    body: str
    name: str
    description: str
    diff_vs_current: str


def get_user_skill_version_view(
    storage_root: str,
    user_id: str,
    skill_id: str,
    version: str,
) -> UserSkillVersionView:
    """Load a snapshot and unified-diff it against the current user SKILL.md."""
    current_path = user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md"
    if not current_path.is_file():
        raise SkillVersionError(f"user skill not found: {skill_id}")
    current = load_skill_file(current_path)
    content, snapshot = read_user_skill_version(storage_root, user_id, skill_id, version)
    current_text = current_path.read_text(encoding="utf-8")
    is_current = snapshot.version == current.version and content == current_text
    diff = ""
    if not is_current:
        diff = "".join(
            difflib.unified_diff(
                content.splitlines(keepends=True),
                current_text.splitlines(keepends=True),
                fromfile=f"user/{skill_id}@{snapshot.version}",
                tofile=f"user/{skill_id}@{current.version} (current)",
            )
        )
    return UserSkillVersionView(
        skill_id=skill_id,
        version=snapshot.version,
        current_version=current.version,
        is_current=is_current,
        content=content,
        body=snapshot.body,
        name=snapshot.name,
        description=snapshot.description,
        diff_vs_current=diff,
    )


# -- Fork ------------------------------------------------------------------------


def parse_forked_from(value: str | None) -> tuple[str, str, str] | None:
    """Parse ``public|platform|community[/|:]<id>@<ver>`` into ``(layer, id, ver)``."""
    text = str(value or "").strip()
    if "@" not in text:
        return None
    if "/" in text:
        layer, rest = text.split("/", 1)
    elif ":" in text:
        layer, rest = text.split(":", 1)
    else:
        return None
    if layer == "platform":
        layer = "public"
    if layer not in {"public", "community"} or "@" not in rest:
        return None
    origin_id, version = rest.rsplit("@", 1)
    origin_id = origin_id.strip()
    version = version.strip()
    if not origin_id or not version:
        return None
    return layer, origin_id, version


def find_user_fork_id(
    storage_root: str, user_id: str, origin_layer: str, origin_id: str
) -> str | None:
    """Return the user-layer skill_id that was copied from *origin_id*, if any."""
    from core.skills.loader import load_skill_file
    from core.skills.validator import SkillValidationError

    normalized_layer = "public" if origin_layer == "platform" else origin_layer
    skills_dir = user_skill_dir(storage_root, user_id, "_").parent
    if not skills_dir.is_dir():
        return None
    for skill_dir in sorted(skills_dir.iterdir()):
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            continue
        try:
            skill = load_skill_file(skill_file)
        except (OSError, UnicodeError, SkillValidationError, ValueError):
            continue
        parsed = parse_forked_from(skill.forked_from)
        if parsed is not None and parsed[0] == normalized_layer and parsed[1] == origin_id:
            return skill.skill_id
    return None


def resolve_user_skill_id(storage_root: str, user_id: str, skill_id: str) -> str | None:
    """Resolve a user-layer path: exact id, else a fork of that id."""
    if (user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md").is_file():
        return skill_id
    return find_user_fork_id(storage_root, user_id, "public", skill_id) or find_user_fork_id(
        storage_root, user_id, "community", skill_id
    )


def _user_existing_names(
    storage_root: str, user_id: str, *, exclude_skill_id: str | None = None
) -> set[str]:
    from core.skills.loader import load_skill_summary

    skills_dir = user_skill_dir(storage_root, user_id, "_").parent
    if not skills_dir.is_dir():
        return set()
    names: set[str] = set()
    for skill_file in skills_dir.glob("*/SKILL.md"):
        if exclude_skill_id and skill_file.parent.name == exclude_skill_id:
            continue
        try:
            summary = load_skill_summary(skill_file)
        except Exception:  # noqa: BLE001
            continue
        if summary.name.strip():
            names.add(summary.name.strip().lower())
    return names


def allocate_copy_skill_id(
    storage_root: str, user_id: str, origin_layer: str, origin_id: str
) -> str:
    """Reuse an existing copy of this origin, else mint a fresh immutable ``sk_<12>`` id."""
    existing = find_user_fork_id(storage_root, user_id, origin_layer, origin_id)
    if existing:
        return existing
    for _ in range(32):
        candidate = generate_skill_id()
        if not (user_skill_dir(storage_root, user_id, candidate) / "SKILL.md").is_file():
            return candidate
    raise SkillVersionError(f"could not allocate copy id for {origin_id}")


def _allocate_fork_display_name(
    storage_root: str,
    user_id: str,
    origin_name: str,
    *,
    dest_id: str,
) -> str:
    """Keep the readable *origin_name* when unique in user's library, else append suffix."""
    base = (origin_name or "").strip() or "skill"
    taken = _user_existing_names(storage_root, user_id, exclude_skill_id=dest_id)
    if base.lower() not in taken:
        return base
    for n in range(1, 100):
        candidate = with_copy_name_suffix(base, n=n)
        if candidate.lower() not in taken:
            return candidate
    return with_copy_name_suffix(base, n=100)


def write_user_fork(
    storage_root: str,
    user_id: str,
    *,
    origin_layer: str,
    origin_id: str,
    origin_name: str,
    origin_version: str,
    source_text: str,
    source_dir: Path,
) -> SkillDocument:
    """Write a user-layer fork with an immutable ``sk_...`` id and ``forked_from`` provenance."""
    from core.skills.install import clear_skill_workspace, copy_skill_companions
    from core.skills.package_write import ensure_sandbox_readable_tree

    dest_id = allocate_copy_skill_id(storage_root, user_id, origin_layer, origin_id)
    dest_dir = user_skill_dir(storage_root, user_id, dest_id)
    if dest_dir.is_dir():
        clear_skill_workspace(dest_dir)
    display_name = _allocate_fork_display_name(
        storage_root,
        user_id,
        origin_name,
        dest_id=dest_id,
    )
    text = set_frontmatter_fields(
        source_text,
        {
            "id": dest_id,
            "name": display_name,
            "forked_from": f"{origin_layer}/{origin_id}@{origin_version}",
        },
    )
    skill = write_user_skill(storage_root, user_id, dest_id, text)
    copy_skill_companions(source_dir, dest_dir)
    ensure_sandbox_readable_tree(dest_dir)
    return skill


def iter_platform_forks(storage_root: str) -> list[tuple[str, str]]:
    """Return ``(origin_skill_id, user_id)`` for user-layer forks of platform Skills."""
    from core.skills.loader import load_skill_file
    from core.skills.validator import SkillValidationError
    from core.tools.paths import storage_base

    users_root = storage_base(storage_root) / "users"
    if not users_root.is_dir():
        return []
    found: list[tuple[str, str]] = []
    for user_dir in users_root.iterdir():
        if not user_dir.is_dir():
            continue
        skills_dir = user_dir / "skills"
        if not skills_dir.is_dir():
            continue
        for skill_dir in skills_dir.iterdir():
            skill_file = skill_dir / "SKILL.md"
            if not skill_file.is_file():
                continue
            try:
                skill = load_skill_file(skill_file)
            except (OSError, UnicodeError, SkillValidationError, ValueError):
                continue
            parsed = parse_forked_from(skill.forked_from)
            if parsed is None or parsed[0] != "public":
                continue
            found.append((parsed[1], user_dir.name))
    return found


def _platform_skill(
    storage_root: str, skill_id: str, *, include_disabled: bool = False
) -> SkillSummary | None:
    """Public-layer skill only（storage / bundled public；不含 user 层覆盖）。"""
    for skill in load_skills(storage_root, include_disabled=include_disabled):
        if skill.skill_id == skill_id:
            return skill
    return None


def fork_skill_to_user(
    storage_root: str,
    user_id: str,
    skill_id: str,
    *,
    include_disabled: bool = False,
) -> SkillDocument:
    """Copy a platform skill package into the user layer with `forked_from` provenance."""
    upstream = _platform_skill(storage_root, skill_id, include_disabled=include_disabled)
    if upstream is None:
        raise SkillVersionError(f"platform skill not found: {skill_id}")
    return write_user_fork(
        storage_root,
        user_id,
        origin_layer="public",
        origin_id=skill_id,
        origin_name=upstream.name,
        origin_version=upstream.version,
        source_text=upstream.path.read_text(encoding="utf-8"),
        source_dir=upstream.path.parent,
    )


@dataclass(frozen=True)
class ForkStatus:
    skill_id: str
    forked_from_version: str | None
    upstream_version: str | None
    behind: bool
    diff: str


def fork_status(storage_root: str, user_id: str, skill_id: str) -> ForkStatus:
    """Report whether the user fork lags the platform upstream, with a diff."""
    fork_id = resolve_user_skill_id(storage_root, user_id, skill_id)
    if fork_id is None:
        raise SkillVersionError(f"user fork not found: {skill_id}")
    fork_file = user_skill_dir(storage_root, user_id, fork_id) / "SKILL.md"
    fork = load_skill_file(fork_file)
    parsed = parse_forked_from(fork.forked_from)
    forked_version = parsed[2] if parsed else None
    upstream_id = parsed[1] if parsed and parsed[0] == "public" else skill_id
    upstream = _platform_skill(storage_root, upstream_id)
    if upstream is None:
        return ForkStatus(fork_id, forked_version, None, behind=False, diff="")
    behind = False
    if forked_version:
        try:
            behind = parse_semver(upstream.version) > parse_semver(forked_version)
        except SkillVersionError:
            behind = upstream.version != forked_version
    diff = ""
    if behind:
        diff = "".join(
            difflib.unified_diff(
                fork_file.read_text(encoding="utf-8").splitlines(keepends=True),
                upstream.path.read_text(encoding="utf-8").splitlines(keepends=True),
                fromfile=f"user/{fork_id}@{fork.version}",
                tofile=f"public/{upstream_id}@{upstream.version}",
            )
        )
    return ForkStatus(fork_id, forked_version, upstream.version, behind=behind, diff=diff)


# -- frontmatter 编辑 --------------------------------------------------------------


def set_frontmatter_fields(text: str, fields: dict[str, Any]) -> str:
    """Round-trip the YAML frontmatter with the given fields set (None → remove)."""
    if text.startswith("---"):
        frontmatter, body = _split_frontmatter(text)
    else:
        frontmatter, body = {}, "\n" + text
    frontmatter = dict(frontmatter)
    for key, value in fields.items():
        if value is None:
            frontmatter.pop(key, None)
        else:
            frontmatter[key] = value
    frontmatter.setdefault("version", DEFAULT_SKILL_VERSION)
    header = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{header}\n---{body if body.startswith(chr(10)) else chr(10) + body}"
