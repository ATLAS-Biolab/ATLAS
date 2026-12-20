"""Local filesystem object store — blobs under a root dir, served back by the BFF."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from urllib.parse import quote

_DEFAULT_URL_PREFIX = "/api/auth/avatars"


class LocalObjectStore:
    """``ObjectStorePort`` over a local directory.

    The returned URL points at the BFF route that serves the blob; ``?v=`` is a
    content digest so re-uploading under the same key busts browser caches.
    """

    def __init__(self, root: Path | str, *, url_prefixes: Mapping[str, str] | None = None) -> None:
        self._root = Path(root)
        self._url_prefixes = {
            prefix.strip("/"): base.rstrip("/") for prefix, base in (url_prefixes or {}).items()
        }

    def _url_base(self, key: str) -> str:
        head = key.split("/", 1)[0]
        return self._url_prefixes.get(head, _DEFAULT_URL_PREFIX)

    async def put(self, *, key: str, data: bytes, content_type: str) -> str:
        path = self.path(key)
        await asyncio.to_thread(_write, path, data)
        base = self._url_base(key)
        return f"{base}/{quote(key)}?v={hashlib.sha256(data).hexdigest()[:8]}"

    async def delete(self, *, key: str) -> None:
        path = self.path(key)
        await asyncio.to_thread(_delete, path)

    def path(self, key: str) -> Path:
        """Where ``key`` lives on disk; the BFF serves blobs back from here."""
        _validate_key(key)
        return self._root / key


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _delete(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _validate_key(key: str) -> None:
    """对象键是存储路径的一部分：拒绝越界（``..`` / 绝对路径 / 空键）。"""
    path = PurePosixPath(key)
    if not key or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe object key: {key!r}")
