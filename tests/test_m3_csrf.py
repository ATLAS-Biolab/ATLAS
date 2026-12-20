"""M3 CSRF middleware tests."""

from __future__ import annotations

import pytest
from apps.web_api.app_factory import create_app
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig
from fastapi.testclient import TestClient
from tests.conftest import csrf_headers, register_and_login, register_payload


@pytest.fixture
def api_client() -> TestClient:
    settings = AtlasSettings(
        database=DatabaseConfig(url="sqlite+aiosqlite:///:memory:"), auth=AuthConfig()
    )
    with TestClient(create_app(settings, dsn=":memory:")) as client:
        yield client


def test_cookie_post_without_csrf_fails(api_client: TestClient) -> None:
    payload = register_payload("csrf_user1", "secret123")
    assert api_client.post("/api/auth/register", json=payload).status_code == 200
    login = api_client.post(
        "/api/auth/login",
        headers={"X-Atlas-Web": "1"},
        json={"username": payload["username"], "password": payload["password"]},
    )
    assert login.status_code == 200
    response = api_client.post("/api/auth/logout")
    assert response.status_code == 403
    assert "csrf" in response.json()["detail"].lower()


def test_bearer_post_without_csrf_passes(api_client: TestClient) -> None:
    headers = register_and_login(api_client, "csrf_bearer", "secret123")
    no_csrf = {"Authorization": headers["Authorization"]}
    response = api_client.post("/api/auth/logout", headers=no_csrf)
    assert response.status_code == 200


def test_post_with_csrf_passes(api_client: TestClient) -> None:
    headers = register_and_login(api_client, "csrf_user2", "secret123")
    response = api_client.post("/api/auth/logout", headers=headers)
    assert response.status_code == 200


def test_internal_sandbox_callback_skips_csrf(api_client: TestClient) -> None:
    response = api_client.post(
        "/internal/sandbox-jobs/completed",
        headers={"Authorization": "Bearer atlas-dev-sandbox-token"},
        json={"job_id": "sleep_60s_job", "state": "completed"},
    )
    assert response.status_code != 403
    assert "csrf" not in str(response.json().get("detail", "")).lower()


def test_csrf_headers_helper_matches_middleware(api_client: TestClient) -> None:
    login = api_client.post("/api/auth/register", json=register_payload("csrf_user3"))
    assert login.status_code == 200
    token = api_client.post("/api/auth/login", json=register_payload("csrf_user3")).json()[
        "auth_session_id"
    ]
    headers = csrf_headers(token)
    response = api_client.post("/api/auth/logout", headers=headers)
    assert response.status_code == 200
