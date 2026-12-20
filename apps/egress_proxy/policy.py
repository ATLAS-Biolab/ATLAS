"""Egress destination policy: port, domain, CIDR allow/deny, and DNS-rebinding pinning.

Zero external DNS library dependencies: uses the OS resolver by default, or
minimal RFC 1035 UDP A/AAAA queries when explicit ``upstream_dns`` servers are
configured (e.g., private enterprise/intranet DNS without container-side DNS).
"""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
import socket
import struct
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from core.config.models import EgressProxyConfig

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_HOST_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")
# Always blocked unless explicitly listed in config.allow_cidrs.
# Includes RFC1918, CGNAT, IMDS, loopback, multicast, IPv6 private/link-local/site-local,
# and IPv6 transition/translation ranges (NAT64, 6to4, Teredo, IPv4-translated/compatible)
# whose stdlib ``is_global`` can otherwise return True.
_BLOCKED_NETWORKS: tuple[IPNetwork, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT / Aliyun & Volcano metadata
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # Cloud IMDS
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("224.0.0.0/4"),  # IPv4 multicast
    ipaddress.ip_network("240.0.0.0/4"),  # Reserved
    ipaddress.ip_network("::/96"),  # Deprecated IPv4-compatible IPv6
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped IPv6
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated IPv6 (SIIT)
    ipaddress.ip_network("64:ff9b::/96"),  # Well-known NAT64 prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # Local-use NAT64 prefix
    ipaddress.ip_network("2001::/32"),  # Teredo
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fec0::/10"),  # Deprecated IPv6 site-local
    ipaddress.ip_network("ff00::/8"),  # IPv6 multicast
)


class EgressPolicyError(ValueError):
    """Raised when an outbound destination violates sandbox egress policy."""


def _normalize_host(raw: str) -> str:
    host = raw.strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or host.startswith(".") or host.endswith(".") or ".." in host:
        raise EgressPolicyError("invalid destination host")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if len(host) > 253 or any(ch not in _HOST_CHARS for ch in host):
        raise EgressPolicyError("invalid destination host")
    labels = host.split(".")
    if any(not label or len(label) > 63 for label in labels):
        raise EgressPolicyError("invalid destination host")
    return host


def _domain_matches(host: str, pattern: str) -> bool:
    rule = pattern.strip().lower().lstrip("*.").rstrip(".")
    if not rule:
        return False
    return host == rule or host.endswith(f".{rule}")


def _parse_dns_server(server: str) -> tuple[str, int]:
    """Parse IPv4, ``host:port``, bare IPv6, or ``[IPv6]:port`` upstream DNS server."""
    cleaned = server.strip()
    if not cleaned:
        raise EgressPolicyError("empty upstream DNS server")
    try:
        ipaddress.ip_address(cleaned)
        return cleaned, 53
    except ValueError:
        pass
    try:
        parsed = urlsplit(f"udp://{cleaned}")
        if not parsed.hostname:
            raise ValueError("missing host")
        port = int(parsed.port or 53)
        if not 1 <= port <= 65535:
            raise ValueError("port out of range")
        return parsed.hostname, port
    except ValueError as exc:
        raise EgressPolicyError(f"invalid upstream DNS server: {server!r}") from exc


def _encode_dns_query(host: str, qtype: int, txid: int) -> bytes:
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    parts: list[bytes] = []
    for part in host.split("."):
        encoded = part.encode("ascii")
        if not 1 <= len(encoded) <= 63:
            raise EgressPolicyError("invalid DNS label length")
        parts.append(bytes([len(encoded)]) + encoded)
    return header + b"".join(parts) + b"\x00" + struct.pack("!HH", qtype, 1)


def _skip_dns_name(packet: bytes, offset: int) -> int:
    length = len(packet)
    while offset < length:
        token = packet[offset]
        if token == 0:
            return offset + 1
        high_bits = token & 0xC0
        if high_bits == 0xC0:
            if offset + 1 >= length:
                raise EgressPolicyError("truncated DNS pointer")
            return offset + 2
        if high_bits != 0:
            raise EgressPolicyError("invalid DNS label header bits")
        offset += 1 + token
    raise EgressPolicyError("truncated DNS name")


def _parse_dns_answers(packet: bytes, expected_txid: int) -> list[str]:
    if len(packet) < 12:
        return []
    txid, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    if txid != expected_txid:
        return []
    # Require QR=1 (response), TC=0 (not truncated — truncated packets could drop private records),
    # and RCODE=0 (NOERROR).
    if (flags & 0x8000) == 0:
        raise EgressPolicyError("invalid DNS response flag")
    if (flags & 0x0200) != 0:
        raise EgressPolicyError("truncated UDP DNS response rejected")
    if (flags & 0x000F) != 0:
        return []
    offset = 12
    for _ in range(qdcount):
        offset = _skip_dns_name(packet, offset) + 4
        if offset > len(packet):
            raise EgressPolicyError("truncated DNS question")
    addresses: list[str] = []
    for _ in range(ancount):
        if offset >= len(packet):
            break
        offset = _skip_dns_name(packet, offset)
        if offset + 10 > len(packet):
            raise EgressPolicyError("truncated DNS answer header")
        rtype, rclass, _ttl, rdlength = struct.unpack("!HHIH", packet[offset : offset + 10])
        offset += 10
        if offset + rdlength > len(packet):
            raise EgressPolicyError("truncated DNS rdata")
        rdata = packet[offset : offset + rdlength]
        offset += rdlength
        if rclass != 1:
            continue
        if rtype == 1 and rdlength == 4:
            addresses.append(str(ipaddress.IPv4Address(rdata)))
        elif rtype == 28 and rdlength == 16:
            addresses.append(str(ipaddress.IPv6Address(rdata)))
    return addresses


class _DnsUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, future: asyncio.Future[bytes]) -> None:
        self._future = future

    def datagram_received(self, data: bytes, addr: Any) -> None:
        del addr
        if not self._future.done():
            self._future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self._future.done():
            self._future.set_exception(exc)


async def _query_single_rr(
    host: str, qtype: int, dns_host: str, dns_port: int, *, timeout: float
) -> list[str]:
    loop = asyncio.get_running_loop()
    txid = secrets.randbelow(65536)
    query = _encode_dns_query(host, qtype, txid)
    fut: asyncio.Future[bytes] = loop.create_future()
    transport = None
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _DnsUdpProtocol(fut),
            remote_addr=(dns_host, dns_port),
        )
        transport.sendto(query)
        packet = await asyncio.wait_for(fut, timeout=timeout)
        return _parse_dns_answers(packet, txid)
    except (OSError, TimeoutError):
        return []
    finally:
        if transport is not None:
            transport.close()


async def resolve_via_upstream_dns(
    host: str, servers: tuple[str, ...], *, timeout: float = 5.0
) -> list[str]:
    """Resolve ``host`` via explicit upstream UDP DNS servers (A + AAAA in parallel)."""
    for server in servers:
        dns_host, dns_port = _parse_dns_server(server)
        results = await asyncio.gather(
            _query_single_rr(host, 1, dns_host, dns_port, timeout=timeout),
            _query_single_rr(host, 28, dns_host, dns_port, timeout=timeout),
            return_exceptions=True,
        )
        found: list[str] = []
        for res in results:
            if isinstance(res, EgressPolicyError):
                raise res
            if isinstance(res, list):
                found.extend(res)
        if found:
            return found
    return []


def _order_ipv4_first(addresses: list[str]) -> list[str]:
    """Deduplicate validated IPs, preferring IPv4 first for IPv4-only Docker bridges."""
    v4: list[str] = []
    v6: list[str] = []
    seen: set[str] = set()
    for addr in addresses:
        if addr in seen:
            continue
        seen.add(addr)
        if ":" in addr:
            v6.append(addr)
        else:
            v4.append(addr)
    return [*v4, *v6]


class EgressPolicy:
    """Validates destination host/port and pins approved IP addresses."""

    def __init__(
        self,
        config: EgressProxyConfig,
        *,
        resolve: Callable[[str, int], Awaitable[list[str]]] | None = None,
    ) -> None:
        self.config = config
        self._allow_cidrs: tuple[IPNetwork, ...] = tuple(
            ipaddress.ip_network(cidr, strict=False) for cidr in config.allow_cidrs
        )
        self._resolve_fn = resolve

    def check_host_and_port(self, raw_host: str, port: int) -> str:
        host = _normalize_host(raw_host)
        if not 1 <= port <= 65535:
            raise EgressPolicyError(f"invalid destination port: {port}")
        if self.config.blocked_domains and any(
            _domain_matches(host, rule) for rule in self.config.blocked_domains
        ):
            raise EgressPolicyError(f"destination domain blocked: {host}")
        if self.config.allowed_domains and not any(
            _domain_matches(host, rule) for rule in self.config.allowed_domains
        ):
            raise EgressPolicyError(f"destination domain not in allowlist: {host}")
        return host

    def check_ip(self, raw_ip: str) -> str:
        try:
            ip: IPAddress = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise EgressPolicyError(f"invalid IP address: {raw_ip}") from exc
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if any(ip in cidr for cidr in self._allow_cidrs):
            return str(ip)
        if (
            not ip.is_global
            or ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
            or any(ip in blocked for blocked in _BLOCKED_NETWORKS)
        ):
            raise EgressPolicyError(f"destination IP blocked: {ip}")
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.sixtofour is not None:
                self.check_ip(str(ip.sixtofour))
            if ip.teredo is not None:
                self.check_ip(str(ip.teredo[0]))
                self.check_ip(str(ip.teredo[1]))
        return str(ip)

    async def resolve_and_pin(self, raw_host: str, port: int) -> tuple[str, list[str]]:
        """Validate ``raw_host:port``, verify EVERY DNS answer, and return ``(host, pinned_ips)``."""
        host = self.check_host_and_port(raw_host, port)
        try:
            ipaddress.ip_address(host)
            return host, [self.check_ip(host)]
        except ValueError:
            pass

        if self._resolve_fn is not None:
            addresses = await self._resolve_fn(host, port)
        elif self.config.upstream_dns:
            addresses = await resolve_via_upstream_dns(host, self.config.upstream_dns)
        else:
            try:
                answers = await asyncio.get_running_loop().getaddrinfo(
                    host, port, type=socket.SOCK_STREAM
                )
            except OSError as exc:
                raise EgressPolicyError(f"DNS lookup failed for {host}") from exc
            addresses = [str(answer[4][0]) for answer in answers]

        if not addresses:
            raise EgressPolicyError(f"no DNS answers for {host}")
        checked = [self.check_ip(addr) for addr in addresses]
        return host, _order_ipv4_first(checked)
