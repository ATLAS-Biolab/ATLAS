"""Shared test fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import fields
from functools import partial
from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from apps.web_api.seed_template import checkpoint_sqlite
from core.auth.csrf import generate_csrf_token
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig, StorageConfig
from core.llm.catalog import LlmModel, ModelCatalog
from core.session.repository import new_chat_session_id
from fastapi.testclient import TestClient


@pytest.fixture(scope="session", autouse=True)
def _atlas_test_seed_template(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Seed built-in system templates once per pytest process, then let startups clone it."""
    os.environ["ATLAS_LOAD_DOTENV"] = "0"
    root = tmp_path_factory.mktemp("atlas-seed-template")
    database = root / "app.db"
    settings = AtlasSettings(
        database=DatabaseConfig(url=f"sqlite+aiosqlite:///{database}"),
        storage=StorageConfig(root=str(root / "storage")),
        auth=AuthConfig(),
    )
    app = create_app(settings)
    with TestClient(app):
        pass
    checkpoint_sqlite(database)
    os.environ["ATLAS_TEST_SEED_TEMPLATE"] = str(root)
    yield
    os.environ.pop("ATLAS_TEST_SEED_TEMPLATE", None)


@pytest.fixture(autouse=True)
def _restore_environ() -> None:
    """Snapshot os.environ before each test; restore after.

    Some tests (e.g. test_m0_config_dotenv) call _load_dotenv() which writes
    directly to os.environ, bypassing monkeypatch.  Without this guard the
    leaked ATLAS_AUTH_CSRF_SECRET (from the developer's .env) would override
    the default csrf_secret for every subsequent test, causing 403 failures.
    """
    snapshot = os.environ.copy()
    yield
    # Remove keys added during the test, restore changed values.
    for key in set(os.environ) - set(snapshot):
        del os.environ[key]
    os.environ.update(snapshot)


@pytest.fixture(autouse=True)
def _isolate_storage_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Tests must never write the developer's ``./data/workspace``.

    Covers both ``load_settings()`` (env override) and bare ``AtlasSettings(...)`` without
    ``storage=`` (dataclass default). Explicit ``StorageConfig(root=...)`` is unaffected.
    """
    root = str(tmp_path / "atlas-storage")
    monkeypatch.setenv("ATLAS_STORAGE_ROOT", root)
    defaults = StorageConfig.__init__.__defaults__ or ()
    assert fields(StorageConfig)[0].name == "root" and len(defaults) == len(fields(StorageConfig))
    monkeypatch.setattr(StorageConfig.__init__, "__defaults__", (root, *defaults[1:]))


@pytest.fixture(autouse=True)
def _disable_repo_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep repo ``.env`` out of unit/API tests unless a test opts in."""
    monkeypatch.setenv("ATLAS_LOAD_DOTENV", "0")
    for key in (
        "OPENAI_API_KEY",
        "ATLAS_LLM_OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "ATLAS_LLM_DEEPSEEK_API_KEY",
        "ATLAS_ORCHESTRATION_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _reset_token_counter() -> None:
    """Isolate the process-wide token counter across tests."""
    from core.providers.tokens import HeuristicTokenCounter, set_token_counter

    set_token_counter(HeuristicTokenCounter())
    yield
    set_token_counter(HeuristicTokenCounter())


@pytest.fixture
def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def tmp_storage_settings(tmp_path: Path) -> AtlasSettings:
    """``load_settings()`` 但存储根指向临时目录：REST 测试不得写入 ``./data/workspace``。"""
    from dataclasses import replace

    from core.config import load_settings

    settings = load_settings()
    return replace(settings, storage=replace(settings.storage, root=str(tmp_path / "ws")))


def csrf_headers(auth_session_id: str, *, secret: str = "atlas-dev-csrf-secret") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {auth_session_id}",
        "X-CSRF-Token": generate_csrf_token(auth_session_id, secret=secret),
    }


def register_payload(
    username: str,
    password: str = "secret123",
    *,
    email: str | None = None,
    nickname: str | None = None,
    password_confirm: str | None = None,
) -> dict[str, str]:
    return {
        "username": username,
        "password": password,
        "password_confirm": password if password_confirm is None else password_confirm,
        "email": email or f"{username.replace('-', '_')}@example.test",
        "nickname": nickname or username,
    }


def register_and_login(
    client: TestClient, username: str, password: str = "secret123"
) -> dict[str, str]:
    client.post("/api/auth/register", json=register_payload(username, password))
    login = client.post("/api/auth/login", json={"username": username, "password": password})
    assert login.status_code == 200
    token = login.json()["auth_session_id"]
    return csrf_headers(token)


def create_test_project(
    client: TestClient, headers: dict[str, str], name: str = "Test project"
) -> str:
    """新会话必须属于项目；返回调用者拥有的项目 id。"""
    resp = client.post("/api/projects", headers=headers, json={"name": name})
    assert resp.status_code == 200, resp.text
    return resp.json()["project"]["id"]


def seed_legacy_daily_session(client: TestClient, headers: dict[str, str], title: str = "") -> dict:
    """旧的无项目会话已不能经 API 新建，只剩存量数据；直接写库造一条。"""
    user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
    create = partial(
        client.app.state.container.sessions.get_or_create,
        new_chat_session_id(),
        user_id=user_id,
        title=title,
    )
    return client.portal.call(create).model_dump(mode="json")


def patch_scripted_llm(container, llm, monkeypatch: pytest.MonkeyPatch) -> None:
    """Inject deterministic LLM into QuerySession pool fallback."""
    monkeypatch.setattr(container, "_build_scripted_fallback", lambda: llm)
    container.llm_pool._fallback = llm  # noqa: SLF001


def patch_pool_clients(container, llm, monkeypatch: pytest.MonkeyPatch) -> None:
    """让 pool 对任意 provider 都返回 ``llm``。

    绕开真实凭证：``LlmClientPool.get`` 缺凭证时会抛 ``NoModelAvailableError``
    而不是静默回落到脚本客户端，所以直接命中它的客户端缓存。
    """
    pool = container.llm_pool
    cache = {
        (provider.id, pool.credential_scope(provider.id)): llm
        for provider in pool._catalog.list_providers()  # noqa: SLF001
    }
    monkeypatch.setattr(pool, "_cache", cache)
    monkeypatch.setattr(pool, "_fallback", llm)
    monkeypatch.setattr(pool, "credentialed_providers", lambda: frozenset({"deepseek"}))


@pytest.fixture
def ws_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings = AtlasSettings(
        database=DatabaseConfig(url="sqlite+aiosqlite:///:memory:"), auth=AuthConfig()
    )
    app = create_app(settings, dsn=":memory:")
    with TestClient(app) as client:
        headers = register_and_login(client, "scen-user", "secret123")
        client.auth_headers = headers
        client.auth_session_id = headers["Authorization"].split(" ", 1)[1]
        client.project_id = create_test_project(client, headers)
        yield client


@pytest.fixture
def model_catalog(project_root: Path) -> ModelCatalog:
    return ModelCatalog.load(project_root / "config" / "llm.catalog.yaml")


@pytest.fixture
def default_model_id(model_catalog: ModelCatalog) -> str:
    preferred = model_catalog.get_model("deepseek-v4-flash")
    if preferred is not None:
        return preferred.id
    models = model_catalog.list_models()
    assert models, "catalog must define at least one model"
    return models[0].id


@pytest.fixture
def balanced_model_id(model_catalog: ModelCatalog, default_model_id: str) -> str:
    """Secondary enabled model distinct from ``default_model_id``."""
    for model in model_catalog.list_models():
        if model.id != default_model_id:
            return model.id
    models = model_catalog.list_models()
    return models[-1].id


def deepseek_models(catalog: ModelCatalog) -> list[LlmModel]:
    return catalog.list_models(provider_id="deepseek")


# Backward-compatible alias for tests that haven't been updated yet.
openai_models = deepseek_models
