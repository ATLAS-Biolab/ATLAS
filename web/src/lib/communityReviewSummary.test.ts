import { describe, expect, it } from "vitest";
import {
  extractSemanticReviewMarkdown,
  formatSkillActor,
  shortDigest,
} from "./communityReviewSummary";

describe("communityReviewSummary", () => {
  it("resolves actor display name prioritizing nickname over username", () => {
    expect(formatSkillActor({ nickname: "Alice", username: "alice01" })).toBe("Alice");
    expect(formatSkillActor({ publisher_nickname: "Bob", publisher_username: "bob" })).toBe("Bob");
    expect(formatSkillActor({ username: "admin" })).toBe("admin");
    expect(formatSkillActor({ user_id: "u-1" })).toBe("u-1");
    expect(formatSkillActor(null)).toBe("—");
  });

  it("formats short package digests cleanly", () => {
    expect(shortDigest("abcdef1234567890", 8)).toBe("abcdef12");
    expect(shortDigest("")).toBe("—");
  });

  it("strips duplicated static scan markdown when structured report is shown", () => {
    const full = [
      "结构校验：通过（无 error / warning）。",
      "",
      "## 确定性安全扫描",
      "",
      "- policy verdict：**ok**",
      "- coverage：complete",
      "- files：2/2",
      "- findings：0",
      "",
      "未发现当前静态规则覆盖的风险。",
      "",
      "## community-reviewer",
      "",
      "| level | location | evidence | risk | remediation |",
      "| ok | SKILL.md | clean | none | keep |",
      "",
      "VERDICT: ok",
    ].join("\n");

    const extracted = extractSemanticReviewMarkdown(full, true);
    expect(extracted).not.toContain("确定性安全扫描");
    expect(extracted).not.toContain("policy verdict");
    expect(extracted).toContain("VERDICT: ok");
  });

  it("preserves LLM failure note while removing duplicate static scan bullets", () => {
    const failed = [
      "结构校验：通过（无 error / warning）。",
      "",
      "## 确定性安全扫描",
      "",
      "- policy verdict：**warn**",
      "- findings：1",
      "| high/high | `ATLAS.EXEC.001` | `a.py:1` | eval(x) | remove |",
      "",
      "未能调用 community-reviewer（无可用模型）。管理员请人工审阅正文。",
    ].join("\n");

    const extracted = extractSemanticReviewMarkdown(failed, true);
    expect(extracted).toBe("未能调用 community-reviewer（无可用模型）。管理员请人工审阅正文。");
  });
});
