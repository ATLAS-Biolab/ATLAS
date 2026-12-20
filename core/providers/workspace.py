"""Workspace resolution Port for multi-tenant storage and Desktop local folders (RT-2.3)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Protocol, runtime_checkable

from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    metadata_root,
    normalize_workspace_path,
    resolve_workspace_path,
    to_display_path,
    workspace_root,
)


@runtime_checkable
class WorkspaceResolver(Protocol):
    """Resolve virtual workspace paths into bounded host filesystem paths."""

    def root_for(self, scope: WorkspaceScope) -> Path: ...

    def normalize_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str: ...

    def resolve_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
        allowed_plugin_ids: Collection[str] | None = None,
        skill_scope: object | None = None,
    ) -> Path: ...

    def display_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str: ...

    def metadata_root_for(self, scope: WorkspaceScope) -> Path: ...


class ManagedStorageWorkspaceResolver:
    """Default multi-tenant resolver backed by ATLAS ``storage_root`` hierarchy."""

    def __init__(self, storage_root: str) -> None:
        self._storage_root = str(storage_root)

    @property
    def storage_root(self) -> str:
        return self._storage_root

    def root_for(self, scope: WorkspaceScope) -> Path:
        return workspace_root(self._storage_root, scope)

    def normalize_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str:
        return normalize_workspace_path(self._storage_root, scope, path, user_id=user_id)

    def resolve_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
        allowed_plugin_ids: Collection[str] | None = None,
        skill_scope: object | None = None,
    ) -> Path:
        return resolve_workspace_path(
            self._storage_root,
            scope,
            path,
            user_id=user_id,
            allowed_plugin_ids=allowed_plugin_ids,
            skill_scope=skill_scope,
        )

    def display_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str:
        return to_display_path(self._storage_root, scope, path, user_id=user_id)

    def metadata_root_for(self, scope: WorkspaceScope) -> Path:
        return metadata_root(self._storage_root, scope)


class LocalDirectoryWorkspaceResolver:
    """Desktop / local-agent resolver binding ``local_root`` scopes to explicit host folders.

    Only directories registered in ``allowed_roots`` are reachable (fail-closed).
    Non-``local_root`` scopes optionally fall back to ``fallback_storage_root`` when
    configured; otherwise they are rejected.
    """

    def __init__(
        self,
        allowed_roots: Mapping[str, Path | str],
        *,
        metadata_base: Path | str | None = None,
        fallback_storage_root: str | None = None,
    ) -> None:
        self._roots: dict[str, Path] = {
            str(key).strip(): Path(val).expanduser().resolve()
            for key, val in allowed_roots.items()
            if str(key).strip()
        }
        self._metadata_base = (
            Path(metadata_base).expanduser().resolve() if metadata_base is not None else None
        )
        self._fallback = (
            ManagedStorageWorkspaceResolver(fallback_storage_root)
            if fallback_storage_root is not None
            else None
        )

    def _local_root(self, scope: WorkspaceScope) -> Path:
        root = self._roots.get(scope.id)
        if root is None:
            raise PathEscapeError(f"unknown local workspace root: {scope.id}")
        root.mkdir(parents=True, exist_ok=True)
        return root

    def root_for(self, scope: WorkspaceScope) -> Path:
        if scope.kind == "local_root":
            return self._local_root(scope)
        if self._fallback is not None:
            return self._fallback.root_for(scope)
        raise PathEscapeError(f"unsupported workspace scope for local resolver: {scope.kind}")

    def normalize_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str:
        if scope.kind != "local_root":
            if self._fallback is not None:
                return self._fallback.normalize_path(scope, path, user_id=user_id)
            raise PathEscapeError(f"unsupported workspace scope for local resolver: {scope.kind}")
        root = self._local_root(scope)
        raw = str(path or "").replace("\\", "/").strip()
        if not raw or "\x00" in raw:
            raise PathEscapeError("path is required and must not contain NUL bytes")
        try:
            if raw == "/workspace" or raw.startswith("/workspace/"):
                rel = raw.removeprefix("/workspace").lstrip("/")
                candidate = (root / rel).resolve()
            elif raw.startswith("/"):
                candidate = Path(raw).expanduser().resolve()
            else:
                candidate = (root / raw).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise PathEscapeError(f"invalid local workspace path: {path}") from exc
        if candidate != root and root not in candidate.parents:
            raise PathEscapeError(f"path escapes local workspace: {path}")
        rel_path = candidate.relative_to(root)
        return "/workspace" if str(rel_path) in {"", "."} else f"/workspace/{rel_path.as_posix()}"

    def resolve_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
        allowed_plugin_ids: Collection[str] | None = None,
        skill_scope: object | None = None,
    ) -> Path:
        if scope.kind != "local_root":
            if self._fallback is not None:
                return self._fallback.resolve_path(
                    scope,
                    path,
                    user_id=user_id,
                    allowed_plugin_ids=allowed_plugin_ids,
                    skill_scope=skill_scope,
                )
            raise PathEscapeError(f"unsupported workspace scope for local resolver: {scope.kind}")
        root = self._local_root(scope)
        normalized = self.normalize_path(scope, path, user_id=user_id)
        rel = normalized.removeprefix("/workspace").lstrip("/")
        target = (root / rel).resolve() if rel else root
        if target != root and root not in target.parents:
            raise PathEscapeError(f"path escapes local workspace: {path}")
        return target

    def display_path(
        self,
        scope: WorkspaceScope,
        path: str,
        *,
        user_id: str | None = None,
    ) -> str:
        if scope.kind != "local_root":
            if self._fallback is not None:
                return self._fallback.display_path(scope, path, user_id=user_id)
            return str(path or "").replace("\\", "/").strip() or "/workspace"
        try:
            return self.normalize_path(scope, path, user_id=user_id)
        except PathEscapeError:
            cleaned = str(path or "").replace("\\", "/").strip()
            return cleaned or "/workspace"

    def metadata_root_for(self, scope: WorkspaceScope) -> Path:
        if scope.kind == "local_root":
            # Always validate allowed_roots unconditionally first (fail-closed).
            root = self._local_root(scope)
            if self._metadata_base is not None:
                base = self._metadata_base
                candidate = base / scope.id
            else:
                base = root
                candidate = root / ".atlas"
            if candidate.is_symlink():
                raise PathEscapeError(f"metadata directory must not be a symlink: {candidate}")
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError, ValueError) as exc:
                raise PathEscapeError(f"invalid metadata directory: {candidate}") from exc
            if resolved != base and base not in resolved.parents:
                raise PathEscapeError(f"metadata directory escapes bounded root: {scope.id}")
            resolved.mkdir(parents=True, exist_ok=True)
            return resolved
        if self._fallback is not None:
            return self._fallback.metadata_root_for(scope)
        raise PathEscapeError(f"unsupported workspace scope for local resolver: {scope.kind}")
