"""Tenant-safe agent catalog service (caches public only; queries user-scoped from DB)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from core.agents.models import MAIN_AGENT_ID, AgentProfile

if TYPE_CHECKING:
    from core.agents.repository import AgentConfigRepository


class AgentCatalogService:
    """Authoritative catalog enforcing strict multi-tenant visibility.

    - ``scope='public'`` profiles are cached in memory for fast reads.
    - ``scope='user'`` profiles are NEVER placed in the shared public cache;
      they are fetched per ``user_id`` from ``AgentConfigRepository`` and
      strictly filtered by ``created_by == user_id``.
    """

    def __init__(self, repo: AgentConfigRepository | None = None) -> None:
        self._repo = repo
        self._public: dict[str, AgentProfile] = {}

    @property
    def repository(self) -> AgentConfigRepository | None:
        return self._repo

    def seed_public(self, profiles: list[AgentProfile]) -> None:
        """Replace in-memory public cache (used in tests or startup)."""
        self._public = {p.agent_id: p for p in profiles if p.scope == "public" and p.is_active}

    async def reload_public(self) -> int:
        """Reload all active public profiles from the database."""
        if self._repo is None:
            return len(self._public)
        public_rows = await self._repo.list_public()
        self._public = {p.agent_id: p for p in public_rows if p.is_active}
        return len(self._public)

    def upsert_public(self, profile: AgentProfile) -> None:
        """Update public cache entry (no-op for user-scoped profiles)."""
        if profile.scope != "public":
            return
        if profile.is_active:
            self._public[profile.agent_id] = profile
        else:
            self._public.pop(profile.agent_id, None)

    def remove_public(self, agent_id: str) -> None:
        self._public.pop(agent_id, None)

    def list_public_cached(self) -> list[AgentProfile]:
        return list(self._public.values())

    def get_public_cached(self, agent_id: str) -> AgentProfile | None:
        return self._public.get(agent_id)

    def get_primary_cached(self) -> AgentProfile | None:
        agent = self._public.get(MAIN_AGENT_ID)
        if agent is not None and agent.is_primary:
            return agent
        for candidate in self._public.values():
            if candidate.is_primary:
                return candidate
        return None

    async def list_visible(
        self,
        user_id: str | None = None,
        *,
        include_inactive: bool = False,
        delegatable_only: bool = False,
    ) -> list[AgentProfile]:
        """Return profiles visible to *user_id* (public + caller's own user-scoped)."""
        if self._repo is not None and (include_inactive or user_id):
            if user_id:
                items = await self._repo.list_visible(user_id, include_inactive=include_inactive)
            elif include_inactive:
                items = await self._repo.list_all_public(include_inactive=True)
            else:
                items = await self._repo.list_public()
        else:
            items = list(self._public.values())
        if delegatable_only:
            items = [a for a in items if a.is_directly_delegatable]
        return items

    async def resolve(
        self,
        agent_id: str,
        *,
        user_id: str | None = None,
        allow_inactive: bool = False,
    ) -> AgentProfile | None:
        """Resolve one profile if visible to *user_id* (never leaks other users' agents)."""
        needle = str(agent_id or "").strip()
        if not needle:
            return None
        cached = self._public.get(needle)
        if cached is not None:
            return cached
        if self._repo is None:
            return None
        found = await self._repo.find_by_id(needle)
        if found is None:
            return None
        if not allow_inactive and not found.is_active:
            return None
        if found.scope == "user" and (not user_id or found.created_by != user_id):
            return None
        if found.scope == "public" and found.is_active:
            self._public[found.agent_id] = found
        return found
