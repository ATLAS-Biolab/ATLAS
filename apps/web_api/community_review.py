"""BFF adapter: resolve LLM + agents, then run the built-in community reviewer."""

from __future__ import annotations

import json
import logging
from typing import Any

from core.agents.models import MAIN_AGENT_CATEGORY
from core.llm.errors import NoModelAvailableError
from core.llm.router import SCRIPTED_PROVIDER_ID
from core.skills.community_review import (
    COMMUNITY_REVIEWER_SYSTEM_PROMPT,
    ReviewCompanion,
    SkillReviewReport,
    read_review_companions,
    run_community_reviewer,
)
from core.skills.community_security import (
    SecurityScanReport,
    failed_security_scan_report,
    scan_community_skill_package,
    security_report_markdown,
)
from core.skills.community_security_policy import (
    scanner_versions,
    security_policy_digest,
)
from core.skills.community_snapshots import (
    CommunityReviewSnapshotError,
    load_community_review_snapshot,
    snapshot_manifest_json,
)
from core.skills.models import SkillDocument
from core.usage import SYSTEM_REVIEW_USERNAME, normalize_usage_counts

from apps.web_api.skill_io import run_heavy_skill_io

logger = logging.getLogger(__name__)


def _preferred_review_model_id(container: Any) -> str:
    default_fn = getattr(container, "default_model_id", None)
    if callable(default_fn):
        raw = str(default_fn() or "").strip()
        if raw and raw != "auto":
            return raw
    pc = getattr(container, "platform_config", None)
    if pc is not None:
        raw = str(pc.get("llm.default_selection") or "").strip()
        if raw and raw != "auto":
            return raw
    return ""


def _credentialed_provider_ids(container: Any) -> frozenset[str]:
    creds = getattr(container, "credentials", None)
    if creds is not None and hasattr(creds, "credentialed_provider_ids"):
        return frozenset(creds.credentialed_provider_ids())
    pool = getattr(container, "llm_pool", None)
    getter = getattr(pool, "credentialed_providers", None)
    if callable(getter):
        return frozenset(getter())
    return frozenset()


def _review_complete_kwargs(model: Any) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if getattr(model, "thinking", None) in {"enabled", "disabled"}:
        extra["thinking"] = "disabled"
    return extra


def _resolve_review_target(
    container: Any,
) -> tuple[Any | None, str | None, str | None, dict[str, Any]]:
    """Return ``(client, wire_model, catalog_model_id, complete_kwargs)``."""
    catalog = getattr(container, "model_catalog", None)
    pool = getattr(container, "llm_pool", None)
    if catalog is None or pool is None:
        return None, None, None, {}
    credentialed = _credentialed_provider_ids(container)
    candidates = [
        item
        for item in catalog.list_models(enabled_only=True)
        if item.provider_id in credentialed and item.provider_id != SCRIPTED_PROVIDER_ID
    ]
    if not candidates:
        return None, None, None, {}
    preferred = _preferred_review_model_id(container)
    model = next((item for item in candidates if item.id == preferred), None)
    if model is None:
        model = candidates[0]
    try:
        client = pool.get(model.provider_id)
    except (NoModelAvailableError, Exception):
        return None, None, None, {}
    return client, model.api_model(), model.id, _review_complete_kwargs(model)


def resolve_review_llm(container: Any) -> tuple[Any | None, str | None, dict[str, Any]]:
    """Only providers with credentials; prefer the platform default model."""
    client, wire_model, _, complete_kwargs = _resolve_review_target(container)
    return client, wire_model, complete_kwargs


async def agent_catalog_snapshot(container: Any) -> list[dict[str, Any]]:
    repo = getattr(container, "agent_repo", None)
    if repo is None:
        return []
    agents = await repo.list_public()
    return [
        {
            "agent_id": item.agent_id,
            "name": item.name,
            "description": item.description or "",
            "tools": list(item.tools or []),
        }
        for item in agents
        if item.category != MAIN_AGENT_CATEGORY
    ]


async def review_community_skill(
    container: Any,
    *,
    skill: SkillDocument,
    skill_text: str,
    companions: list[ReviewCompanion],
    security_report: SecurityScanReport,
    package_manifest: list[dict[str, Any]],
) -> SkillReviewReport:
    llm, model, catalog_model_id, complete_kwargs = _resolve_review_target(container)
    agents = await agent_catalog_snapshot(container)
    usage_meter = getattr(container, "usage_meter", None)
    recorded_model = catalog_model_id or model or ""

    def _record_review_usage(raw_usage: dict[str, Any] | None) -> None:
        if usage_meter is None or not recorded_model:
            return
        normalized = normalize_usage_counts(raw_usage)
        usage_meter.record_background(
            username=SYSTEM_REVIEW_USERNAME,
            model=recorded_model,
            prompt_tokens=normalized.prompt_tokens,
            completion_tokens=normalized.completion_tokens,
            total_tokens=normalized.total_tokens,
            cached_tokens=normalized.cached_tokens,
            credential_source="platform",
            usage_source=normalized.usage_source,
        )

    return await run_community_reviewer(
        skill=skill,
        skill_text=skill_text,
        companions=companions,
        agents=agents,
        llm=llm,
        model=model,
        reviewer_instructions=COMMUNITY_REVIEWER_SYSTEM_PROMPT,
        complete_kwargs=complete_kwargs,
        security_report=security_report,
        package_manifest=package_manifest,
        usage_callback=_record_review_usage if usage_meter is not None else None,
    )


def _prepare_review_inputs(
    storage_root: str,
    snapshot_relpath: str,
    *,
    package_digest: str,
    skill_id: str,
    expected_manifest_json: str,
):
    snapshot = load_community_review_snapshot(
        storage_root,
        snapshot_relpath,
        expected_digest=package_digest,
        expected_skill_id=skill_id,
    )
    if snapshot_manifest_json(snapshot.manifest) != expected_manifest_json:
        raise CommunityReviewSnapshotError("community review DB manifest differs from snapshot")
    security_report = scan_community_skill_package(
        snapshot.package_dir,
        snapshot.manifest,
    )
    skill_text = (snapshot.package_dir / "SKILL.md").read_text(encoding="utf-8")
    companions = read_review_companions(snapshot.package_dir)
    return snapshot, security_report, skill_text, companions


async def complete_community_review(
    container: Any,
    *,
    request_id: str,
    package_digest: str,
) -> None:
    """Background follow-up: fill the queued request with the reviewer report."""
    repo = getattr(container, "community_publish_requests", None)
    if repo is None:
        return
    security_report: SecurityScanReport | None = None
    try:
        request = await repo.find(request_id)
        if (
            request is None
            or request.status != "submitted"
            or request.package_digest != package_digest
        ):
            return
        snapshot, security_report, skill_text, companions = await run_heavy_skill_io(
            _prepare_review_inputs,
            container.filesystem.storage_root,
            request.snapshot_relpath,
            package_digest=package_digest,
            skill_id=request.skill_id,
            expected_manifest_json=request.manifest_json,
        )
        report = await review_community_skill(
            container,
            skill=snapshot.skill,
            skill_text=skill_text,
            companions=companions,
            security_report=security_report,
            package_manifest=[item.to_dict() for item in snapshot.manifest.files],
        )
        await repo.apply_review_report(
            request_id,
            package_digest=package_digest,
            verdict=report.verdict,
            report_md=report.report_md,
            review_model=report.model_id,
            security_report_json=json.dumps(
                security_report.to_dict(),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
            scanner_versions_json=json.dumps(
                scanner_versions(),
                separators=(",", ":"),
                sort_keys=True,
            ),
            policy_digest=security_policy_digest(),
        )
    except Exception as exc:
        logger.exception("community-reviewer failed for %s", request_id)
        if security_report is None:
            detail = f"{type(exc).__name__}: {str(exc).strip() or 'review pipeline failure'}"
            security_report = failed_security_scan_report(package_digest, detail)
        await repo.apply_review_report(
            request_id,
            package_digest=package_digest,
            verdict=("blocker" if security_report.policy_verdict == "blocker" else "unavailable"),
            report_md=(
                security_report_markdown(security_report)
                + "\n\ncommunity-reviewer 调用失败：后台审阅异常。管理员请人工审阅正文。"
            ),
            review_model=None,
            security_report_json=json.dumps(
                security_report.to_dict(),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ),
            scanner_versions_json=json.dumps(
                scanner_versions(),
                separators=(",", ":"),
                sort_keys=True,
            ),
            policy_digest=security_policy_digest(),
        )
