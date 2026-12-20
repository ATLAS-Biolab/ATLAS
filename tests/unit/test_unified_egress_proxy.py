"""Tests for Stage C (C-1..C-3): standalone dual-track streaming egress proxy."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
from pathlib import Path
from typing import Any

import pytest
from apps.egress_proxy.policy import (
    EgressPolicy,
    EgressPolicyError,
    _encode_dns_query,
    _parse_dns_answers,
)
from apps.egress_proxy.server import UnifiedEgressProxy
from apps.sandbox_runner.backends.docker import DockerRuntime
from core.config.loader import load_settings
from core.config.models import EgressProxyConfig
from core.providers.container import SandboxWorkspace


@pytest.mark.asyncio
async def test_egress_policy_blocks_private_imds_cgnat_and_enforces_domains() -> None:
    cfg = EgressProxyConfig(
        mode="proxy",
        allowed_domains=("pubchem.ncbi.nlm.nih.gov", "ebi.ac.uk"),
        blocked_domains=("evil.ebi.ac.uk",),
    )

    async def _resolve_private(host: str, port: int) -> list[str]:
        del host, port
        return ["93.184.216.34", "169.254.169.254"]

    policy_mixed = EgressPolicy(cfg, resolve=_resolve_private)
    # Mixed DNS answer with one IMDS IP must fail closed.
    with pytest.raises(EgressPolicyError, match="IP blocked"):
        await policy_mixed.resolve_and_pin("pubchem.ncbi.nlm.nih.gov", 443)

    async def _resolve_public(host: str, port: int) -> list[str]:
        del host, port
        return ["93.184.216.34"]

    policy = EgressPolicy(cfg, resolve=_resolve_public)
    host, ips = await policy.resolve_and_pin("www.ebi.ac.uk", 443)
    assert host == "www.ebi.ac.uk" and ips == ["93.184.216.34"]

    # Blocked subdomain denied even when parent is in allowlist.
    with pytest.raises(EgressPolicyError, match="domain blocked"):
        await policy.resolve_and_pin("evil.ebi.ac.uk", 443)

    # Domain outside allowlist denied.
    with pytest.raises(EgressPolicyError, match="not in allowlist"):
        await policy.resolve_and_pin("example.com", 443)

    # Non-standard public ports (e.g. academic APIs on 8443) are allowed; out-of-range ports fail.
    host_alt, ips_alt = await policy.resolve_and_pin("www.ebi.ac.uk", 8443)
    assert host_alt == "www.ebi.ac.uk" and ips_alt == ["93.184.216.34"]
    with pytest.raises(EgressPolicyError, match="invalid destination port"):
        await policy.resolve_and_pin("www.ebi.ac.uk", 0)

    # All RFC1918 / IMDS / CGNAT / loopback / NAT64 / multicast / IPv6 private ranges rejected.
    open_policy = EgressPolicy(EgressProxyConfig(mode="proxy"))
    for bad_ip in (
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "fec0::1",
        "ff02::1",
        "64:ff9b::169.254.169.254",
        "::ffff:0:169.254.169.254",
        "::169.254.169.254",
    ):
        with pytest.raises(EgressPolicyError):
            open_policy.check_ip(bad_ip)

    # Explicit allow_cidrs permits self-hosted internal lab endpoints.
    lab_policy = EgressPolicy(EgressProxyConfig(mode="proxy", allow_cidrs=("10.20.0.0/16",)))
    assert lab_policy.check_ip("10.20.1.5") == "10.20.1.5"


def test_dns_wire_encoder_and_answer_parser() -> None:
    query = _encode_dns_query("api.example.com", 1, 0x1234)
    assert query[:2] == b"\x12\x34"
    # Build minimal DNS response echoing the question + one A answer (93.184.216.34).
    header = struct.pack("!HHHHHH", 0x1234, 0x8180, 1, 1, 0, 0)
    question = query[12:]
    answer = struct.pack("!HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton("93.184.216.34")
    packet = header + question + answer
    assert _parse_dns_answers(packet, 0x1234) == ["93.184.216.34"]
    assert _parse_dns_answers(packet, 0x9999) == []


@pytest.mark.asyncio
async def test_unified_proxy_streams_connect_and_plain_http_and_denies_ssrf() -> None:
    # 1. Start a dummy upstream echo/streaming server on localhost.
    payload_chunk = b"X" * 65_536
    total_chunks = 32  # 2 MiB streaming payload

    async def _upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        first = await reader.readline()
        if first.startswith(b"GET /stream "):
            while (await reader.readline()) not in (b"\r\n", b""):
                pass
            total_len = len(payload_chunk) * total_chunks
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Length: {total_len}\r\nConnection: close\r\n\r\n".encode()
            )
            await writer.drain()
            for _ in range(total_chunks):
                writer.write(payload_chunk)
                await writer.drain()
        elif first.startswith(b"RAW-TUNNEL"):
            writer.write(b"TUNNEL-ECHO:")
            writer.write(first)
            for _ in range(total_chunks):
                writer.write(payload_chunk)
                await writer.drain()
        writer.close()
        await writer.wait_closed()

    upstream = await asyncio.start_server(_upstream_handler, "127.0.0.1", 0)
    upstream_port = upstream.sockets[0].getsockname()[1]

    async def _resolve_to_loopback(host: str, port: int) -> list[str]:
        del port
        if host == "blocked-imds.test":
            return ["169.254.169.254"]
        return ["127.0.0.1"]

    cfg = EgressProxyConfig(
        mode="proxy",
        listen_host="127.0.0.1",
        port=0,
        advertised_host="127.0.0.1",
        allow_cidrs=("127.0.0.1/32",),
    )
    proxy = UnifiedEgressProxy(cfg, resolve=_resolve_to_loopback)
    await proxy.start()

    try:
        # Test A: CONNECT streaming tunnel (2 MiB).
        r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
        w.write(
            f"CONNECT data.pubchem.test:{upstream_port} HTTP/1.1\r\n"
            f"Host: data.pubchem.test:{upstream_port}\r\n\r\n".encode()
        )
        await w.drain()
        status_line = await r.readuntil(b"\r\n\r\n")
        assert status_line.startswith(b"HTTP/1.1 200")
        w.write(b"RAW-TUNNEL-HI\n")
        await w.drain()
        received = await r.read()
        assert received.startswith(b"TUNNEL-ECHO:RAW-TUNNEL-HI\n")
        assert len(received) == len(b"TUNNEL-ECHO:RAW-TUNNEL-HI\n") + 2 * 1024 * 1024
        w.close()
        await w.wait_closed()

        # Test B: Plain HTTP streaming forward (2 MiB).
        r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.port)
        w2.write(
            f"GET http://data.pubchem.test:{upstream_port}/stream HTTP/1.1\r\n"
            f"Host: data.pubchem.test:{upstream_port}\r\n"
            "Proxy-Connection: keep-alive\r\n\r\n".encode()
        )
        await w2.drain()
        head = await r2.readuntil(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 200 OK")
        body = await r2.read()
        assert len(body) == 2 * 1024 * 1024
        w2.close()
        await w2.wait_closed()

        # Test C: SSRF to IMDS denied with 403 Forbidden.
        r3, w3 = await asyncio.open_connection("127.0.0.1", proxy.port)
        w3.write(
            f"CONNECT blocked-imds.test:{upstream_port} HTTP/1.1\r\n"
            f"Host: blocked-imds.test:{upstream_port}\r\n\r\n".encode()
        )
        await w3.drain()
        denied = await r3.read()
        assert denied.startswith(b"HTTP/1.1 403 Forbidden")
        w3.close()
        await w3.wait_closed()

        # Test D: CL + TE request smuggling is rejected with 403 Forbidden.
        r4, w4 = await asyncio.open_connection("127.0.0.1", proxy.port)
        w4.write(
            f"POST http://data.pubchem.test:{upstream_port}/stream HTTP/1.1\r\n"
            f"Host: data.pubchem.test:{upstream_port}\r\n"
            "Content-Length: 5\r\n"
            "Transfer-Encoding: chunked\r\n\r\n"
            "0\r\n\r\n".encode()
        )
        await w4.drain()
        smuggled = await r4.read()
        assert smuggled.startswith(b"HTTP/1.1 403 Forbidden")
        w4.close()
        await w4.wait_closed()

        # Test E: CONNECT TCP half-close flushes full upstream response without truncation.
        r5, w5 = await asyncio.open_connection("127.0.0.1", proxy.port)
        w5.write(
            f"CONNECT data.pubchem.test:{upstream_port} HTTP/1.1\r\n"
            f"Host: data.pubchem.test:{upstream_port}\r\n\r\n".encode()
        )
        await w5.drain()
        status5 = await r5.readuntil(b"\r\n\r\n")
        assert status5.startswith(b"HTTP/1.1 200")
        w5.write(b"RAW-TUNNEL-HALFCLOSE\n")
        await w5.drain()
        w5.write_eof()
        received5 = await r5.read()
        assert received5.startswith(b"TUNNEL-ECHO:RAW-TUNNEL-HALFCLOSE\n")
        assert len(received5) == len(b"TUNNEL-ECHO:RAW-TUNNEL-HALFCLOSE\n") + 2 * 1024 * 1024
        w5.close()
        await w5.wait_closed()
    finally:
        await proxy.close()
        upstream.close()
        await upstream.wait_closed()


@pytest.mark.asyncio
async def test_docker_runtime_proxy_mode_wires_internal_net_env_and_runsc_without_public_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = SandboxWorkspace(kind="member", id="p1/alice", user_id="alice")
    conda_root = tmp_path / "conda"
    rt = DockerRuntime(
        storage_root=str(tmp_path / "storage"),
        shared_conda_root=str(conda_root),
        network_mode="atlas-sandbox-egress",
        oci_runtime="runsc",
        credential_network="atlas-secret-egress",
        credential_host="sandbox-runner",
        egress_mode="proxy",
        egress_proxy_network="atlas-sandbox-proxy",
        egress_proxy_host="egress-proxy",
        egress_proxy_port=8767,
    )

    class _FakeProc:
        def __init__(self, stdout: bytes) -> None:
            self._stdout = stdout
            self.returncode = 0

        async def communicate(self):
            return self._stdout, b""

    async def _fake_exec(*cmd: str, **kwargs: Any):
        del kwargs
        if cmd[:2] == ("docker", "ps"):
            return _FakeProc(b"")
        if cmd[:3] == ("docker", "network", "inspect"):
            return _FakeProc(
                json.dumps(
                    {"c1": {"Name": "atlas-egress-proxy-1", "IPv4Address": "172.31.0.9/16"}}
                ).encode()
            )
        raise AssertionError(f"unexpected docker cmd: {cmd}")

    monkeypatch.setattr(DockerRuntime, "is_available", staticmethod(lambda: True))
    monkeypatch.setattr(
        "apps.sandbox_runner.backends.docker.network.asyncio.create_subprocess_exec", _fake_exec
    )

    rt._prepare_conda_mounts()  # noqa: SLF001
    # Proxy mode must NOT write hardcoded public DNS resolv.conf!
    assert not (conda_root / ".atlas-sandbox-resolv.conf").exists()

    await rt._ensure_egress_proxy_host_ip()  # noqa: SLF001
    args_proxy = rt._docker_args(  # noqa: SLF001
        image=None,
        workspace=ws,
        command=["curl", "https://example.com"],
        workdir="/workspace",
        env=None,
        limits=None,
        detached=False,
        container_name="c-proxy",
    )
    assert args_proxy[args_proxy.index("--network") + 1] == "atlas-sandbox-proxy"
    assert args_proxy[args_proxy.index("--add-host") + 1] == "egress-proxy:172.31.0.9"
    assert not any(a.endswith(":/etc/resolv.conf:ro") for a in args_proxy)
    assert "HTTPS_PROXY=http://egress-proxy:8767" in args_proxy
    assert "HTTP_PROXY=http://egress-proxy:8767" in args_proxy
    assert "NO_PROXY=localhost,127.0.0.1,::1" in args_proxy
    assert not any(a.startswith("ALL_PROXY=") for a in args_proxy)

    # Offline filesystem() still stays strictly --network none without proxy env.
    args_offline = rt._docker_args(  # noqa: SLF001
        image=None,
        workspace=ws,
        command=["python", "/opt/atlas/bin/atlas_fs.py"],
        workdir="/workspace",
        env=None,
        limits=None,
        detached=False,
        container_name="c-fs",
        network_override="none",
    )
    assert args_offline[args_offline.index("--network") + 1] == "none"
    assert not any(a.startswith("HTTPS_PROXY=") for a in args_offline)

    # Track 2 (secret_egress) still uses credential_network without Track 1 proxy override.
    args_secret = rt._docker_args(  # noqa: SLF001
        image=None,
        workspace=ws,
        command=["true"],
        workdir="/workspace",
        env={
            "ATLAS_SECRET_EGRESS_CA": "PEM",
            "HTTPS_PROXY": "http://atlas:tok@sandbox-runner:8766",
        },
        limits=None,
        detached=False,
        container_name="c-sec",
    )
    assert args_secret[args_secret.index("--network") + 1] == "atlas-secret-egress"
    assert "HTTPS_PROXY=http://atlas:tok@sandbox-runner:8766" in args_secret


def test_egress_proxy_minimal_env_config_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_cfg = tmp_path / "empty.yaml"
    empty_cfg.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_EGRESS_PROXY_HOST", "proxy.internal")
    monkeypatch.setenv("ATLAS_EGRESS_PROXY_NETWORK", "custom-proxy-net")
    monkeypatch.setenv("ATLAS_EGRESS_PROXY_ALLOW_CIDRS", "198.18.0.0/15,10.20.0.1/32")
    monkeypatch.setenv("ATLAS_EGRESS_PROXY_UPSTREAM_DNS", "10.0.0.53,10.0.0.54")

    settings = load_settings(config_path=empty_cfg)
    ep = settings.container.egress_proxy
    assert ep.mode == "proxy"
    assert ep.port == 8767
    assert ep.advertised_host == "proxy.internal"
    assert ep.network == "custom-proxy-net"
    assert ep.allow_cidrs == ("198.18.0.0/15", "10.20.0.1/32")
    assert ep.upstream_dns == ("10.0.0.53", "10.0.0.54")


@pytest.mark.asyncio
async def test_internal_proxy_network_omits_enable_icc_false_and_rejects_credential_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.sandbox_runner.backends.docker.network import DockerNetworkManager

    # Proxy network cannot collide with protected credential network or use bridge/none.
    with pytest.raises(ValueError, match="credential network"):
        DockerNetworkManager(
            network_mode="atlas-sandbox-egress",
            oci_runtime=None,
            credential_network="atlas-secret-egress",
            credential_host="sandbox-runner",
            shared_conda_root=tmp_path,
            host_shared_conda_root=tmp_path,
            egress_mode="proxy",
            egress_proxy_network="atlas-secret-egress",
            egress_proxy_host="egress-proxy",
        )
    with pytest.raises(ValueError, match="invalid unified egress proxy network"):
        DockerNetworkManager(
            network_mode="atlas-sandbox-egress",
            oci_runtime=None,
            credential_network="atlas-secret-egress",
            credential_host="sandbox-runner",
            shared_conda_root=tmp_path,
            host_shared_conda_root=tmp_path,
            egress_mode="proxy",
            egress_proxy_network="bridge",
            egress_proxy_host="egress-proxy",
        )

    created_cmds: list[tuple[str, ...]] = []

    class _Proc:
        def __init__(self, rc: int) -> None:
            self.returncode = rc

        async def wait(self) -> int:
            return self.returncode

    async def _fake_exec(*cmd: str, **kwargs: Any):
        del kwargs
        argv = tuple(str(x) for x in cmd)
        created_cmds.append(argv)
        if argv[:3] == ("docker", "network", "inspect"):
            return _Proc(1)  # does not exist yet
        return _Proc(0)

    monkeypatch.setattr(
        "apps.sandbox_runner.backends.docker.network.asyncio.create_subprocess_exec", _fake_exec
    )
    mgr = DockerNetworkManager(
        network_mode="atlas-sandbox-egress",
        oci_runtime=None,
        credential_network="atlas-secret-egress",
        credential_host="sandbox-runner",
        shared_conda_root=tmp_path,
        host_shared_conda_root=tmp_path,
        egress_mode="proxy",
        egress_proxy_network="atlas-sandbox-proxy",
        egress_proxy_host="egress-proxy",
    )
    await mgr.ensure_egress_network(
        network_name="atlas-sandbox-proxy", is_available=True, internal=True
    )
    create_cmd = next(c for c in created_cmds if c[:3] == ("docker", "network", "create"))
    assert "--internal" in create_cmd
    assert not any("enable_icc=false" in part for part in create_cmd)


def test_warm_container_omits_docker_init_under_gvisor_runsc(tmp_path: Path) -> None:
    """gVisor (`runsc`) + `--read-only` avoids Docker's injected `--init`; runc keeps `--init`."""
    from apps.sandbox_runner.backends.docker.spec import DockerSpecBuilder

    ws = SandboxWorkspace(kind="session", id="u1/s1", user_id="u1")
    for oci_runtime, expect_init in ((None, True), ("runsc", False)):
        builder = DockerSpecBuilder(
            storage_root=tmp_path / "ws",
            host_storage_root=tmp_path / "ws",
            shared_conda_root=tmp_path / "conda",
            host_shared_conda_root=tmp_path / "conda",
            repo_root=tmp_path,
            host_repo_root=tmp_path,
            cpu_limit=2.0,
            memory_limit="1g",
            pids_limit=128,
            shm_size="128m",
            tmpfs_size="128m",
            nofile_limit=1024,
            oci_runtime=oci_runtime,
            run_uid=10001,
            run_gid=10001,
            prepare_gvisor_resolv=lambda **_: None,
        )
        args = builder.build_run_args(
            image="atlas-sandbox:latest",
            workspace=ws,
            command=["sh", "-c", "sleep 30"],
            workdir="/workspace",
            env=None,
            cpu_limit=2.0,
            memory_limit="1g",
            pids_limit=128,
            network="atlas-sandbox-proxy",
            gvisor_net_args=[],
            mounts=[],
            detached=True,
            container_name="atlas-warm-test",
            kind="warm",
        )
        assert ("--init" in args) is expect_init
