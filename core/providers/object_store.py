"""Object storage port — binary blobs (avatars etc.) on local FS or S3-compatible.

Implementations live under ``object_store_clients`` (R3): core never learns
whether bytes land on a filesystem or behind an HTTP object API.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class ObjectStoreError(Exception):
    """Remote object-store operation failed.

    ``status`` is the HTTP status when one was received; ``detail`` carries an
    excerpt of the response body (bounded by the raising implementation).
    """

    def __init__(self, message: str, *, status: int | None = None, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


@runtime_checkable
class ObjectStorePort(Protocol):
    """Binary object storage addressed by string keys."""

    async def put(self, *, key: str, data: bytes, content_type: str) -> str:
        """存对象，返回浏览器可直接使用的 URL。"""
        ...

    async def delete(self, *, key: str) -> None: ...
