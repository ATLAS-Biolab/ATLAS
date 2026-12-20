import { describe, expect, it } from "vitest";
import { asCommunitySecurityReport } from "./communitySecurityReport";

describe("asCommunitySecurityReport", () => {
  it("treats empty objects as pending", () => {
    expect(asCommunitySecurityReport(undefined)).toBeUndefined();
    expect(asCommunitySecurityReport(null)).toBeUndefined();
    expect(asCommunitySecurityReport({})).toBeUndefined();
  });

  it("normalizes a complete report", () => {
    const report = asCommunitySecurityReport({
      package_digest: "abc",
      status: "complete",
      coverage_complete: true,
      policy_verdict: "ok",
      findings: [{ rule_id: "r1" }],
      unanalyzed_files: [{ path: "bin.dat", size: 12, sha256: "x", reason: "binary" }],
      summary: { files_total: 2, files_analyzed: 1, finding_count: 1 },
      failure_reason: null,
    });
    expect(report?.policy_verdict).toBe("ok");
    expect(report?.summary.files_analyzed).toBe(1);
    expect(report?.findings).toHaveLength(1);
    expect(report?.unanalyzed_files).toHaveLength(1);
  });

  it("fills missing arrays when a verdict is present", () => {
    const report = asCommunitySecurityReport({ policy_verdict: "warn" });
    expect(report?.policy_verdict).toBe("warn");
    expect(report?.findings).toEqual([]);
    expect(report?.unanalyzed_files).toEqual([]);
    expect(report?.summary.files_total).toBe(0);
  });
});
