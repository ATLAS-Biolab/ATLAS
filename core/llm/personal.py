"""Personal model selection and credential access contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

from core.llm.credentials import ProviderCredentials

PERSONAL_PREFIX = "personal:"
CUSTOM_MODEL_PREFIX = "custom:"
CUSTOM_OPENAI_BYOK_ID = "custom-openai"
CUSTOM_OPENAI_NEW_ID = "custom-openai:new"
CUSTOM_PROVIDER_PREFIX = "custom-openai:"


def is_custom_provider_id(provider_id: str) -> bool:
    if provider_id == CUSTOM_OPENAI_BYOK_ID:
        return True
    if not provider_id.startswith(CUSTOM_PROVIDER_PREFIX):
        return False
    slug = provider_id.removeprefix(CUSTOM_PROVIDER_PREFIX)
    return 1 <= len(slug) <= 32 and all(char in "0123456789abcdef" for char in slug)


def custom_provider_slug(provider_id: str) -> str:
    if provider_id == CUSTOM_OPENAI_BYOK_ID:
        return ""
    return provider_id.removeprefix(CUSTOM_PROVIDER_PREFIX)


def personal_access_key(model_id: str, *, custom_provider_id: str | None = None) -> str:
    if not custom_provider_id:
        return model_id
    slug = custom_provider_slug(custom_provider_id)
    if slug:
        return f"{CUSTOM_MODEL_PREFIX}{slug}:{model_id}"
    return f"{CUSTOM_MODEL_PREFIX}{model_id}"


def split_personal_key(access_key: str) -> tuple[str, str | None]:
    """Return ``(catalog_model_id, custom_provider_id | None)``."""
    if not access_key.startswith(CUSTOM_MODEL_PREFIX):
        return access_key, None
    rest = access_key.removeprefix(CUSTOM_MODEL_PREFIX)
    if ":" in rest:
        slug, model_id = rest.split(":", 1)
        if slug and model_id and all(char in "0123456789abcdef" for char in slug):
            return model_id, f"{CUSTOM_PROVIDER_PREFIX}{slug}"
    return rest, CUSTOM_OPENAI_BYOK_ID


@dataclass(frozen=True)
class PersonalModelAccess:
    user_id: str
    revisions: Mapping[str, str]
    provider_names: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def scope(self, model_id: str) -> str:
        return f"user:{self.user_id}:{self.revisions[model_id]}"


class PersonalCredentialPort(Protocol):
    async def access(self, user_id: str) -> PersonalModelAccess: ...

    async def authorize(
        self, *, user_id: str, model_id: str, revision: str
    ) -> ProviderCredentials: ...


class ModelAccessError(Exception):
    def __init__(self, code: str = "model_unavailable", status: int = 404) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
