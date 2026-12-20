"""Reusable SSE + HTTP command client fixture for BFF scenario & integration tests.

Runs real HTTP/ASGI SSE streams (`GET /api/sessions/{id}/events` and `GET /api/events`)
through `httpx.AsyncClient(transport=ASGITransport(app=client.app))` on `TestClient.portal`,
so tests exercise the full middleware stack, auth, SSE wire framing, `Last-Event-ID`
resumption, and clean instantaneous teardown with zero portal deadlocks.
"""

from __future__ import annotations

import asyncio
import json
import queue
from contextlib import suppress
from typing import Any

import httpx
from fastapi.testclient import TestClient
from tests.conftest import csrf_headers


class SseTestStream:
    """Synchronous handle over a live ASGI SSE stream running on ``TestClient.portal``."""

    def __init__(
        self,
        client: TestClient,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._client = client
        self._url = url
        self._headers = dict(headers or {})
        self._cookies = dict(cookies or {})
        self._timeout = timeout
        self._queue: queue.Queue[dict[str, Any] | BaseException | None] = queue.Queue()
        self._ready: queue.Queue[tuple[int, dict[str, str]] | BaseException] = queue.Queue()
        self._task: asyncio.Task[None] | None = None
        self.status_code: int = 0
        self.response_headers: dict[str, str] = {}
        self.last_event_id: str | None = None
        self.events: list[dict[str, Any]] = []

    def __enter__(self) -> SseTestStream:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def start(self) -> SseTestStream:
        portal = self._client.portal
        assert portal is not None, "TestClient must be entered as a context manager"

        async def _spawn() -> None:
            self._task = asyncio.create_task(self._consume())

        portal.call(_spawn)
        first = self._ready.get(timeout=self._timeout)
        if isinstance(first, BaseException):
            raise first
        self.status_code, self.response_headers = first
        return self

    async def _consume(self) -> None:
        from urllib.parse import urlsplit

        parsed_url = urlsplit(self._url)
        raw_headers: list[tuple[bytes, bytes]] = [
            (b"host", b"testserver"),
            (b"accept", b"text/event-stream"),
        ]
        for k, v in self._headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
        if self._cookies:
            cookie_val = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
            raw_headers.append((b"cookie", cookie_val.encode("latin-1")))

        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": parsed_url.path,
            "raw_path": parsed_url.path.encode("latin-1"),
            "query_string": parsed_url.query.encode("latin-1"),
            "root_path": "",
            "headers": raw_headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }

        disconnect_event = asyncio.Event()
        self._disconnect_event = disconnect_event
        received_initial = False

        async def receive() -> dict[str, Any]:
            nonlocal received_initial
            if not received_initial:
                received_initial = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect_event.wait()
            return {"type": "http.disconnect"}

        status_code = 0
        resp_headers: dict[str, str] = {}
        err_chunks: list[bytes] = []
        buf = ""
        event_id: str | None = None
        event_name: str | None = None
        data_lines: list[str] = []

        def _process_chunk(text: str) -> None:
            nonlocal buf, event_id, event_name, data_lines
            buf += text.replace("\r\n", "\n")
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                if line == "":
                    if data_lines:
                        raw = "\n".join(data_lines)
                        try:
                            parsed = json.loads(raw)
                        except json.JSONDecodeError:
                            parsed = {"type": event_name or "raw", "raw": raw}
                        if event_id:
                            self.last_event_id = event_id
                        self.events.append(parsed)
                        self._queue.put(parsed)
                    event_id = None
                    event_name = None
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("id:"):
                    event_id = line[3:].strip()
                elif line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    val = line[5:]
                    if val.startswith(" "):
                        val = val[1:]
                    data_lines.append(val)

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code, resp_headers
            mtype = message["type"]
            if mtype == "http.response.start":
                status_code = int(message["status"])
                resp_headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in message.get("headers", [])
                }
                self._ready.put((status_code, resp_headers))
            elif mtype == "http.response.body":
                body = message.get("body", b"")
                if status_code != 200:
                    if body:
                        err_chunks.append(body)
                    if not message.get("more_body", False):
                        self._queue.put(
                            {
                                "_http_error": True,
                                "status_code": status_code,
                                "body": b"".join(err_chunks).decode("utf-8", errors="replace"),
                            }
                        )
                elif body:
                    _process_chunk(body.decode("utf-8", errors="replace"))

        try:
            await self._client.app(scope, receive, send)
        except asyncio.CancelledError:
            pass
        except BaseException as exc:  # noqa: BLE001
            if self._ready.empty() and status_code == 0:
                self._ready.put(exc)
            else:
                self._queue.put(exc)
        finally:
            self._queue.put(None)

    def receive(self, *, timeout: float | None = None) -> dict[str, Any]:
        item = self._queue.get(timeout=self._timeout if timeout is None else timeout)
        if isinstance(item, BaseException):
            raise item
        if item is None:
            raise EOFError("SSE stream closed")
        return item

    def receive_optional(self, *, timeout: float = 0.25) -> dict[str, Any] | None:
        try:
            item = self._queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(item, BaseException):
            raise item
        return item

    def receive_until(
        self,
        predicate: Any,
        *,
        timeout: float | None = None,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        while True:
            ev = self.receive(timeout=timeout)
            collected.append(ev)
            if predicate(ev):
                return collected

    def receive_turn(
        self,
        *,
        session_id: str | None = None,
        timeout: float | None = None,
    ) -> list[dict[str, Any]]:
        """Drain events until the main session reaches a terminal ``run.state``."""

        def _is_terminal(ev: dict[str, Any]) -> bool:
            if ev.get("type") != "run.state":
                return False
            if session_id is not None and ev.get("session_id") != session_id:
                return False
            if session_id is None and ev.get("session_id") != ev.get("root_session_id"):
                return False
            state = (ev.get("payload") or {}).get("state")
            return state in {"done", "failed", "error", "cancelled", "interrupted"}

        return self.receive_until(_is_terminal, timeout=timeout)

    def close(self) -> None:
        portal = self._client.portal
        task = self._task
        self._task = None
        if portal is None or task is None:
            return

        async def _cancel() -> None:
            disconnect = getattr(self, "_disconnect_event", None)
            if disconnect is not None:
                disconnect.set()
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

        with suppress(Exception):
            portal.call(_cancel)


def open_session_sse(
    client: TestClient,
    session_id: str,
    *,
    auth_session_id: str | None = None,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    project_id: str | None = None,
    after_seq: int | None = None,
    last_event_id: str | int | None = None,
    timeout: float = 10.0,
) -> SseTestStream:
    """Open ``GET /api/sessions/{session_id}/events`` as a context manager."""
    params: list[str] = []
    if project_id is not None:
        params.append(f"project_id={project_id}")
    if after_seq is not None:
        params.append(f"after_seq={after_seq}")
    query = f"?{'&'.join(params)}" if params else ""
    req_headers: dict[str, str] = {}
    if auth_session_id:
        req_headers["Authorization"] = f"Bearer {auth_session_id}"
    if headers:
        req_headers.update(headers)
    if last_event_id is not None:
        req_headers["Last-Event-ID"] = str(last_event_id)
    return SseTestStream(
        client,
        f"/api/sessions/{session_id}/events{query}",
        headers=req_headers,
        cookies=cookies,
        timeout=timeout,
    )


def open_user_sse(
    client: TestClient,
    *,
    auth_session_id: str | None = None,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> SseTestStream:
    """Open user-scoped ``GET /api/events`` as a context manager."""
    req_headers: dict[str, str] = {}
    if auth_session_id:
        req_headers["Authorization"] = f"Bearer {auth_session_id}"
    if headers:
        req_headers.update(headers)
    return SseTestStream(
        client,
        "/api/events",
        headers=req_headers,
        cookies=cookies,
        timeout=timeout,
    )


def cmd_headers(auth_session_id: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    base = csrf_headers(auth_session_id)
    if extra:
        base.update(extra)
    return base


def post_turn(
    client: TestClient,
    session_id: str,
    auth_session_id: str,
    *,
    content: str = "",
    project_id: str | None = None,
    message_id: str | None = None,
    language: str | None = None,
    input_origin: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    composer_context: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"content": content}
    if project_id is not None:
        body["project_id"] = project_id
    if message_id is not None:
        body["message_id"] = message_id
    if language is not None:
        body["language"] = language
    if input_origin is not None:
        body["input_origin"] = input_origin
    if attachments is not None:
        body["attachments"] = attachments
    if composer_context is not None:
        body["composer_context"] = composer_context
    return client.post(
        f"/api/sessions/{session_id}/turns",
        headers=cmd_headers(auth_session_id, headers),
        json=body,
    )


def post_replace_turn(
    client: TestClient,
    session_id: str,
    message_id: str,
    auth_session_id: str,
    *,
    content: str,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post(
        f"/api/sessions/{session_id}/turns/{message_id}/replace",
        headers=cmd_headers(auth_session_id, headers),
        json={"content": content},
    )


def post_cancel(
    client: TestClient,
    session_id: str,
    auth_session_id: str,
    *,
    project_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    q = f"?project_id={project_id}" if project_id else ""
    return client.post(
        f"/api/sessions/{session_id}/cancel{q}",
        headers=cmd_headers(auth_session_id, headers),
    )


def post_permission(
    client: TestClient,
    session_id: str,
    request_id: str,
    auth_session_id: str,
    *,
    decision: bool,
    remember: str | None = None,
    project_id: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    q = f"?project_id={project_id}" if project_id else ""
    body: dict[str, Any] = {"decision": decision}
    if remember is not None:
        body["remember"] = remember
    return client.post(
        f"/api/sessions/{session_id}/permissions/{request_id}{q}",
        headers=cmd_headers(auth_session_id, headers),
        json=body,
    )


def patch_preferences(
    client: TestClient,
    session_id: str,
    auth_session_id: str,
    *,
    project_id: str | None = None,
    language: str | None = None,
    selection: str | None = None,
    thinking_enabled: bool | None = None,
    thinking_effort: str | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {}
    if project_id is not None:
        body["project_id"] = project_id
    if language is not None:
        body["language"] = language
    if selection is not None:
        body["selection"] = selection
    if thinking_enabled is not None:
        body["thinking_enabled"] = thinking_enabled
    if thinking_effort is not None:
        body["thinking_effort"] = thinking_effort
    return client.patch(
        f"/api/sessions/{session_id}/preferences",
        headers=cmd_headers(auth_session_id, headers),
        json=body,
    )
