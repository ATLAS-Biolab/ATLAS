import { describe, expect, it } from "vitest";
import {
  WORKSPACE_DRAWER_MS,
  useWorkspaceDrawer,
  workspaceDrawerDuration,
  workspaceDrawerStyle,
  workspacePreviewBounds,
} from "./useWorkspaceDrawer";

describe("useWorkspaceDrawer", () => {
  it("opens and treats present as open or leaving", () => {
    const drawer = useWorkspaceDrawer();
    expect(drawer.present.value).toBe(false);

    drawer.openDrawer();
    expect(drawer.open.value).toBe(true);
    expect(drawer.leaving.value).toBe(false);
    expect(drawer.present.value).toBe(true);
  });

  it("keeps present true while closing so leave animation can finish", () => {
    const drawer = useWorkspaceDrawer();
    drawer.openDrawer();
    expect(drawer.closeDrawer()).toBe("closing");
    expect(drawer.open.value).toBe(false);
    expect(drawer.leaving.value).toBe(true);
    expect(drawer.present.value).toBe(true);

    drawer.afterLeave();
    expect(drawer.leaving.value).toBe(false);
    expect(drawer.present.value).toBe(false);
  });

  it("reopening during leave cancels the leaving flag", () => {
    const drawer = useWorkspaceDrawer();
    drawer.openDrawer();
    drawer.closeDrawer();
    drawer.openDrawer();
    expect(drawer.open.value).toBe(true);
    expect(drawer.leaving.value).toBe(false);
  });

  it("close on an already closed drawer is a no-op", () => {
    const drawer = useWorkspaceDrawer();
    expect(drawer.closeDrawer()).toBe("closed");
    expect(drawer.leaving.value).toBe(false);
  });
});

describe("workspaceDrawerStyle", () => {
  it("omits width vars when the pane is expanded or full-bleed", () => {
    expect(
      workspaceDrawerStyle(820, 420, { fullBleed: true, expanded: false }),
    ).toBeUndefined();
    expect(
      workspaceDrawerStyle(820, 420, { fullBleed: false, expanded: true }),
    ).toBeUndefined();
  });

  it("sets clip width vars for the split drawer", () => {
    expect(workspaceDrawerStyle(640, 420, { fullBleed: false, expanded: false })).toEqual({
      "--ws-drawer-w": "640px",
      "--ws-chat-min": "420px",
    });
  });
});

describe("workspacePreviewBounds", () => {
  it("caps preview so chat keeps its minimum width", () => {
    expect(
      workspacePreviewBounds(1200, { chatMin: 420, previewMin: 400, fullBleed: false }),
    ).toEqual({ min: 400, max: 780 });
  });

  it("shrinks preview min instead of invading chat when the pane is tight", () => {
    expect(
      workspacePreviewBounds(700, { chatMin: 420, previewMin: 400, fullBleed: false }),
    ).toEqual({ min: 280, max: 280 });
  });

  it("fills the pane in full-bleed mode", () => {
    expect(
      workspacePreviewBounds(390, { chatMin: 420, previewMin: 320, fullBleed: true }),
    ).toEqual({ min: 390, max: 390 });
  });
});

describe("workspaceDrawerDuration", () => {
  it("uses the shared duration when motion is allowed", () => {
    expect(WORKSPACE_DRAWER_MS).toBe(720);
    expect(workspaceDrawerDuration()).toBe(720);
  });
});
