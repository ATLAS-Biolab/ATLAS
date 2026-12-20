"""Generic repository base class."""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from core.providers.storage import DatabaseAdapter

E = TypeVar("E")


class BaseRepository(Generic[E]):
    table: str

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def find_by_id(self, entity_id: str) -> E | None:
        sql = f"SELECT * FROM {self.table} WHERE id = ?"
        row = await self._db.fetch_one(sql, {"id": entity_id})
        return self._row_to_entity(row) if row else None

    async def find_one(self, **filters: Any) -> E | None:
        where, params = self._build_where(filters)
        sql = f"SELECT * FROM {self.table}{where} LIMIT 1"
        row = await self._db.fetch_one(sql, params)
        return self._row_to_entity(row) if row else None

    async def find_all(self, **filters: Any) -> list[E]:
        where, params = self._build_where(filters)
        sql = f"SELECT * FROM {self.table}{where}"
        rows = await self._db.fetch_all(sql, params)
        return [self._row_to_entity(row) for row in rows]

    async def create(self, entity: E) -> E:
        data = self._entity_to_row(entity)
        columns = ", ".join(data.keys())
        placeholders = ", ".join("?" for _ in data)
        sql = f"INSERT INTO {self.table} ({columns}) VALUES ({placeholders})"
        await self._db.execute(sql, data)
        return entity

    async def update(self, entity_id: str, **fields: Any) -> E:
        if not fields:
            existing = await self.find_by_id(entity_id)
            if existing is None:
                raise KeyError(entity_id)
            return existing
        assignments = ", ".join(f"{key} = ?" for key in fields)
        params = dict(fields)
        params["id"] = entity_id
        sql = f"UPDATE {self.table} SET {assignments} WHERE id = ?"
        await self._db.execute(sql, params)
        updated = await self.find_by_id(entity_id)
        if updated is None:
            raise KeyError(entity_id)
        return updated

    async def delete(self, entity_id: str) -> None:
        sql = f"DELETE FROM {self.table} WHERE id = ?"
        await self._db.execute(sql, {"id": entity_id})

    def _build_where(self, filters: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if not filters:
            return "", {}
        clauses = [f"{key} = ?" for key in filters]
        return " WHERE " + " AND ".join(clauses), dict(filters)

    def _entity_to_row(self, entity: E) -> dict[str, Any]:
        raise NotImplementedError

    def _row_to_entity(self, row: dict[str, Any]) -> E:
        raise NotImplementedError
