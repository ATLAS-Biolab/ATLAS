"""Login session sliding expiry and REST 401 codes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from tests.conftest import register_and_login, register_payload
from tests.fixtures.sse_client import open_session_sse, open_user_sse


def test_me_returns_coded_401_when_session_expired(tmp_path) -> None:
    from apps.web_api.app_factory import create_app

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        headers = register_and_login(client, "ttluser", "secret123")
        token = headers["Authorization"].split(" ", 1)[1]
        session = client.app.state.container.auth._sessions  # noqa: SLF001

        async def expire() -> None:
            await session.update(
                token, expires_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat()
            )

        import asyncio

        asyncio.run(expire())
        res = client.get("/api/auth/me", headers=headers)
        assert res.status_code == 401
        detail = res.json()["detail"]
        assert detail["code"] == "session_expired"


def test_ws_handshake_includes_unauthorized_reason(tmp_path) -> None:
    from apps.web_api.app_factory import create_app

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'ws.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        client.post("/api/auth/register", json=register_payload("wsuser", "secret123"))
        with open_session_sse(
            client, "web_0123456789ab", auth_session_id="session_deadbeef12"
        ) as stream:
            assert stream.status_code == 401
            err = stream.receive()
            assert err["_http_error"] is True
            detail = json.loads(err["body"])["detail"]
            assert detail["code"] in {
                "invalid_session",
                "session_revoked",
                "session_expired",
            }
        with open_user_sse(client, auth_session_id="session_deadbeef12") as user_stream:
            assert user_stream.status_code == 401
            user_err = user_stream.receive()
            assert user_err["_http_error"] is True
            user_detail = json.loads(user_err["body"])["detail"]
            assert user_detail["code"] in {
                "invalid_session",
                "session_revoked",
                "session_expired",
            }
