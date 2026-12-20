#!/usr/bin/env python3
"""Idempotent credential re-encryption tool for Atlas secrets at rest.

Re-encrypts stored credentials across both encrypted tables:

- ``resource_secrets`` (plugins, MCP, OAuth tokens, SSH compute host credentials)
- ``personal_llm_bindings`` (user personal BYOK LLM API keys)

Default mode is ``--dry-run`` (read-only preview). Pass ``--apply`` to update
rows atomically inside a database transaction. Rows already decryptable with
the target key are skipped unchanged; unreadable rows are never overwritten.

Usage:
    # Preview migration from the built-in dev fallback key to ATLAS_ENCRYPTION_KEY
    python scripts/reencrypt_secrets.py --dry-run

    # Apply migration from the built-in dev fallback key to ATLAS_ENCRYPTION_KEY
    python scripts/reencrypt_secrets.py --apply

    # Rotate from an older master key (prefer env vars over CLI args)
    OLD_ATLAS_KEY=... ATLAS_ENCRYPTION_KEY=... \\
        python scripts/reencrypt_secrets.py --old-key-env OLD_ATLAS_KEY --apply
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from core.config.loader import DEFAULT_CONFIG_PATH, _load_dotenv  # noqa: E402
from core.llm.encryption import (  # noqa: E402
    DEV_FALLBACK_KEY,
    EncryptionError,
    decrypt_secret,
    encrypt_secret,
)
from core.providers.storage import DatabaseAdapter  # noqa: E402
from core.storage.factory import build_database_adapter  # noqa: E402


@dataclass
class TableReencryptStats:
    table: str
    present: bool = True
    total: int = 0
    already_current: int = 0
    reencrypted: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    unreadable: list[str] = field(default_factory=list)


@dataclass
class ReencryptReport:
    dry_run: bool
    dsn_scheme: str
    tables: list[TableReencryptStats] = field(default_factory=list)

    @property
    def total_rows(self) -> int:
        return sum(t.total for t in self.tables)

    @property
    def total_reencrypted(self) -> int:
        return sum(t.reencrypted for t in self.tables)

    @property
    def total_already_current(self) -> int:
        return sum(t.already_current for t in self.tables)

    @property
    def total_unreadable(self) -> int:
        return sum(len(t.unreadable) for t in self.tables)


def validate_target_key(target_key: str) -> str:
    cleaned = target_key.strip()
    if not cleaned or cleaned == DEV_FALLBACK_KEY or len(cleaned) < 16:
        raise ValueError(
            "Target encryption key must be set (>= 16 chars) and must not be the "
            "built-in development fallback key"
        )
    return cleaned


def build_old_key_candidates(
    *,
    target_key: str,
    old_keys: Sequence[tuple[str, str]] = (),
    include_dev_key: bool = True,
) -> list[tuple[str, str]]:
    """Return deduplicated (label, secret) candidate pairs excluding target_key."""
    candidates: list[tuple[str, str]] = []
    seen: set[str] = {target_key}
    for label, raw in old_keys:
        secret = raw.strip()
        if not secret or secret in seen:
            continue
        seen.add(secret)
        candidates.append((label, secret))
    if include_dev_key and DEV_FALLBACK_KEY not in seen:
        candidates.append(("dev_fallback", DEV_FALLBACK_KEY))
    return candidates


async def _table_exists(db: DatabaseAdapter, table: str) -> bool:
    if db.dialect().name == "sqlite":
        row = await db.fetch_one(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            {"name": table},
        )
        return row is not None
    row = await db.fetch_one(
        "SELECT 1 FROM information_schema.tables "
        "WHERE table_schema = current_schema() AND table_name = ?",
        {"name": table},
    )
    return row is not None


def _decrypt_with_candidates(
    ciphertext: str,
    *,
    target_key: str,
    candidates: Sequence[tuple[str, str]],
) -> tuple[str | None, str | None]:
    """Return (source_label, plaintext); source_label=='current' if already encrypted."""
    try:
        decrypt_secret(ciphertext, secret=target_key)
        return "current", None
    except EncryptionError:
        pass
    for label, old_key in candidates:
        try:
            plaintext = decrypt_secret(ciphertext, secret=old_key)
            return label, plaintext
        except EncryptionError:
            continue
    return None, None


def _reencrypt_verified(plaintext: str, *, target_key: str) -> str:
    new_ct = encrypt_secret(plaintext, secret=target_key)
    if decrypt_secret(new_ct, secret=target_key) != plaintext:
        raise EncryptionError("round-trip verification failed after re-encryption")
    return new_ct


async def _process_resource_secrets(
    db: DatabaseAdapter,
    *,
    target_key: str,
    candidates: Sequence[tuple[str, str]],
    apply: bool,
    now: str,
) -> TableReencryptStats:
    stats = TableReencryptStats(table="resource_secrets")
    if not await _table_exists(db, "resource_secrets"):
        stats.present = False
        return stats
    rows = await db.fetch_all("SELECT ref, ciphertext FROM resource_secrets ORDER BY ref")
    stats.total = len(rows)
    for row in rows:
        ref = str(row["ref"])
        orig_ct = str(row["ciphertext"])
        source, plaintext = _decrypt_with_candidates(
            orig_ct, target_key=target_key, candidates=candidates
        )
        if source == "current":
            stats.already_current += 1
        elif source is not None and plaintext is not None:
            new_ct = _reencrypt_verified(plaintext, target_key=target_key)
            if apply:
                updated = await db.execute(
                    "UPDATE resource_secrets SET ciphertext = ?, updated_at = ? "
                    "WHERE ref = ? AND ciphertext = ?",
                    {"ciphertext": new_ct, "updated_at": now, "ref": ref, "orig_ct": orig_ct},
                )
                if updated == 0:
                    continue
            stats.reencrypted += 1
            stats.by_source[source] = stats.by_source.get(source, 0) + 1
        else:
            stats.unreadable.append(ref)
    return stats


async def _process_personal_llm_bindings(
    db: DatabaseAdapter,
    *,
    target_key: str,
    candidates: Sequence[tuple[str, str]],
    apply: bool,
    now: str,
) -> TableReencryptStats:
    stats = TableReencryptStats(table="personal_llm_bindings")
    if not await _table_exists(db, "personal_llm_bindings"):
        stats.present = False
        return stats
    rows = await db.fetch_all(
        "SELECT user_id, provider_id, ciphertext FROM personal_llm_bindings "
        "ORDER BY user_id, provider_id"
    )
    stats.total = len(rows)
    for row in rows:
        user_id = str(row["user_id"])
        provider_id = str(row["provider_id"])
        orig_ct = str(row["ciphertext"])
        source, plaintext = _decrypt_with_candidates(
            orig_ct, target_key=target_key, candidates=candidates
        )
        if source == "current":
            stats.already_current += 1
        elif source is not None and plaintext is not None:
            new_ct = _reencrypt_verified(plaintext, target_key=target_key)
            if apply:
                updated = await db.execute(
                    "UPDATE personal_llm_bindings SET ciphertext = ?, updated_at = ? "
                    "WHERE user_id = ? AND provider_id = ? AND ciphertext = ?",
                    {
                        "ciphertext": new_ct,
                        "updated_at": now,
                        "user_id": user_id,
                        "provider_id": provider_id,
                        "orig_ct": orig_ct,
                    },
                )
                if updated == 0:
                    continue
            stats.reencrypted += 1
            stats.by_source[source] = stats.by_source.get(source, 0) + 1
        else:
            stats.unreadable.append(f"{user_id}:{provider_id}")
    return stats


async def reencrypt_database(
    db: DatabaseAdapter,
    *,
    target_key: str,
    old_keys: Sequence[tuple[str, str]] = (),
    include_dev_key: bool = True,
    apply: bool = False,
    dsn_scheme: str = "",
) -> ReencryptReport:
    """Re-encrypt all Atlas secret tables from old keys to ``target_key``."""
    validated_target = validate_target_key(target_key)
    candidates = build_old_key_candidates(
        target_key=validated_target,
        old_keys=old_keys,
        include_dev_key=include_dev_key,
    )
    now = datetime.now(UTC).isoformat()
    report = ReencryptReport(
        dry_run=not apply,
        dsn_scheme=dsn_scheme or db.dialect().name,
    )
    if apply:
        async with db.transaction():
            report.tables.append(
                await _process_resource_secrets(
                    db, target_key=validated_target, candidates=candidates, apply=True, now=now
                )
            )
            report.tables.append(
                await _process_personal_llm_bindings(
                    db, target_key=validated_target, candidates=candidates, apply=True, now=now
                )
            )
    else:
        report.tables.append(
            await _process_resource_secrets(
                db, target_key=validated_target, candidates=candidates, apply=False, now=now
            )
        )
        report.tables.append(
            await _process_personal_llm_bindings(
                db, target_key=validated_target, candidates=candidates, apply=False, now=now
            )
        )
    return report


def _resolve_dsn(*, dsn: str | None, config_path: Path | None) -> str:
    if dsn and dsn.strip():
        return dsn.strip()
    if env_dsn := (os.getenv("ATLAS_DATABASE_URL") or "").strip():
        return env_dsn
    cfg_path = (
        config_path
        or (Path(os.environ["ATLAS_CONFIG"]) if os.getenv("ATLAS_CONFIG") else None)
        or DEFAULT_CONFIG_PATH
    )
    if cfg_path.is_file():
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict):
            db_cfg = data.get("database")
            if isinstance(db_cfg, dict) and db_cfg.get("url"):
                return str(db_cfg["url"])
    return "sqlite+aiosqlite:///./data/atlas.db"


def _format_report(report: ReencryptReport) -> str:
    mode = "DRY-RUN (no changes written)" if report.dry_run else "APPLIED"
    lines = [f"[reencrypt_secrets] mode={mode} backend={report.dsn_scheme}"]
    for tbl in report.tables:
        if not tbl.present:
            lines.append(f"  - {tbl.table}: table not present (skipped)")
            continue
        src = ", ".join(f"{k}={v}" for k, v in sorted(tbl.by_source.items())) or "none"
        lines.append(
            f"  - {tbl.table}: total={tbl.total} already_current={tbl.already_current} "
            f"reencrypted={tbl.reencrypted} ({src}) unreadable={len(tbl.unreadable)}"
        )
        for item in tbl.unreadable:
            lines.append(f"      unreadable: {item}")
    lines.append(
        f"Summary: total={report.total_rows} already_current={report.total_already_current} "
        f"reencrypted={report.total_reencrypted} unreadable={report.total_unreadable}"
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Idempotently re-encrypt Atlas stored secrets under ATLAS_ENCRYPTION_KEY."
    )
    parser.add_argument("--dsn", help="Database URL (defaults to ATLAS_DATABASE_URL / config).")
    parser.add_argument("--config", type=Path, help="Optional Atlas YAML config path.")
    parser.add_argument(
        "--new-key-env",
        default="ATLAS_ENCRYPTION_KEY",
        help=(
            "Environment variable holding the target encryption key "
            "(default: ATLAS_ENCRYPTION_KEY)."
        ),
    )
    parser.add_argument(
        "--old-key-env",
        action="append",
        default=[],
        help="Environment variable holding a previous encryption key (repeatable).",
    )
    parser.add_argument(
        "--old-key",
        action="append",
        default=[],
        help="Raw previous encryption key string (repeatable; prefer --old-key-env in production).",
    )
    parser.add_argument(
        "--no-dev-key",
        action="store_true",
        help="Do not attempt decryption with the built-in development fallback key.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying the database (default).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Persist re-encrypted ciphertexts inside a database transaction.",
    )
    return parser


async def _run_cli(args: argparse.Namespace) -> int:
    if os.getenv("ATLAS_LOAD_DOTENV", "1").lower() not in {"0", "false", "no"}:
        _load_dotenv()

    target_key = (os.getenv(args.new_key_env) or "").strip()
    if not target_key:
        print(
            f"ERROR: target encryption key env var {args.new_key_env!r} is empty or unset.",
            file=sys.stderr,
        )
        return 1

    if len(target_key) < 32:
        print(
            "WARNING: target encryption key is shorter than 32 chars; SSH/plugins accept >= 16 "
            "chars, but personal BYOK models require >= 32 chars.",
            file=sys.stderr,
        )

    old_keys: list[tuple[str, str]] = []
    for env_name in args.old_key_env:
        val = (os.getenv(env_name) or "").strip()
        if not val:
            print(
                f"WARNING: --old-key-env {env_name!r} is empty or unset (skipped).",
                file=sys.stderr,
            )
            continue
        old_keys.append((f"env:{env_name}", val))
    for idx, raw in enumerate(args.old_key, start=1):
        if raw.strip():
            old_keys.append((f"cli#{idx}", raw.strip()))

    dsn = _resolve_dsn(dsn=args.dsn, config_path=args.config)
    db = build_database_adapter(dsn)
    await db.connect()
    try:
        report = await reencrypt_database(
            db,
            target_key=target_key,
            old_keys=old_keys,
            include_dev_key=not args.no_dev_key,
            apply=bool(args.apply),
            dsn_scheme=dsn.split("://", 1)[0] if "://" in dsn else db.dialect().name,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        await db.disconnect()

    print(_format_report(report))
    return 2 if report.total_unreadable > 0 else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return asyncio.run(_run_cli(args))


if __name__ == "__main__":
    raise SystemExit(main())
