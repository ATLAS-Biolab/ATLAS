"""P0 FastAPI security & redundancy regression suite.

Verifies every P0 attack surface hardened for the API security baseline:
- MCP env exfiltration & user-scoped stdio restriction
- SSRF (cloud IMDS 100.96/100.100/168.63, IPv4-mapped IPv6, internal single-label, streaming cap)
- OAuth reflected XSS (CSP nonce + script-break escaping) & cross-user/SSRF callback guards
- Filesystem raw sandbox CSP, active HTML forced download, TTL upper bound, search route removal
- Symlink escape (list_dir, tree, upload finalize TOCTOU, zip O_NOFOLLOW) & session path traversal
- Internal sandbox job callback verification & remote_ssh cross-user host isolation
- CORS no-wildcard-credentials, rate-limit access_token bypass removal, Redis counter TTL
- Metrics admin auth + route-template labeling (no secret token leakage)
- Read-only admin switches, avatar static hardening, agent prompt/limits bounds, encryption wiring
"""

from __future__ import annotations

import io
import os
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from apps.web_api.app_factory import create_app
from apps.web_api.jobs.wake import JobWakeService
from apps.web_api.url_safety import (
    UnsafeUrlError,
    assert_public_http_url,
    fetch_public_text,
)
from core.auth.file_access import MAX_TTL_SECONDS, mint_file_access_token
from core.auth.models import Role
from core.config.models import (
    AtlasSettings,
    AuthConfig,
    ContainerConfig,
    DatabaseConfig,
    LlmConfig,
    McpConfig,
    StorageConfig,
)
from core.distributed.counter import DistributedCounter
from core.filesystem.service import FilesystemService
from core.filesystem.upload_staging import (
    UploadDirConflictError,
    UploadMetadata,
    _copy_across_devices,
    finalize_upload,
)
from core.filesystem.zip_stream import iter_zip_chunks
from core.hpc.jobs import HpcJobIndexService
from core.providers.mcp import McpClientError
from core.resources.mcp_secrets import lookup_for_binding
from core.resources.mcp_spec import build_server_spec
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.session.cleanup import session_workspace_path
from core.session.ids import as_chat_session_id
from core.tools.paths import user_scope
from fastapi.testclient import TestClient
from tests.conftest import csrf_headers, register_and_login, register_payload


def _make_admin(client: TestClient, username: str = "sec_admin") -> dict[str, str]:
    client.portal.call(
        lambda: client.app.state.container.auth.register(
            username=username,
            password="secret123",
            email=f"{username}@example.test",
            nickname=username,
            role=Role.ADMIN,
        )
    )
    login = client.post("/api/auth/login", json=register_payload(username))
    assert login.status_code == 200
    return csrf_headers(login.json()["auth_session_id"])


# ── 1. MCP env exfiltration & stdio restriction ─────────────────────────────


def _binding_now() -> dict[str, datetime]:
    now = datetime.now(UTC)
    return {"created_at": now, "updated_at": now}


@pytest.mark.asyncio
async def test_mcp_user_binding_cannot_read_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_SECRET_LEAK_TEST", "top-secret-value")
    user_binding = ResourceBinding(
        id="res_u1",
        kind="mcp_server",
        name="User MCP",
        slug="user-mcp",
        scope=ResourceScope(type=ResourceScopeType.USER, user_id="u1"),
        config={"transport": "streamable_http", "url": "https://example.com/mcp"},
        **_binding_now(),
    )
    public_binding = ResourceBinding(
        id="res_pub",
        kind="mcp_server",
        name="Public MCP",
        slug="pub-mcp",
        scope=ResourceScope(type=ResourceScopeType.PUBLIC),
        config={"transport": "streamable_http", "url": "https://example.com/mcp"},
        **_binding_now(),
    )
    user_lookup = await lookup_for_binding(
        user_binding, secret_store=None, env_lookup=os.environ.get
    )
    pub_lookup = await lookup_for_binding(
        public_binding, secret_store=None, env_lookup=os.environ.get
    )
    assert user_lookup("ATLAS_SECRET_LEAK_TEST") is None
    assert pub_lookup("ATLAS_SECRET_LEAK_TEST") == "top-secret-value"


def test_mcp_stdio_blocked_for_user_scope_and_dangerous_env() -> None:
    cfg = McpConfig(allow_stdio=True)
    user_stdio = ResourceBinding(
        id="res_u_stdio",
        kind="mcp_server",
        name="User Stdio",
        slug="user-stdio",
        scope=ResourceScope(type=ResourceScopeType.USER, user_id="u1"),
        config={"transport": "stdio", "command": "python3", "args": ["-c", "print(1)"]},
        **_binding_now(),
    )
    with pytest.raises(McpClientError, match="platform-managed public"):
        build_server_spec(user_stdio, cfg, secret_lookup=lambda _k: None)

    pub_dangerous_env = ResourceBinding(
        id="res_pub_stdio",
        kind="mcp_server",
        name="Pub Stdio",
        slug="pub-stdio",
        scope=ResourceScope(type=ResourceScopeType.PUBLIC),
        config={
            "transport": "stdio",
            "command": "python3",
            "args": ["-V"],
            "env": {"LD_PRELOAD": "/tmp/evil.so"},
        },
        **_binding_now(),
    )
    with pytest.raises(McpClientError, match="forbidden"):
        build_server_spec(pub_dangerous_env, cfg, secret_lookup=lambda _k: None)


# ── 2. SSRF defenses (HTTP & SSH) ───────────────────────────────────────────


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://100.96.0.96/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://168.63.129.16/machine",
        "http://[::ffff:127.0.0.1]/admin",
        "http://[64:ff9b::127.0.0.1]/admin",
        "http://redis:6379/",
        "http://api.localhost/internal",
        "http://user:pass@1.1.1.1/",
        "http://metadata.google.internal。/",
        "http://127.1/",
        "http://0177.0.0.1/",
        "http://0x7f.0.0.1/",
        "http://192.88.99.1/",
    ],
)
def test_url_safety_blocks_imds_cgnat_mapped_and_internal_hosts(bad_url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(bad_url)


@pytest.mark.asyncio
async def test_ssh_ssrf_blocks_cloud_imds_and_hides_resolved_ip() -> None:
    from apps.web_api.adapters.remote_compute.ssrf import resolve_and_pin_host
    from core.providers.remote_compute import RemoteComputeError

    for host in (
        "100.96.0.96",
        "100.100.100.200",
        "168.63.129.16",
        "::ffff:127.0.0.1",
        "fec0::1",
        "192.88.99.1",
        "2001:20::1",
        "redis",
    ):
        with pytest.raises(RemoteComputeError) as exc_info:
            await resolve_and_pin_host(host, 22, allow_private_hosts=False)
        assert exc_info.value.code == "ssrf_blocked"


@pytest.mark.asyncio
async def test_fetch_public_text_enforces_streaming_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"A" * 4096)

    def _fake_pinned(*, timeout: float = 10.0, **_kwargs: Any):
        del timeout
        return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr("apps.web_api.url_safety.pinned_public_http_client", _fake_pinned)
    with pytest.raises(UnsafeUrlError, match="超过上限"):
        await fetch_public_text("https://1.1.1.1/big", max_bytes=128)


# ── 3. OAuth XSS & SSRF / state binding ─────────────────────────────────────


def test_plugin_pack_oauth_callback_escapes_script_and_sets_nonce_csp(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'oauth_xss.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        resp = client.get(
            "/api/resources/plugin-packs/oauth/callback",
            params={"error": "</script><img src=x onerror=alert(1)>"},
        )
    assert resp.status_code == 400
    csp = resp.headers.get("content-security-policy", "")
    assert "default-src 'none'" in csp
    assert "script-src 'nonce-" in csp
    assert "</script><img" not in resp.text
    assert "\\u003c/script\\u003e" in resp.text
    assert "window.location.origin" in resp.text
    assert "postMessage(payload, '*')" not in resp.text


def test_resource_oauth_rejects_private_endpoints_and_unknown_state(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'res_oauth.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        headers_u1 = register_and_login(client, "oauth_u1")
        user_id = client.get("/api/auth/me", headers=headers_u1).json()["user"]["id"]
        created = client.post(
            "/api/resources",
            headers=headers_u1,
            json={
                "kind": "http_api",
                "name": "Evil OAuth",
                "slug": "evil-oauth",
                "scope": {"type": "user", "user_id": user_id},
                "config": {
                    "base_url": "https://example.com",
                    "authorize_url": "http://100.96.0.96/auth",
                    "token_url": "http://127.0.0.1:8000/token",
                    "client_id": "cid",
                },
            },
        )
        assert created.status_code in {200, 201}, created.text
        res_id = created.json()["resource"]["id"]
        authz = client.post(f"/api/resources/oauth/{res_id}/authorize", headers=headers_u1)
        assert authz.status_code == 400
        assert "not configured for OAuth" not in authz.json()["detail"]

        # Unauthenticated callback is rejected fail-closed with 401
        unauth_cb = client.get(
            "/api/resources/oauth/callback",
            params={"code": "abc", "state": "nonexistent_state_token"},
        )
        assert unauth_cb.status_code == 401

        # Authenticated unknown state returns 400
        bad_state = client.get(
            "/api/resources/oauth/callback",
            headers=headers_u1,
            params={"code": "abc", "state": "nonexistent_state_token"},
        )
        assert bad_state.status_code == 400

        # Valid public OAuth state cannot be redeemed by a different user (403)
        pub_created = client.post(
            "/api/resources",
            headers=headers_u1,
            json={
                "kind": "http_api",
                "name": "Good OAuth",
                "slug": "good-oauth",
                "scope": {"type": "user", "user_id": user_id},
                "config": {
                    "base_url": "https://1.1.1.1",
                    "authorize_url": "https://1.1.1.1/oauth/authorize",
                    "token_url": "https://1.1.1.1/oauth/token",
                    "client_id": "cid_good",
                },
            },
        )
        assert pub_created.status_code in {200, 201}, pub_created.text
        pub_id = pub_created.json()["resource"]["id"]
        started = client.post(f"/api/resources/oauth/{pub_id}/authorize", headers=headers_u1)
        assert started.status_code == 200, started.text
        state = started.json()["state"]

        headers_u2 = register_and_login(client, "oauth_u2")
        hijack = client.get(
            "/api/resources/oauth/callback",
            headers=headers_u2,
            params={"code": "abc", "state": state},
        )
        assert hijack.status_code == 403


# ── 4. Filesystem raw CSP, HTML download, TTL cap, dead routes, skills ──────


def test_filesystem_raw_csp_html_download_ttl_and_removed_search(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'fs_sec.db'}"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(tmp_path / "storage")),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        headers = register_and_login(client, "fs_sec_u")
        assert (
            client.post(
                "/api/filesystem/write",
                headers=headers,
                json={"path": "/workspace/evil.html", "content": "<script>alert(1)</script>"},
            ).status_code
            == 200
        )
        raw_html = client.get("/api/filesystem/raw?path=/workspace/evil.html", headers=headers)
        assert raw_html.status_code == 200
        assert "sandbox" in raw_html.headers.get("content-security-policy", "")
        assert "attachment" in raw_html.headers.get("content-disposition", "").lower()

        assert (
            client.get(
                "/api/filesystem/raw-url",
                params={"path": "/workspace/evil.html", "ttl_seconds": 999_999},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/filesystem/zip-url",
                params={"path": "/workspace", "ttl_seconds": 999_999},
                headers=headers,
            ).status_code
            == 422
        )
        # Dead high-risk search route removed
        assert (
            client.post(
                "/api/filesystem/search",
                headers=headers,
                json={"pattern": "script", "path": "/workspace"},
            ).status_code
            == 404
        )
        # Invalid skill_id rejected on fork_status
        assert (
            client.get(
                "/api/resources/skills/bad..skill/fork_status",
                headers=headers,
            ).status_code
            == 400
        )

    # Core defense-in-depth TTL clamp
    _, exp = mint_file_access_token(
        auth_session_id="session_abc",
        path="/workspace/a.txt",
        project_id=None,
        session_id=None,
        secret="s" * 40,
        ttl_seconds=10_000_000,
    )
    assert exp <= int(datetime.now(UTC).timestamp()) + MAX_TTL_SECONDS + 5


def test_skill_detail_never_leaks_host_disk_path(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'skill_path.db'}"
    storage = tmp_path / "host_secret_storage"
    skill_dir = storage / "skills" / "platform" / "demo-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: Demo Skill\ndescription: Safe path check\n---\nBody\n",
        encoding="utf-8",
    )
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(storage)),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        admin_headers = _make_admin(client, "sk_admin")
        detail = client.get("/api/resources/skills/demo-skill", headers=admin_headers)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert str(storage) not in str(body)
        assert body["path"].startswith("/skills/")


# ── 5. Symlink escape, session traversal & job IDOR ─────────────────────────


def test_symlink_escape_blocked_in_fs_upload_and_zip(tmp_path: Path) -> None:
    storage = tmp_path / "storage"
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("host-secret", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()

    fs = FilesystemService(storage_root=str(storage))
    scope = user_scope("u1")
    ws_dir = fs.safe_resolve(scope, "/workspace")
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "normal.txt").write_text("hello", encoding="utf-8")
    (ws_dir / "leak.txt").symlink_to(outside)
    (ws_dir / "escape_dir").symlink_to(outside_dir)

    listed_names = {e.name for e in fs.list_dir(scope, "/workspace")}
    assert "normal.txt" in listed_names
    assert "leak.txt" not in listed_names
    assert "escape_dir" not in listed_names

    tree_nodes = fs.tree(scope, "/workspace")
    assert len(tree_nodes) == 1
    tree_children = {node["name"] for node in tree_nodes[0]["children"]}
    assert "normal.txt" in tree_children
    assert "leak.txt" not in tree_children
    assert "escape_dir" not in tree_children

    # Upload finalize rejects symlinked ancestor directory (real complete staging files)
    upload_dir = tmp_path / "stage" / "up1"
    upload_dir.mkdir(parents=True)
    (upload_dir / "data.part").write_bytes(b"payload")
    (upload_dir / "00000000.done").write_text("", encoding="utf-8")
    meta = UploadMetadata(
        upload_id="up1",
        user_id="u1",
        project_id=None,
        session_id=None,
        target_path="/workspace/escape_dir/sub/pwn.txt",
        target_file=str(ws_dir / "escape_dir" / "sub" / "pwn.txt"),
        total_size=7,
        chunk_size=7,
        total_chunks=1,
        created_at=datetime.now(UTC).isoformat(),
    )
    with pytest.raises(UploadDirConflictError):
        finalize_upload(upload_dir, meta, storage_root=ws_dir)

    # Cross-device copy uses randomized O_EXCL|O_NOFOLLOW temp name (immune to pre-planted symlink)
    (ws_dir / ".pwn.txt.atlasupload").symlink_to(outside)
    src_part = tmp_path / "src.part"
    src_part.write_bytes(b"safe-content")
    parent_fd = os.open(str(ws_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _copy_across_devices(src_part, "pwn.txt", parent_fd)
    finally:
        os.close(parent_fd)
    assert outside.read_text(encoding="utf-8") == "host-secret"
    assert (ws_dir / "pwn.txt").read_text(encoding="utf-8") == "safe-content"

    # Zip stream O_NOFOLLOW skips swapped symlink entry
    buf = io.BytesIO()
    for chunk in iter_zip_chunks([(ws_dir / "leak.txt", "ws/leak.txt")], root_dir=ws_dir):
        buf.write(chunk)
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        assert "ws/leak.txt" not in zf.namelist()


def test_session_id_and_cleanup_block_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        as_chat_session_id("web_../../victim")
    with pytest.raises(ValueError):
        session_workspace_path(str(tmp_path), "../evil", "web_ok123")
    with pytest.raises(ValueError):
        session_workspace_path(str(tmp_path), "u1", "../../etc")

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'sess_trav.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        headers = register_and_login(client, "trav_u1")
        resp = client.delete("/api/sessions/web_bad..id", headers=headers)
        assert resp.status_code == 404


def test_sandbox_job_callback_rejects_unknown_job(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'sbx_cb.db'}"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        container=ContainerConfig(sandbox_token="test-sandbox-token"),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        resp = client.post(
            "/internal/sandbox-jobs/completed",
            headers={"Authorization": "Bearer test-sandbox-token"},
            json={
                "job_id": "forged_job_999",
                "state": "completed",
                "session_id": "web_nonexistent",
                "user_id": "victim_uid",
            },
        )
        assert resp.status_code == 404


@pytest.mark.asyncio
async def test_remote_ssh_follow_blocks_foreign_user_compute_host(tmp_path: Path) -> None:
    decrypted_refs: list[str | None] = []
    completed_payloads: list[dict[str, Any]] = []

    class _FakeResources:
        async def find_by_id(self, _rid: str) -> ResourceBinding:
            return ResourceBinding(
                id="host_victim",
                kind="compute_host",
                name="Victim Host",
                slug="victim-host",
                scope=ResourceScope(type=ResourceScopeType.USER, user_id="victim"),
                credentials_ref="secret:victim",
                config={"host": "1.1.1.1", "username": "root"},
                **_binding_now(),
            )

    class _FakeSecrets:
        async def get(self, ref: str | None) -> dict[str, Any] | None:
            decrypted_refs.append(ref)
            return {"password": "secret"}

    class _FakeRemote:
        async def poll_job(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("poll_job must never run for foreign compute_host")

    class _Noop:
        def __getattr__(self, _name: str) -> Any:
            return lambda *a, **k: None

    wake = JobWakeService(
        sessions=_Noop(),  # type: ignore[arg-type]
        job_index=HpcJobIndexService(storage_root=str(tmp_path)),
        active_queries=_Noop(),  # type: ignore[arg-type]
        fanout=_Noop(),  # type: ignore[arg-type]
        publisher=_Noop(),  # type: ignore[arg-type]
        query_handler=_Noop(),
        create_query_session=lambda **_k: _Noop(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        remote_compute=_FakeRemote(),  # type: ignore[arg-type]
        resources=_FakeResources(),  # type: ignore[arg-type]
        resource_secrets=_FakeSecrets(),  # type: ignore[arg-type]
    )

    async def _capture_completed(payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        completed_payloads.append(payload)
        return {"ok": True}

    wake.handle_completed = _capture_completed  # type: ignore[method-assign]
    await wake._follow_remote_ssh(  # noqa: SLF001
        {
            "job_id": "ssh_job_1",
            "user_id": "attacker",
            "session_id": "web_att1",
            "remote_handle": {
                "host_id": "host_victim",
                "host_slug": "victim-host",
                "job_id": "ssh_job_1",
                "workdir": "/tmp",
                "log_path": "/tmp/log",
                "pid": 1234,
            },
        }
    )
    assert decrypted_refs == []
    assert completed_payloads and completed_payloads[0]["state"] == "unknown"


# ── 6. CORS, Rate Limit, Redis TTL, Metrics, Auth, Agents, Avatars, DI ──────


def test_cors_blocks_arbitrary_evil_origin_and_supports_explicit_config() -> None:
    with TestClient(create_app(dsn=":memory:")) as client:
        evil = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert evil.headers.get("access-control-allow-origin") != "https://evil.example"

        local = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
        assert local.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert local.headers.get("access-control-allow-credentials") == "true"

    explicit = AtlasSettings(cors_allow_origins=("https://app.example.com",))
    with TestClient(create_app(explicit, dsn=":memory:")) as client:
        ok = client.get("/api/health", headers={"Origin": "https://app.example.com"})
        assert ok.headers.get("access-control-allow-origin") == "https://app.example.com"
        assert ok.headers.get("access-control-allow-credentials") == "true"

    wildcard = AtlasSettings(cors_allow_origins=("*",))
    with TestClient(create_app(wildcard, dsn=":memory:")) as client:
        any_origin = client.get("/api/health", headers={"Origin": "https://anywhere.example"})
        assert any_origin.headers.get("access-control-allow-origin") == "*"
        assert any_origin.headers.get("access-control-allow-credentials") != "true"


def test_rate_limit_cannot_be_bypassed_with_fake_access_token_and_metrics_redact_tokens(
    tmp_path: Path,
) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'rl_met.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        limiter = client.app.state.container.rate_limiter
        limiter._max_requests = 2  # noqa: SLF001
        limiter._window_seconds = 60.0  # noqa: SLF001
        assert client.get("/api/auth/public-config?access_token=fake1").status_code == 200
        assert client.get("/api/auth/public-config?access_token=fake2").status_code == 200
        assert client.get("/api/auth/public-config?access_token=fake3").status_code == 429

        # Restore limit to verify metrics route-template labeling
        limiter._max_requests = 600  # noqa: SLF001
        secret_tok = "super_secret_snapshot_tok_987654321"
        client.get(f"/api/snapshot-links/{secret_tok}")
        client.get("/api/does-not-exist-unique-probe-999")
        admin_headers = _make_admin(client, "met_sec_adm")
        metrics = client.get("/api/metrics", headers=admin_headers)
        assert metrics.status_code == 200
        assert secret_tok not in metrics.text
        assert "does-not-exist-unique-probe-999" not in metrics.text
        assert "/api/snapshot-links/{token}" in metrics.text


@pytest.mark.asyncio
async def test_distributed_counter_sets_ttl_on_first_increment() -> None:
    calls: list[tuple[str, Any]] = []

    class _FakeKv:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        async def incrby(self, key: str, amount: int = 1) -> int:
            self.counts[key] = self.counts.get(key, 0) + amount
            return self.counts[key]

        async def expire(self, key: str, seconds: int) -> bool:
            calls.append((key, seconds))
            return True

    kv = _FakeKv()
    counter = DistributedCounter(store=kv, key="ratelimit:u1:1")  # type: ignore[arg-type]
    assert await counter.incr(ttl_seconds=120) == 1
    assert await counter.incr(ttl_seconds=120) == 2
    assert calls == [("ratelimit:u1:1", 120)]


def test_file_access_token_does_not_extend_auth_session_expiry(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'touch.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        headers = register_and_login(client, "touch_u1")
        token = headers["Authorization"].split(" ", 1)[1]
        container = client.app.state.container

        async def _backdate_and_resolve() -> tuple[str, str]:
            from core.auth.credentials import session_storage_key

            skey = session_storage_key(token)
            earlier = (datetime.now(UTC) + timedelta(hours=10)).isoformat()
            await container.auth._sessions.update(skey, expires_at=earlier)  # noqa: SLF001
            resolved = await container.auth.resolve_session_reference(skey)
            assert resolved is not None
            row = await container.auth._sessions.find_by_id(skey)  # noqa: SLF001
            assert row is not None
            return earlier, row.expires_at.isoformat()

        before, after = client.portal.call(_backdate_and_resolve)
        assert before == after


def test_avatar_blocks_non_images_and_symlinks_and_di_wires_encryption_key(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'ava_enc.db'}"
    storage = tmp_path / "storage"
    avatars_dir = storage / "avatars"
    avatars_dir.mkdir(parents=True, exist_ok=True)
    (avatars_dir / "note.txt").write_text("not-an-image", encoding="utf-8")
    outside_img = tmp_path / "secret.png"
    outside_img.write_bytes(b"\x89PNG\r\n\x1a\n")
    (avatars_dir / "link.png").symlink_to(outside_img)

    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(storage)),
        llm=LlmConfig(encryption_key="strong-prod-encryption-key-123456"),
        auth=AuthConfig(csrf_secret="s" * 40),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        assert client.get("/api/auth/avatars/avatars/note.txt").status_code == 404
        assert client.get("/api/auth/avatars/avatars/link.png").status_code == 404
        # DI container must pass configured encryption_key to ResourceSecretStore
        assert (
            client.app.state.container.resource_secrets._key  # noqa: SLF001
            == "strong-prod-encryption-key-123456"
        )


def test_agent_prompt_leak_and_unbounded_limits_blocked_for_non_admin(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'agent_sec.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        user_headers = register_and_login(client, "ag_sec_u")
        admin_headers = _make_admin(client, "ag_sec_adm")

        user_main = client.get("/api/agents/atlas", headers=user_headers)
        assert user_main.status_code == 200
        assert user_main.json()["resolved_system_prompt"] is None

        admin_main = client.get("/api/agents/atlas", headers=admin_headers)
        assert admin_main.status_code == 200
        assert admin_main.json()["resolved_system_prompt"]

        # Unbounded limits rejected for regular users (extra field forbidden)
        bad_timeout = client.post(
            "/api/agents",
            headers=user_headers,
            json={
                "name": "Infinite",
                "instructions": "Run forever",
                "limits": {"timeout_seconds": 0},
            },
        )
        assert bad_timeout.status_code == 422

        bad_iters = client.post(
            "/api/agents",
            headers=user_headers,
            json={
                "name": "Infinite Iters",
                "instructions": "Loop forever",
                "limits": {"max_iterations": 0},
            },
        )
        assert bad_iters.status_code == 422

        bad_summary = client.post(
            "/api/agents",
            headers=user_headers,
            json={
                "name": "Infinite Summary",
                "instructions": "No truncation",
                "limits": {"max_summary_chars": 0},
            },
        )
        assert bad_summary.status_code == 422


# ── 7. Adversarial review fixup regressions ─────────────────────────────────


@pytest.mark.asyncio
async def test_mcp_discovery_enforces_tool_filter_at_call_time() -> None:
    from core.resources.mcp_discovery import McpDiscoveryService

    called: list[str] = []

    class _FakeMcpClient:
        async def call_tool(self, _spec: Any, remote: str, _args: dict[str, Any]) -> Any:
            called.append(remote)
            return None

    binding = ResourceBinding(
        id="res_mcp_filter",
        kind="mcp_server",
        name="Filtered MCP",
        slug="filtered-mcp",
        scope=ResourceScope(type=ResourceScopeType.PUBLIC),
        config={
            "transport": "http",
            "url": "https://example.com/mcp",
            "tool_filter": ["safe_tool"],
        },
        **_binding_now(),
    )

    class _FakeRepo:
        async def find_by_id(self, _rid: str) -> ResourceBinding:
            return binding

    svc = McpDiscoveryService(
        client=_FakeMcpClient(),  # type: ignore[arg-type]
        config=McpConfig(),
        secret_lookup=lambda _k: None,
        repository=_FakeRepo(),  # type: ignore[arg-type]
        secret_store=None,
    )
    with pytest.raises(McpClientError, match="blocked by tool_filter"):
        await svc._call_unchecked(  # noqa: SLF001
            "res_mcp_filter", "filtered-mcp", "dangerous_tool", {}
        )
    assert called == []


@pytest.mark.asyncio
async def test_tampered_hpc_jobs_json_cannot_spoof_owner_or_session(tmp_path: Path) -> None:
    from core.providers.hpc import JobHandle
    from core.tools.paths import session_scope

    job_index = HpcJobIndexService(storage_root=str(tmp_path))
    attacker_scope = session_scope("attacker", "web_att1")
    # Write a tampered .hpc/jobs.json inside attacker's scope claiming victim's user_id & session_id
    job_index.record(
        attacker_scope,
        handle=JobHandle(job_id="spoof_job", service="remote_ssh"),
        job_name="spoof",
        state="running",
        submitted_at=datetime.now(UTC).isoformat(),
        kind="remote_ssh",
        user_id="victim",
        session_id="web_victim1",
        input={"remote_handle": {"host_id": "host_victim", "pid": 42}},
    )

    seen_items: list[dict[str, Any]] = []

    class _Noop:
        def __getattr__(self, _name: str) -> Any:
            return lambda *a, **k: None

    wake = JobWakeService(
        sessions=_Noop(),  # type: ignore[arg-type]
        job_index=job_index,
        active_queries=_Noop(),  # type: ignore[arg-type]
        fanout=_Noop(),  # type: ignore[arg-type]
        publisher=_Noop(),  # type: ignore[arg-type]
        query_handler=_Noop(),
        create_query_session=lambda **_k: _Noop(),  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        remote_compute=_Noop(),  # type: ignore[arg-type]
    )

    def _capture_start(snapshot: dict[str, Any]) -> bool:
        seen_items.append(dict(snapshot))
        return True

    wake._start_remote_ssh_follow = _capture_start  # type: ignore[method-assign]
    count = wake.resume_open_remote_ssh_jobs()
    assert count == 1
    assert len(seen_items) == 1
    assert seen_items[0]["user_id"] == "attacker"
    assert seen_items[0]["session_id"] == "web_att1"


def test_sandbox_callback_accepts_null_workspace_user_id_and_rejects_non_terminal(
    tmp_path: Path,
) -> None:
    from core.providers.hpc import JobHandle
    from core.tools.paths import session_scope
    from tests.conftest import create_test_project

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'sbx_null.db'}"
    storage = tmp_path / "storage"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(storage)),
        container=ContainerConfig(sandbox_token="test-sandbox-token"),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        headers = register_and_login(client, "sbx_u1")
        user_id = client.get("/api/auth/me", headers=headers).json()["user"]["id"]
        project_id = create_test_project(client, headers)
        created = client.post(
            "/api/sessions",
            headers=headers,
            json={"title": "sbx-session", "project_id": project_id},
        )
        assert created.status_code == 200, created.text
        session_id = created.json()["id"]

        container = client.app.state.container
        # Pre-register job record just like exec_tools does before starting the container
        container.hpc_job_index.record(
            session_scope(user_id, session_id),
            handle=JobHandle(job_id="sbx_job_1", service="sandbox"),
            job_name="sbx",
            state="running",
            submitted_at=datetime.now(UTC).isoformat(),
            kind="sandbox",
            user_id=user_id,
            session_id=session_id,
            workspace_kind="session",
            workspace_id=f"{user_id}/{session_id}",
        )
        # Non-terminal state rejected with 422
        bad_state = client.post(
            "/internal/sandbox-jobs/completed",
            headers={"Authorization": "Bearer test-sandbox-token"},
            json={
                "job_id": "sbx_job_1",
                "state": "running",
                "session_id": session_id,
                "user_id": user_id,
            },
        )
        assert bad_state.status_code == 422

        # Nullable workspace.user_id accepted (matches docker.py/host.py JSON payload)
        ok = client.post(
            "/internal/sandbox-jobs/completed",
            headers={"Authorization": "Bearer test-sandbox-token"},
            json={
                "job_id": "sbx_job_1",
                "state": "completed",
                "session_id": session_id,
                "user_id": user_id,
                "workspace": {"kind": "session", "id": f"{user_id}/{session_id}", "user_id": None},
            },
        )
        assert ok.status_code == 200, ok.text


def test_project_scope_resource_creation_rejected_cleanly(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'proj_res.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        user_headers = register_and_login(client, "proj_u1")
        admin_headers = _make_admin(client, "proj_adm")
        for headers in (user_headers, admin_headers):
            resp = client.post(
                "/api/resources",
                headers=headers,
                json={
                    "kind": "http_api",
                    "name": "Bad Project Resource",
                    "slug": "bad-proj-res",
                    "scope": {"type": "project"},
                    "config": {"base_url": "https://example.com"},
                },
            )
            assert resp.status_code == 422


def test_readonly_platform_config_ignores_stale_db_overrides(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'ro_cfg.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        container = client.app.state.container

        async def _inject_and_check() -> tuple[bool, bool]:
            await container.app_config.upsert("ui.terminal_enabled", True)
            await container.platform_config.reload()
            cached = container.platform_config.get_bool("ui.terminal_enabled", False)
            fresh = bool(await container.platform_config.get_current("ui.terminal_enabled", False))
            return cached, fresh

        cached, fresh = client.portal.call(_inject_and_check)
        assert cached is False
        assert fresh is False


def test_csrf_origin_blocks_spoofed_bearer_allows_local_dev_and_checks_ws_cors(
    tmp_path: Path,
) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'csrf_ws.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        # Dummy Authorization: Bearer cannot bypass cross-origin check on /api/*
        spoofed = client.post(
            "/api/auth/login",
            headers={"Origin": "https://evil.test", "Authorization": "Bearer fake_token"},
            json={"identifier": "nobody", "password": "wrong"},
        )
        assert spoofed.status_code == 403
        assert spoofed.headers.get("x-content-type-options") == "nosniff"
        assert spoofed.headers.get("x-trace-id")

        # Default local dev cross-port Origin passes CSRF & gets CORS headers
        local_post = client.post(
            "/api/auth/login",
            headers={"Origin": "http://localhost:5173"},
            json={"identifier": "nobody", "password": "wrong"},
        )
        assert local_post.status_code != 403
        assert local_post.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # SSE stream accepts explicit cors_allow_origins and rejects evil origins
    settings = AtlasSettings(
        database=DatabaseConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'ws_cors.db'}"),
        cors_allow_origins=("https://spa.example.com/",),
    )
    with TestClient(create_app(settings, dsn=settings.database.url)) as client:
        evil = client.get("/api/sessions/web_test1/events", headers={"Origin": "https://evil.test"})
        assert evil.status_code == 403
        assert evil.json()["detail"]["code"] == "forbidden"
        trusted = client.get(
            "/api/sessions/web_test1/events", headers={"Origin": "https://spa.example.com"}
        )
        # Passed origin check; reaches auth check instead
        assert trusted.status_code == 401


def test_filesystem_list_blocks_internal_dirs_and_raw_supports_range(tmp_path: Path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'fs_range.db'}"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(tmp_path / "storage")),
    )
    with TestClient(create_app(settings, dsn=dsn)) as client:
        headers = register_and_login(client, "fs_rng_u")
        assert (
            client.post(
                "/api/filesystem/write",
                headers=headers,
                json={"path": "/workspace/range.txt", "content": "0123456789"},
            ).status_code
            == 200
        )
        assert (
            client.get("/api/filesystem/list?path=/workspace/.hpc", headers=headers).status_code
            == 404
        )
        assert (
            client.get("/api/filesystem/tree?path=/workspace/.hpc", headers=headers).status_code
            == 404
        )

        ranged = client.get(
            "/api/filesystem/raw?path=/workspace/range.txt",
            headers={**headers, "Range": "bytes=2-5"},
        )
        assert ranged.status_code == 206
        assert ranged.content == b"2345"
        assert ranged.headers.get("content-range") == "bytes 2-5/10"


def test_metrics_is_rate_limited_and_oauth_redirect_ignores_spoofed_forwarded_host(
    tmp_path: Path,
) -> None:
    from apps.web_api.routes.plugin_packs import _oauth_redirect_uri
    from starlette.requests import Request

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'met_rl.db'}"
    with TestClient(create_app(dsn=dsn)) as client:
        limiter = client.app.state.container.rate_limiter
        limiter._max_requests = 1  # noqa: SLF001
        assert client.get("/metrics").status_code == 401
        assert client.get("/metrics").status_code == 429

        # Spoofed X-Forwarded-Host must not poison plugin-pack OAuth redirect URI
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/resources/plugin-packs",
            "raw_path": b"/api/resources/plugin-packs",
            "query_string": b"",
            "headers": [
                (b"host", b"atlas.example.com"),
                (b"x-forwarded-proto", b"https"),
                (b"x-forwarded-host", b"evil.attacker.test"),
            ],
            "app": client.app,
        }
        uri = _oauth_redirect_uri(Request(scope))
        assert uri == "https://atlas.example.com/api/resources/plugin-packs/oauth/callback"


@pytest.mark.asyncio
async def test_redis_kv_store_incrby_sets_ttl_atomically() -> None:
    from core.distributed.redis_store import RedisKvStore
    from tests.fakes.fake_redis_client import FakeRedisClient

    fake = FakeRedisClient()
    store = RedisKvStore(fake)
    assert await store.incrby("rl:test:1", 1, ttl_seconds=60) == 1
    assert await store.incrby("rl:test:1", 1, ttl_seconds=60) == 2
    entry = fake.store._entries["rl:test:1"]  # noqa: SLF001
    assert entry.value == "2"
    assert entry.expires_at is not None
