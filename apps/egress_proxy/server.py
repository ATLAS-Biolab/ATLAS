"""Standalone streaming HTTP/HTTPS egress proxy for ordinary sandbox traffic.

Track 1 (ordinary traffic):
- ``CONNECT host:port`` -> policy check + DNS-pinned TCP tunnel (64 KiB zero-copy streaming,
  proper TCP half-close propagation, multi-IP fallback on IPv4-only Docker bridges).
- Plain ``HTTP`` (``GET/POST/... http://host[:port]/path``) -> strict anti-smuggling header
  checks (rejects CL+TE, strips Connection-nominated hop-by-hop headers) + DNS-pinned
  ``h11`` streaming request & streaming response forwarding (O(1) memory, clean framing).

Track 2 (``secret_egress`` credential injection) stays on ``SecretEgressProxy`` so its
bounded response buffer and ``check_response()`` anti-reflection scan remain intact.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import h11
from core.config.models import EgressProxyConfig

from apps.egress_proxy.policy import EgressPolicy, EgressPolicyError

_AUDIT = logging.getLogger("atlas.audit.egress_proxy")
_CHUNK_SIZE = 65_536
_HALF_CLOSE_GRACE_SECONDS = 30.0
_HOP_HEADERS = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"upgrade",
    }
)


def _sanitize_log(value: object) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")[:200]


def _format_connect_host_port(target: str) -> tuple[str, int]:
    try:
        parsed = urlsplit("https://" + target)
        port = parsed.port
    except ValueError as exc:
        raise EgressPolicyError("invalid CONNECT target") from exc
    if (
        not parsed.hostname
        or port is None
        or not 1 <= port <= 65535
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise EgressPolicyError("invalid CONNECT target")
    return parsed.hostname, int(port)


def _parse_http_origin(target: str, headers: list[tuple[bytes, bytes]]) -> tuple[str, int, str]:
    try:
        parsed = urlsplit(target)
    except ValueError as exc:
        raise EgressPolicyError("invalid HTTP target") from exc
    if parsed.scheme:
        try:
            port = int(parsed.port or 80)
        except ValueError as exc:
            raise EgressPolicyError("invalid HTTP port") from exc
        if parsed.scheme.lower() != "http" or not parsed.hostname or not 1 <= port <= 65535:
            raise EgressPolicyError("unsupported HTTP proxy scheme or port")
        if parsed.username or parsed.password:
            raise EgressPolicyError("userinfo not permitted in proxy target")
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        return parsed.hostname, port, path
    try:
        host_headers = [v.decode("ascii") for k, v in headers if k.lower() == b"host"]
    except UnicodeDecodeError as exc:
        raise EgressPolicyError("non-ASCII Host header") from exc
    if len(host_headers) != 1 or not target.startswith("/"):
        raise EgressPolicyError("invalid HTTP request target")
    try:
        parsed_host = urlsplit("http://" + host_headers[0])
        port = int(parsed_host.port or 80)
    except ValueError as exc:
        raise EgressPolicyError("invalid Host header") from exc
    if (
        not parsed_host.hostname
        or not 1 <= port <= 65535
        or parsed_host.username
        or parsed_host.password
        or parsed_host.path
        or parsed_host.query
        or parsed_host.fragment
    ):
        raise EgressPolicyError("invalid Host header")
    return parsed_host.hostname, port, target


def _nominated_hop_headers(headers: list[tuple[bytes, bytes]]) -> set[bytes]:
    nominated: set[bytes] = set()
    for key, value in headers:
        if key.lower() == b"connection":
            for token in value.split(b","):
                cleaned = token.strip().lower()
                if cleaned:
                    nominated.add(cleaned)
    return nominated


def _format_host_header(host: str, port: int) -> str:
    bracketed = f"[{host}]" if ":" in host else host
    return bracketed if port == 80 else f"{bracketed}:{port}"


async def _pipe_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    chunk_size: int = _CHUNK_SIZE,
) -> None:
    while True:
        chunk = await reader.read(chunk_size)
        if not chunk:
            if writer.can_write_eof():
                with contextlib.suppress(OSError):
                    writer.write_eof()
            return
        writer.write(chunk)
        await writer.drain()


class UnifiedEgressProxy:
    """Zero-copy streaming HTTP/HTTPS proxy enforcing SSRF & domain/port policies."""

    def __init__(
        self,
        config: EgressProxyConfig,
        *,
        resolve: Callable[[str, int], Awaitable[list[str]]] | None = None,
    ) -> None:
        self.config = config
        self.policy = EgressPolicy(config, resolve=resolve)
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._client_conns: Counter[str] = Counter()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._accept,
            self.config.listen_host,
            self.config.port,
            limit=self.config.max_header_bytes,
        )

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("egress proxy is not started")
        return int(self._server.sockets[0].getsockname()[1])

    @property
    def url(self) -> str:
        return f"http://{self.config.advertised_host}:{self.port}"

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._client_conns.clear()

    async def _open_pinned_connection(
        self, pinned_ips: list[str], port: int
    ) -> tuple[str, asyncio.StreamReader, asyncio.StreamWriter]:
        """Try each policy-validated pinned IP sequentially (no DNS re-lookup)."""
        last_exc: Exception | None = None
        for ip in pinned_ips:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, port),
                    timeout=self.config.connect_timeout_seconds,
                )
                return ip, reader, writer
            except (OSError, TimeoutError) as exc:
                last_exc = exc
        raise last_exc or OSError("failed to connect to any pinned upstream IP")

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        peer = writer.get_extra_info("peername")
        client_ip = str(peer[0]) if isinstance(peer, tuple) and peer else "unknown"
        if (
            task is None
            or len(self._tasks) >= self.config.max_connections
            or self._client_conns[client_ip] >= self.config.max_connections_per_client
        ):
            _AUDIT.warning(
                "egress_proxy client=%s outcome=rate_limited active=%d client_active=%d",
                _sanitize_log(client_ip),
                len(self._tasks),
                self._client_conns[client_ip],
            )
            with contextlib.suppress(Exception):
                writer.write(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Connection: close\r\nContent-Length: 0\r\n\r\n"
                )
                await writer.drain()
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return

        self._tasks.add(task)
        self._client_conns[client_ip] += 1
        host = ""
        pinned_ip = ""
        port = 0
        method = ""
        outcome = "denied"
        reason = ""
        downstream_started = False

        def _mark_started() -> None:
            nonlocal downstream_started
            downstream_started = True

        try:
            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"),
                timeout=self.config.connect_timeout_seconds,
            )
            if len(raw_head) > self.config.max_header_bytes:
                raise asyncio.LimitOverrunError("request headers exceed limit", len(raw_head))
            conn = h11.Connection(
                h11.SERVER, max_incomplete_event_size=self.config.max_header_bytes
            )
            conn.receive_data(raw_head)
            event = conn.next_event()
            if not isinstance(event, h11.Request):
                raise EgressPolicyError("malformed HTTP request")
            method = event.method.decode("ascii", errors="replace").upper()
            try:
                target = event.target.decode("ascii")
            except UnicodeDecodeError as exc:
                raise EgressPolicyError("non-ASCII request target") from exc

            if method == "CONNECT":
                raw_host, port = _format_connect_host_port(target)
                host = raw_host
                host, pinned_ips = await asyncio.wait_for(
                    self.policy.resolve_and_pin(raw_host, port),
                    timeout=self.config.connect_timeout_seconds,
                )
                pinned_ip = await self._handle_connect(
                    reader, writer, pinned_ips, port, on_start=_mark_started
                )
                outcome = "completed"
            else:
                raw_host, port, origin_path = _parse_http_origin(target, list(event.headers))
                host = raw_host
                host, pinned_ips = await asyncio.wait_for(
                    self.policy.resolve_and_pin(raw_host, port),
                    timeout=self.config.connect_timeout_seconds,
                )
                pinned_ip = await self._handle_http_forward(
                    reader,
                    writer,
                    conn,
                    event,
                    host,
                    port,
                    pinned_ips,
                    origin_path,
                    on_start=_mark_started,
                )
                outcome = "completed"
        except asyncio.LimitOverrunError:
            reason = "header_too_large"
            if not downstream_started:
                with contextlib.suppress(Exception):
                    writer.write(
                        b"HTTP/1.1 431 Request Header Fields Too Large\r\n"
                        b"Connection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                    await writer.drain()
        except EgressPolicyError as exc:
            reason = str(exc)
            if not downstream_started:
                with contextlib.suppress(Exception):
                    writer.write(
                        b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                    await writer.drain()
        except asyncio.IncompleteReadError as exc:
            if not exc.partial and not method:
                # Quietly ignore empty TCP probes (e.g. Docker Compose healthcheck).
                outcome = "probe"
                return
            outcome = "error"
            reason = type(exc).__name__
            if not downstream_started:
                with contextlib.suppress(Exception):
                    writer.write(
                        b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                    await writer.drain()
        except (TimeoutError, OSError, h11.ProtocolError) as exc:
            outcome = "error"
            reason = type(exc).__name__
            if not downstream_started:
                with contextlib.suppress(Exception):
                    writer.write(
                        b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                    )
                    await writer.drain()
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            if outcome != "probe":
                _AUDIT.info(
                    "egress_proxy client=%s method=%s host=%s port=%d ip=%s outcome=%s reason=%s",
                    _sanitize_log(client_ip),
                    _sanitize_log(method),
                    _sanitize_log(host),
                    port,
                    _sanitize_log(pinned_ip),
                    _sanitize_log(outcome),
                    _sanitize_log(reason),
                )
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            self._tasks.discard(task)
            self._client_conns[client_ip] -= 1
            if self._client_conns[client_ip] <= 0:
                self._client_conns.pop(client_ip, None)

    async def _handle_connect(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        pinned_ips: list[str],
        port: int,
        *,
        on_start: Callable[[], None],
    ) -> str:
        pinned_ip, upstream_reader, upstream_writer = await self._open_pinned_connection(
            pinned_ips, port
        )
        try:
            on_start()
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            c2u = asyncio.create_task(_pipe_stream(reader, upstream_writer))
            u2c = asyncio.create_task(_pipe_stream(upstream_reader, writer))
            tasks = {c2u, u2c}
            try:
                async with asyncio.timeout(self.config.request_timeout_seconds):
                    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    # If one direction finished cleanly (TCP half-close), give the reverse
                    # direction bounded grace to flush remaining response bytes.
                    errored = any(not t.cancelled() and t.exception() is not None for t in done)
                    if pending and not errored:
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(
                                asyncio.gather(*pending, return_exceptions=True),
                                timeout=min(
                                    _HALF_CLOSE_GRACE_SECONDS,
                                    self.config.request_timeout_seconds,
                                ),
                            )
            finally:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            upstream_writer.close()
            with contextlib.suppress(Exception):
                await upstream_writer.wait_closed()
        return pinned_ip

    async def _handle_http_forward(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        server_conn: h11.Connection,
        request: h11.Request,
        host: str,
        port: int,
        pinned_ips: list[str],
        origin_path: str,
        *,
        on_start: Callable[[], None],
    ) -> str:
        """Stream plain HTTP request & response via ``h11`` with anti-smuggling checks."""
        req_headers = list(request.headers)
        header_names = {key.lower() for key, _ in req_headers}
        if b"transfer-encoding" in header_names and b"content-length" in header_names:
            raise EgressPolicyError("conflicting Transfer-Encoding and Content-Length headers")
        strip_set = _HOP_HEADERS | _nominated_hop_headers(req_headers)

        host_header = _format_host_header(host, port).encode("ascii")
        out_headers: list[tuple[bytes, bytes]] = []
        has_host = False
        for key, value in req_headers:
            lower = key.lower()
            if lower in strip_set or lower == b"expect":
                continue
            if lower == b"host":
                has_host = True
                out_headers.append((b"Host", host_header))
            else:
                out_headers.append((key, value))
        if not has_host:
            out_headers.insert(0, (b"Host", host_header))
        out_headers.append((b"Connection", b"close"))

        pinned_ip, upstream_reader, upstream_writer = await self._open_pinned_connection(
            pinned_ips, port
        )
        try:
            expects_continue = any(
                k.lower() == b"expect" and b"100-continue" in v.lower() for k, v in req_headers
            )
            if expects_continue:
                writer.write(
                    server_conn.send(h11.InformationalResponse(status_code=100, headers=[]))
                )
                await writer.drain()
            client_conn = h11.Connection(
                h11.CLIENT, max_incomplete_event_size=self.config.max_header_bytes
            )
            upstream_writer.write(
                client_conn.send(
                    h11.Request(
                        method=request.method,
                        target=origin_path.encode("ascii"),
                        headers=out_headers,
                    )
                )
            )
            await upstream_writer.drain()

            async with asyncio.timeout(self.config.request_timeout_seconds):
                # Stream request body chunks straight to upstream; abort on premature client EOF.
                while True:
                    ev = server_conn.next_event()
                    if ev is h11.NEED_DATA:
                        data = await reader.read(_CHUNK_SIZE)
                        if not data:
                            raise OSError("client disconnected before end of HTTP request body")
                        server_conn.receive_data(data)
                    elif isinstance(ev, h11.Data):
                        upstream_writer.write(client_conn.send(h11.Data(data=ev.data)))
                        await upstream_writer.drain()
                    elif isinstance(ev, h11.EndOfMessage):
                        upstream_writer.write(client_conn.send(h11.EndOfMessage()))
                        await upstream_writer.drain()
                        break
                    else:
                        break

                # Stream upstream HTTP/1.1 response through h11 so framing is clean,
                # ``Connection: close`` is guaranteed to clients (e.g. httpx pool), and
                # keep-alive upstreams do not stall until request_timeout_seconds.
                while True:
                    up_ev = client_conn.next_event()
                    if up_ev is h11.NEED_DATA:
                        chunk = await upstream_reader.read(_CHUNK_SIZE)
                        client_conn.receive_data(chunk)
                        if not chunk:
                            # EOF signals end of close-delimited body if h11 awaits it.
                            up_ev = client_conn.next_event()
                            if up_ev is h11.NEED_DATA:
                                break
                        else:
                            continue
                    if isinstance(up_ev, h11.InformationalResponse):
                        continue
                    if isinstance(up_ev, h11.Response):
                        resp_strip = _HOP_HEADERS | _nominated_hop_headers(list(up_ev.headers))
                        resp_headers = [
                            (k, v) for k, v in up_ev.headers if k.lower() not in resp_strip
                        ]
                        resp_headers.append((b"Connection", b"close"))
                        on_start()
                        writer.write(
                            server_conn.send(
                                h11.Response(
                                    status_code=up_ev.status_code,
                                    reason=up_ev.reason,
                                    headers=resp_headers,
                                )
                            )
                        )
                        await writer.drain()
                    elif isinstance(up_ev, h11.Data):
                        if up_ev.data:
                            writer.write(server_conn.send(h11.Data(data=up_ev.data)))
                            await writer.drain()
                    elif isinstance(up_ev, h11.EndOfMessage):
                        writer.write(server_conn.send(h11.EndOfMessage()))
                        await writer.drain()
                        break
                    elif up_ev is h11.PAUSED:
                        break
        finally:
            upstream_writer.close()
            with contextlib.suppress(Exception):
                await upstream_writer.wait_closed()
        return pinned_ip
