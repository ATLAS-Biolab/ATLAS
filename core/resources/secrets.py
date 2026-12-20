"""Encrypted persistence for resource credentials (API keys, OAuth tokens).

The plaintext secret payload never leaves this store: callers write a plaintext
mapping and receive an opaque ``credentials_ref`` to persist on the binding.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.llm.encryption import EncryptionError, decrypt_secret, encrypt_secret
from core.providers.dialect import MYSQL_DIALECT, POSTGRES_DIALECT
from core.providers.storage import DatabaseAdapter

_TABLE = "resource_secrets"
_LOG = logging.getLogger(__name__)


def new_secret_ref() -> str:
    return f"secret:{uuid4().hex}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ResourceSecretStore:
    """Store and retrieve encrypted secret payloads keyed by ``credentials_ref``."""

    def __init__(self, db: DatabaseAdapter, *, encryption_key: str | None = None) -> None:
        self._db = db
        self._key = encryption_key

    async def put(
        self,
        payload: dict[str, str],
        *,
        owner_user_id: str | None = None,
        ref: str | None = None,
    ) -> str:
        """Encrypt and persist ``payload``; returns the credentials_ref.

        When ``ref`` is provided the existing record is overwritten (rotate),
        otherwise a fresh ref is minted.
        """
        target_ref = ref or new_secret_ref()
        ciphertext = encrypt_secret(
            json.dumps(payload, ensure_ascii=False),
            secret=self._key,
        )
        now = _now()
        existing = await self._db.fetch_one(
            f"SELECT ref FROM {_TABLE} WHERE ref = ?",
            {"ref": target_ref},
        )
        if existing is None:
            await self._db.execute(
                f"INSERT INTO {_TABLE} (ref, owner_user_id, ciphertext, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                {
                    "ref": target_ref,
                    "owner_user_id": owner_user_id,
                    "ciphertext": ciphertext,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        else:
            await self._db.execute(
                f"UPDATE {_TABLE} SET ciphertext = ?, updated_at = ? WHERE ref = ?",
                {"ciphertext": ciphertext, "updated_at": now, "ref": target_ref},
            )
        return target_ref

    def _decrypt_payload(self, ciphertext: str) -> dict[str, Any] | None:
        plaintext = decrypt_secret(ciphertext, secret=self._key)
        data = json.loads(plaintext)
        return data if isinstance(data, dict) else None

    async def merge(
        self,
        ref: str | None,
        updates: dict[str, str],
        *,
        owner_user_id: str | None = None,
    ) -> str:
        """Merge ``updates`` into the existing payload (creating it if absent)."""
        current: dict[str, Any] | None = None
        if ref:
            try:
                current = await self.get(ref)
            except EncryptionError:
                _LOG.warning(
                    "overwriting undecryptable resource secret during merge ref=%s",
                    ref,
                )
                current = None
        merged: dict[str, str] = {**(current or {}), **updates}
        return await self.put(merged, owner_user_id=owner_user_id, ref=ref)

    async def get(self, ref: str | None) -> dict[str, Any] | None:
        if not ref:
            return None
        row = await self._db.fetch_one(
            f"SELECT ciphertext FROM {_TABLE} WHERE ref = ?",
            {"ref": ref},
        )
        if row is None:
            return None
        return self._decrypt_payload(str(row["ciphertext"]))

    async def get_many(self, refs: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Batch-fetch and decrypt multiple secret refs in one SQL query."""
        unique = list(dict.fromkeys(r for r in refs if r))
        if not unique:
            return {}
        placeholders = ", ".join("?" for _ in unique)
        params = {f"r{i}": ref for i, ref in enumerate(unique)}
        rows = await self._db.fetch_all(
            f"SELECT ref, ciphertext FROM {_TABLE} WHERE ref IN ({placeholders})",
            params,
        )
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            ref = str(row["ref"])
            try:
                data = self._decrypt_payload(str(row["ciphertext"]))
            except EncryptionError:
                _LOG.warning(
                    "skipping undecryptable resource secret in batch read ref=%s",
                    ref,
                )
                continue
            if data is not None:
                out[ref] = data
        return out

    async def pop(self, ref: str | None) -> dict[str, Any] | None:
        """Atomically fetch and delete ``ref`` (prevents concurrent one-time state replay)."""
        if not ref:
            return None
        row: Any | None = None
        dialect_name = self._db.dialect().name
        async with self._db.transaction():
            if dialect_name == POSTGRES_DIALECT.name:
                row = await self._db.fetch_one(
                    f"DELETE FROM {_TABLE} WHERE ref = ? RETURNING ciphertext",
                    {"ref": ref},
                )
            else:
                lock = " FOR UPDATE" if dialect_name == MYSQL_DIALECT.name else ""
                row = await self._db.fetch_one(
                    f"SELECT ciphertext FROM {_TABLE} WHERE ref = ?{lock}",
                    {"ref": ref},
                )
                if row is not None:
                    await self._db.execute(f"DELETE FROM {_TABLE} WHERE ref = ?", {"ref": ref})
        if row is None:
            return None
        return self._decrypt_payload(str(row["ciphertext"]))

    async def delete(self, ref: str | None) -> None:
        if not ref:
            return
        await self._db.execute(f"DELETE FROM {_TABLE} WHERE ref = ?", {"ref": ref})

    async def delete_expired_by_prefix(self, prefix: str, *, older_than_iso: str) -> None:
        """Delete ephemeral secret rows for ``prefix`` updated before ``older_than_iso``.

        Uses a B-tree range predicate (``ref >= prefix AND ref < upper``) rather than
        ``LIKE`` so underscores/percents in ``prefix`` are never wildcards and PostgreSQL
        can use the primary-key index.
        """
        if not prefix:
            return
        last_ord = ord(prefix[-1])
        if last_ord >= 0x10FFFF:
            return
        upper = prefix[:-1] + chr(last_ord + 1)
        await self._db.execute(
            f"DELETE FROM {_TABLE} WHERE ref >= ? AND ref < ? AND updated_at < ?",
            {"lower": prefix, "upper": upper, "cutoff": older_than_iso},
        )
