"""Tenant-safe in-memory agent registry (unit-test & public-cache facade).

Replaces the legacy ``RoleProfile`` cloning design: no ``role_from_agent``
duplication and strict ``scope='user'`` ownership checks whenever ``user_id``
is provided.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from core.agents.models import AgentProfile

if TYPE_CHECKING:
    from core.agents.catalog import AgentCatalogService
    from core.agents.repository import AgentConfigRepository


class RoleProfileRegistry:
    """In-memory profile index with optional AgentCatalogService or DB delegation."""

    def __init__(
        self,
        agents: list[AgentProfile] | None = None,
        *,
        repo: AgentConfigRepository | None = None,
        catalog: AgentCatalogService | None = None,
    ) -> None:
        self._agents: dict[str, AgentProfile] = {}
        self._catalog = catalog
        self._repo = repo or (catalog.repository if catalog is not None else None)
        for agent in agents or []:
            self.register_agent(agent)

    @property
    def repository(self) -> AgentConfigRepository | None:
        return self._repo

    @property
    def catalog(self) -> AgentCatalogService | None:
        return self._catalog

    @classmethod
    async def from_repository(
        cls,
        repo: AgentConfigRepository,
        user_id: str | None = None,
    ) -> RoleProfileRegistry:
        """Build a registry from DB.

        With *user_id=None* loads only active PUBLIC profiles (and keeps a
        reference to *repo* so user-scoped lookups stay tenant-isolated).
        """
        if user_id:
            configs = await repo.list_visible(user_id)
        else:
            configs = await repo.list_public()
        return cls(configs, repo=repo)

    def register_agent(self, config: AgentProfile) -> None:
        if self._catalog is not None:
            self._catalog.upsert_public(config)
            return
        self._agents[config.agent_id] = config

    def unregister_agent(self, agent_id: str) -> None:
        if self._catalog is not None:
            self._catalog.remove_public(agent_id)
            return
        self._agents.pop(agent_id, None)

    def list_agents(self, *, user_id: str | None = None) -> list[AgentProfile]:
        """List agents visible to *user_id* (or only public if *user_id* is None)."""
        if self._catalog is not None:
            return self._catalog.list_public_cached()
        if user_id is None:
            return [a for a in self._agents.values() if a.scope == "public"]
        return [
            a
            for a in self._agents.values()
            if a.scope == "public" or (a.scope == "user" and a.created_by == user_id)
        ]

    def get_agent(
        self,
        agent_id: str,
        *,
        user_id: str | None = None,
    ) -> AgentProfile | None:
        if self._catalog is not None:
            return self._catalog.get_public_cached(agent_id)
        agent = self._agents.get(agent_id)
        if agent is None:
            return None
        if agent.scope == "user" and (user_id is None or agent.created_by != user_id):
            return None
        return agent

    async def resolve_agent_async(
        self,
        agent_id: str,
        *,
        user_id: str | None = None,
        allow_inactive: bool = False,
    ) -> AgentProfile | None:
        """Tenant-safe async resolution: checks memory first, then DB for user-scoped."""
        if self._catalog is not None:
            return await self._catalog.resolve(
                agent_id,
                user_id=user_id,
                allow_inactive=allow_inactive,
            )
        agent = self.get_agent(agent_id, user_id=user_id)
        if agent is not None:
            if allow_inactive or agent.is_active:
                return agent
            return None
        if self._repo is None:
            return None
        found = await self._repo.find_by_id(agent_id)
        if found is None:
            return None
        if not allow_inactive and not found.is_active:
            return None
        if found.scope == "user" and (not user_id or found.created_by != user_id):
            return None
        if found.scope == "public" and found.is_active:
            self._agents[found.agent_id] = found
        return found

    async def list_visible_async(
        self,
        *,
        user_id: str | None = None,
        delegatable_only: bool = False,
    ) -> list[AgentProfile]:
        """Tenant-safe async listing merging DB user agents without polluting global cache."""
        if self._catalog is not None:
            return await self._catalog.list_visible(
                user_id=user_id,
                delegatable_only=delegatable_only,
            )
        if self._repo is not None:
            if user_id:
                items = await self._repo.list_visible(user_id)
            else:
                items = await self._repo.list_public()
        else:
            items = self.list_agents(user_id=user_id)
        if delegatable_only:
            items = [a for a in items if a.is_directly_delegatable]
        return items
