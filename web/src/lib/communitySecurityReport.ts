import type { CommunitySecurityReport } from "@/composables/useSkills";

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/**
 * Admin 详情在扫描未完成时会带上 `security_report: {}`。空对象在模板里是 truthy，
 * 访问 `summary.files_analyzed` 会在弹窗挂载时抛错，表现为「点了没反应」。
 */
export function asCommunitySecurityReport(
  value: unknown,
): CommunitySecurityReport | undefined {
  if (!isRecord(value)) return undefined;
  const summary = isRecord(value.summary) ? value.summary : undefined;
  const hasVerdict = typeof value.policy_verdict === "string" && value.policy_verdict.length > 0;
  const hasFindings = Array.isArray(value.findings);
  if (!summary && !hasVerdict && !hasFindings) return undefined;

  return {
    package_digest: String(value.package_digest ?? ""),
    status: (value.status as CommunitySecurityReport["status"]) || "incomplete",
    coverage_complete: Boolean(value.coverage_complete),
    policy_verdict:
      (value.policy_verdict as CommunitySecurityReport["policy_verdict"]) || "unavailable",
    findings: hasFindings ? (value.findings as CommunitySecurityReport["findings"]) : [],
    unanalyzed_files: Array.isArray(value.unanalyzed_files)
      ? (value.unanalyzed_files as CommunitySecurityReport["unanalyzed_files"])
      : [],
    summary: {
      files_total: Number(summary?.files_total ?? 0),
      files_analyzed: Number(summary?.files_analyzed ?? 0),
      bytes_total: Number(summary?.bytes_total ?? 0),
      bytes_analyzed: Number(summary?.bytes_analyzed ?? 0),
      finding_count: Number(summary?.finding_count ?? 0),
    },
    failure_reason:
      typeof value.failure_reason === "string" ? value.failure_reason : null,
  };
}
