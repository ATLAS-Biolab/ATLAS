"""Tests for SQL placeholder binding and SqliteAdapter/Postgres dialect parity."""

from __future__ import annotations

import asyncio
import warnings
from pathlib import Path

import pytest
from core.providers.dialect import POSTGRES_DIALECT, SQLITE_DIALECT
from core.storage.adapters.sqlite import SqliteAdapter
from core.storage.migration import MigrationManager
from core.storage.sql_bind import prepare_statement


@pytest.mark.parametrize(
    ("dialect", "expected_sql"),
    [
        (SQLITE_DIALECT, "SELECT ? AS b, ? AS a"),
        (POSTGRES_DIALECT, "SELECT $1 AS b, $2 AS a"),
    ],
)
def test_named_params_shuffled_dict_order(dialect, expected_sql: str) -> None:
    sql, values = prepare_statement(
        "SELECT :b AS b, :a AS a",
        {"a": 1, "b": 2},
        dialect,
    )
    assert sql == expected_sql
    assert values == (2, 1)


@pytest.mark.parametrize(
    ("dialect", "expected_sql"),
    [
        (SQLITE_DIALECT, "SELECT * FROM items WHERE x = ? OR y = ? AND z = ?"),
        (POSTGRES_DIALECT, "SELECT * FROM items WHERE x = $1 OR y = $2 AND z = $3"),
    ],
)
def test_named_params_repeated_and_unused_extra(dialect, expected_sql: str) -> None:
    sql, values = prepare_statement(
        "SELECT * FROM items WHERE x = :v OR y = :v AND z = :other",
        {"other": "ok", "v": 7, "unused": "ignored"},
        dialect,
    )
    assert sql == expected_sql
    assert values == (7, 7, "ok")


def test_named_params_ignore_literals_comments_and_casts() -> None:
    raw = (
        'SELECT \'{"flag":false, "q":"?"}\'::jsonb, '
        '"col:keep" -- :ignored_line ?\n'
        "/* :ignored_block ? */ "
        "FROM t WHERE id = :id AND note = 'it''s :literal'"
    )
    pg_sql, pg_vals = prepare_statement(raw, {"id": 42}, POSTGRES_DIALECT)
    assert pg_vals == (42,)
    assert '":false' in pg_sql or ":false" in pg_sql
    assert "::jsonb" in pg_sql
    assert '"col:keep"' in pg_sql
    assert "'it''s :literal'" in pg_sql
    assert "id = $1" in pg_sql

    sq_sql, sq_vals = prepare_statement(raw, {"id": 42}, SQLITE_DIALECT)
    assert sq_vals == (42,)
    assert "id = ?" in sq_sql
    assert "'it''s :literal'" in sq_sql


def test_positional_qmark_binding_and_counts() -> None:
    sq_sql, sq_vals = prepare_statement(
        "SELECT * FROM t WHERE a = ? AND b = ?",
        {"first": "x", "second": "y"},
        SQLITE_DIALECT,
    )
    assert sq_sql == "SELECT * FROM t WHERE a = ? AND b = ?"
    assert sq_vals == ("x", "y")

    pg_sql, pg_vals = prepare_statement(
        "SELECT 'keep?' FROM t WHERE a = ? AND b = ?",
        {"first": "x", "second": "y"},
        POSTGRES_DIALECT,
    )
    assert pg_sql == "SELECT 'keep?' FROM t WHERE a = $1 AND b = $2"
    assert pg_vals == ("x", "y")

    with pytest.raises(ValueError, match="placeholder"):
        prepare_statement("SELECT * FROM t WHERE a = ? AND b = ?", {"first": "x"}, SQLITE_DIALECT)


def test_missing_empty_and_mixed_params() -> None:
    assert prepare_statement("SELECT 1", None, SQLITE_DIALECT) == ("SELECT 1", ())
    assert prepare_statement("SELECT 1", {}, SQLITE_DIALECT) == ("SELECT 1", ())
    assert prepare_statement("SELECT 1", None, POSTGRES_DIALECT) == ("SELECT 1", ())

    for dialect in (SQLITE_DIALECT, POSTGRES_DIALECT):
        with pytest.raises(KeyError, match="missing"):
            prepare_statement("SELECT :missing", {}, dialect)
        with pytest.raises(KeyError, match="missing"):
            prepare_statement("SELECT :missing", None, dialect)
        with pytest.raises(ValueError, match="mix"):
            prepare_statement("SELECT :a, ?", {"a": 1, "b": 2}, dialect)


async def test_sqlite_adapter_named_binding_no_deprecation_warning(tmp_path: Path) -> None:
    db = SqliteAdapter(str(tmp_path / "bind.db"))
    await db.connect()
    try:
        await db.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v1 TEXT, v2 TEXT)")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            await db.execute(
                "INSERT INTO kv (k, v1, v2) VALUES (:k, :second, :first)",
                {"first": "ONE", "second": "TWO", "k": "row1"},
            )
            row = await db.fetch_one(
                "SELECT k, v1, v2 FROM kv WHERE k = :target OR v1 = :target",
                {"target": "row1"},
            )
        sqlite_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        assert sqlite_warnings == []
        assert row == {"k": "row1", "v1": "TWO", "v2": "ONE"}

        # Transaction rollback restores prior state.
        with pytest.raises(RuntimeError, match="boom"):
            async with db.transaction():
                await db.execute(
                    "UPDATE kv SET v1 = :val WHERE k = :k",
                    {"k": "row1", "val": "ROLLED_BACK"},
                )
                raise RuntimeError("boom")
        after = await db.fetch_one("SELECT v1 FROM kv WHERE k = :k", {"k": "row1"})
        assert after == {"v1": "TWO"}

        # Concurrent writes serialize cleanly with shuffled named parameters.
        async def insert_one(idx: int) -> None:
            await db.execute(
                "INSERT INTO kv (k, v1, v2) VALUES (:k, :b, :a)",
                {"a": f"a{idx}", "b": f"b{idx}", "k": f"k{idx}"},
            )

        await asyncio.gather(*(insert_one(i) for i in range(12)))
        rows = await db.fetch_all("SELECT k, v1, v2 FROM kv WHERE k LIKE 'k%'")
        assert len(rows) == 12
        for item in rows:
            idx = item["k"][1:]
            assert item["v1"] == f"b{idx}"
            assert item["v2"] == f"a{idx}"
    finally:
        await db.disconnect()


async def test_sqlite_migrations_emit_no_binding_deprecation_warnings(tmp_path: Path) -> None:
    db = SqliteAdapter(str(tmp_path / "mig.db"))
    await db.connect()
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            manager = MigrationManager(db)
            await manager.upgrade()
            await manager.upgrade()
        binding_warnings = [w for w in caught if "named parameter" in str(w.message).lower()]
        assert binding_warnings == []
    finally:
        await db.disconnect()
