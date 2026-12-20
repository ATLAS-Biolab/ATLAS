import { nextTick } from "vue";
import { beforeEach, describe, expect, it, vi } from "vitest";

describe("useWorkspaceLayout", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.resetModules();
  });

  it("clamps and persists rail widths and visibility", async () => {
    const { useWorkspaceLayout } = await import("./useWorkspaceLayout");
    const layout = useWorkspaceLayout();
    layout.setLeftWidth(999);
    layout.setRightWidth(10);
    expect(layout.leftWidth.value).toBe(520);
    expect(layout.rightWidth.value).toBe(280);

    layout.setRightWidth(999);
    layout.rightRailVisible.value = false;
    expect(layout.rightWidth.value).toBe(820);
    await nextTick();

    const stored = JSON.parse(localStorage.getItem("atlas.workspace.layout.v1") || "{}");
    expect(stored.leftWidth).toBe(520);
    expect(stored.rightWidth).toBe(820);
    expect(stored.rightRailVisible).toBe(false);
  });

  it("clamps and persists bench left split", async () => {
    const { useWorkspaceLayout } = await import("./useWorkspaceLayout");
    const layout = useWorkspaceLayout();
    layout.setLeftSplitRatio(0.99);
    expect(layout.leftSplitRatio.value).toBe(0.85);
    layout.setLeftSplitRatio(0.01);
    expect(layout.leftSplitRatio.value).toBe(0.15);
    layout.setLeftSplitRatio(0.6);
    await nextTick();

    const stored = JSON.parse(localStorage.getItem("atlas.workspace.layout.v1") || "{}");
    expect(stored.leftSplitRatio).toBe(0.6);
  });
});
