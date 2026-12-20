"""Authenticated HTTPS proxy: exact-header substitution outside agent containers."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
from collections.abc import Sequence
from urllib.parse import urlsplit

import h11
import httpx
from core.config.models import EgressProxyConfig, SecretEgressConfig

from apps.egress_proxy.policy import EgressPolicy, EgressPolicyError
from apps.sandbox_runner.egress.certificates import EgressCertificates
from apps.sandbox_runner.egress.grants import EgressDenied, GrantStore, ProcessGrant

_HOP_HEADERS = {
    b"connection",
    b"transfer-encoding",
    b"keep-alive",
    b"proxy-connection",
    b"proxy-authorization",
    b"proxy-authenticate",
    b"upgrade",
    b"trailer",
    b"te",
}
_AUDIT = logging.getLogger("atlas.audit.secret_egress")


async def public_address(
    host: str,
    *,
    allow_cidrs: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network] = (),
) -> str:
    """Validate every DNS answer via the unified SSRF policy and pin the selected IP."""
    answers = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [answer[4][0] for answer in answers]
    if not addresses:
        raise EgressDenied()
    policy = EgressPolicy(EgressProxyConfig(allow_cidrs=tuple(str(c) for c in allow_cidrs)))
    try:
        validated = [policy.check_ip(address) for address in addresses]
    except EgressPolicyError as exc:
        raise EgressDenied() from exc
    return validated[0]


class SecretEgressProxy:
    def __init__(self, config: SecretEgressConfig, *, transport=None, resolve=None) -> None:
        self.config = config
        self.grants = GrantStore(config.max_grants)
        self.certificates = EgressCertificates()
        self._allow_cidrs = tuple(
            ipaddress.ip_network(cidr, strict=False) for cidr in config.allow_cidrs
        )
        self._resolve = (
            resolve
            if resolve is not None
            else (lambda host: public_address(host, allow_cidrs=self._allow_cidrs))
        )
        self._client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=config.request_timeout_seconds,
            transport=transport,
            http2=False,
            limits=httpx.Limits(
                max_connections=config.max_connections, max_keepalive_connections=0
            ),
        )
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()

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
            raise RuntimeError("protected egress is not started")
        return self._server.sockets[0].getsockname()[1]

    @property
    def url(self) -> str:
        return f"http://{self.config.advertised_host}:{self.port}"

    async def close(self) -> None:
        self.grants.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._client.aclose()
        self.certificates.close()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if len(self._tasks) >= self.config.max_connections:
            writer.close()
            return
        self._tasks.add(task)
        grant = None
        host = ""
        outcome = "denied"
        try:
            async with asyncio.timeout(self.config.request_timeout_seconds):
                host, grant = await self._connect(reader)
                address = await self._resolve(host)
                if not grant.valid:
                    raise EgressDenied()
                grant.connections.add(writer)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                if host in grant.hosts:
                    await writer.start_tls(self.certificates.for_host(host))
                    await self._intercept(reader, writer, host, address, grant)
                else:
                    await self._tunnel(reader, writer, address, grant)
                outcome = "completed"
        except (Exception, asyncio.CancelledError):
            # No exception text: upstream and validation errors can contain request credentials.
            with contextlib.suppress(Exception):
                writer.write(
                    b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                )
                await writer.drain()
        finally:
            if grant:
                _AUDIT.info(
                    "protected_egress",
                    extra={
                        "user_id": grant.context.user_id,
                        "session_id": grant.context.session_id,
                        "host": host,
                        "outcome": outcome,
                    },
                )
                grant.connections.discard(writer)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            self._tasks.discard(task)

    async def _connect(self, reader) -> tuple[str, ProcessGrant]:
        raw = await reader.readuntil(b"\r\n\r\n")
        if len(raw) > self.config.max_header_bytes:
            raise EgressDenied()
        connection = h11.Connection(
            h11.SERVER, max_incomplete_event_size=self.config.max_header_bytes
        )
        connection.receive_data(raw)
        event = connection.next_event()
        if not isinstance(event, h11.Request) or event.method != b"CONNECT":
            raise EgressDenied()
        target = urlsplit("https://" + event.target.decode("ascii"))
        if (
            target.port != 443
            or not target.hostname
            or target.username
            or target.password
            or target.path
            or target.query
            or target.fragment
        ):
            raise EgressDenied()
        host = target.hostname.lower()
        if host.endswith(".") or any(
            c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host
        ):
            raise EgressDenied()
        auth = [value for key, value in event.headers if key.lower() == b"proxy-authorization"]
        if len(auth) != 1:
            raise EgressDenied()
        return host, self.grants.authenticate(auth[0].decode("ascii"))

    async def _request(self, reader) -> tuple[h11.Request, bytes]:
        connection = h11.Connection(
            h11.SERVER, max_incomplete_event_size=self.config.max_header_bytes
        )
        raw = await reader.readuntil(b"\r\n\r\n")
        if len(raw) > self.config.max_header_bytes:
            raise EgressDenied()
        connection.receive_data(raw)
        request = None
        body = bytearray()
        while True:
            event = connection.next_event()
            if event is h11.NEED_DATA:
                data = await reader.read(65536)
                if not data:
                    raise EgressDenied()
                connection.receive_data(data)
            elif isinstance(event, h11.Request):
                request = event
            elif isinstance(event, h11.Data):
                body.extend(event.data)
                if len(body) > self.config.max_request_bytes:
                    raise EgressDenied()
            elif isinstance(event, h11.EndOfMessage):
                if request is None or connection.trailing_data[0]:
                    raise EgressDenied()
                return request, bytes(body)
            else:
                raise EgressDenied()

    async def _intercept(
        self, reader, writer, host: str, address: str, grant: ProcessGrant
    ) -> None:
        request, body = await self._request(reader)
        path = request.target.decode("ascii")
        if (
            not path.startswith("/")
            or path.startswith("//")
            or b"atlas-secret-v1-" in request.target + body
        ):
            raise EgressDenied()
        authority = [
            value.decode("ascii").lower() for key, value in request.headers if key == b"host"
        ]
        if authority not in ([host], [host + ":443"]):
            raise EgressDenied()
        headers = grant.replace_headers(host, list(request.headers))
        headers = [(key, value) for key, value in headers if key.lower() not in _HOP_HEADERS]
        headers.extend([(b"accept-encoding", b"identity"), (b"connection", b"close")])
        ip = f"[{address}]" if ":" in address else address
        url = f"https://{ip}{path}"
        # httpcore uses this extension both for TLS SNI and certificate hostname verification.
        async with self._client.stream(
            request.method.decode("ascii"),
            url,
            headers=headers,
            content=body,
            extensions={"sni_hostname": host},
        ) as response:
            content = bytearray()
            async for chunk in response.aiter_bytes():
                if not grant.valid:
                    raise EgressDenied()
                content.extend(chunk)
                if len(content) > self.config.max_response_bytes:
                    raise EgressDenied()
            response_headers = list(response.headers.raw)
            grant.check_response(bytes(content))
            grant.check_response(
                b"\r\n".join(key + b": " + value for key, value in response_headers)
            )
            if not grant.valid:
                raise EgressDenied()
            connection = h11.Connection(h11.SERVER)
            # Feed the request to put h11 into a legal response state.
            connection.receive_data(
                request.method + b" / HTTP/1.1\r\nHost: " + host.encode() + b"\r\n\r\n"
            )
            connection.next_event()
            response_headers = [
                (k, v)
                for k, v in response_headers
                if k.lower() not in _HOP_HEADERS | {b"content-length", b"content-encoding"}
            ]
            response_headers.extend(
                [(b"content-length", str(len(content)).encode()), (b"connection", b"close")]
            )
            writer.write(
                connection.send(
                    h11.Response(status_code=response.status_code, headers=response_headers)
                )
            )
            writer.write(connection.send(h11.Data(data=bytes(content))))
            writer.write(connection.send(h11.EndOfMessage()))
            await writer.drain()

    async def _tunnel(self, reader, writer, address: str, grant: ProcessGrant) -> None:
        """No credential binding at this host: preserve end-to-end TLS and binary uploads."""
        upstream_reader, upstream_writer = await asyncio.open_connection(address, 443)
        grant.connections.add(upstream_writer)

        async def copy(source, destination):
            while grant.valid:
                data = await source.read(65536)
                if not data or not grant.valid:
                    return
                destination.write(data)
                await destination.drain()

        tasks = [
            asyncio.create_task(copy(reader, upstream_writer)),
            asyncio.create_task(copy(upstream_reader, writer)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            grant.connections.discard(upstream_writer)
            upstream_writer.close()
