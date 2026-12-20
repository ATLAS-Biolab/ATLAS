"""Container runtime factory — core only builds the trusted HostRuntime test double.

Concrete container backends (Docker, K8s, E2B, Modal) live outside ``core/``
and are injected at the application composition root.
"""

from __future__ import annotations

from core.config.models import ContainerConfig
from core.container.host import HostRuntime
from core.providers.container import ContainerRuntime


def build_container_runtime(config: ContainerConfig) -> ContainerRuntime:
    if config.runtime in {"sandbox", "docker"}:
        raise RuntimeError(f"{config.runtime} runtime must be injected by an application adapter")
    if config.runtime == "host":
        return HostRuntime(
            max_output_bytes=config.exec_max_output_bytes,
            max_spill_bytes=config.exec_max_spill_bytes,
        )
    raise RuntimeError(f"unsupported container runtime: {config.runtime}")
