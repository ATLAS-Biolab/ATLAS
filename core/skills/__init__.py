"""Skill package APIs.

Submodules are imported on attribute access so ``core.skills.mounts`` (used by
sandbox-runner) does not load the catalog / LLM stack at import time.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "ForkStatus",
    "CommunityReviewSnapshot",
    "CommunityReviewSnapshotConflictError",
    "CommunityReviewSnapshotError",
    "SecurityFileAnalysis",
    "SecurityFinding",
    "SecurityScanReport",
    "InvalidSkillIdError",
    "InvokedSkill",
    "SkillSessionTracker",
    "SkillCatalogEntry",
    "SkillCatalogRender",
    "SkillDocument",
    "SkillPackageDigestError",
    "SkillPackageFile",
    "SkillPackageManifest",
    "SkillSummary",
    "SkillRef",
    "SKILL_VISIBILITIES",
    "SkillUsage",
    "SkillUsageRepository",
    "SkillValidationError",
    "SkillVersionError",
    "ValidationIssue",
    "as_skill_summary",
    "assert_valid_skill_id",
    "build_skill_catalog_entries",
    "build_package_manifest",
    "bump_version",
    "compute_catalog_budget_chars",
    "create_community_review_snapshot",
    "canonical_package_digest",
    "delete_community_review_snapshot",
    "fit_catalog_to_budget",
    "format_invoked_skills_restore",
    "fork_skill_to_user",
    "fork_status",
    "has_errors",
    "is_valid_skill_id",
    "invalidate_skill_parse_cache",
    "list_user_skill_versions",
    "load_skill_file",
    "load_community_review_snapshot",
    "load_skill_summary",
    "load_skills",
    "normalize_skill_id",
    "parse_skill_document",
    "publish_community_review_snapshot",
    "reconstruct_invoked",
    "render_skills_catalog",
    "resolve_skills_catalog",
    "resolve_skills_prompt",
    "scan_community_skill_package",
    "scanner_versions",
    "security_policy_digest",
    "validate_skill_document",
    "write_user_skill",
]

_EXPORTS: dict[str, str] = {
    "SkillCatalogEntry": "core.skills.catalog",
    "SkillCatalogRender": "core.skills.catalog",
    "build_skill_catalog_entries": "core.skills.catalog",
    "compute_catalog_budget_chars": "core.skills.catalog",
    "fit_catalog_to_budget": "core.skills.catalog",
    "render_skills_catalog": "core.skills.catalog",
    "resolve_skills_catalog": "core.skills.catalog",
    "resolve_skills_prompt": "core.skills.catalog",
    "SecurityFileAnalysis": "core.skills.community_security",
    "SecurityFinding": "core.skills.community_security",
    "SecurityScanReport": "core.skills.community_security",
    "scan_community_skill_package": "core.skills.community_security",
    "scanner_versions": "core.skills.community_security_policy",
    "security_policy_digest": "core.skills.community_security_policy",
    "CommunityReviewSnapshot": "core.skills.community_snapshots",
    "CommunityReviewSnapshotConflictError": "core.skills.community_snapshots",
    "CommunityReviewSnapshotError": "core.skills.community_snapshots",
    "create_community_review_snapshot": "core.skills.community_snapshots",
    "delete_community_review_snapshot": "core.skills.community_snapshots",
    "load_community_review_snapshot": "core.skills.community_snapshots",
    "publish_community_review_snapshot": "core.skills.community_snapshots",
    "InvalidSkillIdError": "core.skills.ids",
    "assert_valid_skill_id": "core.skills.ids",
    "is_valid_skill_id": "core.skills.ids",
    "normalize_skill_id": "core.skills.ids",
    "invalidate_skill_parse_cache": "core.skills.loader",
    "load_skill_file": "core.skills.loader",
    "load_skill_summary": "core.skills.loader",
    "load_skills": "core.skills.loader",
    "parse_skill_document": "core.skills.loader",
    "SKILL_VISIBILITIES": "core.skills.models",
    "SkillDocument": "core.skills.models",
    "SkillRef": "core.skills.models",
    "SkillSummary": "core.skills.models",
    "as_skill_summary": "core.skills.models",
    "SkillPackageDigestError": "core.skills.package_digest",
    "SkillPackageFile": "core.skills.package_digest",
    "SkillPackageManifest": "core.skills.package_digest",
    "build_package_manifest": "core.skills.package_digest",
    "canonical_package_digest": "core.skills.package_digest",
    "InvokedSkill": "core.skills.session_tracker",
    "SkillSessionTracker": "core.skills.session_tracker",
    "format_invoked_skills_restore": "core.skills.session_tracker",
    "reconstruct_invoked": "core.skills.session_tracker",
    "SkillUsage": "core.skills.usage",
    "SkillUsageRepository": "core.skills.usage",
    "SkillValidationError": "core.skills.validator",
    "ValidationIssue": "core.skills.validator",
    "has_errors": "core.skills.validator",
    "validate_skill_document": "core.skills.validator",
    "ForkStatus": "core.skills.versioning",
    "SkillVersionError": "core.skills.versioning",
    "bump_version": "core.skills.versioning",
    "fork_skill_to_user": "core.skills.versioning",
    "fork_status": "core.skills.versioning",
    "list_user_skill_versions": "core.skills.versioning",
    "write_user_skill": "core.skills.versioning",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
