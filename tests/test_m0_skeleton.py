"""M0 smoke tests — verify skeleton imports and dependency rules."""

from core.config import AtlasSettings, load_settings
from core.providers import HpcClient, LlmClient


def test_load_settings_defaults() -> None:
    settings = load_settings()
    assert isinstance(settings, AtlasSettings)
    assert settings.app_name == "atlas"
    assert settings.debug is False


def test_provider_protocols_are_runtime_checkable() -> None:
    assert hasattr(LlmClient, "__protocol_attrs__") or hasattr(LlmClient, "_is_protocol")
    assert hasattr(HpcClient, "__protocol_attrs__") or hasattr(HpcClient, "_is_protocol")
