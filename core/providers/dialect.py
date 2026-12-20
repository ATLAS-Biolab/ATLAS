"""SQL dialect metadata for storage adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SqlDialect:
    name: str
    placeholder: str = "?"

    def render_placeholder(self, index: int = 0) -> str:
        if self.name == "sqlite":
            return "?"
        if self.name == "postgres":
            return f"${index + 1}"
        if self.name == "mysql":
            return "%s"
        return self.placeholder


SQLITE_DIALECT = SqlDialect(name="sqlite", placeholder="?")
POSTGRES_DIALECT = SqlDialect(name="postgres", placeholder="$1")
MYSQL_DIALECT = SqlDialect(name="mysql", placeholder="%s")
