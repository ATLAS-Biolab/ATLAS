import { afterEach, describe, expect, it } from "vitest";
import { setLocalePreference } from "@/i18n";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";

describe("displayWorkspacePath", () => {
  afterEach(() => setLocalePreference("zh-CN"));

  it("replaces the virtual root and keeps the rest of the path", () => {
    setLocalePreference("zh-CN");
    expect(displayWorkspacePath("/data")).toBe("云盘");
    expect(displayWorkspacePath("/data/data")).toBe("云盘/data");
    expect(displayWorkspacePath("/data/马.png")).toBe("云盘/马.png");
    expect(displayWorkspacePath("/workspace/out/report.md")).toBe("工作区/out/report.md");
    expect(displayWorkspacePath("/shared/report.md")).toBe("分享区/report.md");
    expect(displayWorkspacePath("/data/")).toBe("云盘/");
  });

  it("uses the active locale", () => {
    setLocalePreference("en-US");
    expect(displayWorkspacePath("/data/inbox")).toBe("Cloud disk/inbox");
    expect(displayWorkspacePath("/workspace")).toBe("Workspace");
    expect(displayWorkspacePath("/shared/a")).toBe("Shared/a");
  });

  it("leaves paths that are not a workspace root unchanged", () => {
    setLocalePreference("zh-CN");
    expect(displayWorkspacePath("/public/readme.md")).toBe("/public/readme.md");
    expect(displayWorkspacePath("/data/workspace/projects/p1/members/u1/x")).toBe(
      "/data/workspace/projects/p1/members/u1/x",
    );
  });
});
