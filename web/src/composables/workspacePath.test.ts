import { describe, expect, it } from "vitest";
import {
  isVisibleWorkspaceName,
  normalizeWorkspacePath,
  placeInSharedDir,
  placeInWorkspaceDir,
  sharedPublishTarget,
  shouldFetchDirForReveal,
  staticDirEntries,
  toWorkspacePath,
  validateFolderName,
  virtualRootOf,
  workspaceCopyTarget,
  workspaceParentDir,
} from "@/composables/workspacePath";

describe("isVisibleWorkspaceName", () => {
  it("hides sandbox and system dot entries", () => {
    for (const name of [".home", ".venvs", ".gitkeep", ".memory"]) {
      expect(isVisibleWorkspaceName(name)).toBe(false);
    }
    expect(isVisibleWorkspaceName("target-heat-2026")).toBe(true);
    expect(isVisibleWorkspaceName("report.v2.md")).toBe(true);
  });
});

describe("validateFolderName", () => {
  it("rejects empty, path separators, dot segments, hidden names, and duplicates", () => {
    expect(validateFolderName("   ")).toBe("empty");
    expect(validateFolderName(".")).toBe("invalid");
    expect(validateFolderName("..")).toBe("invalid");
    expect(validateFolderName("a/b")).toBe("invalid");
    expect(validateFolderName("a\\b")).toBe("invalid");
    expect(validateFolderName(".memory")).toBe("hidden");
    expect(validateFolderName("data", ["data", "notes"])).toBe("exists");
    expect(validateFolderName("  raw_data  ", ["data"])).toBeNull();
  });
});

describe("staticDirEntries", () => {
  const files = ["report.md", "figs/b.png", "figs/a.png", "/workspace/data/raw/x.csv", "a.txt"];

  it("lists direct children with folders first", () => {
    expect(staticDirEntries(files, "/workspace")).toEqual([
      { name: "data", path: "/workspace/data", is_dir: true },
      { name: "figs", path: "/workspace/figs", is_dir: true },
      { name: "a.txt", path: "/workspace/a.txt", is_dir: false },
      { name: "report.md", path: "/workspace/report.md", is_dir: false },
    ]);
  });

  it("descends into nested folders", () => {
    expect(staticDirEntries(files, "/workspace/figs").map((e) => e.path)).toEqual([
      "/workspace/figs/a.png",
      "/workspace/figs/b.png",
    ]);
    expect(staticDirEntries(files, "/workspace/data")).toEqual([
      { name: "raw", path: "/workspace/data/raw", is_dir: true },
    ]);
  });
});

describe("toWorkspacePath", () => {
  it("keeps virtual workspace paths", () => {
    expect(toWorkspacePath("/workspace/readme.md")).toBe("/workspace/readme.md");
  });

  it("maps session worktree absolute paths", () => {
    const abs =
      "/data/workspace/users/u1/sessions/web_abc/.atlas/team_runs/run1/worktrees/worker";
    expect(toWorkspacePath(abs, { sessionId: "web_abc" })).toBe(
      "/workspace/.atlas/team_runs/run1/worktrees/worker",
    );
  });

  it("maps project absolute paths", () => {
    const abs = "/data/workspace/projects/proj_1/artifacts/report.md";
    expect(toWorkspacePath(abs, { projectId: "proj_1" })).toBe("/workspace/artifacts/report.md");
  });
});

describe("workspaceParentDir", () => {
  it("returns the folder that should list a nested file", () => {
    expect(workspaceParentDir("/workspace/p2y14_ibd/antagonist_potency.png")).toBe(
      "/workspace/p2y14_ibd",
    );
  });

  it("stays at workspace root for a top-level file", () => {
    expect(workspaceParentDir("/workspace/readme.md")).toBe("/workspace");
  });
});

describe("shouldFetchDirForReveal", () => {
  it("skips refetch when the tree is already on that folder", () => {
    expect(
      shouldFetchDirForReveal({
        parentDir: "/workspace/p2y14_ibd",
        currentDir: "/workspace/p2y14_ibd",
        hasEntries: true,
      }),
    ).toBe(false);
  });

  it("fetches when jumping from another folder", () => {
    expect(
      shouldFetchDirForReveal({
        parentDir: "/workspace/p2y14_ibd",
        currentDir: "/workspace",
        hasEntries: true,
      }),
    ).toBe(true);
  });

  it("fetches when the current list is empty", () => {
    expect(
      shouldFetchDirForReveal({
        parentDir: "/workspace/p2y14_ibd",
        currentDir: "/workspace/p2y14_ibd",
        hasEntries: false,
      }),
    ).toBe(true);
  });

  it("does not start a second list while one is in flight", () => {
    expect(
      shouldFetchDirForReveal({
        parentDir: "/workspace/p2y14_ibd",
        currentDir: "/workspace/p2y14_ibd",
        hasEntries: false,
        listingInFlight: true,
      }),
    ).toBe(false);
  });
});

describe("sharedPublishTarget", () => {
  it("keeps a bare filename at the shared area root", () => {
    expect(sharedPublishTarget("LICENSE")).toBe("/shared/LICENSE");
    expect(sharedPublishTarget("/shared/LICENSE")).toBe("/shared/LICENSE");
    expect(sharedPublishTarget("shared/LICENSE")).toBe("/shared/LICENSE");
  });

  it("treats any other prefix as a folder inside the shared area", () => {
    expect(sharedPublishTarget("sh/LICENSE")).toBe("/shared/sh/LICENSE");
    expect(sharedPublishTarget("/shared")).toBe("");
    expect(sharedPublishTarget("../x")).toBe("");
  });

  it("keeps the file name when the destination folder changes", () => {
    expect(placeInSharedDir("main.py", "/shared")).toBe("main.py");
    expect(placeInSharedDir("docs/main.py", "/shared/reports")).toBe("reports/main.py");
    expect(placeInSharedDir("main.py", "/shared/a/b")).toBe("a/b/main.py");
  });
});

describe("normalizeWorkspacePath", () => {
  it("maps host worktree paths into /workspace virtual paths", () => {
    const abs =
      "/home/alice/Projects/atlas/data/workspace/users/user_x/sessions/web_abc/.atlas/team_runs/teamrun_1/worktrees/hypothesis_generator";
    expect(normalizeWorkspacePath(abs)).toBe(
      "/workspace/.atlas/team_runs/teamrun_1/worktrees/hypothesis_generator",
    );
  });

  it("maps member disks to /workspace and the project shared area to /shared", () => {
    const member = "/data/workspace/projects/p1/members/u1/instances/mem_a/workspace/data/a.csv";
    const shared = "/data/workspace/projects/p1/shared/workspace/report.md";
    expect(normalizeWorkspacePath(member)).toBe("/workspace/data/a.csv");
    expect(normalizeWorkspacePath(shared)).toBe("/shared/report.md");
    expect(toWorkspacePath(member, { projectId: "p1" })).toBe("/workspace/data/a.csv");
    expect(toWorkspacePath(shared, { projectId: "p1" })).toBe("/shared/report.md");
  });

  it("keeps /shared virtual paths and roots their parent dir at /shared", () => {
    expect(normalizeWorkspacePath("/shared/a/b.md")).toBe("/shared/a/b.md");
    expect(workspaceParentDir("/shared/a/b.md")).toBe("/shared/a");
    expect(workspaceParentDir("/shared/b.md")).toBe("/shared");
    expect(virtualRootOf("/shared")).toBe("/shared");
    expect(virtualRootOf("/sharedx/a")).toBeNull();
  });

  it("keeps /data virtual and maps the account disk off a host path", () => {
    expect(normalizeWorkspacePath("/data/a.csv")).toBe("/data/a.csv");
    expect(virtualRootOf("/data/a.csv")).toBe("/data");
    expect(workspaceParentDir("/data/a/b.csv")).toBe("/data/a");
    const host = "/data/workspace/users/u1/data/a.csv";
    expect(normalizeWorkspacePath(host)).toBe("/data/a.csv");
    expect(toWorkspacePath(host)).toBe("/data/a.csv");
    expect(virtualRootOf("/data/workspace/projects/p1/members/u1/x")).toBeNull();
    expect(virtualRootOf("/data/projects/readme.md")).toBe("/data");
    expect(normalizeWorkspacePath("/data/projects/readme.md")).toBe("/data/projects/readme.md");
    expect(virtualRootOf("/data/users/notes.md")).toBe("/data");
    expect(workspaceParentDir("/data/notes.md")).toBe("/data");
    expect(workspaceParentDir("/data/users/notes.md")).toBe("/data/users");
    expect(toWorkspacePath("/data/users/alice/notes.md")).toBe("/data/users/alice/notes.md");
  });

  it("keeps cloud folders that look like the storage layout", () => {
    expect(normalizeWorkspacePath("/data/users/alice/data/file.csv")).toBe(
      "/data/users/alice/data/file.csv",
    );
    expect(normalizeWorkspacePath("/data/users/alice/sessions/s1/notes.md")).toBe(
      "/data/users/alice/sessions/s1/notes.md",
    );
    expect(normalizeWorkspacePath("/data/projects/p1/members/readme.md")).toBe(
      "/data/projects/p1/members/readme.md",
    );
    expect(virtualRootOf("/data/users/alice/sessions/s1/notes.md")).toBe("/data");
    expect(workspaceParentDir("/data/users/alice/sessions/s1/notes.md")).toBe(
      "/data/users/alice/sessions/s1",
    );
    expect(toWorkspacePath("/data/users/alice/data/file.csv")).toBe(
      "/data/users/alice/data/file.csv",
    );
  });
});

describe("workspaceCopyTarget and placeInWorkspaceDir", () => {
  it("normalizes user input under /workspace and rejects escapes", () => {
    expect(workspaceCopyTarget("report.md")).toBe("/workspace/report.md");
    expect(workspaceCopyTarget("/workspace/sub/report.md")).toBe("/workspace/sub/report.md");
    expect(workspaceCopyTarget("workspace/sub/report.md")).toBe("/workspace/sub/report.md");
    expect(workspaceCopyTarget("../secret.txt")).toBe("");
    expect(workspaceCopyTarget("")).toBe("");
  });

  it("replaces the destination folder while preserving the file name", () => {
    expect(placeInWorkspaceDir("old/report.md", "/workspace/imports")).toBe("imports/report.md");
    expect(placeInWorkspaceDir("old/report.md", "/workspace")).toBe("report.md");
  });
});
