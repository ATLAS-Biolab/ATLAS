"""REST routes for user-managed SSH compute hosts (keygen, TOFU probe, key upgrade)."""

from __future__ import annotations

import json
import shlex
from datetime import UTC, datetime
from typing import Any

from core.llm.encryption import EncryptionError, assert_strong_encryption_key
from core.providers.remote_compute import RemoteComputeError, RemoteComputeProvider
from core.remote_compute.spec import (
    compute_host_credentials_from_secret,
    compute_host_spec_from_binding,
)
from core.resources import (
    ResourceBinding,
    ResourceHealthStatus,
    ResourceRepository,
    ResourceSecretStore,
)
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from apps.web_api.routes.resources import (
    _check_resource_access,
    _get_binding_or_404,
    _public_payload,
    get_resource_catalog,
    get_resources,
    get_secrets,
)
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/compute-hosts", tags=["compute-hosts"])


class ProbeRequest(BaseModel):
    trust_on_first_use: bool = False


def _require_provider(request: Request) -> RemoteComputeProvider:
    provider = getattr(request.app.state.container, "remote_compute", None)
    if provider is None:
        raise HTTPException(
            status_code=503,
            detail="remote SSH compute is disabled on this deployment",
        )
    return provider


def _require_strong_key(request: Request) -> None:
    settings = request.app.state.container.settings
    try:
        assert_strong_encryption_key(
            secret=settings.llm.encryption_key.strip() or None,
            allow_dev_key=settings.remote_compute.allow_dev_encryption_key,
        )
    except EncryptionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


async def _load_compute_host(
    request: Request,
    resources: ResourceRepository,
    resource_id: str,
    user: Any,
    *,
    write: bool = False,
) -> ResourceBinding:
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        official_catalog=get_resource_catalog(request),
    )
    await _check_resource_access(binding, user, write=write, request=request)
    if binding.kind != "compute_host":
        raise HTTPException(status_code=400, detail="resource is not a compute_host")
    return binding


def _install_command(public_key: str) -> str:
    return (
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
        f"printf '%s\\n' {shlex.quote(public_key)} >> ~/.ssh/authorized_keys && "
        "chmod 600 ~/.ssh/authorized_keys"
    )


@router.post("/{resource_id}/generate-key")
async def generate_host_keypair(
    request: Request,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Generate a dedicated Ed25519 keypair; store private key encrypted, return public key only."""
    _, user = auth_ctx
    _require_strong_key(request)
    provider = _require_provider(request)
    binding = await _load_compute_host(request, resources, resource_id, user, write=True)

    pair = provider.generate_keypair(comment=f"atlas-{binding.slug}")
    ref = await secrets.put(
        {"private_key": pair.private_key_pem},
        owner_user_id=binding.scope.user_id,
        ref=binding.credentials_ref,
    )
    cfg = dict(binding.config or {})
    cfg["auth_type"] = "generated_key"
    cfg["public_key"] = pair.public_key_openssh
    cfg["key_fingerprint"] = pair.fingerprint

    updated = await resources.update(
        binding.id,
        config=json.dumps(cfg),
        credentials_ref=ref,
        health_status=ResourceHealthStatus.UNKNOWN.value,
        health_message=None,
        updated_at=datetime.now(UTC).isoformat(),
    )
    await provider.close_host(binding.id)
    return {
        "resource": _public_payload(updated),
        "public_key": pair.public_key_openssh,
        "key_fingerprint": pair.fingerprint,
        "algorithm": pair.algorithm,
        "install_command": _install_command(pair.public_key_openssh),
    }


@router.post("/{resource_id}/probe")
async def probe_compute_host(
    request: Request,
    resource_id: str,
    body: ProbeRequest | None = None,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Connect over SSH, verify/pin host key (TOFU), and cache hardware/scheduler specs."""
    _, user = auth_ctx
    provider = _require_provider(request)
    binding = await _load_compute_host(request, resources, resource_id, user, write=True)
    trust = bool(body.trust_on_first_use) if body is not None else False

    try:
        spec = compute_host_spec_from_binding(binding)
        secret_payload = await secrets.get(binding.credentials_ref)
        creds = compute_host_credentials_from_secret(spec, secret_payload)
        result = await provider.probe(spec, creds, trust_on_first_use=trust)
    except RemoteComputeError as exc:
        status_code = 409 if exc.code in {"host_key_untrusted", "host_key_mismatch"} else 400
        if exc.code == "ssrf_blocked":
            status_code = 403
        await resources.set_health(
            binding.id,
            status=ResourceHealthStatus.DEGRADED
            if exc.code == "host_key_untrusted"
            else ResourceHealthStatus.ERROR,
            message=f"{exc.code}: {exc}",
        )
        raise HTTPException(
            status_code=status_code,
            detail={"code": exc.code, "message": str(exc), **exc.details},
        ) from exc

    cfg = dict(binding.config or {})
    if result.host_key_fingerprint and (trust or not cfg.get("host_key_fingerprint")):
        cfg["host_key_fingerprint"] = result.host_key_fingerprint
    probe_snapshot = result.to_dict()
    probe_snapshot.pop("raw", None)
    cfg["probe"] = probe_snapshot
    if result.workdir and not str(cfg.get("workdir") or "").strip():
        cfg["workdir"] = result.workdir

    summary_parts = [result.hostname or spec.host]
    if result.cpus:
        summary_parts.append(f"{result.cpus} CPU")
    if result.gpus:
        summary_parts.append(f"{len(result.gpus)} GPU")
    if result.schedulers:
        summary_parts.append("/".join(result.schedulers))
    health_msg = " · ".join(summary_parts)

    updated = await resources.update(
        binding.id,
        config=json.dumps(cfg),
        health_status=ResourceHealthStatus.OK.value,
        health_message=health_msg,
        updated_at=datetime.now(UTC).isoformat(),
    )
    return {
        "resource": _public_payload(updated),
        "probe": probe_snapshot,
    }


@router.post("/{resource_id}/upgrade-to-key")
async def upgrade_password_to_key(
    request: Request,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Install a fresh platform Ed25519 key onto a password-authenticated host and drop password."""
    _, user = auth_ctx
    _require_strong_key(request)
    provider = _require_provider(request)
    binding = await _load_compute_host(request, resources, resource_id, user, write=True)

    try:
        spec = compute_host_spec_from_binding(binding)
        if spec.auth_type != "password":
            raise HTTPException(
                status_code=400,
                detail="upgrade-to-key is only applicable to auth_type=password hosts",
            )
        secret_payload = await secrets.get(binding.credentials_ref)
        creds = compute_host_credentials_from_secret(spec, secret_payload)
        pair = provider.generate_keypair(comment=f"atlas-{binding.slug}")
        await provider.install_public_key(spec, creds, pair.public_key_openssh)
    except RemoteComputeError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), **exc.details},
        ) from exc

    ref = await secrets.put(
        {"private_key": pair.private_key_pem},
        owner_user_id=binding.scope.user_id,
        ref=binding.credentials_ref,
    )
    cfg = dict(binding.config or {})
    cfg["auth_type"] = "generated_key"
    cfg["public_key"] = pair.public_key_openssh
    cfg["key_fingerprint"] = pair.fingerprint
    updated = await resources.update(
        binding.id,
        config=json.dumps(cfg),
        credentials_ref=ref,
        updated_at=datetime.now(UTC).isoformat(),
    )
    await provider.close_host(binding.id)
    return {
        "resource": _public_payload(updated),
        "public_key": pair.public_key_openssh,
        "key_fingerprint": pair.fingerprint,
    }
