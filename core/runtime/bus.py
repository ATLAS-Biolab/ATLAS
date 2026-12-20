"""Transport-agnostic sequenced event bus with bounded replay & Redis fan-out.

Assigns strictly monotonic per-topic ``seq`` numbers, retains a bounded per-topic
replay ring buffer for ``Last-Event-ID`` / ``after_seq`` resumption, enforces
bounded per-subscriber queues (fail-fast overflow for slow consumers), and
optionally broadcasts over Redis pub/sub when enabled.
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from core.distributed.coordinator import DistributedCoordinator, build_redis_client
from core.monitoring import get_logger
from core.monitoring.metrics import observe_fanout_publish_failure, set_ws_connections

logger = get_logger(__name__)

SendFn = Callable[[dict[str, Any]], Awaitable[None]]
_CHANNEL = "atlas:stream:fanout"
_BROADCAST_TOPIC = "*"
AUTH_TOPIC_PREFIX = "auth:"
USER_TOPIC_PREFIX = "user:"

_DEFAULT_REPLAY_SIZE = 512
_DEFAULT_MAX_TOPICS = 2048
_DEFAULT_QUEUE_CAPACITY = 2048


def auth_topic(auth_session_key: str) -> str:
    """Fan-out topic targeting every active stream bound to one hashed auth_session_key."""
    return f"{AUTH_TOPIC_PREFIX}{auth_session_key}"


def user_topic(user_id: str) -> str:
    """Fan-out topic carrying one user's cross-session events (run.state / activity.seen)."""
    return f"{USER_TOPIC_PREFIX}{user_id}"


class _StreamOverflowError(Exception):
    """Raised when a slow subscriber overflows its bounded queue."""


@dataclass
class _TopicStream:
    """Bounded per-topic local sequence space with its own collision-proof epoch."""

    epoch: str
    seq: int = 0
    history: deque[dict[str, Any]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.history is None:
            self.history = deque(maxlen=_DEFAULT_REPLAY_SIZE)


@dataclass(frozen=True)
class StreamDelivery:
    """Internal delivery wrapper preserving origin metadata without polluting StreamEvent JSON."""

    event: dict[str, Any]
    origin_epoch: str | None = None
    is_remote: bool = False


class EventSubscription:
    """Bounded async queue registered on one or more EventStreamBus topics."""

    def __init__(
        self,
        *,
        bus: EventStreamBus,
        connection_id: str,
        topics: list[str],
        maxsize: int = _DEFAULT_QUEUE_CAPACITY,
    ) -> None:
        self._bus = bus
        self.connection_id = connection_id
        self._topics = list(topics)
        self._queue: asyncio.Queue[StreamDelivery | BaseException | None] = asyncio.Queue(
            maxsize=maxsize
        )
        self._closed = False
        self._overflowed = False

    async def enqueue(
        self,
        event: dict[str, Any],
        *,
        origin_epoch: str | None = None,
        is_remote: bool = False,
    ) -> None:
        if self._closed or self._overflowed:
            return
        delivery = StreamDelivery(
            event=event,
            origin_epoch=origin_epoch,
            is_remote=is_remote,
        )
        try:
            self._queue.put_nowait(delivery)
        except asyncio.QueueFull:
            self._overflowed = True
            while not self._queue.empty():
                with suppress(asyncio.QueueEmpty):
                    self._queue.get_nowait()
            with suppress(asyncio.QueueFull):
                self._queue.put_nowait(_StreamOverflowError("subscriber queue overflow"))

    async def get_delivery(self, *, timeout: float | None = None) -> StreamDelivery | None:
        """Wait for next delivery with origin metadata; None on close, TimeoutError on idle."""
        item = (
            await asyncio.wait_for(self._queue.get(), timeout=timeout)
            if timeout is not None
            else await self._queue.get()
        )
        if isinstance(item, BaseException):
            raise item
        return item

    async def get(self, *, timeout: float | None = None) -> dict[str, Any] | None:
        """Wait for next event; returns None on clean close, raises TimeoutError on idle."""
        delivery = await self.get_delivery(timeout=timeout)
        return delivery.event if delivery is not None else None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for topic in self._topics:
            self._bus.unregister(topic, self.connection_id)
        self._bus._subscriptions.discard(self)  # noqa: SLF001
        if self._bus._subscriptions_by_id.get(self.connection_id) is self:  # noqa: SLF001
            self._bus._subscriptions_by_id.pop(self.connection_id, None)  # noqa: SLF001
        with suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)


class EventStreamBus:
    def __init__(
        self,
        *,
        instance_id: str,
        replay_size: int = _DEFAULT_REPLAY_SIZE,
        max_topics: int = _DEFAULT_MAX_TOPICS,
    ) -> None:
        self._instance_id = instance_id
        self._replay_size = max(16, int(replay_size))
        self._max_topics = max(64, int(max_topics))
        self._coordinator: DistributedCoordinator | None = None
        self._local: dict[str, dict[str, SendFn]] = {}
        self._subscriptions: set[EventSubscription] = set()
        self._subscriptions_by_id: dict[str, EventSubscription] = {}
        self._topics: OrderedDict[str, _TopicStream] = OrderedDict()
        self._listener_task: asyncio.Task[None] | None = None
        self._pubsub: Any | None = None
        self._pubsub_client: Any | None = None
        self._publish_client: Any | None = None

    @property
    def is_distributed(self) -> bool:
        return self._coordinator is not None and self._coordinator.mode == "redis"

    def configure(self, coordinator: DistributedCoordinator) -> None:
        self._coordinator = coordinator
        self._instance_id = coordinator.instance_id

    def topic_cursor(self, topic: str) -> tuple[str | None, int]:
        """Return ``(epoch, seq)`` for ``topic``'s active local stream, or ``(None, 0)``."""
        stream = self._topics.get(topic)
        if stream is None:
            return None, 0
        return stream.epoch, stream.seq

    def topic_epoch(self, topic: str) -> str | None:
        stream = self._topics.get(topic)
        return stream.epoch if stream is not None else None

    def current_seq(self, topic: str) -> int:
        stream = self._topics.get(topic)
        return stream.seq if stream is not None else 0

    def local_events_after(self, topic: str, after_seq: int) -> list[dict[str, Any]]:
        """Return locally-originated ring-buffer events with ``seq > after_seq``."""
        stream = self._topics.get(topic)
        if stream is None or not stream.history or after_seq < 0:
            return []
        return [ev for ev in stream.history if int(ev.get("seq") or 0) > after_seq]

    def replay_after(
        self,
        topic: str,
        after_seq: int,
        *,
        epoch: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return ``(events, complete)`` for ``seq > after_seq``."""
        stream = self._topics.get(topic)
        if stream is None or not stream.history:
            return [], False
        if epoch is not None and epoch != stream.epoch:
            return [], False
        if self.is_distributed and epoch is None:
            return [], False
        head = stream.seq
        if head == 0 or after_seq < 0 or after_seq > head:
            return [], False
        if after_seq == head:
            return [], True
        oldest = int(stream.history[0].get("seq") or 0)
        if after_seq < oldest - 1:
            return [], False
        return [ev for ev in stream.history if int(ev.get("seq") or 0) > after_seq], True

    def subscribe(
        self,
        topics: list[str],
        *,
        connection_id: str | None = None,
        maxsize: int = _DEFAULT_QUEUE_CAPACITY,
    ) -> EventSubscription:
        cid = connection_id or f"sub_{uuid4().hex[:12]}"
        sub = EventSubscription(bus=self, connection_id=cid, topics=topics, maxsize=maxsize)
        self._subscriptions.add(sub)
        self._subscriptions_by_id[cid] = sub
        for topic in topics:
            self.register(topic, cid, sub.enqueue)
        return sub

    def register(self, topic: str, connection_id: str, send: SendFn) -> None:
        connections = self._local.setdefault(topic, {})
        connections[connection_id] = send
        set_ws_connections(self._connection_count())

    def has_local(self, topic: str) -> bool:
        """True when this process has a live subscriber watching ``topic``."""
        return bool(self._local.get(topic))

    def unregister(self, topic: str, connection_id: str) -> None:
        connections = self._local.get(topic)
        if connections is None:
            return
        connections.pop(connection_id, None)
        if not connections:
            self._local.pop(topic, None)
        set_ws_connections(self._connection_count())

    def close_topic(self, topic: str) -> int:
        """Close all local subscriptions attached to ``topic`` and drop its replay buffer."""
        cids = list(self._local.get(topic, {}).keys())
        closed = 0
        for cid in cids:
            sub = self._subscriptions_by_id.get(cid)
            if sub is not None:
                sub.close()
                closed += 1
            else:
                self.unregister(topic, cid)
        self._topics.pop(topic, None)
        return closed

    async def start(self) -> None:
        if self._coordinator is None or self._coordinator.mode != "redis":
            return
        if self._listener_task is not None and not self._listener_task.done():
            return
        url = self._coordinator.redis_url
        if url:
            cfg = self._coordinator.redis_config
            connect_timeout = float(getattr(cfg, "socket_connect_timeout", 5.0))
            fanout_timeout = float(getattr(cfg, "fanout_socket_timeout", 15.0))
            fanout_max_conn = int(getattr(cfg, "fanout_max_connections", 16))
            retry_attempts = int(getattr(cfg, "retry_attempts", 2))
            self._pubsub_client = build_redis_client(
                url,
                socket_timeout=fanout_timeout,
                socket_connect_timeout=connect_timeout,
                max_connections=fanout_max_conn,
                retry_attempts=retry_attempts,
            )
            self._publish_client = build_redis_client(
                url,
                socket_timeout=fanout_timeout,
                socket_connect_timeout=connect_timeout,
                max_connections=fanout_max_conn,
                retry_attempts=retry_attempts,
            )
            pubsub_source = self._pubsub_client
        else:
            pubsub_source = self._coordinator.redis_client
            if pubsub_source is None:
                return
        self._pubsub = pubsub_source.pubsub()
        await self._pubsub.subscribe(_CHANNEL)
        self._listener_task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        for sub in list(self._subscriptions):
            sub.close()
        if self._listener_task is not None:
            self._listener_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._listener_task
            self._listener_task = None
        if self._pubsub is not None:
            with suppress(Exception):
                await self._pubsub.unsubscribe(_CHANNEL)
                await self._pubsub.close()
            self._pubsub = None
        if self._pubsub_client is not None:
            with suppress(Exception):
                await self._pubsub_client.aclose()
            self._pubsub_client = None
        if self._publish_client is not None:
            with suppress(Exception):
                await self._publish_client.aclose()
            self._publish_client = None

    def _stamp_and_record(
        self, topic: str, envelope: dict[str, Any]
    ) -> tuple[dict[str, Any], str | None]:
        if topic.startswith(AUTH_TOPIC_PREFIX):
            return dict(envelope), None
        stream = self._topics.get(topic)
        if stream is None:
            stream = _TopicStream(
                epoch=uuid4().hex[:12],
                seq=0,
                history=deque(maxlen=self._replay_size),
            )
            self._topics[topic] = stream
            while len(self._topics) > self._max_topics:
                self._topics.popitem(last=False)
        else:
            self._topics.move_to_end(topic)
        stream.seq += 1
        stamped = {**envelope, "seq": stream.seq}
        stream.history.append(stamped)
        return stamped, stream.epoch

    async def publish(self, topic: str, envelope: dict[str, Any]) -> dict[str, Any]:
        stamped, topic_epoch = self._stamp_and_record(topic, envelope)
        await self._deliver_local(topic, stamped, origin_epoch=topic_epoch)
        if self._coordinator is None or self._coordinator.mode != "redis":
            return stamped
        client = self._publish_client or self._coordinator.redis_client
        if client is None:
            return stamped
        payload = json.dumps(
            {
                "chat_id": topic,
                "envelope": stamped,
                "origin_instance": self._instance_id,
                "origin_epoch": topic_epoch,
            }
        )
        try:
            await client.publish(_CHANNEL, payload)
        except Exception as exc:  # noqa: BLE001 — 广播失败绝不拖垮已本地送达的主流程
            observe_fanout_publish_failure(reason=type(exc).__name__)
            logger.warning(
                "stream.fanout.publish_failed",
                topic=topic,
                error=str(exc),
                error_type=type(exc).__name__,
            )
        return stamped

    async def broadcast(self, envelope: dict[str, Any]) -> None:
        """Deliver one global envelope (e.g. admin notice) to every active subscriber."""
        await self._deliver_all_local(envelope)
        if self._coordinator is None or self._coordinator.mode != "redis":
            return
        client = self._publish_client or self._coordinator.redis_client
        if client is None:
            return
        payload = json.dumps(
            {
                "chat_id": _BROADCAST_TOPIC,
                "envelope": envelope,
                "origin_instance": self._instance_id,
            }
        )
        try:
            await client.publish(_CHANNEL, payload)
        except Exception as exc:  # noqa: BLE001
            observe_fanout_publish_failure(reason=type(exc).__name__)
            logger.warning(
                "stream.fanout.broadcast_failed",
                error=str(exc),
                error_type=type(exc).__name__,
            )

    async def _listen(self) -> None:
        assert self._pubsub is not None
        while True:
            message = await self._pubsub.get_message(
                ignore_subscribe_messages=True,
                timeout=1.0,
            )
            if not message or message.get("type") != "message":
                await asyncio.sleep(0)
                continue
            raw = message.get("data")
            if raw is None:
                continue
            if isinstance(raw, bytes):
                raw = raw.decode()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if payload.get("origin_instance") == self._instance_id:
                continue
            topic = str(payload.get("chat_id") or "")
            envelope = payload.get("envelope")
            if not isinstance(envelope, dict):
                continue
            if topic == _BROADCAST_TOPIC:
                await self._deliver_all_local(envelope, is_remote=True)
                continue
            if not topic:
                continue
            origin_epoch = str(payload.get("origin_epoch") or "") or None
            if not topic.startswith(AUTH_TOPIC_PREFIX):
                self._topics.pop(topic, None)
            await self._deliver_local(
                topic,
                envelope,
                is_remote=True,
                origin_epoch=origin_epoch,
            )

    async def _deliver_local(
        self,
        topic: str,
        envelope: dict[str, Any],
        *,
        is_remote: bool = False,
        origin_epoch: str | None = None,
    ) -> None:
        for cid, send in list(self._local.get(topic, {}).items()):
            sub = self._subscriptions_by_id.get(cid)
            if sub is not None:
                await sub.enqueue(envelope, origin_epoch=origin_epoch, is_remote=is_remote)
            else:
                await self._safe_send(send, envelope)

    async def _deliver_all_local(
        self, envelope: dict[str, Any], *, is_remote: bool = False
    ) -> None:
        seen: set[str] = set()
        for topic, connections in list(self._local.items()):
            if not topic.startswith(USER_TOPIC_PREFIX):
                continue
            for connection_id, send in list(connections.items()):
                if connection_id in seen:
                    continue
                seen.add(connection_id)
                sub = self._subscriptions_by_id.get(connection_id)
                if sub is not None:
                    await sub.enqueue(envelope, origin_epoch=None, is_remote=is_remote)
                else:
                    await self._safe_send(send, envelope)

    @staticmethod
    async def _safe_send(send: SendFn, envelope: dict[str, Any]) -> None:
        try:
            await send(envelope)
        except RuntimeError as exc:
            if "close message" in str(exc):
                return
            raise

    def connection_count(self) -> int:
        return self._connection_count()

    def _connection_count(self) -> int:
        return len(
            {
                connection_id
                for topic, connections in self._local.items()
                if not topic.startswith(AUTH_TOPIC_PREFIX)
                for connection_id in connections
            }
        )
