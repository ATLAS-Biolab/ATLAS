from dataclasses import replace

import pytest
from apps.sandbox_runner.egress.grants import EgressDenied, GrantStore, ProcessGrant
from core.plugins.credential_bindings import validate_binding
from core.providers.secret_egress import CredentialBinding, EgressCredential, SecretEgressContext


def credential_context(user="alice", value="real-test-long-term-key"):
    binding = CredentialBinding(
        "api_key", "IMA_OPENAPI_APIKEY", ("ima.qq.com",), ("ima-openapi-apikey",)
    )
    return SecretEgressContext(user, "chat-1", (EgressCredential("ima", binding, value),))


def test_real_credentials_are_absent_from_repr_and_environment():
    context = credential_context()
    grant = ProcessGrant(context, float("inf"))
    environment = grant.environment("http://runner:8766", "PUBLIC CA")
    assert "real-test-long-term-key" not in repr(context)
    assert "real-test-long-term-key" not in repr(context.credentials[0])
    assert "real-test-long-term-key" not in str(environment)
    assert environment["IMA_OPENAPI_APIKEY"].startswith("atlas-secret-v1-")
    assert grant.token not in repr(grant)


def test_only_registered_host_header_and_live_grant_can_substitute():
    grant = ProcessGrant(credential_context(), float("inf"))
    sentinel = next(iter(grant.bindings)).encode()
    assert grant.replace_headers("ima.qq.com", [(b"ima-openapi-apikey", sentinel)]) == [
        (b"ima-openapi-apikey", b"real-test-long-term-key")
    ]
    for host, header in [("evil.example", b"ima-openapi-apikey"), ("ima.qq.com", b"x-debug")]:
        with pytest.raises(EgressDenied):
            grant.replace_headers(host, [(header, sentinel)])
    grant.revoke()
    with pytest.raises(EgressDenied):
        grant.replace_headers("ima.qq.com", [(b"ima-openapi-apikey", sentinel)])


def test_cross_process_sentinels_are_not_usable():
    alice = ProcessGrant(credential_context(), float("inf"))
    bob = ProcessGrant(credential_context("bob", "bobs-distinct-private-key"), float("inf"))
    sentinel = next(iter(alice.bindings)).encode()
    with pytest.raises(EgressDenied):
        bob.replace_headers("ima.qq.com", [(b"ima-openapi-apikey", sentinel)])


@pytest.mark.parametrize(
    "body",
    [
        b"real-test-long-term-key",
        b'{"echo":"real-test-long-term-key"}',
        b"cmVhbC10ZXN0LWxvbmctdGVybS1rZXk=",
        b'{"echo":"\\u0072eal-test-long-term-key"}',
    ],
)
def test_response_reflections_are_rejected(body):
    with pytest.raises(EgressDenied):
        ProcessGrant(credential_context(), float("inf")).check_response(body)


def test_temporary_credentials_are_not_treated_as_protected_long_term_keys():
    ProcessGrant(credential_context(), float("inf")).check_response(
        b'{"cos_credential":{"secret_key":"temporary-cos-key","token":"temporary-token"}}'
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"env": "PATH"},
        {"env": "NODE_OPTIONS"},
        {"env": "ATLAS_SANDBOX_TOKEN"},
        {"hosts": ("*.qq.com",)},
        {"hosts": ("https://ima.qq.com",)},
        {"hosts": ("ima.qq.com:443",)},
        {"hosts": ("127.0.0.1",)},
        {"headers": ("host",)},
        {"headers": ("proxy-authorization",)},
        {"headers": ("content-length",)},
    ],
)
def test_reserved_or_ambiguous_binding_is_rejected(changes):
    with pytest.raises(ValueError):
        validate_binding(replace(credential_context().credentials[0].binding, **changes))


def test_revoke_user_does_not_revoke_other_users():
    store = GrantStore(4)
    alice = store.issue(credential_context(), 60)
    bob = store.issue(credential_context("bob"), 60)
    store.revoke_user("alice", "ima")
    assert not alice.valid
    assert bob.valid
    store.close()


def test_runner_validation_errors_never_echo_protected_payload(monkeypatch):
    from apps.sandbox_runner.app import create_app
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    payload = credential_context().to_payload()
    payload["credentials"][0]["headers"] = "invalid-array-with-real-test-long-term-key"
    with TestClient(create_app()) as runner:
        response = runner.post(
            "/v1/exec",
            json={
                "workspace": {"kind": "user", "id": "alice"},
                "command": ["node"],
                "limits": {"cpu": 1, "memory_mb": 128, "pids": 32},
                "secret_egress": payload,
            },
            headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
        )
    assert response.status_code == 422
    assert "real-test-long-term-key" not in response.text
    assert "invalid protected execution request" in response.text


async def test_old_runner_rejects_protected_execution_without_exposing_validation_payload(
    monkeypatch,
):
    import json

    import httpx
    from apps.web_api.adapters.sandbox_runtime import SandboxRuntimeClient
    from core.providers.container import SandboxWorkspace

    real_client = httpx.AsyncClient
    seen = []

    async def old_runner(request):
        seen.append(request)
        body = json.loads(request.content)
        assert body["env"] is None
        assert body["secret_egress"]["credentials"][0]["value"] == "real-test-long-term-key"
        return httpx.Response(404, json={"detail": body})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(old_runner), **kwargs),
    )
    runtime = SandboxRuntimeClient(
        base_url="http://old-runner", token="test-runner-token-0123456789abcdef"
    )
    with pytest.raises(RuntimeError) as exc:
        await runtime.exec(
            image=None,
            command=["node"],
            workspace=SandboxWorkspace("user", "alice", "alice"),
            secret_egress=credential_context(),
        )
    assert seen[0].url.path == "/v1/exec/protected"
    assert "real-test-long-term-key" not in str(exc.value)
    assert "404" in str(exc.value)


def test_secret_egress_defaults_and_container_vs_host_resolution(monkeypatch):
    from apps.sandbox_runner.app import _resolve_secret_egress_config
    from core.config import load_settings

    for var in (
        "ATLAS_SECRET_EGRESS_ENABLED",
        "ATLAS_SECRET_EGRESS_HOST",
        "ATLAS_SECRET_EGRESS_PORT",
        "ATLAS_SECRET_EGRESS_NETWORK",
        "ATLAS_SECRET_EGRESS_ALLOW_CIDRS",
    ):
        monkeypatch.delenv(var, raising=False)

    from core.config.models import SecretEgressConfig
    from core.paths import project_root

    # Dataclass default and config/atlas.default.yaml both keep secret_egress enabled by default.
    assert SecretEgressConfig().enabled is True
    assert (
        load_settings(
            config_path=project_root() / "config" / "atlas.default.yaml"
        ).container.secret_egress.enabled
        is True
    )
    monkeypatch.delenv("ATLAS_CONFIG", raising=False)
    settings = load_settings()
    cfg = settings.container.secret_egress
    assert cfg.enabled is (settings.container.runtime != "disabled")
    assert cfg.port == 0
    assert cfg.advertised_host == ""
    assert cfg.network == "atlas-secret-egress"
    assert cfg.allow_cidrs == ()

    in_docker = _resolve_secret_egress_config(cfg, in_container=True)
    assert in_docker.advertised_host == "sandbox-runner"
    assert in_docker.port == 8766

    on_host = _resolve_secret_egress_config(cfg, in_container=False)
    assert on_host.advertised_host == "host.docker.internal"
    assert on_host.port == 0

    explicit = replace(cfg, advertised_host="custom-runner", port=9443)
    assert _resolve_secret_egress_config(explicit, in_container=False).advertised_host == (
        "custom-runner"
    )
    assert _resolve_secret_egress_config(explicit, in_container=False).port == 9443


def test_linux_host_secret_egress_adds_host_gateway(monkeypatch, tmp_path):
    from apps.sandbox_runner.backends.docker.network import DockerNetworkManager

    net = DockerNetworkManager(
        network_mode="bridge",
        oci_runtime=None,
        credential_network="atlas-secret-egress",
        credential_host="host.docker.internal",
        credential_network_auto_create=True,
        shared_conda_root=tmp_path,
        host_shared_conda_root=tmp_path,
    )
    monkeypatch.setattr("apps.sandbox_runner.backends.docker.network.sys.platform", "linux")
    assert net.gvisor_network_args("atlas-secret-egress") == [
        "--add-host",
        "host.docker.internal:host-gateway",
    ]
    assert net.gvisor_network_args("bridge") == []

    monkeypatch.setattr("apps.sandbox_runner.backends.docker.network.sys.platform", "darwin")
    assert net.gvisor_network_args("atlas-secret-egress") == []


async def test_public_address_honors_optional_allow_cidrs(monkeypatch):
    import ipaddress
    import socket

    from apps.sandbox_runner.egress.server import public_address

    class _FakeLoop:
        async def getaddrinfo(self, host, port, type=0):
            del host, port, type
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.19.0.7", 443))]

    monkeypatch.setattr("asyncio.get_running_loop", lambda: _FakeLoop())
    with pytest.raises(EgressDenied):
        await public_address("open.feishu.cn")

    allowed = (ipaddress.ip_network("198.18.0.0/15"),)
    assert await public_address("open.feishu.cn", allow_cidrs=allowed) == "198.19.0.7"


def test_two_host_runners_bind_distinct_ephemeral_secret_egress_ports(monkeypatch):
    from apps.sandbox_runner.app import create_app
    from fastapi.testclient import TestClient

    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.delenv("ATLAS_SECRET_EGRESS_PORT", raising=False)
    monkeypatch.setattr("apps.sandbox_runner.app._running_in_container", lambda: False)
    with TestClient(create_app()) as r1, TestClient(create_app()) as r2:
        assert r1.get("/health").status_code == 200
        assert r2.get("/health").status_code == 200
