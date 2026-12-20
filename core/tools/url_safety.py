"""Public-URL SSRF guard and IP-pinned HTTP transport for agent web fetching."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlsplit

import httpx

_IP = ipaddress.IPv4Address | ipaddress.IPv6Address
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_IPV6_UNICAST = ipaddress.ip_network("2000::/3")
_SPECIAL_NETWORKS = tuple(
    ipaddress.ip_network(network)
    for network in (
        "100.64.0.0/10",  # CGNAT / shared address space
        "168.63.129.16/32",  # Azure wireserver / metadata
        "192.0.0.0/24",
        "192.88.99.0/24",
        "2001::/32",  # Teredo
        "2001:20::/28",  # ORCHIDv2 (RFC 7343)
        "2001:30::/28",  # Drone Remote ID (RFC 9374)
        "2002::/16",  # 6to4
    )
)
_BLOCKED_HOST_EXACT = frozenset({"localhost", "metadata.goog", "metadata.google.internal"})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")
_DNS_TIMEOUT_SECONDS = 5.0
_MAX_URL_LENGTH = 4096
_BINARY_MIME_EXTS: dict[str, str] = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/tiff": "tiff",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/gzip": "gz",
    "application/x-gzip": "gz",
    "application/x-tar": "tar",
}
_OOXML_MIME_EXTS = (
    ("wordprocessingml", "docx"),
    ("spreadsheetml", "xlsx"),
    ("presentationml", "pptx"),
)
_OFFICE_ZIP_EXTS = frozenset({"docx", "xlsx", "pptx"})
_TEXT_CONTROL_ALLOW = frozenset({9, 10, 11, 12, 13})


def _url_ext_hint(url: str) -> str | None:
    tail = urlsplit(url).path.rsplit("/", 1)[-1]
    if "." not in tail:
        return None
    ext = tail.rsplit(".", 1)[-1].lower()
    if not ext or not ext[0].isalpha() or not ext.isalnum() or len(ext) > 6:
        return None
    return ext


def _looks_binary_bytes(data: bytes) -> bool:
    if not data:
        return False
    sample = data[:8_192]
    if b"\x00" in sample[:4_096]:
        return True
    decoded: str | None = None
    for trim in range(min(4, len(sample))):
        chunk = sample[: len(sample) - trim] if trim else sample
        try:
            decoded = chunk.decode("utf-8")
            break
        except UnicodeDecodeError as exc:
            if exc.end == len(chunk):
                continue
            return True
    if decoded is None:
        return True
    if not decoded:
        return False
    bad = sum(1 for ch in decoded if ord(ch) < 32 and ord(ch) not in _TEXT_CONTROL_ALLOW)
    return (bad / len(decoded)) > 0.10


def detect_binary_ext(content_type: str, data: bytes, url: str = "") -> str | None:
    """Return a file extension when an HTTP response is binary (PDF/image/archive/NUL), else None."""
    head = data[:16]
    if b"%PDF-" in data[:1_024]:
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        hint = _url_ext_hint(url)
        return hint if hint in _OFFICE_ZIP_EXTS else "zip"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"\x1f\x8b"):
        return "gz"
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in _BINARY_MIME_EXTS:
        return _BINARY_MIME_EXTS[mime]
    for marker, ext in _OOXML_MIME_EXTS:
        if marker in mime:
            return ext
    if mime.startswith(("image/", "audio/", "video/")):
        sub = mime.split("/", 1)[1].split("+", 1)[0]
        if sub == "svg":
            return None
        return _url_ext_hint(url) or (sub if sub.isalnum() and len(sub) <= 6 else "bin")
    return (_url_ext_hint(url) or "bin") if _looks_binary_bytes(data) else None


class UnsafeFetchUrlError(ValueError):
    """Raised when a URL targets a disallowed scheme, host, or non-public IP."""


def _unwrap_ip(ip: _IP) -> _IP:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def require_public_ip(ip: _IP) -> None:
    target = _unwrap_ip(ip)
    if (
        not target.is_global
        or target.is_private
        or target.is_loopback
        or target.is_link_local
        or target.is_multicast
        or target.is_reserved
        or target.is_unspecified
        or any(target in network for network in _SPECIAL_NETWORKS)
        or (isinstance(target, ipaddress.IPv6Address) and target not in _IPV6_UNICAST)
    ):
        raise UnsafeFetchUrlError(f"blocked non-public IP address: {target}")


def validate_url_syntax(raw_url: str) -> tuple[str, str, int]:
    """Validate scheme/host/port statically and return ``(cleaned_url, ascii_host, port)``."""
    url = raw_url.strip()
    if not url or len(url) > _MAX_URL_LENGTH:
        raise UnsafeFetchUrlError("URL is empty or exceeds maximum length")
    if any(ch.isspace() or not ch.isprintable() or ch == "\\" for ch in url):
        raise UnsafeFetchUrlError("URL contains whitespace, backslash, or control characters")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        hx_url = httpx.URL(url)
        raw_host = hx_url.raw_host.decode("ascii").lower().removesuffix(".")
    except (ValueError, UnicodeDecodeError, httpx.InvalidURL) as exc:
        raise UnsafeFetchUrlError(f"invalid URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeFetchUrlError(f"unsupported URL scheme: {scheme or '(missing)'}")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeFetchUrlError("URL credentials are not allowed")
    if "%" in parsed.netloc:
        raise UnsafeFetchUrlError("percent-encoding in URL authority is not allowed")
    if not raw_host:
        raise UnsafeFetchUrlError("URL hostname is missing")
    if port is not None and not 1 <= port <= 65535:
        raise UnsafeFetchUrlError(f"invalid port: {port}")

    try:
        ip = ipaddress.ip_address(raw_host)
    except ValueError:
        # Reject single-label hosts (e.g. Docker Compose service names like `api`/`redis`),
        # reserved internal suffixes, and malformed DNS labels after IDNA normalization.
        if (
            "." not in raw_host
            or len(raw_host) > 253
            or raw_host in _BLOCKED_HOST_EXACT
            or raw_host.endswith(_BLOCKED_HOST_SUFFIXES)
            or not all(_DNS_LABEL.fullmatch(label) for label in raw_host.split("."))
        ):
            raise UnsafeFetchUrlError(f"blocked non-public hostname: {raw_host}") from None
    else:
        require_public_ip(ip)
        raw_host = str(ip)

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    normalized = str(hx_url.copy_with(host=raw_host))
    return normalized, raw_host, effective_port


async def resolve_host_ips(host: str, port: int) -> list[_IP]:
    """Resolve DNS for *host* (as FQDN) with a bounded timeout."""
    try:
        ip = ipaddress.ip_address(host)
        return [ip]
    except ValueError:
        pass
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(f"{host}.", port, type=socket.SOCK_STREAM),
            timeout=_DNS_TIMEOUT_SECONDS,
        )
    except (OSError, TimeoutError) as exc:
        raise UnsafeFetchUrlError(f"DNS lookup failed for {host}: {exc}") from exc
    if not infos:
        raise UnsafeFetchUrlError(f"DNS lookup returned no addresses for {host}")
    resolved: list[_IP] = []
    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        resolved.append(ipaddress.ip_address(raw_ip))
    return resolved


async def validate_public_fetch_url(raw_url: str) -> str:
    """Validate URL syntax and ensure every resolved IP is globally routable."""
    url, host, port = validate_url_syntax(raw_url)
    for ip in await resolve_host_ips(host, port):
        require_public_ip(ip)
    return url


class PublicFetchTransport(httpx.AsyncHTTPTransport):
    """IP-pinned HTTP(S) transport preventing DNS rebinding and proxy/.netrc bypasses."""

    def __init__(self) -> None:
        super().__init__(
            trust_env=False,
            http2=False,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url_str, host, port = validate_url_syntax(str(request.url))
        ips = await resolve_host_ips(host, port)
        for ip in ips:
            require_public_ip(ip)
        pinned_ip = str(ips[0])
        original_url = httpx.URL(url_str)
        # Connect strictly to the validated IP; keep original Host header and TLS SNI.
        request.url = original_url.copy_with(host=pinned_ip)
        request.headers["Host"] = original_url.netloc.decode("ascii")
        request.extensions["sni_hostname"] = original_url.raw_host.decode("ascii")
        return await super().handle_async_request(request)
