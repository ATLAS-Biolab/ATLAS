"""Standalone entrypoint: ``python -m apps.egress_proxy``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from core.config import load_settings

from apps.egress_proxy.server import UnifiedEgressProxy

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
_LOG = logging.getLogger("apps.egress_proxy")


async def _serve() -> None:
    cfg = load_settings().container.egress_proxy
    proxy = UnifiedEgressProxy(cfg)
    await proxy.start()
    _LOG.info(
        "egress proxy listening on %s:%d (network=%s upstream_dns=%s)",
        cfg.listen_host,
        proxy.port,
        cfg.network,
        cfg.upstream_dns or ("system",),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await proxy.close()


def main() -> None:
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
