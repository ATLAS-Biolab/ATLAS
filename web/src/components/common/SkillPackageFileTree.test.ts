import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import SkillPackageFileTree from "./SkillPackageFileTree.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("SkillPackageFileTree", () => {
  it("starts collapsed and expands folders on click", async () => {
    const onSelect = vi.fn();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(SkillPackageFileTree, {
          files: [
            { path: "references/examples/pipeline.md", size: 512 },
            { path: "scripts/run.py", size: 128 },
          ],
          onSelect,
        }),
    });
    app.mount(root);
    await nextTick();

    const initialRows = [...root.querySelectorAll('[role="treeitem"]')].map((el) =>
      (el.textContent || "").trim(),
    );
    expect(initialRows.length).toBe(2);
    expect(initialRows[0]).toContain("references");
    expect(initialRows[1]).toContain("scripts");

    // Click `scripts` folder to expand it and select `run.py`.
    (root.querySelectorAll('[role="treeitem"]')[1] as HTMLButtonElement).click();
    await nextTick();
    const afterExpand = [...root.querySelectorAll('[role="treeitem"]')];
    expect(afterExpand.length).toBe(3);
    (afterExpand[2] as HTMLButtonElement).click();
    expect(onSelect).toHaveBeenCalledWith("scripts/run.py");
  });
});
