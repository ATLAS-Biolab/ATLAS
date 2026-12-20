"""HTTPS transport for user-configured model endpoints."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import AsyncIterator
from urllib.parse import urlsplit

import httpx

_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_IP = ipaddress.IPv4Address | ipaddress.IPv6Address
_IPV6_UNICAST = ipaddress.ip_network("2000::/3")
_SPECIAL_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in ("168.63.129.16/32", "192.0.0.0/24", "192.88.99.0/24", "2001::/32", "2002::/16")
)
_DNS_TIMEOUT_SECONDS = 5
_REQUEST_TIMEOUT_SECONDS = 300
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class UnsafeEndpoint(ValueError):
    """A configured model endpoint cannot be reached safely."""


def _require_public_ip(ip: _IP) -> None:
    if (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or any(ip in network for network in _SPECIAL_NETWORKS)
        or (isinstance(ip, ipaddress.IPv6Address) and ip not in _IPV6_UNICAST)
    ):
        raise UnsafeEndpoint("non-public model endpoint")


def public_https_url(value: str) -> httpx.URL:
    if (
        not value
        or len(value) > 2048
        or any(char.isspace() or not char.isprintable() or char in "\\?#" for char in value)
    ):
        raise UnsafeEndpoint("invalid model endpoint")
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.username is not None or "%" in parsed.netloc:
            raise UnsafeEndpoint("model endpoint requires HTTPS without URL credentials")
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise UnsafeEndpoint("invalid model endpoint port")
        url = httpx.URL(value)
        host = url.raw_host.decode("ascii").lower().removesuffix(".")
    except (ValueError, httpx.InvalidURL) as exc:
        raise UnsafeEndpoint("invalid model endpoint") from exc
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if (
            "." not in host
            or len(host) > 253
            or host == "metadata.goog"
            or host.endswith((".localhost", ".internal", ".local", ".home.arpa"))
            or not all(_DNS_LABEL.fullmatch(label) for label in host.split("."))
        ):
            raise UnsafeEndpoint("invalid model endpoint hostname") from None
    else:
        _require_public_ip(ip)
        host = str(ip)
    return url.copy_with(host=host)


async def resolve_public_ip(url: httpx.URL) -> str:
    host = url.raw_host.decode("ascii")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            addresses = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(
                    f"{host}.",
                    url.port or 443,
                    type=socket.SOCK_STREAM,
                ),
                timeout=_DNS_TIMEOUT_SECONDS,
            )
        except (OSError, TimeoutError) as exc:
            raise UnsafeEndpoint("model endpoint DNS failed") from exc
        if not addresses:
            raise UnsafeEndpoint("model endpoint DNS had no addresses") from None
        for address in addresses:
            _require_public_ip(ipaddress.ip_address(address[4][0]))
        return str(ipaddress.ip_address(addresses[0][4][0]))
    _require_public_ip(ip)
    return str(ip)


class PublicHttpsTransport(httpx.AsyncHTTPTransport):
    def __init__(self) -> None:
        super().__init__(
            trust_env=False, http2=False, limits=httpx.Limits(max_keepalive_connections=0)
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = public_https_url(str(request.url))
        address = await resolve_public_ip(url)
        # Connect to the checked address. TLS and the Host header use the original authority.
        request.url = url.copy_with(host=address)
        request.headers["Host"] = url.netloc.decode("ascii")
        request.headers["Accept-Encoding"] = "identity"
        request.extensions["sni_hostname"] = url.raw_host.decode("ascii")
        deadline = asyncio.get_running_loop().time() + _REQUEST_TIMEOUT_SECONDS
        async with asyncio.timeout_at(deadline):
            response = await super().handle_async_request(request)
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            await response.aclose()
            raise httpx.DecodingError("encoded response from custom model endpoint")
        response.stream = _BoundedStream(response.stream, deadline=deadline)
        return response


class _BoundedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, *, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        chunks = aiter(self._stream)
        while True:
            async with asyncio.timeout_at(self._deadline):
                chunk = await anext(chunks, None)
            if chunk is None:
                return
            size += len(chunk)
            if size > _MAX_RESPONSE_BYTES:
                raise httpx.DecodingError("custom model response too large")
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()
