"""LlmClient pool keyed by provider."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.llm.catalog import (
    LlmModel,
    LlmProvider,
    LlmProviderKind,
    ModelCatalog,
)
from core.llm.credentials import PLATFORM_SCOPE, CredentialStore, ProviderCredentials
from core.llm.errors import LlmApiError, NoModelAvailableError, is_image_unsupported
from core.llm.personal import (
    PERSONAL_PREFIX,
    ModelAccessError,
    PersonalCredentialPort,
    PersonalModelAccess,
    is_custom_provider_id,
    personal_access_key,
    split_personal_key,
)
from core.llm.router import SCRIPTED_PROVIDER_ID
from core.providers.llm import LlmClient
from core.providers.llm_clients.openai_compat import OpenAiCompatClient
from core.providers.llm_clients.public_https import UnsafeEndpoint, public_https_url
from core.providers.scripted_llm import ScriptedLlmClient

if TYPE_CHECKING:
    from core.llm.router import ResolvedModel


class UnconfiguredLlmClient:
    """Fail-closed fallback client when no LLM credentials are configured.

    Injected by the web composition root so chat turns surface a localized
    configuration error instead of a fake scripted assistant message.
    """

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        del model, messages, tools, kwargs
        raise NoModelAvailableError("no LLM credentials configured", code="no_llm_credentials")
        if False:  # pragma: no cover — keep async generator shape for LlmClient.stream
            yield {}

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del model, messages, tools, kwargs
        raise NoModelAvailableError("no LLM credentials configured", code="no_llm_credentials")


@dataclass(frozen=True)
class AvailableModel:
    model: LlmModel
    personal: bool = False
    custom_provider_id: str | None = None
    custom_provider_name: str | None = None

    @property
    def selection_id(self) -> str:
        if not self.personal:
            return self.model.id
        return (
            f"{PERSONAL_PREFIX}"
            f"{personal_access_key(self.model.id, custom_provider_id=self.custom_provider_id)}"
        )

    @property
    def provider_id(self) -> str:
        return self.custom_provider_id or self.model.provider_id

    @property
    def tool_calling_mode(self) -> str:
        return "openai" if self.custom_provider_id else self.model.tool_calling_mode


class LlmClientPool:
    def __init__(
        self,
        *,
        catalog: ModelCatalog,
        credentials: CredentialStore,
        fallback: LlmClient | None = None,
        egress_proxy: str = "",
    ) -> None:
        self._catalog = catalog
        self._credentials = credentials
        self._fallback = fallback or ScriptedLlmClient()
        self._egress_proxy = egress_proxy
        self.personal: PersonalCredentialPort | None = None
        # 键必须含凭证作用域：只按 provider 缓存会把用户 A 的 key 建出的客户端
        # 复用给 B，等于拿别人的账号发请求。
        self._cache: dict[tuple[str, str], LlmClient] = {}
        self._cache_meta: dict[tuple[str, str], tuple[LlmProvider, ProviderCredentials]] = {}
        self._retired: list[LlmClient] = []

    @property
    def catalog(self) -> ModelCatalog:
        return self._catalog

    def set_catalog(self, catalog: ModelCatalog) -> None:
        """Swap catalog; retain unchanged provider pools and retire changed/removed ones."""
        self._catalog = catalog
        for key in list(self._cache):
            provider_id = key[0]
            cached_meta = self._cache_meta.get(key)
            new_provider = catalog.get_provider(provider_id)
            new_creds = self._credentials.get_provider_credentials(provider_id)
            if (
                cached_meta is not None
                and new_provider is not None
                and new_creds is not None
                and (new_provider, new_creds) == cached_meta
            ):
                continue
            self._retired.append(self._cache.pop(key))
            self._cache_meta.pop(key, None)

    async def aclose_retired(self) -> None:
        """Gracefully retire pooled HTTP clients evicted by a catalog reload."""
        retired = self._retired
        self._retired = []
        for client in retired:
            await _retire_client(client)

    async def aclose(self) -> None:
        """Force-close all pooled HTTP clients and personal auth pools (shutdown)."""
        if self._cache:
            self._retired.extend(self._cache.values())
            self._cache.clear()
            self._cache_meta.clear()
        retired = self._retired
        self._retired = []
        for client in retired:
            await _aclose_client(client)
        if self.personal is not None:
            await _aclose_client(self.personal)

    def get(self, provider_id: str) -> LlmClient:
        """取 provider 客户端；缺凭证/未知 provider 直接报错。

        只有路由显式判定"整个部署都没有凭证"时才会传入 ``SCRIPTED_PROVIDER_ID``。
        除此之外绝不静默返回脚本客户端：那会把编造内容当成模型回答发给用户。
        """
        if provider_id == SCRIPTED_PROVIDER_ID:
            return self._fallback
        key = (provider_id, self.credential_scope(provider_id))
        if key in self._cache:
            return self._cache[key]
        provider = self._catalog.get_provider(provider_id)
        if provider is None:
            raise NoModelAvailableError(f"unknown or disabled provider: {provider_id}")
        creds = self._credentials.get_provider_credentials(provider_id)
        if creds is None:
            raise NoModelAvailableError(f"no credentials configured for provider: {provider_id}")
        client = self._build_client(provider, creds)
        self._cache[key] = client
        self._cache_meta[key] = (provider, creds)
        return client

    def credentialed_providers(self) -> frozenset[str]:
        return self._credentials.credentialed_provider_ids()

    async def available_models(
        self,
        user_id: str,
        *,
        provider_id: str | None = None,
    ) -> list[AvailableModel]:
        access = await self.personal.access(user_id) if self.personal else None
        platform = self.credentialed_providers()
        items: list[AvailableModel] = []
        custom_by_model: dict[str, list[str]] = {}
        if access is not None:
            for key in access.revisions:
                catalog_id, custom_pid = split_personal_key(key)
                if custom_pid is not None and (provider_id is None or provider_id == custom_pid):
                    custom_by_model.setdefault(catalog_id, []).append(custom_pid)
        for model in self._catalog.list_models(enabled_only=False):
            matches_catalog_provider = provider_id is None or model.provider_id == provider_id
            if (
                matches_catalog_provider
                and self._catalog.is_model_enabled(model.id)
                and model.provider_id in platform
            ):
                items.append(AvailableModel(model, personal=False))
            if matches_catalog_provider and access is not None and model.id in access.revisions:
                items.append(AvailableModel(model, personal=True))
            if access is not None:
                for custom_pid in sorted(
                    custom_by_model.get(model.id, ()),
                    key=lambda pid: (access.provider_names.get(pid, pid), pid),
                ):
                    items.append(
                        AvailableModel(
                            model,
                            personal=True,
                            custom_provider_id=custom_pid,
                            custom_provider_name=access.provider_names.get(custom_pid),
                        )
                    )
        return items

    def for_model(self, resolved: ResolvedModel) -> LlmClient:
        if resolved.personal_access is None:
            return self.get(resolved.provider_id)
        return self.personal_client(resolved.personal_access_key, resolved.personal_access)

    def personal_client(self, model_id: str, access: PersonalModelAccess) -> LlmClient:
        if self.personal is None or model_id not in access.revisions:
            raise ModelAccessError()
        return _PersonalClient(self, self.personal, model_id, access)

    def credential_scope(self, provider_id: str) -> str:
        """当前调用者在该 provider 上用的是谁的 key（见 CredentialStore）。"""
        getter = getattr(self._credentials, "credential_scope", None)
        return getter(provider_id) if callable(getter) else PLATFORM_SCOPE

    def _build_client(self, provider: LlmProvider, creds: ProviderCredentials) -> LlmClient:
        if provider.kind.value == "openai_compat":
            default_base = provider.base_url or "https://api.openai.com/v1"
            return OpenAiCompatClient(
                credentials=creds,
                default_base_url=default_base,
                vertex=provider.google_cloud,
                public_endpoint=is_custom_provider_id(provider.id),
                egress_proxy=self._egress_proxy,
            )
        if provider.kind.value == "openai_responses":
            from core.providers.llm_clients.openai_responses import OpenAiResponsesClient

            default_base = provider.base_url or "https://api.openai.com/v1"
            return OpenAiResponsesClient(
                credentials=creds,
                default_base_url=default_base,
                egress_proxy=self._egress_proxy,
            )
        if provider.kind.value == "anthropic":
            from core.providers.llm_clients.anthropic import AnthropicClient

            default_base = provider.base_url or "https://api.anthropic.com"
            return AnthropicClient(
                credentials=creds,
                default_base_url=default_base,
                vertex=provider.google_cloud,
                egress_proxy=self._egress_proxy,
            )
        if provider.kind.value == "google":
            from core.providers.llm_clients.google import GoogleClient

            default_base = (
                provider.base_url or "https://generativelanguage.googleapis.com/v1beta/models"
            )
            return GoogleClient(
                credentials=creds,
                default_base_url=default_base,
                vertex=provider.google_cloud,
                egress_proxy=self._egress_proxy,
            )
        raise NoModelAvailableError(f"unsupported provider kind: {provider.kind.value}")


class _PersonalClient:
    def __init__(
        self,
        pool: LlmClientPool,
        port: PersonalCredentialPort,
        model_id: str,
        access: PersonalModelAccess,
    ) -> None:
        self._pool = pool
        self._port = port
        self._model_id = model_id
        self._access = access

    async def _client(self) -> tuple[LlmClient, str]:
        credentials = await self._port.authorize(
            user_id=self._access.user_id,
            model_id=self._model_id,
            revision=self._access.revisions[self._model_id],
        )
        if not credentials.personal:
            raise ModelAccessError("byok_configuration_changed", 409)
        catalog_id, custom_pid = split_personal_key(self._model_id)
        model = self._pool._catalog.get_model(catalog_id)
        if not model or not model.byok_enabled:
            raise ModelAccessError()
        if custom_pid:
            try:
                checked = public_https_url(credentials.base_url or "")
            except UnsafeEndpoint:
                raise ModelAccessError("byok_configuration_changed", 409) from None
            provider = LlmProvider(
                id=custom_pid,
                display_name=self._access.provider_names.get(custom_pid, "Custom Endpoint"),
                kind=LlmProviderKind.OPENAI_COMPAT,
                base_url=str(checked).rstrip("/"),
                supports_tools=True,
            )
            return self._pool._build_client(provider, credentials), model.api_model()
        provider = self._pool._catalog.get_provider(model.provider_id)
        if not provider:
            raise ModelAccessError()
        if not provider.matches_personal_endpoint(credentials.base_url):
            raise ModelAccessError("byok_configuration_changed", 409)
        return self._pool._build_client(provider, credentials), model.api_model()

    async def stream(self, *, model: str, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        client, wire_model = await self._client()
        try:
            async with contextlib.aclosing(client.stream(model=wire_model, **kwargs)) as parts:
                async for part in parts:
                    yield part
        except LlmApiError as exc:
            raise _safe_personal_error(exc) from None
        except Exception:
            raise LlmApiError("personal_provider_error") from None
        finally:
            await _aclose_client(client)

    async def complete(self, *, model: str, **kwargs: Any) -> dict[str, Any]:
        client, wire_model = await self._client()
        try:
            return await client.complete(model=wire_model, **kwargs)
        except LlmApiError as exc:
            raise _safe_personal_error(exc) from None
        except Exception:
            raise LlmApiError("personal_provider_error") from None
        finally:
            await _aclose_client(client)


async def _retire_client(client: Any) -> None:
    retire = getattr(client, "retire", None)
    if callable(retire):
        with contextlib.suppress(Exception):
            await retire()
        return
    await _aclose_client(client)


async def _aclose_client(client: Any) -> None:
    closer = getattr(client, "aclose", None)
    if callable(closer):
        with contextlib.suppress(Exception):
            await closer()


def _safe_personal_error(exc: LlmApiError) -> LlmApiError | ModelAccessError:
    if exc.status_code in {401, 403}:
        return ModelAccessError("byok_credential_invalid", 422)
    return LlmApiError(
        "model does not support image input"
        if is_image_unsupported(exc)
        else "personal_provider_error",
        status_code=exc.status_code,
        retry_after=exc.retry_after,
        error_class=exc.error_class,
        retryable=exc.retryable,
    )
