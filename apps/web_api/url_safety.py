"""URL safety helpers for BFF-side fetches (skill/plugin install, OAuth, MCP)."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

_IP = ipaddress.IPv4Address | ipaddress.IPv6Address

# Clash / Surge / mihomo fake-ip 默认落在 RFC 2544 基准测试网段。
# Python ``ipaddress.is_private`` 把它算进私网，但该段不是可路由局域网；
# 拦截会导致公网 HTTPS MCP 在开了 fake-ip 的开发机上全部失败。
_FAKE_IP_NETWORKS = (ipaddress.ip_network("198.18.0.0/15"),)

# Cloud IMDS / CGNAT / transition ranges that Python ``is_private`` misses.
_SPECIAL_BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "100.64.0.0/10",  # RFC 6598 CGNAT (includes Volcengine 100.96.0.96 & Alibaba 100.100.100.200)
        "168.63.129.16/32",  # Azure Wireserver / IMDS
        "192.0.0.0/24",
        "192.88.99.0/24",
        "64:ff9b::/96",  # NAT64 well-known prefix
        "2001::/32",  # Teredo
        "2001:20::/28",  # ORCHIDv2
        "2001:30::/28",  # Drone Remote ID
        "2002::/16",  # 6to4
    )
)
_IPV6_UNICAST = ipaddress.ip_network("2000::/3")
_DNS_TIMEOUT_SECONDS = 5.0

# Literal hosts / suffixes that must never be fetched by user-controlled URLs.
_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")


class UnsafeUrlError(ValueError):
    """Raised when a URL is rejected by the SSRF policy."""


def _unwrap_ip(ip: _IP) -> _IP:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _reject_bad_ip(ip: _IP, *, allow_fake_ip: bool = True) -> None:
    target = _unwrap_ip(ip)
    if allow_fake_ip and any(target in network for network in _FAKE_IP_NETWORKS):
        return
    if (
        not target.is_global
        or target.is_private
        or target.is_loopback
        or target.is_link_local
        or target.is_multicast
        or target.is_reserved
        or target.is_unspecified
        or any(target in network for network in _SPECIAL_BLOCKED_NETWORKS)
        or (isinstance(target, ipaddress.IPv6Address) and target not in _IPV6_UNICAST)
    ):
        raise UnsafeUrlError("不允许访问内网或保留地址")


def _parse_noncanonical_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Detect shorthand/octal/hex IPv4 literals (e.g. ``127.1``, ``0177.0.0.1``, ``0x7f.0.0.1``)."""
    labels = host.split(".")
    if not labels or not all(
        label.isdigit() or (label.startswith(("0x", "0X")) and len(label) > 2) for label in labels
    ):
        return None
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _normalize_host(raw_host: str) -> str:
    stripped = raw_host.strip().rstrip(".")
    if not stripped:
        raise UnsafeUrlError("URL 缺少主机名")
    # Literal IPv6 contains colons; skip IDNA for bracketed IPv6 literals.
    if ":" in stripped:
        return stripped.lower()
    try:
        ascii_host = stripped.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise UnsafeUrlError("URL 主机名非法") from exc
    if not ascii_host:
        raise UnsafeUrlError("URL 缺少主机名")
    return ascii_host


def _validate_syntax(url: str) -> tuple[str, str, int, _IP | None]:
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() or not ch.isprintable() or ch == "\\" for ch in cleaned):
        raise UnsafeUrlError("URL 非法")
    try:
        parsed = urlparse(cleaned)
    except ValueError as exc:
        raise UnsafeUrlError("URL 非法") from exc
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("仅允许 http/https URL")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlError("URL 不允许包含内嵌凭据")
    host = _normalize_host(parsed.hostname or "")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeUrlError("不允许访问该主机")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeUrlError("URL 端口非法") from exc
    if port is not None and not 1 <= port <= 65535:
        raise UnsafeUrlError("URL 端口非法")
    effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None:
        shorthand = _parse_noncanonical_ipv4(host)
        if shorthand is not None:
            raise UnsafeUrlError("URL 不允许使用非规范 IPv4 地址")
    if ip is not None:
        _reject_bad_ip(ip)
        return cleaned, host, effective_port, ip

    # Reject single-label internal hostnames (e.g. Docker Compose `redis`/`api`/`sandbox-runner`).
    if "." not in host:
        raise UnsafeUrlError("不允许访问该主机")
    return cleaned, host, effective_port, None


def assert_public_http_url(url: str, *, resolve_dns: bool = True) -> None:
    """Reject non-http(s) schemes, blocked hosts, and private/reserved/IMDS addresses."""
    _, host, _, ip = _validate_syntax(url)
    if ip is not None or not resolve_dns:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UnsafeUrlError("无法解析主机名") from exc
    if not infos:
        raise UnsafeUrlError("无法解析主机名")
    for info in infos:
        addr = str(info[4][0]).split("%", 1)[0]
        _reject_bad_ip(ipaddress.ip_address(addr), allow_fake_ip=True)


async def _resolve_and_validate_ips(host: str, port: int) -> list[_IP]:
    try:
        infos = await asyncio.wait_for(
            asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM),
            timeout=_DNS_TIMEOUT_SECONDS,
        )
    except (OSError, TimeoutError) as exc:
        raise UnsafeUrlError("无法解析主机名") from exc
    if not infos:
        raise UnsafeUrlError("无法解析主机名")
    ips: list[_IP] = []
    for info in infos:
        addr = str(info[4][0]).split("%", 1)[0]
        ip = ipaddress.ip_address(addr)
        _reject_bad_ip(ip, allow_fake_ip=True)
        ips.append(ip)
    return ips


async def resolve_pinned_target(url: str) -> tuple[str, str, str]:
    """Validate *url*, resolve & check every IP, and return ``(cleaned_url, pinned_ip, sni_host)``."""
    cleaned, host, port, literal = _validate_syntax(url)
    if literal is not None:
        pinned = str(literal)
    else:
        ips = await _resolve_and_validate_ips(host, port)
        # Prefer IPv4 on dual-stack hosts so broken IPv6 egress does not stall valid HTTPS calls.
        v4 = next((ip for ip in ips if isinstance(ip, ipaddress.IPv4Address)), None)
        pinned = str(v4 or ips[0])
    sni_host = host.rstrip(".")
    return cleaned, pinned, sni_host


class PublicHttpTransport(httpx.AsyncHTTPTransport):
    """IP-pinned HTTP(S) transport preventing DNS rebinding and proxy/.netrc bypass."""

    def __init__(self) -> None:
        super().__init__(
            trust_env=False,
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        cleaned, pinned, sni_host = await resolve_pinned_target(str(request.url))
        try:
            original_url = httpx.URL(cleaned)
        except httpx.InvalidURL as exc:
            raise UnsafeUrlError("URL 非法") from exc
        request.url = original_url.copy_with(host=pinned)
        request.headers["Host"] = original_url.netloc.decode("ascii")
        request.extensions["sni_hostname"] = sni_host
        return await super().handle_async_request(request)


def pinned_public_http_client(*, timeout: float = 15.0) -> httpx.AsyncClient:
    """Create an ``httpx.AsyncClient`` bound to ``PublicHttpTransport`` (no redirects/proxies)."""
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        transport=PublicHttpTransport(),
    )


async def fetch_public_text(url: str, *, max_bytes: int, timeout: float = 15.0) -> str:
    """GET *url* with IP-pinning, redirect re-validation, and streaming byte cap."""
    _validate_syntax(url)
    current = url.strip()
    async with pinned_public_http_client(timeout=timeout) as client:
        for _ in range(5):
            _validate_syntax(current)
            try:
                async with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise UnsafeUrlError("重定向缺少 Location")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code >= 400:
                        raise UnsafeUrlError(f"failed to fetch url ({resp.status_code})")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise UnsafeUrlError(f"远程内容过大：超过上限 {max_bytes} 字节")
                        chunks.append(chunk)
                    return b"".join(chunks).decode("utf-8", errors="replace")
            except httpx.HTTPError as exc:
                raise UnsafeUrlError(f"failed to fetch url ({type(exc).__name__})") from exc
    raise UnsafeUrlError("重定向次数过多")
