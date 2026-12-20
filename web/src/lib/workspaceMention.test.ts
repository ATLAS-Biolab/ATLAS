import { describe, expect, it } from "vitest";
import { isWorkspaceDirectory, mentionDiskOf, parentWorkspaceDir } from "./workspaceMention";

describe("isWorkspaceDirectory", () => {
  it("uses is_dir on workspace_path items", () => {
    expect(isWorkspaceDirectory({ kind: "workspace_path", is_dir: true })).toBe(true);
    expect(isWorkspaceDirectory({ kind: "workspace_path", is_dir: false })).toBe(false);
    expect(isWorkspaceDirectory({ kind: "workspace_path" })).toBe(false);
    expect(isWorkspaceDirectory({ kind: "resource", is_dir: true })).toBe(false);
  });
});

describe("parentWorkspaceDir", () => {
  it("walks up until the workspace root", () => {
    expect(parentWorkspaceDir("/workspace/reports/out")).toBe("/workspace/reports");
    expect(parentWorkspaceDir("/workspace/reports")).toBeNull();
    expect(parentWorkspaceDir("/workspace")).toBeNull();
  });

  it("walks the cloud disk without treating a name like data as the root", () => {
    expect(mentionDiskOf("/data/inbox")).toBe("data");
    expect(mentionDiskOf("/database")).toBeNull();
    expect(parentWorkspaceDir("/data/inbox/a", "/data")).toBe("/data/inbox");
    expect(parentWorkspaceDir("/data/inbox", "/data")).toBeNull();
    expect(parentWorkspaceDir("/data/database", "/data")).toBeNull();
  });
});
