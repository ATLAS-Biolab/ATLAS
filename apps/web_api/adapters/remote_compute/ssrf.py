"""SSRF and DNS-rebinding guard for remote SSH targets."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Sequence

from core.providers.remote_compute import RemoteComputeError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
_BLOCKED_CLOUD_IPS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "100.64.0.0/10",  # CGNAT / Volcengine & Alibaba IMDS
        "168.63.129.16/32",  # Azure Wireserver / IMDS
        "192.0.0.0/24",
        "192.88.99.0/24",
        "64:ff9b::/96",  # NAT64
        "2001::/32",  # Teredo
        "2001:20::/28",  # ORCHIDv2
        "2001:30::/28",  # Drone Remote ID
        "2002::/16",  # 6to4
    )
)
_IPV6_UNICAST = ipaddress.ip_network("2000::/3")
_DNS_TIMEOUT_SECONDS = 5.0
_BLOCKED_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")


def _unwrap_ip(ip: IPAddress) -> IPAddress:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def parse_allowed_cidrs(cidrs: Sequence[str]) -> tuple[IPNetwork, ...]:
    networks: list[IPNetwork] = []
    for raw in cidrs:
        text = str(raw or "").strip()
        if not text:
            continue
        networks.append(ipaddress.ip_network(text, strict=False))
    return tuple(networks)


def is_ip_allowed(
    ip: IPAddress,
    *,
    allow_private_hosts: bool,
    allowed_networks: Sequence[IPNetwork],
) -> bool:
    """Return True when ``ip`` is safe to connect to under deployment policy."""
    if allow_private_hosts:
        return True
    target = _unwrap_ip(ip)
    if any(target in net for net in allowed_networks):
        return True
    if any(target in net for net in _BLOCKED_CLOUD_IPS):
        return False
    if (
        target.is_private
        or target.is_loopback
        or target.is_link_local
        or target.is_multicast
        or target.is_reserved
        or target.is_unspecified
        or (isinstance(target, ipaddress.IPv6Address) and target not in _IPV6_UNICAST)
    ):
        return False
    return target.is_global


async def resolve_and_pin_host(
    host: str,
    port: int,
    *,
    allow_private_hosts: bool = False,
    allowed_cidrs: Sequence[str] = (),
) -> str:
    """Resolve ``host``, validate EVERY returned IP, and return a pinned IP to connect to.

    Connecting to the pinned IP prevents DNS rebinding between validation and TCP dial.
    """
    cleaned = host.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise RemoteComputeError("invalid_host", "SSH host cannot be empty or contain whitespace")
    allowed_networks = parse_allowed_cidrs(allowed_cidrs)

    # Literal IP fast path (no DNS lookup needed).
    try:
        literal = ipaddress.ip_address(cleaned)
    except ValueError:
        literal = None

    if literal is not None:
        if not is_ip_allowed(
            literal,
            allow_private_hosts=allow_private_hosts,
            allowed_networks=allowed_networks,
        ):
            raise RemoteComputeError(
                "ssrf_blocked",
                f"SSH target {cleaned} is in a blocked private/internal IP range",
            )
        return str(literal)

    lowered = cleaned.lower().rstrip(".")
    if (
        not allow_private_hosts
        and not allowed_networks
        and (
            lowered == "localhost"
            or "." not in lowered
            or lowered.endswith(_BLOCKED_INTERNAL_SUFFIXES)
        )
    ):
        raise RemoteComputeError("ssrf_blocked", "SSH target hostname is blocked by SSRF policy")
    if lowered == "localhost" and not allow_private_hosts:
        for candidate in (ipaddress.IPv4Address("127.0.0.1"), ipaddress.IPv6Address("::1")):
            if is_ip_allowed(
                candidate,
                allow_private_hosts=allow_private_hosts,
                allowed_networks=allowed_networks,
            ):
                return str(candidate)
        raise RemoteComputeError("ssrf_blocked", "SSH target hostname is blocked by SSRF policy")

    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(cleaned, port, type=socket.SOCK_STREAM),
            timeout=_DNS_TIMEOUT_SECONDS,
        )
    except (OSError, TimeoutError) as exc:
        raise RemoteComputeError(
            "connect_failed", f"DNS resolution failed for {cleaned}: {exc}"
        ) from exc

    resolved_ips: list[IPAddress] = []
    for info in infos:
        addr = str(info[4][0]).split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise RemoteComputeError(
                "ssrf_blocked",
                "SSH target resolved to an unparseable IP address",
            ) from exc
        if not is_ip_allowed(
            ip,
            allow_private_hosts=allow_private_hosts,
            allowed_networks=allowed_networks,
        ):
            raise RemoteComputeError(
                "ssrf_blocked",
                "SSH target resolved to a blocked private/internal IP range",
            )
        resolved_ips.append(ip)

    if not resolved_ips:
        raise RemoteComputeError("connect_failed", f"no usable IP address found for {cleaned}")
    # Prefer IPv4 when both v4 and v6 are returned to avoid broken v6-only container routes.
    for ip in resolved_ips:
        if isinstance(ip, ipaddress.IPv4Address):
            return str(ip)
    return str(resolved_ips[0])
