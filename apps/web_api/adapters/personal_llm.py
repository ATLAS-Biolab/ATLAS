"""Persist and authorize the signed-in user's model bindings."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import MappingProxyType
from urllib.parse import urlsplit
from uuid import uuid4

from core.llm.catalog import (
    GOOGLE_CLOUD_BYOK_ID,
    GOOGLE_PROJECT_ENDPOINT,
    LlmModel,
    LlmProvider,
    ModelCatalog,
    google_project_endpoint,
    google_project_from_endpoint,
)
from core.llm.credentials import ProviderCredentials
from core.llm.encryption import EncryptionError, decrypt_secret, encrypt_secret
from core.llm.personal import (
    CUSTOM_OPENAI_BYOK_ID,
    CUSTOM_OPENAI_NEW_ID,
    CUSTOM_PROVIDER_PREFIX,
    ModelAccessError,
    PersonalModelAccess,
    is_custom_provider_id,
    personal_access_key,
    split_personal_key,
)
from core.providers.llm_clients.google_auth import (
    GoogleAccessTokenCache,
    InvalidServiceAccountError,
    is_service_account_json,
    parse_service_account_json,
    serialize_service_account,
)
from core.providers.llm_clients.public_https import (
    UnsafeEndpoint,
    public_https_url,
    resolve_public_ip,
)
from core.providers.storage import DatabaseAdapter

MAX_CUSTOM_ENDPOINTS_PER_USER = 20


class PersonalModels:
    def __init__(
        self,
        db: DatabaseAdapter,
        catalog: Callable[[], ModelCatalog],
        enabled: Callable[[], Awaitable[bool]],
        encryption_key: str,
        egress_proxy: str = "",
    ) -> None:
        self._db = db
        self._catalog = catalog
        self._enabled = enabled
        self._key = encryption_key
        self._google_tokens = GoogleAccessTokenCache(egress_proxy=egress_proxy)

    async def aclose(self) -> None:
        await self._google_tokens.aclose()

    async def available(self) -> bool:
        return await self._enabled() and len(self._key.strip()) >= 32

    async def _require_available(self) -> None:
        if not await self._enabled():
            raise ModelAccessError("byok_disabled", 403)
        if len(self._key.strip()) < 32:
            raise ModelAccessError("byok_unavailable", 503)

    async def _rows(self, user_id: str) -> list[dict]:
        return await self._db.fetch_all(
            "SELECT b.provider_id, b.endpoint, b.model_ids, b.revision, b.updated_at "
            "FROM personal_llm_bindings b JOIN users u ON u.id = b.user_id "
            "WHERE b.user_id = ? AND u.is_active = 1 AND u.is_banned = 0 "
            "AND u.account_state = 'active'",
            {"user_id": user_id},
        )

    async def options(self, user_id: str) -> list[dict]:
        saved = {row["provider_id"]: row for row in await self._rows(user_id)}
        custom_rows = {pid: saved.pop(pid) for pid in list(saved) if is_custom_provider_id(pid)}
        catalog = self._catalog()
        items = []
        available = await self.available()
        cloud_providers = []
        for provider in catalog.list_providers(enabled_only=False):
            if provider.google_cloud:
                cloud_providers.append(provider)
                continue
            row = saved.pop(provider.id, None)
            base = provider.personal_base_url()
            models = (
                [
                    m
                    for m in catalog.list_models(provider_id=provider.id, enabled_only=False)
                    if m.byok_enabled
                ]
                if base
                else []
            )
            item = self._option(provider.id, provider.display_name, base, models, row, available)
            item["requires_key"] = not row or not provider.matches_personal_endpoint(
                row["endpoint"]
            )
            items.append(item)
        if cloud_providers:
            rows = {provider.id: saved.pop(provider.id, None) for provider in cloud_providers}
            models = sorted(
                [
                    model
                    for provider in cloud_providers
                    if provider.personal_base_url()
                    for model in catalog.list_models(provider_id=provider.id, enabled_only=False)
                    if model.byok_enabled
                ],
                key=lambda model: model.display_name,
            )
            items.append(self._google_option(cloud_providers, models, rows, available))
        for provider_id, row in saved.items():
            items.append(self._option(provider_id, provider_id, None, [], row, available))
        items.sort(key=lambda item: item["display_name"])
        items.extend(self._custom_options(catalog, custom_rows, available))
        return items

    def _custom_options(
        self,
        catalog: ModelCatalog,
        rows: dict[str, dict],
        available: bool,
    ) -> list[dict]:
        models, provider_labels = _custom_catalog_models(catalog)
        allowed_ids = {model.id for model in models}
        model_items = [
            {
                "model_id": model.id,
                "display_name": model.display_name,
                "provider_id": model.provider_id,
                "provider_name": provider_labels[model.provider_id],
            }
            for model in models
        ]
        configured_items: list[dict] = []
        for pid, row in rows.items():
            raw_selected, raw_name = _parse_custom_payload(row)
            selected = [model_id for model_id in raw_selected if model_id in allowed_ids]
            endpoint = _valid_custom_endpoint(row["endpoint"]) if selected else None
            if endpoint is None:
                continue
            configured_items.append(
                {
                    "provider_id": pid,
                    "display_name": _custom_display_name(raw_name, endpoint),
                    "credential_kind": "custom_openai",
                    "endpoint": endpoint,
                    "configurable": bool(available and models),
                    "models": model_items,
                    "selected_model_ids": selected,
                    "configured": True,
                    "updated_at": row["updated_at"],
                    "requires_key": False,
                }
            )
        configured_items.sort(key=lambda item: (item["display_name"].lower(), item["provider_id"]))
        has_legacy_id = any(
            item["provider_id"] == CUSTOM_OPENAI_BYOK_ID for item in configured_items
        )
        creator_id = CUSTOM_OPENAI_NEW_ID if has_legacy_id else CUSTOM_OPENAI_BYOK_ID
        configured_items.append(
            {
                "provider_id": creator_id,
                "display_name": "Custom Endpoint (OpenAI)",
                "credential_kind": "custom_openai",
                "endpoint": None,
                "configurable": bool(
                    available and models and len(configured_items) < MAX_CUSTOM_ENDPOINTS_PER_USER
                ),
                "models": model_items,
                "selected_model_ids": [],
                "configured": False,
                "updated_at": None,
                "requires_key": True,
            }
        )
        return configured_items

    def _google_option(
        self,
        providers: list[LlmProvider],
        models: list[LlmModel],
        rows: dict[str, dict | None],
        available: bool,
    ) -> dict:
        shared = rows.get(GOOGLE_CLOUD_BYOK_ID)
        project = google_project_from_endpoint(shared["endpoint"]) if shared else None
        row = shared if project else None
        legacy = [entry for entry in rows.values() if entry is not None]
        if not row and legacy:
            latest = max(legacy, key=lambda entry: entry["updated_at"])
            selected = sorted(
                {model for entry in legacy for model in json.loads(entry["model_ids"])}
            )
            row = {**latest, "model_ids": json.dumps(selected)}
        item = self._option(
            GOOGLE_CLOUD_BYOK_ID,
            "Google Cloud",
            GOOGLE_PROJECT_ENDPOINT,
            models,
            row,
            available,
        )
        requires_key = project is None
        if requires_key:
            projects = {
                provider.project_from_endpoint(entry["endpoint"])
                for provider in providers
                if (entry := rows[provider.id])
            }
            if len(projects) == 1:
                project = next(iter(projects))
        item.update(
            credential_kind="google_service_account",
            project_id=project,
            requires_key=requires_key,
        )
        return item

    def _option(self, provider_id, display_name, endpoint, models, row, available) -> dict:
        selected = json.loads(row["model_ids"]) if row else []
        return {
            "provider_id": provider_id,
            "display_name": display_name,
            "endpoint": endpoint,
            "configurable": bool(available and models),
            "models": [
                {"model_id": model.id, "display_name": model.display_name} for model in models
            ],
            "selected_model_ids": selected if isinstance(selected, list) else [],
            "configured": row is not None,
            "updated_at": row["updated_at"] if row else None,
            "requires_key": True,
        }

    async def save(
        self,
        user_id: str,
        provider_id: str,
        model_ids: list[str],
        api_key: str | None,
        *,
        project_id: str | None = None,
        base_url: str | None = None,
        display_name: str | None = None,
    ) -> dict:
        await self._require_available()
        catalog = self._catalog()
        if provider_id == CUSTOM_OPENAI_NEW_ID or is_custom_provider_id(provider_id):
            return await self._save_custom(
                user_id,
                catalog,
                provider_id,
                model_ids,
                api_key,
                base_url=base_url,
                project_id=project_id,
                display_name=display_name,
            )
        if base_url is not None or display_name is not None:
            raise ModelAccessError("invalid_byok_input", 400)
        is_google = provider_id == GOOGLE_CLOUD_BYOK_ID
        secret_to_store = api_key
        effective_project_id = project_id
        if is_google and api_key is not None and is_service_account_json(api_key):
            try:
                sa = parse_service_account_json(api_key)
            except InvalidServiceAccountError:
                raise ModelAccessError("invalid_byok_input", 400) from None
            effective_project_id = project_id or sa.project_id
            secret_to_store = serialize_service_account(sa)
        else:
            _validate_api_key(api_key)
        endpoint = google_project_endpoint(effective_project_id) if is_google else None
        providers = (
            catalog.list_providers(enabled_only=False)
            if is_google
            else [catalog.get_provider(provider_id)]
        )
        allowed = set()
        for provider in providers:
            if not provider:
                continue
            if provider.google_cloud != is_google or not provider.personal_endpoint(
                effective_project_id
            ):
                continue
            if not is_google:
                endpoint = provider.personal_endpoint(effective_project_id)
            allowed.update(
                m.id
                for m in catalog.list_models(provider_id=provider.id, enabled_only=False)
                if m.byok_enabled
            )
        if (
            not endpoint
            or not model_ids
            or len(set(model_ids)) != len(model_ids)
            or not set(model_ids) <= allowed
        ):
            raise ModelAccessError("invalid_byok_input", 400)
        result = await self._save_binding(
            user_id, provider_id, endpoint, model_ids, json.dumps(model_ids), secret_to_store
        )
        if is_google:
            self._google_tokens.invalidate_prefix(f"{user_id}:")
        return result

    async def _save_custom(
        self,
        user_id: str,
        catalog: ModelCatalog,
        provider_id: str,
        model_ids: list[str],
        api_key: str | None,
        *,
        base_url: str | None,
        project_id: str | None,
        display_name: str | None,
    ) -> dict:
        if project_id is not None or not base_url:
            raise ModelAccessError("invalid_byok_input", 400)
        if display_name is not None:
            clean_label = display_name.strip()
            if not 1 <= len(clean_label) <= 60 or any(ord(c) < 32 for c in clean_label):
                raise ModelAccessError("invalid_byok_input", 400)
        else:
            clean_label = None
        custom_models, _ = _custom_catalog_models(catalog)
        allowed = {m.id for m in custom_models}
        if not model_ids or len(set(model_ids)) != len(model_ids) or not set(model_ids) <= allowed:
            raise ModelAccessError("invalid_byok_input", 400)
        _validate_api_key(api_key)
        try:
            url = public_https_url(base_url)
            await resolve_public_ip(url)
        except UnsafeEndpoint:
            raise ModelAccessError("byok_unsafe_endpoint", 400) from None
        endpoint = str(url).rstrip("/")
        existing = {
            row["provider_id"]: row
            for row in await self._rows(user_id)
            if is_custom_provider_id(row["provider_id"])
        }
        active_existing = {
            pid: row
            for pid, row in existing.items()
            if _parse_custom_payload(row)[0] and _valid_custom_endpoint(row["endpoint"])
        }
        creating = provider_id == CUSTOM_OPENAI_NEW_ID or (
            provider_id == CUSTOM_OPENAI_BYOK_ID and CUSTOM_OPENAI_BYOK_ID not in active_existing
        )
        cleanup_stale_legacy = False
        if creating:
            if api_key is None or len(active_existing) >= MAX_CUSTOM_ENDPOINTS_PER_USER:
                raise ModelAccessError("invalid_byok_input", 400)
            target_id = f"{CUSTOM_PROVIDER_PREFIX}{uuid4().hex[:12]}"
            cleanup_stale_legacy = (
                CUSTOM_OPENAI_BYOK_ID in existing and CUSTOM_OPENAI_BYOK_ID not in active_existing
            )
        else:
            if provider_id not in active_existing:
                raise ModelAccessError("invalid_byok_input", 400)
            target_id = provider_id
            if clean_label is None:
                clean_label = _parse_custom_payload(active_existing[provider_id])[1]
        stored_name = _custom_display_name(clean_label, endpoint)
        payload = json.dumps({"models": model_ids, "name": stored_name})
        return await self._save_binding(
            user_id,
            target_id,
            endpoint,
            model_ids,
            payload,
            api_key,
            cleanup_stale_legacy=cleanup_stale_legacy,
        )

    async def _save_binding(
        self,
        user_id: str,
        provider_id: str,
        endpoint: str,
        model_ids: list[str],
        stored_models: str,
        api_key: str | None,
        *,
        cleanup_stale_legacy: bool = False,
    ) -> dict:
        params = {
            "user": user_id,
            "provider": provider_id,
            "endpoint": endpoint,
            "models": stored_models,
            "revision": uuid4().hex,
            "updated": datetime.now(UTC).isoformat(),
        }
        if api_key is None:
            changed = await self._db.execute(
                "UPDATE personal_llm_bindings SET model_ids = ?, revision = ?, updated_at = ? "
                "WHERE user_id = ? AND provider_id = ? AND endpoint = ?",
                {
                    key: params[key]
                    for key in ("models", "revision", "updated", "user", "provider", "endpoint")
                },
            )
            if not changed:
                raise ModelAccessError("invalid_byok_input", 400)
        else:
            params["secret"] = encrypt_secret(
                json.dumps([user_id, provider_id, endpoint, api_key]), secret=self._key
            )
            async with self._db.transaction():
                await self._db.execute(
                    "INSERT INTO personal_llm_bindings (user_id, provider_id, endpoint, model_ids, "
                    "revision, updated_at, ciphertext) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(user_id, provider_id) DO UPDATE SET endpoint = excluded.endpoint, "
                    "model_ids = excluded.model_ids, revision = excluded.revision, "
                    "updated_at = excluded.updated_at, ciphertext = excluded.ciphertext",
                    params,
                )
                if provider_id == GOOGLE_CLOUD_BYOK_ID:
                    await self._delete_google_rows(user_id, include_shared=False)
                if cleanup_stale_legacy:
                    await self._delete_row(user_id, CUSTOM_OPENAI_BYOK_ID)
        return {
            "provider_id": provider_id,
            "model_ids": model_ids,
            "stored": True,
            "updated_at": params["updated"],
        }

    async def delete(self, user_id: str, provider_id: str) -> None:
        if provider_id == GOOGLE_CLOUD_BYOK_ID:
            async with self._db.transaction():
                await self._delete_google_rows(user_id, include_shared=True)
            self._google_tokens.invalidate_prefix(f"{user_id}:")
            return
        await self._delete_row(user_id, provider_id)

    async def _delete_google_rows(self, user_id: str, *, include_shared: bool) -> None:
        if include_shared:
            await self._delete_row(user_id, GOOGLE_CLOUD_BYOK_ID)
        for provider in self._catalog().list_providers(enabled_only=False):
            if provider.google_cloud and provider.id != GOOGLE_CLOUD_BYOK_ID:
                await self._delete_row(user_id, provider.id)

    async def _delete_row(self, user_id: str, provider_id: str) -> None:
        await self._db.execute(
            "DELETE FROM personal_llm_bindings WHERE user_id = ? AND provider_id = ?",
            {"user_id": user_id, "provider_id": provider_id},
        )

    async def access(self, user_id: str) -> PersonalModelAccess:
        revisions: dict[str, str] = {}
        provider_names: dict[str, str] = {}
        if user_id and await self.available():
            catalog = self._catalog()
            rows = {row["provider_id"]: row for row in await self._rows(user_id)}
            for provider in catalog.list_providers(enabled_only=False):
                if not (row := _binding_for(provider, rows)):
                    continue
                if not _outbound_endpoint(provider, row):
                    continue
                selected = set(_selected_list(row))
                for model in catalog.list_models(provider_id=provider.id, enabled_only=False):
                    if model.byok_enabled and model.id in selected:
                        revisions[model.id] = row["revision"]
            all_models = [
                model for model in catalog.list_models(enabled_only=False) if model.byok_enabled
            ]
            for pid, custom_row in rows.items():
                if not is_custom_provider_id(pid):
                    continue
                endpoint = _valid_custom_endpoint(custom_row["endpoint"])
                raw_selected, raw_name = _parse_custom_payload(custom_row)
                selected = set(raw_selected)
                if not endpoint or not selected:
                    continue
                provider_names[pid] = _custom_display_name(raw_name, endpoint)
                for model in all_models:
                    if model.id in selected:
                        revisions[personal_access_key(model.id, custom_provider_id=pid)] = (
                            custom_row["revision"]
                        )
        return PersonalModelAccess(
            user_id, MappingProxyType(revisions), MappingProxyType(provider_names)
        )

    async def authorize(self, *, user_id: str, model_id: str, revision: str) -> ProviderCredentials:
        await self._require_available()
        catalog_id, custom_pid = split_personal_key(model_id)
        model = self._catalog().get_model(catalog_id)
        if model is None or not model.byok_enabled:
            raise ModelAccessError()
        if custom_pid:
            rows = await self._credential_rows(user_id, custom_pid, custom_pid)
            row = rows.get(custom_pid)
            if (
                not row
                or not (endpoint := _valid_custom_endpoint(row["endpoint"]))
                or catalog_id not in _parse_custom_payload(row)[0]
                or row["revision"] != revision
            ):
                raise ModelAccessError("byok_configuration_changed", 409)
            return self._decrypt_binding(row, user_id, endpoint)
        provider = self._catalog().get_provider(model.provider_id)
        if not provider:
            raise ModelAccessError()
        group_id = GOOGLE_CLOUD_BYOK_ID if provider.google_cloud else provider.id
        rows = await self._credential_rows(user_id, provider.id, group_id)
        row = _binding_for(provider, rows)
        if (
            not row
            or not (endpoint := _outbound_endpoint(provider, row))
            or catalog_id not in _selected_list(row)
            or row["revision"] != revision
        ):
            raise ModelAccessError("byok_configuration_changed", 409)
        creds = self._decrypt_binding(row, user_id, endpoint)
        if provider.google_cloud and is_service_account_json(creds.api_key):
            try:
                sa = parse_service_account_json(creds.api_key)
            except InvalidServiceAccountError:
                raise ModelAccessError("byok_credential_invalid", 422) from None
            token = await self._google_tokens.get_token(f"{user_id}:{row['revision']}", sa)
            return ProviderCredentials(token, endpoint, personal=True)
        return creds

    async def has_any_binding(self, user_id: str) -> bool:
        row = await self._db.fetch_one(
            "SELECT 1 AS ok FROM personal_llm_bindings WHERE user_id = ? LIMIT 1",
            {"user": user_id},
        )
        return row is not None

    async def _credential_rows(
        self, user_id: str, provider_id: str, group_id: str
    ) -> dict[str, dict]:
        rows = await self._db.fetch_all(
            "SELECT b.* FROM personal_llm_bindings b JOIN users u ON u.id = b.user_id "
            "WHERE b.user_id = ? AND b.provider_id IN (?, ?) AND u.is_active = 1 "
            "AND u.is_banned = 0 AND u.account_state = 'active'",
            {"user": user_id, "provider": provider_id, "group": group_id},
        )
        return {row["provider_id"]: row for row in rows}

    def _decrypt_binding(self, row: dict, user_id: str, endpoint: str) -> ProviderCredentials:
        try:
            owner, bound_provider, bound_endpoint, key = json.loads(
                decrypt_secret(row["ciphertext"], secret=self._key)
            )
            if (owner, bound_provider, bound_endpoint) != (
                user_id,
                row["provider_id"],
                row["endpoint"],
            ):
                raise ValueError("invalid credential binding")
            if not isinstance(key, str) or not key:
                raise ValueError("invalid credential")
        except (EncryptionError, TypeError, ValueError):
            raise ModelAccessError("byok_credential_invalid", 422) from None
        return ProviderCredentials(key, endpoint, personal=True)

    async def record_job(
        self, session_id: str, job_id: str, user_id: str, selection_id: str
    ) -> None:
        await self._db.execute(
            "INSERT INTO personal_llm_jobs (session_id, job_id, user_id, selection_id) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(session_id, job_id) DO NOTHING",
            {"session": session_id, "job": job_id, "user": user_id, "selection": selection_id},
        )

    async def claim_job(self, session_id: str, job_id: str) -> tuple[str, str] | None:
        params = {"session": session_id, "job": job_id}
        row = await self._db.fetch_one(
            "SELECT user_id, selection_id FROM personal_llm_jobs WHERE session_id = ? AND job_id = ?",
            params,
        )
        if row is None:
            return None
        claimed = await self._db.execute(
            "UPDATE personal_llm_jobs SET claimed = 1 WHERE session_id = ? AND job_id = ? "
            "AND claimed = 0",
            params,
        )
        return (row["user_id"], row["selection_id"]) if claimed else ("", "")


def _binding_for(provider: LlmProvider, rows: dict[str, dict]) -> dict | None:
    if provider.google_cloud:
        shared = rows.get(GOOGLE_CLOUD_BYOK_ID)
        if shared and google_project_from_endpoint(shared["endpoint"]):
            return shared
    return rows.get(provider.id)


def _validate_api_key(api_key: str | None) -> None:
    if api_key is not None and (
        not 0 < len(api_key) <= 8192 or any(not 33 <= ord(char) <= 126 for char in api_key)
    ):
        raise ModelAccessError("invalid_byok_input", 400)


def _outbound_endpoint(provider: LlmProvider, row: dict) -> str | None:
    endpoint = row["endpoint"]
    if (
        provider.google_cloud
        and row["provider_id"] == GOOGLE_CLOUD_BYOK_ID
        and (project := google_project_from_endpoint(endpoint))
    ):
        return provider.personal_endpoint(project)
    if provider.matches_personal_endpoint(endpoint):
        return endpoint
    return None


def _valid_custom_endpoint(endpoint: str | None) -> str | None:
    if not endpoint:
        return None
    try:
        return str(public_https_url(endpoint)).rstrip("/")
    except UnsafeEndpoint:
        return None


def _selected_list(row: dict | None) -> list[str]:
    if not row:
        return []
    raw = json.loads(row["model_ids"])
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def _parse_custom_payload(row: dict | None) -> tuple[list[str], str | None]:
    if not row:
        return [], None
    raw = json.loads(row["model_ids"])
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, str)], None
    if isinstance(raw, dict) and isinstance(raw.get("models"), list):
        models = [item for item in raw["models"] if isinstance(item, str)]
        name = raw.get("name")
        clean_name = name.strip() if isinstance(name, str) and name.strip() else None
        return models, clean_name
    return [], None


def _custom_display_name(name: str | None, endpoint: str) -> str:
    if name and name.strip():
        return name.strip()
    return urlsplit(endpoint).hostname or "Custom Endpoint"


def _custom_catalog_models(catalog: ModelCatalog) -> tuple[list[LlmModel], dict[str, str]]:
    """Return deduplicated catalog models for custom OpenAI-compatible endpoints.

    Prefers native direct-provider entries over mirror entries (e.g. keeps
    ``deepseek-flash`` over Doubao's ``deepseek-v4-1-flash-261214``, and keeps
    direct OpenAI/Anthropic IDs over Google Cloud Vertex duplicates).
    """
    providers = {p.id: p for p in catalog.list_providers(enabled_only=False)}
    provider_labels = {
        pid: ("Google Cloud" if p.google_cloud else p.display_name) for pid, p in providers.items()
    }
    candidates = [
        m
        for m in catalog.list_models(enabled_only=False)
        if m.byok_enabled and m.provider_id in providers
    ]

    def _priority(model: LlmModel) -> tuple[int, int, int, str]:
        provider = providers[model.provider_id]
        pid = model.provider_id.lower()
        native = 0 if pid in model.display_name.lower() or pid in model.id.lower() else 1
        return (1 if provider.google_cloud else 0, 1 if model.wire_model else 0, native, model.id)

    candidates.sort(key=_priority)
    seen_wire: set[str] = set()
    seen_name: set[str] = set()
    deduped: list[LlmModel] = []
    for model in candidates:
        wire_key = model.api_model().strip().lower().removeprefix("google/")
        name_key = model.display_name.strip().lower()
        if wire_key in seen_wire or name_key in seen_name:
            continue
        seen_wire.add(wire_key)
        seen_name.add(name_key)
        deduped.append(model)
    deduped.sort(key=lambda m: (provider_labels[m.provider_id], m.display_name))
    return deduped, provider_labels
