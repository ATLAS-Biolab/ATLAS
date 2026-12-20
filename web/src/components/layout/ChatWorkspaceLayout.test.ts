import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import ChatWorkspaceLayout from "./ChatWorkspaceLayout.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  localStorage.clear();
});

describe("ChatWorkspaceLayout", () => {
  it("hides .tree-resize when the file tree collapses and restores it via expandTree", async () => {
    Object.defineProperty(window, "innerWidth", { value: 1440, configurable: true });
    localStorage.setItem("atlas.assistant.previewWidth.v2", "820");
    localStorage.setItem("atlas.assistant.treeWidth.v1", "200");

    root = document.createElement("div");
    document.body.appendChild(root);

    let lastCompact = false;

    app = createApp({
      render: () =>
        h(
          ChatWorkspaceLayout,
          { open: true, expanded: false, previewEmpty: false },
          {
            bar: () => h("div"),
            chat: () => h("div"),
            head: () => h("div"),
            tree: () => h("div", { class: "mock-tree" }),
            preview: (slotProps: {
              treeCompact: boolean;
              expandTree: () => void;
            }) => {
              lastCompact = slotProps.treeCompact;
              return h("div", { class: "mock-preview" }, [
                slotProps.treeCompact
                  ? h("button", { class: "mock-expand-btn", onClick: slotProps.expandTree }, "expand")
                  : null,
              ]);
            },
          },
        ),
    });
    app.mount(root);
    await nextTick();

    // Expanded tree by default: both .ws-tree and .tree-resize exist
    expect(lastCompact).toBe(false);
    expect(root.querySelector(".ws-tree")).not.toBeNull();
    expect(root.querySelector(".tree-resize")).not.toBeNull();

    // Drag tree divider left below collapse threshold (132px)
    const divider = root.querySelector<HTMLButtonElement>(".tree-resize")!;
    divider.dispatchEvent(new PointerEvent("pointerdown", { clientX: 200, bubbles: true }));
    window.dispatchEvent(new PointerEvent("pointermove", { clientX: 80, bubbles: true }));
    window.dispatchEvent(new PointerEvent("pointerup", { clientX: 80, bubbles: true }));
    await nextTick();

    // Tree and resize border are both gone when collapsed
    expect(lastCompact).toBe(true);
    expect(root.querySelector(".ws-tree")).toBeNull();
    expect(root.querySelector(".tree-resize")).toBeNull();

    // Clicking the expand-tree control restores both tree and divider
    root.querySelector<HTMLButtonElement>(".mock-expand-btn")?.click();
    await nextTick();
    expect(lastCompact).toBe(false);
    expect(root.querySelector(".ws-tree")).not.toBeNull();
    expect(root.querySelector(".tree-resize")).not.toBeNull();
  });
});
