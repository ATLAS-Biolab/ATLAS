"""Versioned schema migrations."""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Protocol

from core.providers.storage import DatabaseAdapter
from core.storage.sql_bind import schema_migrations_ddl


class Migration(Protocol):
    version: int
    description: str

    async def up(self, adapter: DatabaseAdapter) -> None: ...

    async def down(self, adapter: DatabaseAdapter) -> None: ...


@dataclass(frozen=True)
class MigrationRecord:
    version: int
    description: str


class MigrationManager:
    def __init__(self, adapter: DatabaseAdapter, package: str = "core.storage.migrations") -> None:
        self._adapter = adapter
        self._package = package

    def discover(self) -> list[Migration]:
        migrations: list[Migration] = []
        package = importlib.import_module(self._package)
        for module_info in pkgutil.iter_modules(package.__path__, prefix=f"{self._package}."):
            module = importlib.import_module(module_info.name)
            migration = getattr(module, "migration", None)
            if migration is not None:
                migrations.append(migration)
        versions = [item.version for item in migrations]
        dupes = sorted({version for version in versions if versions.count(version) > 1})
        if dupes:
            raise RuntimeError(f"duplicate migration versions: {dupes}")
        return sorted(migrations, key=lambda item: item.version)

    async def ensure_schema_table(self) -> None:
        ddl = schema_migrations_ddl(self._adapter.dialect())
        await self._adapter.execute(ddl)

    async def current_version(self) -> int:
        await self.ensure_schema_table()
        row = await self._adapter.fetch_one("SELECT MAX(version) AS version FROM schema_migrations")
        if row is None or row.get("version") is None:
            return 0
        return int(row["version"])

    async def upgrade(self, to: int | None = None) -> None:
        await self.ensure_schema_table()
        current = await self.current_version()
        migrations = self.discover()
        for migration in migrations:
            if migration.version <= current:
                continue
            if to is not None and migration.version > to:
                break
            await migration.up(self._adapter)
            await self._adapter.execute(
                "INSERT INTO schema_migrations (version, description) VALUES (?, ?)",
                {"version": migration.version, "description": migration.description},
            )
            current = migration.version

    async def downgrade(self, to: int) -> None:
        await self.ensure_schema_table()
        current = await self.current_version()
        migrations = sorted(self.discover(), key=lambda item: item.version, reverse=True)
        for migration in migrations:
            if migration.version <= to:
                break
            if migration.version > current:
                continue
            await migration.down(self._adapter)
            await self._adapter.execute(
                "DELETE FROM schema_migrations WHERE version = ?",
                {"version": migration.version},
            )
            current = migration.version - 1
