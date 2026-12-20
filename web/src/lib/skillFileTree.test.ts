import { describe, expect, it } from "vitest";
import {
  ancestorFolderPaths,
  buildSkillFileTree,
  filterSkillFileTree,
  flattenVisibleSkillTree,
} from "./skillFileTree";

describe("skillFileTree", () => {
  const sample = [
    { path: "references/examples/intro/pipeline.md", size: 1200 },
    { path: "references/guide.md", size: 800 },
    { path: "scripts/run.py", size: 420 },
    { path: "README.md", size: 200 },
  ];

  it("nests multi-level directories and collapses by default", () => {
    const tree = buildSkillFileTree(sample, new Set(["references/examples/intro/pipeline.md"]));
    expect(tree.map((n) => `${n.kind}:${n.name}`)).toEqual([
      "dir:references",
      "dir:scripts",
      "file:README.md",
    ]);
    expect(tree[0].fileCount).toBe(2);
    expect(tree[0].hasFlag).toBe(true);
    expect(tree[1].hasFlag).toBe(false);

    // Collapsed by default: only top-level entries are visible.
    const collapsed = flattenVisibleSkillTree(tree, new Set());
    expect(collapsed.map((r) => r.path)).toEqual(["references", "scripts", "README.md"]);

    // Expanding ancestor paths reveals only the target branch.
    const ancestors = ancestorFolderPaths("references/examples/intro/pipeline.md");
    expect(ancestors).toEqual([
      "references",
      "references/examples",
      "references/examples/intro",
    ]);
    const revealed = flattenVisibleSkillTree(tree, new Set(ancestors));
    expect(revealed.map((r) => `${r.depth}:${r.path}`)).toEqual([
      "0:references",
      "1:references/examples",
      "2:references/examples/intro",
      "3:references/examples/intro/pipeline.md",
      "1:references/guide.md",
      "0:scripts",
      "0:README.md",
    ]);
  });

  it("filters tree and preserves matching branches", () => {
    const tree = buildSkillFileTree(sample);
    const filtered = filterSkillFileTree(tree, "pipeline");
    const rows = flattenVisibleSkillTree(filtered, new Set(), true);
    expect(rows.map((r) => r.path)).toEqual([
      "references",
      "references/examples",
      "references/examples/intro",
      "references/examples/intro/pipeline.md",
    ]);
  });
});
