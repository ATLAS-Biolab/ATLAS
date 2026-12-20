"""Security audit checks for NFR-9."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.config.models import AtlasSettings
from core.llm.encryption import DEV_FALLBACK_KEY


@dataclass(frozen=True)
class SecurityCheck:
    id: str
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class SecurityAuditReport:
    checks: tuple[SecurityCheck, ...]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": [
                {
                    "id": check.id,
                    "name": check.name,
                    "passed": check.passed,
                    "detail": check.detail,
                }
                for check in self.checks
            ],
        }


def run_security_audit(settings: AtlasSettings) -> SecurityAuditReport:
    checks = [
        _check_pbkdf2_strength(settings),
        _check_csrf_configured(settings),
        _check_encryption_key(settings),
        _check_session_ttl(settings),
        _check_redis_degradation(settings),
        _check_runtime_topology(settings),
        _check_metrics_endpoint(settings),
    ]
    return SecurityAuditReport(checks=tuple(checks))


def _check_pbkdf2_strength(settings: AtlasSettings) -> SecurityCheck:
    iterations = settings.auth.pbkdf2_iterations
    passed = iterations >= 100_000
    return SecurityCheck(
        id="AUTH-1",
        name="password hashing strength",
        passed=passed,
        detail=f"pbkdf2_iterations={iterations}",
    )


def _check_csrf_configured(settings: AtlasSettings) -> SecurityCheck:
    secret = settings.auth.csrf_secret.strip()
    if not secret:
        return SecurityCheck(
            id="CSRF-1",
            name="csrf protection configured",
            passed=False,
            detail="csrf_secret is empty",
        )
    if secret == "atlas-dev-csrf-secret":
        return SecurityCheck(
            id="CSRF-1",
            name="csrf protection configured",
            passed=False,
            detail="using development csrf secret (rotate for production)",
        )
    if len(secret) < 32:
        return SecurityCheck(
            id="CSRF-1",
            name="csrf protection configured",
            passed=False,
            detail="csrf_secret shorter than 32 characters (rotate for production)",
        )
    return SecurityCheck(
        id="CSRF-1",
        name="csrf protection configured",
        passed=True,
        detail="csrf_secret configured",
    )


def _check_encryption_key(settings: AtlasSettings) -> SecurityCheck:
    secret = (settings.llm.encryption_key or "").strip()
    if not secret or secret == DEV_FALLBACK_KEY:
        return SecurityCheck(
            id="CRYPTO-1",
            name="credential encryption key configured",
            passed=False,
            detail="using development fallback encryption key (set ATLAS_ENCRYPTION_KEY)",
        )
    if len(secret) < 16:
        return SecurityCheck(
            id="CRYPTO-1",
            name="credential encryption key configured",
            passed=False,
            detail="encryption_key shorter than 16 characters",
        )
    return SecurityCheck(
        id="CRYPTO-1",
        name="credential encryption key configured",
        passed=True,
        detail="encryption key configured",
    )


def _check_session_ttl(settings: AtlasSettings) -> SecurityCheck:
    ttl = settings.auth.session_ttl_hours
    passed = 1 <= ttl <= 24 * 30
    return SecurityCheck(
        id="AUTH-2",
        name="auth session ttl bounds",
        passed=passed,
        detail=f"session_ttl_hours={ttl}",
    )


def _check_redis_degradation(settings: AtlasSettings) -> SecurityCheck:
    passed = True
    detail = (
        "redis enabled for multi-instance"
        if settings.redis.enabled
        else "redis disabled; in-process coordination fallback"
    )
    return SecurityCheck(
        id="INFRA-1",
        name="redis optional degradation",
        passed=passed,
        detail=detail,
    )


def _check_runtime_topology(settings: AtlasSettings) -> SecurityCheck:
    single = settings.runtime.single_instance
    if not single and not settings.redis.enabled:
        return SecurityCheck(
            id="RUNTIME-1",
            name="runtime deployment topology consistency",
            passed=False,
            detail=(
                "runtime.single_instance=false requires redis.enabled=true "
                "for multi-instance coordination"
            ),
        )
    detail = f"single_instance={single}, redis_enabled={settings.redis.enabled}"
    return SecurityCheck(
        id="RUNTIME-1",
        name="runtime deployment topology consistency",
        passed=True,
        detail=detail,
    )


def _check_metrics_endpoint(settings: AtlasSettings) -> SecurityCheck:
    passed = True
    detail = (
        "metrics endpoint enabled"
        if settings.monitoring.metrics_enabled
        else "metrics endpoint disabled"
    )
    return SecurityCheck(
        id="OBS-1",
        name="metrics exposure configurable",
        passed=passed,
        detail=detail,
    )
