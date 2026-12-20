"""Workspace path resolution for tools."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal


class PathEscapeError(ValueError):
    pass


SHARED_ROOT = "/shared"
DATA_ROOT = "/data"


@dataclass(frozen=True)
class WorkspaceScope:
    """Logical workspace identity.

    ``member`` 是项目内某成员的个人盘（id=``project/user``）；
    ``project`` 只指项目根，供迁移和平台内部元数据使用，不再作为人或 Agent 的工作区。
    """

    kind: Literal["project", "user", "session", "member", "local_root"]
    id: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("workspace scope id is required")
        if self.kind == "session" and "/" not in self.id:
            raise ValueError("session workspace scope id must include user/session")
        if self.kind == "member":
            parts = self.id.split("/")
            if len(parts) != 2 or any(not part or part in {".", ".."} for part in parts):
                raise ValueError("member workspace scope id must be project/user")
        if self.kind == "local_root" and (
            self.id in {".", ".."} or "/" in self.id or "\\" in self.id or "\x00" in self.id
        ):
            raise ValueError("local_root workspace scope id must be a single safe segment")


def user_scope(user_id: str) -> WorkspaceScope:
    return WorkspaceScope(kind="user", id=user_id)


def project_scope(project_id: str) -> WorkspaceScope:
    return WorkspaceScope(kind="project", id=project_id)


def session_scope(user_id: str, session_id: str) -> WorkspaceScope:
    return WorkspaceScope(kind="session", id=f"{user_id}/{session_id}")


def member_scope(project_id: str, user_id: str) -> WorkspaceScope:
    return WorkspaceScope(kind="member", id=f"{project_id}/{user_id}")


def local_root_scope(root_id: str) -> WorkspaceScope:
    """Explicit local directory scope (Desktop / headless local workspaces)."""
    return WorkspaceScope(kind="local_root", id=root_id)


def scope_user_id(scope: WorkspaceScope | None) -> str | None:
    """Account that owns this scope. Member id is ``project/user``; session id is ``user/session``."""
    if scope is None:
        return None
    if scope.kind == "user":
        return scope.id
    if scope.kind == "session":
        user_id, sep, _session_id = scope.id.partition("/")
        return user_id if sep and user_id else None
    if scope.kind == "member":
        _project_id, sep, user_id = scope.id.partition("/")
        return user_id if sep and user_id else None
    return None


def personal_data_dir(storage_root: str, user_id: str) -> Path:
    """``users/<uid>/data`` without creating it. Invalid ids raise ``PathEscapeError``."""
    if not user_id or "/" in user_id or user_id in {".", ".."}:
        raise PathEscapeError(f"invalid user id: {user_id}")
    return storage_base(storage_root) / "users" / user_id / "data"


def data_root(storage_root: str, user_id: str) -> Path:
    """The user's 云盘. Same directory for every session and project of this user."""
    root = personal_data_dir(storage_root, user_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def is_data_virtual_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip()
    return normalized == DATA_ROOT or normalized.startswith(f"{DATA_ROOT}/")


# ``/public/data`` and ``/database`` are not the account disk. A path character
# on either side of ``/data`` does not count, so ``/data;`` and ``/data&&`` do.
_PATH_CHAR = r"A-Za-z0-9_.-"
_DATA_MENTION = re.compile(rf"(?<![{_PATH_CHAR}])/data(?![{_PATH_CHAR}])")


def mentions_personal_data(*parts: object) -> bool:
    """True when a command, script, or workdir names the account disk ``/data``."""
    for part in parts:
        text = str(part or "").replace("\\", "/")
        if not text.strip():
            continue
        if is_data_virtual_path(text.strip()) or _DATA_MENTION.search(text):
            return True
    return False


def quota_scope(
    scope: WorkspaceScope,
    path: str,
    *,
    user_id: str | None = None,
) -> WorkspaceScope:
    """Quota row for a write. ``/data`` counts against the account row, not the workspace."""
    if is_data_virtual_path(path):
        owner = user_id or scope_user_id(scope)
        if owner:
            return user_scope(owner)
    return scope


def scope_project_id(scope: WorkspaceScope | None) -> str | None:
    """Project a scope belongs to (member disk or legacy project root)."""
    if scope is None:
        return None
    if scope.kind == "member":
        return scope.id.split("/", 1)[0]
    if scope.kind == "project":
        return scope.id
    return None


def conversation_scope(*, user_id: str, session_id: str) -> WorkspaceScope:
    """Todo / artifact / job indexes stay per chat session (even inside a project)."""
    return session_scope(user_id, session_id)


def storage_base(storage_root: str) -> Path:
    root = Path(storage_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def public_root(storage_root: str) -> Path:
    root = storage_base(storage_root) / "public"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _validate_id_segment(value: str, label: str) -> str:
    if not value or "/" in value or "\\" in value or "\x00" in value or value in {".", ".."}:
        raise PathEscapeError(f"invalid {label}: {value}")
    return value


def _ensure_no_symlink_path(base: Path, *parts: str) -> Path:
    """Return ``base / parts...`` while rejecting any symlink along traversed components."""
    resolved_base = base.resolve()
    current = resolved_base
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise PathEscapeError(f"workspace path component cannot be a symlink: {part}")
    resolved = current.resolve()
    if resolved != current:
        raise PathEscapeError(f"workspace path resolved outside expected location: {current.name}")
    return current


def session_root(storage_root: str, scope: WorkspaceScope) -> Path:
    """``users/<uid>/sessions/<sid>``：会话级元数据根（.hpc/.todos/.artifacts，永不挂入沙箱）。"""
    if scope.kind != "session":
        raise ValueError("session root requires a session scope")
    user_id, session_id = scope.id.split("/", 1)
    _validate_id_segment(user_id, "session user id")
    _validate_id_segment(session_id, "session id")
    return _ensure_no_symlink_path(
        storage_base(storage_root), "users", user_id, "sessions", session_id
    )


def metadata_root(storage_root: str, scope: WorkspaceScope) -> Path:
    """Platform-internal metadata root (`.hpc`/`.todos`/`.artifacts`) outside sandbox `/workspace`."""
    if scope.kind == "session":
        root = session_root(storage_root, scope)
        root.mkdir(parents=True, exist_ok=True)
        return root
    if scope.kind == "member":
        root = member_root(storage_root, scope)
        root.mkdir(parents=True, exist_ok=True)
        return root
    return workspace_root(storage_root, scope)


def member_root(storage_root: str, scope: WorkspaceScope) -> Path:
    """``projects/<pid>/members/<uid>``：成员在项目内的全部数据，退出时整体删除。"""
    if scope.kind != "member":
        raise ValueError("member root requires a member scope")
    project_id, user_id = scope.id.split("/")
    _validate_id_segment(project_id, "member project id")
    _validate_id_segment(user_id, "member user id")
    return _ensure_no_symlink_path(
        storage_base(storage_root), "projects", project_id, "members", user_id
    )


def shared_root(storage_root: str, project_id: str) -> Path:
    if not project_id or "/" in project_id or project_id in {".", ".."}:
        raise PathEscapeError(f"invalid project id: {project_id}")
    root = storage_base(storage_root) / "projects" / project_id / "shared" / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    return root


def workspace_root(storage_root: str, scope: WorkspaceScope) -> Path:
    if scope.kind == "local_root":
        raise PathEscapeError(
            f"local_root workspace {scope.id!r} requires a LocalDirectoryWorkspaceResolver"
        )
    base = storage_base(storage_root)
    if scope.kind == "member":
        root = _ensure_no_symlink_path(member_root(storage_root, scope), "workspace")
    elif scope.kind == "project":
        _validate_id_segment(scope.id, "project id")
        root = _ensure_no_symlink_path(base, "projects", scope.id)
    elif scope.kind == "session":
        # 数据面工作区下沉到 workspace/ 子目录，与会话级控制面元数据（.hpc/.todos/.artifacts）物理隔离。
        root = _ensure_no_symlink_path(session_root(storage_root, scope), "workspace")
    else:
        _validate_id_segment(scope.id, "user id")
        root = _ensure_no_symlink_path(base, "users", scope.id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def normalize_workspace_path(
    storage_root: str,
    scope: WorkspaceScope,
    path: str,
    *,
    user_id: str | None = None,
) -> str:
    """Normalize API paths to ``/workspace``, ``/data``, ``/shared``, ``/public``, or ``/skills``.

    Accepts canonical virtual paths, relative paths, and host absolute paths
    that resolve inside the scoped workspace, the account data disk, the project
    shared root, public root, or skill mounts. ``/shared`` exists only for
    project member scopes.
    """
    normalized = str(path or "").replace("\\", "/").strip()
    if not normalized:
        raise PathEscapeError("path is required")
    from core.skills.mounts import is_skills_virtual_path, validate_skills_virtual_path

    if is_skills_virtual_path(normalized):
        return validate_skills_virtual_path(normalized)
    if _is_virtual_root(normalized, SHARED_ROOT):
        if scope.kind != "member":
            raise PathEscapeError(f"/shared is only available inside a project: {path}")
        return normalized
    if is_data_virtual_path(normalized):
        parts = [part for part in normalized.split("/") if part]
        if ".." in parts or "." in parts:
            raise PathEscapeError(f"path escapes personal data: {path}")
        return "/" + "/".join(parts)
    if _is_virtual_root(normalized, "/workspace") or _is_virtual_root(normalized, "/public"):
        return normalized
    if normalized.startswith("/"):
        from core.skills.mounts import is_internal_platform_skill_target
        from core.skills.paths import (
            agent_skills_root,
            community_skills_root,
            platform_skills_root,
        )

        try:
            resolved = Path(normalized).expanduser().resolve()
        except OSError as exc:
            raise PathEscapeError(f"invalid path: {path}") from exc
        if is_internal_platform_skill_target(storage_root, resolved):
            raise PathEscapeError(f"skill path is not available: {path}")
        roots: list[tuple[Path, str]] = [
            (platform_skills_root(storage_root).resolve(), "/skills/platform"),
            (community_skills_root(storage_root).resolve(), "/skills/community"),
            (agent_skills_root(storage_root).resolve(), "/skills/agents"),
            (workspace_root(storage_root, scope).resolve(), "/workspace"),
        ]
        owner = user_id or scope_user_id(scope)
        if owner:
            user_skills = (storage_base(storage_root) / "users" / owner / "skills").resolve()
            roots.insert(0, (user_skills, "/skills/user"))
            roots.insert(0, (personal_data_dir(storage_root, owner).resolve(), DATA_ROOT))
        if scope.kind == "member":
            project_id = scope_project_id(scope) or ""
            roots.append((shared_root(storage_root, project_id).resolve(), SHARED_ROOT))
        roots.append((public_root(storage_root).resolve(), "/public"))
        for root, virtual in roots:
            if resolved == root or root in resolved.parents:
                rel = resolved.relative_to(root)
                suffix = "" if not str(rel) or str(rel) == "." else f"/{rel.as_posix()}"
                return f"{virtual}{suffix}"
        raise PathEscapeError(f"path must be under /workspace, /data, /public, or /skills: {path}")
    return f"/workspace/{normalized.removeprefix('/')}"


def _is_virtual_root(path: str, root: str) -> bool:
    return path == root or path.startswith(f"{root}/")


def resolve_workspace_path(
    storage_root: str,
    scope: WorkspaceScope,
    path: str,
    *,
    user_id: str | None = None,
    allowed_plugin_ids: Collection[str] | None = None,
    skill_scope: object | None = None,
) -> Path:
    from core.skills.mounts import (
        is_internal_platform_skill_target,
        is_skills_virtual_path,
        owner_user_id,
        resolve_skills_virtual_path,
    )

    normalized = normalize_workspace_path(storage_root, scope, path, user_id=user_id)
    if is_skills_virtual_path(normalized):
        return resolve_skills_virtual_path(
            storage_root,
            normalized,
            user_id=owner_user_id(scope, user_id=user_id),
            allowed_plugin_ids=allowed_plugin_ids,
            skill_scope=skill_scope,  # type: ignore[arg-type]
        )
    if normalized.startswith("/workspace/"):
        base = workspace_root(storage_root, scope)
        rel = normalized.removeprefix("/workspace/")
    elif normalized == "/workspace":
        base = workspace_root(storage_root, scope)
        rel = ""
    elif normalized.startswith("/public/"):
        base = public_root(storage_root)
        rel = normalized.removeprefix("/public/")
    elif normalized == "/public":
        base = public_root(storage_root)
        rel = ""
    elif _is_virtual_root(normalized, DATA_ROOT):
        owner = user_id or scope_user_id(scope)
        if not owner:
            raise PathEscapeError(f"personal data path requires a user: {path}")
        base = data_root(storage_root, owner)
        rel = normalized.removeprefix(DATA_ROOT).lstrip("/")
    elif _is_virtual_root(normalized, SHARED_ROOT):
        base = shared_root(storage_root, scope_project_id(scope) or "")
        rel = normalized.removeprefix(SHARED_ROOT).lstrip("/")
    else:
        raise PathEscapeError(f"path must be under /workspace, /data, /public, or /skills: {path}")
    target = (base / rel).resolve()
    resolved_base = base.resolve()
    if target != resolved_base and resolved_base not in target.parents:
        raise PathEscapeError(f"path escapes workspace: {path}")
    if is_internal_platform_skill_target(storage_root, target):
        raise PathEscapeError(f"path is not available: {path}")
    return target


def to_display_path(
    storage_root: str,
    scope: WorkspaceScope,
    path: str,
    *,
    user_id: str | None = None,
) -> str:
    """User/LLM-facing path: ``/workspace/...``, ``/public/...``, or ``/skills/...``."""
    try:
        return normalize_workspace_path(storage_root, scope, path, user_id=user_id)
    except PathEscapeError:
        cleaned = str(path or "").replace("\\", "/").strip()
        return cleaned or "/workspace"


# 挂载源不一定带本机 storage_root。NFS 在容器里显示的是
# ``server:/export/.../projects/<id>/members/<uid>/workspace``，不包含本地挂载点。
# 按目录形状替换，并把左侧整段路径（含导出前缀）一并收成虚拟根。
_LAYOUT_TAILS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"projects/[^/\s\"']+/members/[^/\s\"']+/workspace"), "/workspace"),
    (re.compile(r"projects/[^/\s\"']+/shared/workspace"), SHARED_ROOT),
    (re.compile(r"users/[^/\s\"']+/sessions/[^/\s\"']+/workspace"), "/workspace"),
    (re.compile(r"users/[^/\s\"']+/sessions/[^/\s\"']+"), "/workspace"),
    (re.compile(r"users/[^/\s\"']+/data(?=/|$)"), DATA_ROOT),
    (re.compile(r"users/[^/\s\"']+/skills(?=/|$)"), "/skills/user"),
    (re.compile(r"(?<![\w.-])skills/platform-disabled(?=/|$)"), "/skills/platform-disabled"),
    (re.compile(r"(?<![\w.-])skills/platform(?=/|$)"), "/skills/platform"),
    (re.compile(r"(?<![\w.-])skills/community-quarantine(?=/|$)"), "/skills/community-quarantine"),
    (re.compile(r"(?<![\w.-])skills/community(?=/|$)"), "/skills/community"),
    (re.compile(r"(?<![\w.-])skills/agents(?=/|$)"), "/skills/agents"),
    (re.compile(r"(?<![\w.-])skills/internal(?=/|$)"), "/skills/internal"),
    (re.compile(r"(?<![\w.-])skills/revisions(?=/|$)"), "/skills/revisions"),
    (re.compile(r"(?<![\w.-])skills/review-queue(?=/|$)"), "/skills/review-queue"),
    (re.compile(r"(?<![\w.-])skills/\.tmp(?=/|$)"), "/skills/.tmp"),
    (re.compile(r"(?<![\w.-])skills/\.empty(?=/|$)"), "/skills/.empty"),
    (re.compile(r"\.skill-mounts/platform"), "/skills/platform"),
    (re.compile(r"(?<![\w.-])public/skills"), "/skills/platform"),
    (re.compile(r"/public(?=/|\s|$)"), "/public"),
    (re.compile(r"users/[^/\s\"']+(?!(?:/skills|/sessions|/data)(?:/|$))"), "/workspace"),
)
_CAS_PLUGIN_SKILLS_RE = re.compile(
    r"(?<![\w.-])plugins/([a-z][a-z0-9-]{0,62})/[0-9a-f]{20,64}/skills(?=/|$)"
)
_PATH_PREFIX_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-:@"
)


def _redact_storage_layout(text: str) -> str:
    """Collapse host, runner, and NFS forms of the same storage layout."""
    # Collapse CAS plugin skill roots ({storage_root}/plugins/<pack>/<digest>/skills) first.
    cursor = 0
    cas_chunks: list[str] = []
    while True:
        match = _CAS_PLUGIN_SKILLS_RE.search(text, cursor)
        if match is None:
            break
        start = match.start()
        while start > cursor and text[start - 1] in _PATH_PREFIX_CHARS:
            start -= 1
        virtual = f"/skills/plugins/{match.group(1)}"
        cas_chunks.append(text[cursor:start])
        cas_chunks.append(virtual)
        cursor = match.end()
    if cas_chunks:
        cas_chunks.append(text[cursor:])
        text = "".join(cas_chunks)
    for pattern, virtual in _LAYOUT_TAILS:
        cursor = 0
        chunks: list[str] = []
        while True:
            match = pattern.search(text, cursor)
            if match is None:
                break
            start = match.start()
            while start > cursor and text[start - 1] in _PATH_PREFIX_CHARS:
                start -= 1
            if text[start : match.end()] == virtual:
                chunks.append(text[cursor : match.end()])
                cursor = match.end()
                continue
            chunks.append(text[cursor:start])
            chunks.append(virtual)
            cursor = match.end()
        if chunks:
            chunks.append(text[cursor:])
            text = "".join(chunks)
    return text


def redact_host_paths(
    text: str,
    storage_root: str,
    scope: WorkspaceScope,
    *,
    user_id: str | None = None,
    workspace_resolver: Any | None = None,
) -> str:
    """Replace host storage prefixes in tool output with virtual workspace paths."""
    if not text:
        return text
    from core.skills.mounts import owner_user_id
    from core.skills.paths import (
        agent_skills_root,
        community_quarantine_root,
        community_review_queue_root,
        community_skills_root,
        internal_skills_root,
        platform_disabled_skills_root,
        platform_skills_root,
        sandbox_empty_dir_root,
        skill_revisions_root,
        skills_tmp_root,
    )

    ws_host = (
        Path(workspace_resolver.root_for(scope))
        if workspace_resolver is not None
        else workspace_root(storage_root, scope)
    )
    # Longest / most specific first. Do NOT replace bare storage_base with a
    # placeholder mid-path — that produced corrupt display like ``data[storage]/``.
    replacements: list[tuple[str, str]] = [
        (str(ws_host.resolve()), "/workspace"),
    ]
    if storage_root:
        replacements.append((str(public_root(storage_root).resolve()), "/public"))
        if scope.kind == "member":
            project_id = scope_project_id(scope) or ""
            replacements.insert(
                0, (str(shared_root(storage_root, project_id).resolve()), SHARED_ROOT)
            )
        owner = owner_user_id(scope, user_id=user_id)
        if owner:
            replacements.insert(
                0, (str(personal_data_dir(storage_root, owner).resolve()), DATA_ROOT)
            )
            user_skills = storage_base(storage_root) / "users" / owner / "skills"
            replacements.insert(0, (str(user_skills.resolve()), "/skills/user"))
        for host_dir, virtual in (
            (public_root(storage_root) / "skills", "/skills/platform"),
            (sandbox_empty_dir_root(storage_root), "/skills/.empty"),
            (skills_tmp_root(storage_root), "/skills/.tmp"),
            (community_review_queue_root(storage_root), "/skills/review-queue"),
            (skill_revisions_root(storage_root), "/skills/revisions"),
            (internal_skills_root(storage_root), "/skills/internal"),
            (agent_skills_root(storage_root), "/skills/agents"),
            (community_quarantine_root(storage_root), "/skills/community-quarantine"),
            (community_skills_root(storage_root), "/skills/community"),
            (platform_disabled_skills_root(storage_root), "/skills/platform-disabled"),
            (platform_skills_root(storage_root), "/skills/platform"),
        ):
            replacements.insert(0, (str(host_dir.resolve()), virtual))
    out = text
    for host, virtual in replacements:
        out = _replace_host_root(out, host, virtual)
    return _redact_storage_layout(out)


def _replace_host_root(text: str, host: str, virtual: str) -> str:
    """Replace a resolved directory only at a path boundary.

    ``.../users/u1/data`` must not rewrite ``.../users/u1/database``.
    """
    if not host or host not in text:
        return text
    return re.sub(re.escape(host) + r"(?=/|[\"'\s:]|$)", lambda _match: virtual, text)


def materialize_virtual_paths(
    text: str,
    storage_root: str,
    scope: WorkspaceScope,
    *,
    user_id: str | None = None,
    allowed_plugin_ids: Collection[str] | None = None,
    allowed_agent_skill_ids: Collection[str] | None = None,
) -> str:
    """Rewrite virtual ``/workspace``, ``/public``, and ``/skills`` roots to host paths.

    HostRuntime has no bind-mount, so shell/Python must see real directories while
    the LLM keeps using virtual paths in tool args and (redacted) outputs.

    Only rewrites path tokens that *are* the virtual root (e.g. ``/workspace/foo``),
    never the substring ``/workspace`` inside a host path like
    ``.../data/workspace/users/...``. ``/data`` is the account disk; ``/public/data``
    stays on the public mount because a path character precedes that ``/data``.

    ``/shared`` is intentionally not rewritten: HostRuntime cannot mount it
    read-only, so shell access to the project shared area requires the sandbox.
    """
    if not text or (
        "/workspace" not in text
        and "/public" not in text
        and "/skills" not in text
        and "/data" not in text
    ):
        return text

    from core.paths import project_root
    from core.skills.mounts import owner_user_id
    from core.skills.paths import agent_skills_root, community_skills_root, platform_skills_root

    ws = str(workspace_root(storage_root, scope).resolve())
    pub = str(public_root(storage_root).resolve())

    # Preceded by start or a non-path character so ``.../data/workspace/...``
    # (letter before ``/workspace``) is left untouched.
    def _rewrite(virtual: str, host: str, source: str) -> str:
        return re.sub(
            rf"(?<![A-Za-z0-9_.-]){re.escape(virtual)}(?=/|[\"'\s:]|$)",
            host,
            source,
        )

    out = _rewrite("/workspace", ws, text)
    out = _rewrite("/public", pub, out)
    owner = owner_user_id(scope, user_id=user_id)
    if owner:
        user_data = str(personal_data_dir(storage_root, owner).resolve())
        out = _rewrite(DATA_ROOT, user_data, out)
        user_skills = str((storage_base(storage_root) / "users" / owner / "skills").resolve())
        out = _rewrite("/skills/user", user_skills, out)
    platform_skills = str(platform_skills_root(storage_root).resolve())
    out = _rewrite("/skills/platform", platform_skills, out)
    community_skills = str(community_skills_root(storage_root).resolve())
    out = _rewrite("/skills/community", community_skills, out)
    allowed_agents = {str(sid) for sid in (allowed_agent_skill_ids or ())}
    if allowed_agents:
        agents_host = agent_skills_root(storage_root).resolve()

        def _agent_host(match: re.Match[str]) -> str:
            sid = match.group(1)
            if sid not in allowed_agents:
                return match.group(0)
            return str((agents_host / sid).resolve())

        out = re.sub(
            r"(?<![A-Za-z0-9_.-])/skills/agents/([^/\"'\s:]+)(?=/|[\"'\s:]|$)",
            _agent_host,
            out,
        )
    plugins_root = project_root() / "plugins"
    cas_root = (storage_base(storage_root) / "plugins").resolve()
    cas_index: dict[str, str] = {}
    index_file = cas_root / "index.json"
    cas_authoritative = index_file.is_file()
    if cas_authoritative:
        try:
            import json as _json

            raw_idx = _json.loads(index_file.read_text(encoding="utf-8"))
            if isinstance(raw_idx, dict) and isinstance(raw_idx.get("packs"), dict):
                cas_index = {
                    str(k): str(v)
                    for k, v in raw_idx["packs"].items()
                    if re.match(r"^[a-z][a-z0-9-]{0,62}$", str(k))
                    and re.match(r"^[0-9a-f]{20,64}$", str(v))
                }
        except (OSError, ValueError):
            cas_index = {}
    allowed = {
        str(name)
        for name in (allowed_plugin_ids or ())
        if re.match(r"^[a-z][a-z0-9-]{0,62}$", str(name))
    }

    def _plugin_host(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in allowed:
            return match.group(0)
        digest = cas_index.get(name)
        if digest:
            cas_skills = (cas_root / name / digest / "skills").resolve()
            if cas_skills.is_relative_to(cas_root) and cas_skills.is_dir():
                return str(cas_skills)
        if cas_authoritative:
            return match.group(0)
        connectors = plugins_root / "official-connectors" / name / "skills"
        return str(connectors.resolve())

    out = re.sub(
        r"(?<![A-Za-z0-9_.-])/skills/plugins/([^/\"'\s:]+)(?=/|[\"'\s:]|$)",
        _plugin_host,
        out,
    )
    return out
