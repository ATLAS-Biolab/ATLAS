"""Image-gen client factory. Credentials reuse the LLM vendor env keys."""

from __future__ import annotations

from core.image_gen.catalog import ImageCatalog, ImageGenProviderKind
from core.image_gen.resolve import default_image_model
from core.llm.credentials import CredentialStore
from core.providers.image_gen import ImageGenClient
from core.providers.image_gen_clients.openai_images import OpenAiImagesClient


def build_image_gen_client(
    catalog: ImageCatalog,
    credentials: CredentialStore,
    *,
    enabled_ids: frozenset[str] | None = None,
) -> ImageGenClient | None:
    """None when no enabled model exists or the vendor has no API key."""
    model = default_image_model(catalog, enabled_ids=enabled_ids)
    if model is None:
        return None
    provider = catalog.get_provider(model.provider_id)
    if provider is None or not provider.enabled:
        return None
    creds = credentials.get_provider_credentials(provider.id)
    if creds is None:
        return None
    if provider.kind is ImageGenProviderKind.OPENAI_IMAGES:
        default_base = provider.base_url or "https://api.openai.com/v1"
        return OpenAiImagesClient(credentials=creds, default_base_url=default_base)
    return None
