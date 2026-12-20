import { describe, expect, it } from "vitest";
import {
  fileBasename,
  filePathParts,
  previewTabId,
  rewriteMovedPath,
  samePreviewPath,
} from "./previewTabs";

describe("previewTabs helpers", () => {
  it("builds ids and splits path display parts", () => {
    expect(previewTabId("/workspace/out/report.md")).toBe("preview:/workspace/out/report.md");
    expect(fileBasename("/workspace/out/report.md")).toBe("report.md");
    expect(filePathParts("/workspace/out/report.md")).toEqual({
      directory: "/workspace/out/",
      name: "report.md",
    });
    expect(filePathParts("report.md")).toEqual({ directory: "", name: "report.md" });
  });

  it("rewrites a moved file and everything inside a moved folder", () => {
    expect(rewriteMovedPath("/data/马.png", "/data/马.png", "/data/inbox/马.png")).toBe(
      "/data/inbox/马.png",
    );
    expect(rewriteMovedPath("/data/box/a.txt", "/data/box", "/data/inbox/box")).toBe(
      "/data/inbox/box/a.txt",
    );
    expect(rewriteMovedPath("/workspace/other.txt", "/data/box", "/data/inbox/box")).toBe(
      "/workspace/other.txt",
    );
  });

  it("treats equivalent workspace paths as the same tab", () => {
    expect(samePreviewPath("/workspace/a.md", "a.md")).toBe(true);
    expect(samePreviewPath("/workspace/a.md", "/workspace/b.md")).toBe(false);
  });
});
