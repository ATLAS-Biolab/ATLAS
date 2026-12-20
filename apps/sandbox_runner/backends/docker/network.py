"""Docker network & gVisor DNS/host helpers for sandbox containers."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

_NETWORK_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_SANDBOX_BRIDGE_NAME = "br-atlas-sbx"
# gVisor (`runsc`) runs a userspace netstack loopback that cannot reach Docker's
# kernel-netns embedded DNS at 127.0.0.11 on user-defined bridge networks.
_GVISOR_RESOLV_FILENAME = ".atlas-sandbox-resolv.conf"
DEFAULT_GVISOR_DNS_SERVERS = ("223.5.5.5", "119.29.29.29", "8.8.8.8")
_EGRESS_PROXY_IP_TTL_SECONDS = 15.0


def validate_network_mode(value: str | None) -> str:
    cleaned = str(value or "bridge").strip()
    lowered = cleaned.lower()
    if lowered in {"bridge", "none"}:
        return lowered
    if lowered in {"host", "default"} or not _NETWORK_NAME_RE.fullmatch(cleaned):
        raise ValueError(f"invalid sandbox network mode: {value!r}")
    return cleaned


def validate_protected_network(network: str | None, *, normal_network: str) -> str | None:
    if not network:
        return None
    if not _NETWORK_NAME_RE.fullmatch(network) or network.lower() in {"host", "none", "default"}:
        raise ValueError("invalid protected egress network")
    if normal_network == network:
        raise ValueError("sandbox network_mode cannot reuse protected egress network")
    return network


def validate_egress_proxy_network(
    network: str | None, *, credential_network: str | None
) -> str | None:
    if not network:
        return None
    cleaned = str(network).strip()
    if not _NETWORK_NAME_RE.fullmatch(cleaned) or cleaned.lower() in {
        "bridge",
        "none",
        "host",
        "default",
    }:
        raise ValueError(f"invalid unified egress proxy network: {network!r}")
    if credential_network and cleaned == credential_network:
        raise ValueError("egress_proxy_network cannot reuse protected credential network")
    return cleaned


def _container_matches_service(cname: str, host: str) -> bool:
    """Match Docker container name exactly or on Compose delimiter boundaries (``_<host>_`` / ``-<host>-``)."""
    name = cname.lstrip("/").lower()
    target = host.lower()
    if name == target:
        return True
    parts = re.split(r"[-_]", name)
    if target in parts:
        return True
    # Compose names like ``atlas-egress-proxy-1`` or ``atlas_egress-proxy_1``.
    return bool(re.search(rf"(?:^|[-_]){re.escape(target)}(?:[-_]\d+)?$", name))


class DockerNetworkManager:
    """Manages ICC-disabled legacy bridges, internal proxy networks, and gVisor resolution."""

    def __init__(
        self,
        *,
        network_mode: str,
        oci_runtime: str | None,
        credential_network: str | None,
        credential_host: str | None,
        credential_network_auto_create: bool = False,
        shared_conda_root: Path,
        host_shared_conda_root: Path,
        gvisor_dns_servers: tuple[str, ...] = DEFAULT_GVISOR_DNS_SERVERS,
        egress_mode: str = "legacy_bridge",
        egress_proxy_network: str | None = None,
        egress_proxy_host: str | None = None,
        egress_proxy_port: int = 8767,
    ) -> None:
        self.network_mode = validate_network_mode(network_mode)
        self.oci_runtime = oci_runtime
        self.credential_network = validate_protected_network(
            credential_network, normal_network=self.network_mode
        )
        self.credential_host = (credential_host or "").strip() or None
        self.credential_network_auto_create = bool(credential_network_auto_create)
        self.credential_host_ip: str | None = None
        self.egress_mode = str(egress_mode or "legacy_bridge").strip().lower()
        if self.egress_mode not in {"legacy_bridge", "proxy"}:
            raise ValueError(f"invalid sandbox egress_mode: {egress_mode!r}")
        self.egress_proxy_network = (
            validate_egress_proxy_network(
                egress_proxy_network, credential_network=self.credential_network
            )
            if self.egress_mode == "proxy" and egress_proxy_network
            else None
        )
        self.egress_proxy_host = (egress_proxy_host or "").strip() or None
        self.egress_proxy_port = int(egress_proxy_port)
        self.egress_proxy_host_ip: str | None = None
        self._egress_proxy_ip_expires_at: float = 0.0
        self._shared_conda_root = shared_conda_root
        self._host_shared_conda_root = host_shared_conda_root
        self._gvisor_dns_servers = tuple(
            s.strip() for s in gvisor_dns_servers if str(s or "").strip()
        )
        self.ensured_networks: set[str] = {"bridge", "none"}
        self._network_lock: asyncio.Lock | None = None

    def execution_network(
        self, env: dict[str, str] | None, *, profile_network: str | None = None
    ) -> str:
        if env and "ATLAS_SECRET_EGRESS_CA" in env:
            if not self.credential_network or self.network_mode == "none":
                raise RuntimeError("protected egress network is unavailable")
            return self.credential_network
        # Network monotonicity: global air-gap (none) cannot be widened by any profile.
        if self.network_mode == "none":
            return "none"
        validated_profile: str | None = None
        if profile_network:
            validated_profile = validate_network_mode(profile_network)
            if self.credential_network and validated_profile == self.credential_network:
                raise ValueError("sandbox profile cannot reuse protected credential network")
            if validated_profile == "none":
                return "none"
        if self.egress_mode == "proxy":
            if not self.egress_proxy_network or not self.egress_proxy_host:
                raise RuntimeError("unified egress proxy network is not configured")
            return self.egress_proxy_network
        if validated_profile:
            return validated_profile
        return self.network_mode

    def proxy_env_for_network(self, network: str) -> dict[str, str]:
        """Proxy env vars injected for ordinary containers on the internal proxy network."""
        if (
            self.egress_mode != "proxy"
            or not self.egress_proxy_network
            or network != self.egress_proxy_network
            or not self.egress_proxy_host
        ):
            return {}
        url = f"http://{self.egress_proxy_host}:{self.egress_proxy_port}"
        no_proxy = "localhost,127.0.0.1,::1"
        return {
            "HTTP_PROXY": url,
            "http_proxy": url,
            "HTTPS_PROXY": url,
            "https_proxy": url,
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
            "NODE_USE_ENV_PROXY": "1",
        }

    def gvisor_resolv_content(self) -> str:
        servers = self._gvisor_dns_servers or DEFAULT_GVISOR_DNS_SERVERS
        lines = [f"nameserver {server}" for server in servers]
        lines.append("options ndots:0")
        return "\n".join(lines) + "\n"

    def _needs_gvisor_resolv(self, network: str | None = None) -> bool:
        target = network or (
            self.egress_proxy_network if self.egress_mode == "proxy" else self.network_mode
        )
        return (
            self.oci_runtime == "runsc"
            and bool(target)
            and target not in {"bridge", "none"}
            and target != self.credential_network
            and target != self.egress_proxy_network
        )

    def prepare_gvisor_resolv_file(self, *, network: str | None = None) -> None:
        if not self._needs_gvisor_resolv(network):
            return
        self._shared_conda_root.mkdir(parents=True, exist_ok=True)
        resolv = self._shared_conda_root / _GVISOR_RESOLV_FILENAME
        content = self.gvisor_resolv_content()
        if not resolv.is_file() or resolv.read_text(encoding="utf-8") != content:
            resolv.write_text(content, encoding="utf-8")
            os.chmod(resolv, 0o644)

    def gvisor_network_args(self, network: str) -> list[str]:
        if (
            self.credential_network
            and network == self.credential_network
            and self.credential_host == "host.docker.internal"
            and sys.platform.startswith("linux")
        ):
            return ["--add-host", "host.docker.internal:host-gateway"]
        if self.oci_runtime != "runsc":
            return []
        if self.egress_proxy_network and network == self.egress_proxy_network:
            if not self.egress_proxy_host or not self.egress_proxy_host_ip:
                raise RuntimeError("egress proxy IP is unresolved for gVisor container")
            # Proxy mode resolves DNS on the proxy side: container needs NO external resolv.conf.
            return ["--add-host", f"{self.egress_proxy_host}:{self.egress_proxy_host_ip}"]
        if (
            self.credential_network
            and network == self.credential_network
            and self.credential_host
            and self.credential_host_ip
        ):
            return ["--add-host", f"{self.credential_host}:{self.credential_host_ip}"]
        if self._needs_gvisor_resolv(network):
            self.prepare_gvisor_resolv_file(network=network)
            resolv_host = self._host_shared_conda_root / _GVISOR_RESOLV_FILENAME
            return ["-v", f"{resolv_host}:/etc/resolv.conf:ro"]
        return []

    async def ensure_egress_network(
        self,
        *,
        network_name: str | None = None,
        is_available: bool = True,
        internal: bool = False,
    ) -> None:
        """Ensure named sandbox network exists; verify ``Internal=true`` for internal proxy nets."""
        target = network_name or self.network_mode
        if target in self.ensured_networks or target in {"bridge", "none"}:
            return
        if not is_available:
            return
        if self._network_lock is None:
            self._network_lock = asyncio.Lock()
        async with self._network_lock:
            if target in self.ensured_networks:
                return
            if await self._network_exists(target):
                if internal and not await self._is_network_internal(target):
                    raise RuntimeError(
                        f"egress proxy network {target!r} exists but is not Docker internal=true"
                    )
                self.ensured_networks.add(target)
                return
            bridge = _SANDBOX_BRIDGE_NAME if target == self.network_mode and not internal else None
            created = await self._create_sandbox_network(
                target, bridge_name=bridge, internal=internal
            )
            if not created and not await self._network_exists(target):
                created = await self._create_sandbox_network(
                    target, bridge_name=None, internal=internal
                )
            if not created and not await self._network_exists(target):
                raise RuntimeError(f"failed to ensure sandbox network: {target}")
            self.ensured_networks.add(target)

    def mark_network_missing(self, network_name: str) -> None:
        self.ensured_networks.discard(network_name)

    @staticmethod
    async def _network_exists(name: str) -> bool:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "network",
            "inspect",
            name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await proc.wait() == 0

    @staticmethod
    async def _is_network_internal(name: str) -> bool:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "network",
            "inspect",
            name,
            "--format",
            "{{.Internal}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return False
        return stdout.decode("utf-8", errors="replace").strip().lower() == "true"

    @staticmethod
    async def _create_sandbox_network(
        name: str, *, bridge_name: str | None, internal: bool = False
    ) -> bool:
        cmd = ["docker", "network", "create", "--driver", "bridge"]
        if internal:
            # ``internal=true`` blocks direct internet/host/VPC routing while allowing
            # sandbox containers on the bridge to reach ``egress-proxy:8767``.
            cmd.append("--internal")
        else:
            # Legacy bridge mode relies on ``enable_icc=false`` + host DOCKER-USER rules.
            cmd.extend(["-o", "com.docker.network.bridge.enable_icc=false"])
        if bridge_name:
            cmd.extend(["-o", f"com.docker.network.bridge.name={bridge_name}"])
        cmd.append(name)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return await proc.wait() == 0

    async def ensure_credential_host_ip(self, *, is_available: bool = True) -> None:
        """Resolve runner IP on the internal credential network for gVisor (``runsc``)."""
        if (
            self.oci_runtime != "runsc"
            or not self.credential_network
            or not self.credential_host
            or self.credential_host_ip is not None
        ):
            return
        self.credential_host_ip = await self._resolve_host_ip_on_network(
            self.credential_network,
            self.credential_host,
            is_available=is_available,
            try_self_inspect=True,
        )

    async def ensure_egress_proxy_host_ip(self, *, is_available: bool = True) -> None:
        """Resolve standalone egress-proxy IP on the internal proxy network with short TTL."""
        if (
            self.oci_runtime != "runsc"
            or not self.egress_proxy_network
            or not self.egress_proxy_host
        ):
            return
        now = time.monotonic()
        if self.egress_proxy_host_ip is not None and now < self._egress_proxy_ip_expires_at:
            return
        resolved = await self._resolve_host_ip_on_network(
            self.egress_proxy_network,
            self.egress_proxy_host,
            is_available=is_available,
            try_self_inspect=False,
        )
        if not resolved:
            self.egress_proxy_host_ip = None
            self._egress_proxy_ip_expires_at = 0.0
            raise RuntimeError(
                f"failed to resolve egress proxy host {self.egress_proxy_host!r} "
                f"on network {self.egress_proxy_network!r} for gVisor"
            )
        self.egress_proxy_host_ip = resolved
        self._egress_proxy_ip_expires_at = now + _EGRESS_PROXY_IP_TTL_SECONDS

    @staticmethod
    async def _resolve_host_ip_on_network(
        net: str,
        host: str,
        *,
        is_available: bool,
        try_self_inspect: bool,
    ) -> str | None:
        try:
            ipaddress.ip_address(host)
            return host
        except ValueError:
            pass
        if not is_available:
            return None
        if try_self_inspect:
            fmt = (
                f'{{{{with index .NetworkSettings.Networks "{net}"}}}}{{{{.IPAddress}}}}{{{{end}}}}'
            )
            proc = await asyncio.create_subprocess_exec(
                "docker",
                "inspect",
                socket.gethostname(),
                "--format",
                fmt,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await proc.communicate()
            candidate = (
                stdout.decode("utf-8", errors="replace").strip() if proc.returncode == 0 else ""
            )
            if candidate:
                try:
                    ipaddress.ip_address(candidate)
                    return candidate
                except ValueError:
                    pass
        # First prefer Docker Compose service label match for deterministic resolution.
        ps = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-q",
            "--filter",
            f"network={net}",
            "--filter",
            f"label=com.docker.compose.service={host}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        ps_out, _ = await ps.communicate()
        if ps.returncode == 0:
            cid = next(
                (
                    ln.strip()
                    for ln in ps_out.decode("utf-8", errors="replace").splitlines()
                    if ln.strip()
                ),
                "",
            )
            if cid:
                fmt = f'{{{{with index .NetworkSettings.Networks "{net}"}}}}{{{{.IPAddress}}}}{{{{end}}}}'
                insp = await asyncio.create_subprocess_exec(
                    "docker",
                    "inspect",
                    cid,
                    "--format",
                    fmt,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                insp_out, _ = await insp.communicate()
                raw_ip = (
                    insp_out.decode("utf-8", errors="replace").strip()
                    if insp.returncode == 0
                    else ""
                )
                if raw_ip:
                    try:
                        ipaddress.ip_address(raw_ip)
                        return raw_ip
                    except ValueError:
                        pass

        proc = await asyncio.create_subprocess_exec(
            "docker",
            "network",
            "inspect",
            net,
            "--format",
            "{{json .Containers}}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return None
        try:
            containers = json.loads(stdout.decode("utf-8", errors="replace").strip() or "{}")
        except json.JSONDecodeError:
            return None
        if not isinstance(containers, dict):
            return None
        for info in containers.values():
            if not isinstance(info, dict):
                continue
            cname = str(info.get("Name") or "")
            raw_ip = str(info.get("IPv4Address") or "").split("/", 1)[0].strip()
            if _container_matches_service(cname, host) and raw_ip:
                try:
                    ipaddress.ip_address(raw_ip)
                    return raw_ip
                except ValueError:
                    continue
        return None
