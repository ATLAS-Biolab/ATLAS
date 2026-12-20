"""LLM provider and model catalog."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml

from core.config.models import ToolCallingMode

logger = logging.getLogger(__name__)

ThinkingMode = Literal["enabled", "disabled"]
# OpenAI-compat thinking wire: DeepSeek/豆包 ``thinking.type``；DashScope ``enable_thinking``；
# Google Gemini / OpenAI / Anthropic 及中转端点用标准 ``reasoning_effort``。
ThinkingParam = Literal["type", "enable_thinking", "reasoning_effort"]
# Chat Completions 输出上限字段：多数兼容接口用 ``max_tokens``；MiMo 用 ``max_completion_tokens``.
OutputTokenParam = Literal["max_tokens", "max_completion_tokens"]

TEXT_MODALITY = "text"
IMAGE_MODALITY = "image"


class ModalitySupport(StrEnum):
    """Tri-state capability answer for one input modality."""

    UNKNOWN = "unknown"
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"


class LlmProviderKind(StrEnum):
    OPENAI_COMPAT = "openai_compat"
    OPENAI_RESPONSES = "openai_responses"
    ANTHROPIC = "anthropic"
    GOOGLE = "google"


class ModelKind(StrEnum):
    LLM = "llm"
    EMBEDDING = "embedding"
    # 废弃：多模态是能力不是类别，视觉能力由 LlmModel.input_modalities 表达；
    # 保留枚举成员仅为兼容读取存量 yaml，加载期归一为 LLM。
    MULTIMODAL = "multimodal"
    IMAGE_GEN = "image_gen"
    ASR = "asr"
    TTS = "tts"


@dataclass(frozen=True)
class ModelEntry:
    """Unified governance projection across chat LLMs, image_gen, and embedding models."""

    id: str
    kind: ModelKind
    provider_id: str
    display_name: str
    enabled: bool = True
    dimensions: int | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class LlmProvider:
    id: str
    display_name: str
    kind: LlmProviderKind
    base_url: str | None = None
    supports_tools: bool = True
    enabled: bool = True
    thinking_param: ThinkingParam = "type"
    output_token_param: OutputTokenParam = "max_tokens"
    byok_base_url: str | None = None
    legacy_base_urls: tuple[str, ...] = ()
    google_cloud: bool = False

    def personal_base_url(self) -> str | None:
        endpoint = self.byok_base_url or self.base_url
        if not endpoint or not _safe_https(endpoint):
            return None
        if self.google_cloud and not _vertex_base(endpoint):
            return None
        return endpoint.rstrip("/")

    def _accepted_base_urls(self) -> tuple[str, ...]:
        primary = self.personal_base_url()
        if not primary:
            return ()
        extras = tuple(
            url.rstrip("/")
            for url in self.legacy_base_urls
            if url
            and _safe_https(url)
            and (not self.google_cloud or _vertex_base(url))
            and url.rstrip("/") != primary
        )
        return (primary, *extras)

    def personal_endpoint(self, project_id: str | None = None) -> str | None:
        base = self.personal_base_url()
        if not base:
            return None
        if not self.google_cloud:
            return base if project_id is None else None
        if project_id is None or not _GOOGLE_PROJECT.fullmatch(project_id):
            return None
        return base.replace("{project_id}", project_id)

    def project_from_endpoint(self, endpoint: str) -> str | None:
        if not self.google_cloud:
            return None
        clean = endpoint.rstrip("/")
        for base in self._accepted_base_urls():
            prefix, _, suffix = base.partition("{project_id}")
            if not (clean.startswith(prefix) and clean.endswith(suffix)):
                continue
            project_id = clean[len(prefix) : len(clean) - len(suffix) if suffix else None]
            if (
                _GOOGLE_PROJECT.fullmatch(project_id)
                and base.replace("{project_id}", project_id) == clean
            ):
                return project_id
        return None

    def matches_personal_endpoint(self, endpoint: str | None) -> bool:
        if not endpoint:
            return False
        clean = endpoint.rstrip("/")
        accepted = self._accepted_base_urls()
        if not self.google_cloud:
            return clean in accepted
        project_id = self.project_from_endpoint(clean)
        if not project_id:
            return False
        return any(base.replace("{project_id}", project_id) == clean for base in accepted)


_GOOGLE_PROJECT = re.compile(r"(?:[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20})")
GOOGLE_CLOUD_BYOK_ID = "google-cloud"
GOOGLE_PROJECT_ENDPOINT = "https://aiplatform.googleapis.com/v1/projects/{project_id}"


def google_project_endpoint(project_id: str | None) -> str | None:
    if project_id and _GOOGLE_PROJECT.fullmatch(project_id):
        return GOOGLE_PROJECT_ENDPOINT.format(project_id=project_id)
    return None


def google_project_from_endpoint(endpoint: str) -> str | None:
    project_id = endpoint.removeprefix(GOOGLE_PROJECT_ENDPOINT.partition("{")[0])
    return project_id if google_project_endpoint(project_id) == endpoint else None


def _vertex_base(endpoint: str) -> bool:
    return (
        endpoint.startswith(f"{GOOGLE_PROJECT_ENDPOINT}/") and endpoint.count("{project_id}") == 1
    )


def _safe_https(endpoint: str) -> bool:
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return False
    return bool(
        parsed.scheme == "https"
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
        and not any(char.isspace() or char == "\\" for char in endpoint)
    )


@dataclass(frozen=True)
class LlmModel:
    id: str
    provider_id: str
    display_name: str
    context_window: int
    max_output_tokens: int
    tool_calling_mode: ToolCallingMode
    # 声明的输入模态。空 tuple 表示"未声明"，不等于"不支持"：自建网关与用户自填
    # 模型无从声明能力，本地拒绝会把可用路由堵死，误判交给 provider 的真实错误。
    input_modalities: tuple[str, ...] = ()
    enabled: bool = True
    byok_enabled: bool = True
    wire_model: str | None = None
    # DeepSeek V4 等：enabled/disabled；None 表示不传，走提供商默认。
    thinking: ThinkingMode | None = None
    # 用户可选的思考强度；空 tuple 表示该模型不暴露强度（或根本不支持思考）。
    thinking_efforts: tuple[str, ...] = ()
    # 单次请求可携带的图片张数上限；None 表示不限制（由 provider 兜底）。
    max_images_per_request: int | None = None
    # OpenAI 专有的 image_url.detail 默认值；仅在 OpenAI Renderer 生效。
    default_image_detail: str = "auto"

    def api_model(self) -> str:
        """Provider API model name (may differ from catalog ``id``)."""
        return self.wire_model or self.id

    def image_support(self) -> ModalitySupport:
        if not self.input_modalities:
            return ModalitySupport.UNKNOWN
        if IMAGE_MODALITY in self.input_modalities:
            return ModalitySupport.SUPPORTED
        return ModalitySupport.UNSUPPORTED

    def accepts_images(self) -> bool:
        """能否给该模型送图；"未声明"按放行处理（见 ``input_modalities``）。"""
        return self.image_support() is not ModalitySupport.UNSUPPORTED

    def declares_image_support(self) -> bool:
        """是否**明确**声明支持图片；Auto 优先选型只认这一档。"""
        return self.image_support() is ModalitySupport.SUPPORTED

    def supports_thinking(self) -> bool:
        """目录声明了思考开关或强度，用户才能在选择器里调。"""
        return self.thinking is not None or bool(self.thinking_efforts)

    def default_thinking_enabled(self) -> bool:
        """未写用户偏好时：catalog 显式 disabled 为关，其余支持思考的型号为开。"""
        if not self.supports_thinking():
            return False
        return self.thinking != "disabled"

    def default_thinking_effort(self) -> str | None:
        if not self.thinking_efforts:
            return None
        if "high" in self.thinking_efforts:
            return "high"
        return self.thinking_efforts[0]

    def to_entry(self) -> ModelEntry:
        """Project this chat LLM into the unified admin governance view."""
        tags = ("vision",) if self.declares_image_support() else ()
        return ModelEntry(
            id=self.id,
            kind=ModelKind.LLM,
            provider_id=self.provider_id,
            display_name=self.display_name,
            enabled=self.enabled,
            tags=tags,
        )


MODEL_OVERRIDE_FIELDS = frozenset({"enabled", "display_name", "byok_enabled"})
ENTRY_OVERRIDE_FIELDS = frozenset({"enabled", "display_name", "dimensions", "tags"})
PROVIDER_OVERRIDE_FIELDS = frozenset({"enabled", "display_name"})
# Programmatic patch_provider() also allows updating byok_base_url (e.g. endpoint rotation);
# persisted DB overrides are restricted to PROVIDER_OVERRIDE_FIELDS in apply_db_overrides().
_PROVIDER_PATCH_FIELDS = PROVIDER_OVERRIDE_FIELDS | {"byok_base_url"}


class ModelCatalog:
    def __init__(
        self,
        *,
        providers: dict[str, LlmProvider],
        models: dict[str, LlmModel],
        auxiliary_models: dict[str, ModelEntry] | None = None,
    ) -> None:
        self._providers = providers
        self._models = models
        self._auxiliary: dict[str, ModelEntry] = dict(auxiliary_models or {})

    @classmethod
    def load(cls, path: Path | str) -> ModelCatalog:
        raw_path = Path(path)
        data = yaml.safe_load(raw_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"invalid catalog: {raw_path}")
        providers: dict[str, LlmProvider] = {}
        for item in data.get("providers") or []:
            provider = _parse_provider(item)
            providers[provider.id] = provider
        models: dict[str, LlmModel] = {}
        auxiliary: dict[str, ModelEntry] = {}
        for item in data.get("models") or []:
            kind = _parse_optional_kind(item)
            if kind is not None and kind is not ModelKind.LLM:
                entry = _parse_auxiliary_entry(item, kind=kind)
                auxiliary[entry.id] = entry
            else:
                model = _parse_model(item)
                models[model.id] = model
        for item in data.get("auxiliary_models") or []:
            entry = _parse_auxiliary_entry(item)
            if entry.kind is ModelKind.LLM:
                raise ValueError(
                    f"auxiliary_models entry {entry.id!r} cannot use kind=llm; "
                    "declare chat LLMs under models:"
                )
            auxiliary[entry.id] = entry
        return cls(providers=providers, models=models, auxiliary_models=auxiliary)

    def get_provider(self, provider_id: str) -> LlmProvider | None:
        return self._providers.get(provider_id)

    def get_model(self, model_id: str) -> LlmModel | None:
        return self._models.get(model_id)

    def is_model_enabled(self, model_id: str) -> bool:
        """Return whether a platform model and its provider are both enabled."""
        model = self._models.get(model_id)
        if model is None or not model.enabled:
            return False
        provider = self._providers.get(model.provider_id)
        return provider is None or provider.enabled

    def list_providers(self, *, enabled_only: bool = True) -> list[LlmProvider]:
        items = list(self._providers.values())
        if enabled_only:
            items = [p for p in items if p.enabled]
        return sorted(items, key=lambda p: p.display_name)

    def list_models(
        self,
        *,
        provider_id: str | None = None,
        enabled_only: bool = True,
        sort_by_name: bool = True,
    ) -> list[LlmModel]:
        items = list(self._models.values())
        if provider_id is not None:
            items = [m for m in items if m.provider_id == provider_id]
        if enabled_only:
            items = [m for m in items if self.is_model_enabled(m.id)]
        if sort_by_name:
            items.sort(key=lambda m: m.display_name)
        return items

    def merge_auxiliary(self, entries: list[ModelEntry]) -> None:
        """Overlay non-chat entries (e.g. image_gen from ImageCatalog) by id."""
        for entry in entries:
            if entry.kind is ModelKind.LLM:
                continue
            self._auxiliary[entry.id] = entry

    def get_entry(self, model_id: str) -> ModelEntry | None:
        """Look up any model (chat LLM or auxiliary) in the unified governance view."""
        model = self._models.get(model_id)
        if model is not None:
            return model.to_entry()
        return self._auxiliary.get(model_id)

    def list_entries(
        self,
        *,
        kind: ModelKind | None = None,
        enabled_only: bool = False,
    ) -> list[ModelEntry]:
        """List all models across chat LLMs and auxiliary kinds."""
        items: list[ModelEntry] = []
        if kind is None or kind is ModelKind.LLM:
            for model in self._models.values():
                if enabled_only and not self.is_model_enabled(model.id):
                    continue
                items.append(model.to_entry())
        if kind is not ModelKind.LLM:
            for entry in self._auxiliary.values():
                if kind is not None and entry.kind is not kind:
                    continue
                if enabled_only and not entry.enabled:
                    continue
                items.append(entry)
        return sorted(items, key=lambda item: item.id)

    def enabled_ids(self, *, kind: ModelKind) -> frozenset[str]:
        """Return enabled model ids for the given model kind."""
        return frozenset(entry.id for entry in self.list_entries(kind=kind, enabled_only=True))

    def patch_model(self, model_id: str, **fields: Any) -> LlmModel | None:
        model = self._models.get(model_id)
        if model is None:
            return None
        allowed = _sanitize_patch_fields(fields, MODEL_OVERRIDE_FIELDS)
        if not allowed:
            return model
        updated = replace(model, **allowed)
        self._models[model_id] = updated
        return updated

    def patch_entry(self, model_id: str, **fields: Any) -> ModelEntry | None:
        """Patch either a chat LLM or an auxiliary model entry in place."""
        if model_id in self._models:
            updated_llm = self.patch_model(model_id, **fields)
            return updated_llm.to_entry() if updated_llm is not None else None
        entry = self._auxiliary.get(model_id)
        if entry is None:
            return None
        allowed = _sanitize_patch_fields(fields, ENTRY_OVERRIDE_FIELDS)
        if not allowed:
            return entry
        updated = replace(entry, **allowed)
        self._auxiliary[model_id] = updated
        return updated

    def patch_provider(self, provider_id: str, **fields: Any) -> LlmProvider | None:
        provider = self._providers.get(provider_id)
        if provider is None:
            return None
        allowed = _sanitize_patch_fields(fields, _PROVIDER_PATCH_FIELDS)
        if not allowed:
            return provider
        updated = replace(provider, **allowed)
        self._providers[provider_id] = updated
        return updated

    def models_for_provider(self, provider_id: str) -> list[LlmModel]:
        return self.list_models(provider_id=provider_id)


def _sanitize_patch_fields(fields: dict[str, Any], allowlist: frozenset[str]) -> dict[str, Any]:
    """Filter and type-coerce admin/DB patch dicts without crashing on stale keys."""
    cleaned: dict[str, Any] = {}
    for key, value in fields.items():
        if key not in allowlist or value is None:
            continue
        if key in {"enabled", "byok_enabled"}:
            if isinstance(value, bool):
                cleaned[key] = value
        elif key == "display_name":
            if isinstance(value, str) and value.strip():
                cleaned[key] = value.strip()
        elif key == "dimensions":
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                cleaned[key] = value
        elif key == "byok_base_url":
            if isinstance(value, str) and _safe_https(value.strip()):
                cleaned[key] = value.strip().rstrip("/")
        elif key == "tags" and isinstance(value, (list, tuple)):
            cleaned[key] = tuple(str(item) for item in value if str(item).strip())
    return cleaned


def _parse_provider(raw: Any) -> LlmProvider:
    if not isinstance(raw, dict):
        raise ValueError("provider entry must be a mapping")
    kind = LlmProviderKind(str(raw.get("kind", "openai_compat")))
    endpoint = raw.get("byok_base_url")
    if endpoint and not _safe_https(endpoint):
        raise ValueError("BYOK requires an HTTPS base URL without embedded credentials")
    google_cloud = bool(raw.get("google_cloud"))
    if google_cloud:
        base = endpoint or raw.get("base_url") or ""
        if not _vertex_base(base) or not _safe_https(base):
            raise ValueError(
                "Google Cloud requires a fixed Vertex endpoint and project placeholder"
            )
    raw_legacy = raw.get("legacy_base_urls") or []
    if not isinstance(raw_legacy, list):
        raise ValueError("legacy_base_urls must be a list of HTTPS URLs")
    legacy_base_urls: list[str] = []
    for item in raw_legacy:
        legacy_url = str(item or "").strip().rstrip("/")
        if not legacy_url:
            continue
        if not _safe_https(legacy_url):
            raise ValueError("legacy_base_urls requires HTTPS URLs without embedded credentials")
        if google_cloud and not _vertex_base(legacy_url):
            raise ValueError("Google Cloud legacy_base_urls requires a fixed Vertex endpoint")
        legacy_base_urls.append(legacy_url)
    return LlmProvider(
        id=str(raw["id"]),
        display_name=str(raw.get("display_name", raw["id"])),
        kind=kind,
        base_url=raw.get("base_url"),
        supports_tools=bool(raw.get("supports_tools", True)),
        enabled=bool(raw.get("enabled", True)),
        thinking_param=_parse_thinking_param(raw.get("thinking_param")),
        output_token_param=_parse_output_token_param(raw.get("output_token_param")),
        byok_base_url=endpoint.rstrip("/") if endpoint else None,
        legacy_base_urls=tuple(legacy_base_urls),
        google_cloud=google_cloud,
    )


def _parse_model(raw: Any) -> LlmModel:
    if not isinstance(raw, dict):
        raise ValueError("model entry must be a mapping")
    mode = str(raw.get("tool_calling_mode", "openai"))
    if mode not in {"generic", "openai", "anthropic"}:
        mode = "openai"
    model_id = str(raw["id"])
    if model_id.startswith(("personal:", "custom:")):
        raise ValueError("personal: and custom: are reserved for user model selections")
    image_options = raw.get("image") if isinstance(raw.get("image"), dict) else {}
    max_images = image_options.get("max_images_per_request")
    return LlmModel(
        id=model_id,
        provider_id=str(raw["provider_id"]),
        display_name=str(raw.get("display_name", raw["id"])),
        context_window=int(raw.get("context_window", 8192)),
        max_output_tokens=int(raw.get("max_output_tokens", 4096)),
        tool_calling_mode=mode,  # type: ignore[arg-type]
        input_modalities=_parse_input_modalities(raw, model_id=model_id),
        enabled=bool(raw.get("enabled", True)),
        byok_enabled=bool(raw.get("byok_enabled", True)),
        wire_model=str(raw["wire_model"]) if raw.get("wire_model") else None,
        thinking=_parse_thinking(raw.get("thinking")),
        thinking_efforts=_parse_thinking_efforts(raw.get("thinking_efforts")),
        max_images_per_request=int(max_images) if max_images else None,
        default_image_detail=str(image_options.get("default_detail", "auto")),
    )


def _parse_optional_kind(raw: Any) -> ModelKind | None:
    if not isinstance(raw, dict) or raw.get("kind") is None:
        return None
    raw_kind = str(raw["kind"]).strip().lower()
    kind = ModelKind(raw_kind)
    if kind is ModelKind.MULTIMODAL:
        logger.warning(
            "model %s uses deprecated kind=multimodal; "
            "migrate to kind: llm plus input_modalities in the LLM catalog",
            raw.get("id"),
        )
        return ModelKind.LLM
    return kind


def _parse_auxiliary_entry(raw: Any, *, kind: ModelKind | None = None) -> ModelEntry:
    if not isinstance(raw, dict):
        raise ValueError("auxiliary model entry must be a mapping")
    resolved_kind = kind
    if resolved_kind is None:
        raw_kind = str(raw.get("kind") or ModelKind.EMBEDDING).strip().lower()
        resolved_kind = ModelKind(raw_kind)
        if resolved_kind is ModelKind.MULTIMODAL:
            logger.warning(
                "model %s uses deprecated kind=multimodal; "
                "migrate to kind: llm plus input_modalities in the LLM catalog",
                raw.get("id"),
            )
            resolved_kind = ModelKind.LLM
    tags = raw.get("tags") or []
    return ModelEntry(
        id=str(raw["id"]),
        kind=resolved_kind,
        provider_id=str(raw.get("provider_id") or "local"),
        display_name=str(raw.get("display_name") or raw["id"]),
        enabled=bool(raw.get("enabled", True)),
        dimensions=int(raw["dimensions"]) if raw.get("dimensions") else None,
        tags=tuple(str(t) for t in tags) if isinstance(tags, list) else (),
    )


def _parse_input_modalities(raw: dict[str, Any], *, model_id: str) -> tuple[str, ...]:
    declared = raw.get("input_modalities")
    if declared is not None:
        if not isinstance(declared, list):
            raise ValueError(f"input_modalities must be a list: {model_id}")
        seen = (str(item).strip().lower() for item in declared)
        return tuple(dict.fromkeys(item for item in seen if item))
    # 兼容旧字段。只有显式 true 才归一：supports_vision: false 与字段缺省一样
    # 都是"未声明"，把它读成"明确不支持"会让存量目录集体丧失送图资格。
    if raw.get("supports_vision"):
        logger.warning(
            "model %s uses deprecated supports_vision; migrate to input_modalities: [text, image]",
            model_id,
        )
        return (TEXT_MODALITY, IMAGE_MODALITY)
    return ()


def _parse_thinking(raw: Any) -> ThinkingMode | None:
    if raw is None or raw == "":
        return None
    value = str(raw).strip().lower()
    if value in {"enabled", "disabled"}:
        return value  # type: ignore[return-value]
    raise ValueError(f"invalid thinking mode: {raw!r} (expected enabled|disabled)")


def _parse_thinking_param(raw: Any) -> ThinkingParam:
    if raw is None or raw == "":
        return "type"
    value = str(raw).strip().lower()
    if value in {"type", "enable_thinking", "reasoning_effort"}:
        return value  # type: ignore[return-value]
    raise ValueError(
        f"invalid thinking_param: {raw!r} (expected type|enable_thinking|reasoning_effort)"
    )


def _parse_output_token_param(raw: Any) -> OutputTokenParam:
    if raw is None or raw == "":
        return "max_tokens"
    value = str(raw).strip().lower()
    if value in {"max_tokens", "max_completion_tokens"}:
        return value  # type: ignore[return-value]
    raise ValueError(
        f"invalid output_token_param: {raw!r} (expected max_tokens|max_completion_tokens)"
    )


def _parse_thinking_efforts(raw: Any) -> tuple[str, ...]:
    if raw is None or raw == "":
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"thinking_efforts must be a list, got {raw!r}")
    seen: list[str] = []
    for item in raw:
        value = str(item).strip().lower()
        if value and value not in seen:
            seen.append(value)
    return tuple(seen)
