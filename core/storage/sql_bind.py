"""SQL placeholder and dialect tweaks for storage adapters."""

from __future__ import annotations

import re

from core.providers.dialect import SqlDialect

# Skip literals, quoted identifiers, comments, and Postgres ``::`` type casts so
# only active ``?`` and ``:name`` placeholders are scanned or rewritten.
_SQL_TOKEN = re.compile(
    r"""
    '(?:''|[^'])*'               # single-quoted string literal
    | "(?:""|[^"])*"             # double-quoted identifier
    | --[^\n]*                   # line comment
    | /\*[\s\S]*?\*/             # block comment
    | ::                         # Postgres type cast operator
    | (?P<named>:(?P<name>[A-Za-z_][A-Za-z0-9_]*))
    | (?P<qmark>\?)
    """,
    re.VERBOSE,
)
_INSERT_OR_IGNORE = re.compile(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)


def adapt_sql(sql: str, dialect: SqlDialect) -> str:
    if dialect.name != "postgres":
        return sql
    statement = sql.replace("datetime('now')", "NOW()")
    # SQLite → Postgres idempotent insert
    if _INSERT_OR_IGNORE.search(statement):
        statement = _INSERT_OR_IGNORE.sub("INSERT INTO", statement)
        stripped = statement.rstrip().rstrip(";")
        if "ON CONFLICT" not in stripped.upper():
            statement = f"{stripped} ON CONFLICT DO NOTHING"
    return statement


def prepare_statement(
    sql: str,
    params: dict[str, object] | None,
    dialect: SqlDialect,
) -> tuple[str, tuple[object, ...]]:
    statement = adapt_sql(sql, dialect)
    is_postgres = dialect.name == "postgres"
    named_seen = False
    qmark_seen = False
    for match in _SQL_TOKEN.finditer(statement):
        if match.lastgroup == "named":
            named_seen = True
        elif match.lastgroup == "qmark":
            qmark_seen = True
        if named_seen and qmark_seen:
            raise ValueError("cannot mix named (:name) and positional (?) SQL placeholders")

    if named_seen:
        mapping = params or {}
        values: list[object] = []

        def _replace_named(match: re.Match[str]) -> str:
            if match.lastgroup != "named":
                return match.group(0)
            key = match.group("name")
            if key not in mapping:
                raise KeyError(f"missing SQL param :{key}")
            values.append(mapping[key])
            return f"${len(values)}" if is_postgres else "?"

        return _SQL_TOKEN.sub(_replace_named, statement), tuple(values)

    if qmark_seen:
        positional = tuple((params or {}).values())
        count = 0

        def _replace_qmark(match: re.Match[str]) -> str:
            nonlocal count
            if match.lastgroup != "qmark":
                return match.group(0)
            count += 1
            return f"${count}" if is_postgres else "?"

        rebuilt = _SQL_TOKEN.sub(_replace_qmark, statement)
        if len(positional) != count:
            raise ValueError(
                f"SQL placeholder count mismatch: expected {count}, got {len(positional)}"
            )
        return rebuilt, positional

    return statement, ()


def schema_migrations_ddl(dialect: SqlDialect) -> str:
    if dialect.name == "postgres":
        return """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
    return """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """


def list_tables_sql(dialect: SqlDialect) -> str:
    if dialect.name == "postgres":
        return (
            "SELECT table_name AS name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        )
    return "SELECT name FROM sqlite_master WHERE type='table'"


def is_postgres_url(url: str) -> bool:
    lowered = url.lower()
    return lowered.startswith("postgresql") or lowered.startswith("postgres+")
