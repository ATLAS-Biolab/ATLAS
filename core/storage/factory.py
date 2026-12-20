"""Database adapter factory."""

from __future__ import annotations

from core.providers.storage import DatabaseAdapter
from core.storage.adapters.postgres import PostgresAdapter
from core.storage.adapters.sqlite import SqliteAdapter
from core.storage.sql_bind import is_postgres_url


def build_database_adapter(
    url: str,
    *,
    pool_min_size: int = 2,
    pool_max_size: int = 25,
) -> DatabaseAdapter:
    if is_postgres_url(url):
        return PostgresAdapter(url, min_size=pool_min_size, max_size=pool_max_size)
    sqlite_path = url.replace("sqlite+aiosqlite:///", "")
    if sqlite_path.startswith("./"):
        sqlite_path = sqlite_path[2:]
    return SqliteAdapter(sqlite_path if sqlite_path != ":memory:" else ":memory:")
