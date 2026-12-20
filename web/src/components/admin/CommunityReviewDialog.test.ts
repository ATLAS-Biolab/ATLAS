import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import CommunityReviewDialog from "./CommunityReviewDialog.vue";
import type { CommunityPublishRequest } from "@/composables/useSkills";

vi.mock("@/components/MarkdownMessage.vue", () => ({
  default: {
    name: "MarkdownMessage",
    props: ["content", "interactive"],
    template: `<div class="md-stub">{{ content }}</div>`,
  },
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function pendingRequest(
  overrides: Partial<CommunityPublishRequest> = {},
): CommunityPublishRequest {
  return {
    request_id: "req-1",
    skill_id: "demo-skill",
    user_id: "u1",
    username: "alice",
    skill_name: "Demo Skill",
    skill_version: "1.0.0",
    package_digest: "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
    status: "submitted",
    verdict: "unavailable",
    review_in_progress: true,
    report_md: "审阅进行中。",
    review_model: null,
    admin_comment: null,
    reviewed_by: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    reviewed_at: null,
    security_report: {} as CommunityPublishRequest["security_report"],
    ...overrides,
  };
}

function mountDialog(
  request: CommunityPublishRequest,
  extra: Record<string, unknown> = {},
): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(CommunityReviewDialog, {
        request,
        comment: "",
        busy: false,
        ...extra,
      }),
  });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("CommunityReviewDialog", () => {
  it("shows unified overview with AI-reviewing state when security_report is empty", async () => {
    mountDialog(pendingRequest());
    await nextTick();
    const dialog = document.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("Demo Skill");
    expect(dialog?.textContent).toContain("AI 审阅中");
    expect(dialog?.textContent).toContain("安全扫描尚未完成");
  });

  it("renders SKILL.md frontmatter as a YAML fence instead of raw ---", async () => {
    mountDialog(
      pendingRequest({
        skill_content: "---\nname: Demo Skill\nversion: 1.0.0\n---\n\n# Demo\n\nDo the work.\n",
      }),
    );
    await nextTick();
    const skillTab = [...document.querySelectorAll('[role="tab"]')].find((el) =>
      (el.textContent || "").includes("SKILL.md"),
    );
    expect(skillTab).toBeDefined();
    (skillTab as HTMLButtonElement).click();
    await nextTick();
    const preview = document.querySelector(".md-stub")?.textContent || "";
    expect(preview).toContain("```yaml");
    expect(preview).toContain("name: Demo Skill");
    expect(preview).toContain("# Demo");
    expect(preview.startsWith("---")).toBe(false);
  });

  it("uses compact single-row decision bar and disables approve on snapshot error", async () => {
    mountDialog(
      pendingRequest({
        verdict: "ok",
        review_in_progress: false,
        reviewed_at: "2026-01-01T00:05:00Z",
        snapshot_error: "community review snapshot digest mismatch",
      }),
    );
    await nextTick();
    const labels = [...document.querySelectorAll("footer .atlas-btn")].map((el) =>
      (el.textContent || "").trim(),
    );
    expect(labels).toContain("取消");
    expect(labels).toContain("驳回");
    expect(labels).toContain("通过并发布");
    const approveBtn = document.querySelector("footer .atlas-btn-primary") as HTMLButtonElement;
    expect(approveBtn.disabled).toBe(true);
  });

  it("strips duplicated static scan markdown when structured security report exists", async () => {
    mountDialog(
      pendingRequest({
        verdict: "ok",
        review_in_progress: false,
        reviewed_at: "2026-01-01T00:05:00Z",
        report_md: [
          "结构校验：通过（无 error / warning）。",
          "",
          "## 确定性安全扫描",
          "",
          "- policy verdict：**ok**",
          "- files：2/2",
          "",
          "## community-reviewer",
          "",
          "语义清晰，建议通过。",
          "",
          "VERDICT: ok",
        ].join("\n"),
        security_report: {
          package_digest: "abc",
          status: "complete",
          coverage_complete: true,
          policy_verdict: "ok",
          findings: [],
          unanalyzed_files: [],
          summary: {
            files_total: 2,
            files_analyzed: 2,
            bytes_total: 100,
            bytes_analyzed: 100,
            finding_count: 0,
          },
          failure_reason: null,
        },
      }),
    );
    await nextTick();
    const mdText = document.querySelector(".md-stub")?.textContent || "";
    expect(mdText).toContain("语义清晰，建议通过");
    expect(mdText).not.toContain("确定性安全扫描");
    expect(mdText).not.toContain("policy verdict");
  });

  it("shows decided history without approve, reject, or header rerun actions", async () => {
    mountDialog(
      pendingRequest({
        status: "rejected",
        review_in_progress: false,
        admin_comment: "needs rewrite",
        report_md: "建议驳回",
        skill_content: "# Demo\n",
      }),
    );
    await nextTick();
    const dialog = document.querySelector('[role="dialog"]');
    expect(dialog?.textContent).toContain("未通过");
    expect(dialog?.textContent).toContain("needs rewrite");
    const labels = [...document.querySelectorAll("footer .atlas-btn")].map((el) =>
      (el.textContent || "").trim(),
    );
    expect(labels).toContain("关闭");
    expect(labels).not.toContain("驳回");
    expect(labels).not.toContain("通过并发布");
    expect(document.querySelector(".header-rerun-btn")).toBeNull();
  });

  it("renders diff_vs_live tab and emits rerun from header action", async () => {
    const onRerun = vi.fn();
    mountDialog(
      pendingRequest({
        skill_version: "1.1.0",
        diff_vs_live: {
          from_version: "1.0.0",
          to_version: "1.1.0",
          from_content: "old",
          to_content: "new",
          diff_text: "--- a/SKILL.md\n+++ b/SKILL.md\n-old\n+new\n",
          companions_added: ["references/guide.md"],
          companions_modified: ["scripts/run.py"],
          companions_removed: [],
        },
      }),
      { onRerun },
    );
    await nextTick();

    const diffTab = [...document.querySelectorAll('[role="tab"]')].find((el) =>
      (el.textContent || "").includes("与线上版差异"),
    );
    expect(diffTab).toBeDefined();
    (diffTab as HTMLButtonElement).click();
    await nextTick();
    expect(document.body.textContent).toContain("+ references/guide.md");
    expect(document.body.textContent).toContain("~ scripts/run.py");
    expect(document.body.textContent).toContain("+new");

    const rerunBtn = document.querySelector(".header-rerun-btn") as HTMLButtonElement | null;
    expect(rerunBtn).not.toBeNull();
    rerunBtn!.click();
    expect(onRerun).toHaveBeenCalledTimes(1);
  });

  it("counts only high-confidence critical blockers in the blocker summary pill", async () => {
    mountDialog(
      pendingRequest({
        verdict: "blocker",
        review_in_progress: false,
        reviewed_at: "2026-01-01T00:05:00Z",
        security_report: {
          package_digest: "abc",
          status: "complete",
          coverage_complete: true,
          policy_verdict: "blocker",
          findings: [
            {
              rule_id: "ATLAS.SECRET.003",
              severity: "critical",
              confidence: "high",
              file: "scripts/run.py",
              line_start: 2,
              line_end: 2,
              evidence_redacted: "token",
              remediation: "remove",
              execution_tier: "on_invocation",
            },
            {
              rule_id: "ATLAS.SECRET.003",
              severity: "medium",
              confidence: "medium",
              file: "tests/fixture.py",
              line_start: 3,
              line_end: 3,
              evidence_redacted: "test token",
              remediation: "replace",
              execution_tier: "static_text",
            },
            {
              rule_id: "ATLAS.PATH.001",
              severity: "medium",
              confidence: "medium",
              file: "a/b/c.md",
              line_start: 1,
              line_end: 1,
              evidence_redacted: "deep path",
              remediation: "flatten",
              execution_tier: "static_text",
            },
          ],
          unanalyzed_files: [],
          summary: {
            files_total: 10,
            files_analyzed: 10,
            bytes_total: 500,
            bytes_analyzed: 500,
            finding_count: 3,
          },
          failure_reason: null,
        },
      }),
    );
    await nextTick();
    const dialogText = document.querySelector('[role="dialog"]')?.textContent || "";
    expect(dialogText).toContain("1 条阻断");
    expect(dialogText).not.toContain("3 条阻断");
  });

  it("displays submitter nickname before username", async () => {
    mountDialog(pendingRequest({ username: "u914f8c5c5a", nickname: "Dr. Lin" }));
    await nextTick();
    const dialog = document.querySelector('[role="dialog"]');
    expect(dialog?.textContent).toContain("Dr. Lin");
    expect(dialog?.textContent).not.toContain("u914f8c5c5a");
  });
});
