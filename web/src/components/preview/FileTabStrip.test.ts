import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import FileTabStrip from "./FileTabStrip.vue";
import type { FileTabItem } from "@/lib/previewTabs";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

function mountStrip(items: FileTabItem[], activeId = items[0]?.id || "") {
  root = document.createElement("div");
  document.body.appendChild(root);
  const current = ref(activeId);
  const closed: string[] = [];
  let closedAll = 0;
  app = createApp({
    render: () =>
      h(FileTabStrip, {
        items,
        activeId: current.value,
        onActivate: (id: string) => {
          current.value = id;
        },
        onClose: (id: string) => {
          closed.push(id);
        },
        onCloseAll: () => {
          closedAll += 1;
        },
      }),
  });
  app.mount(root);
  return { current, closed, closedAll: () => closedAll };
}

describe("FileTabStrip", () => {
  it("activates a chip and closes it", async () => {
    const state = mountStrip([
      { id: "/workspace/a.md", title: "a.md", path: "/workspace/a.md", closable: true },
      { id: "/workspace/b.md", title: "b.md", path: "/workspace/b.md", closable: true },
    ]);
    const chips = root?.querySelectorAll<HTMLElement>(".file-tab");
    chips?.[1]?.click();
    await nextTick();
    expect(state.current.value).toBe("/workspace/b.md");

    root?.querySelectorAll<HTMLButtonElement>(".tab-close")[0]?.click();
    await nextTick();
    expect(state.closed).toEqual(["/workspace/a.md"]);
    expect(root?.querySelector(".file-tab-add")).toBeNull();
  });

  it("closes every file preview from the leading control", async () => {
    const state = mountStrip([
      { id: "/workspace/a.md", title: "a.md", path: "/workspace/a.md", closable: true },
      { id: "/workspace/b.md", title: "b.md", path: "/workspace/b.md", closable: true },
    ]);
    const bar = root?.querySelector(".file-tab-bar");
    const button = root?.querySelector<HTMLButtonElement>(".file-tab-close-all");
    expect(bar?.firstElementChild).toBe(button);
    expect(button?.getAttribute("aria-label")).toBeTruthy();
    button?.click();
    await nextTick();
    expect(state.closedAll()).toBe(1);
  });

  it("hides the close-all control when there are no file previews", () => {
    mountStrip([{ id: "chat", title: "对话", closable: false }]);
    expect(root?.querySelector(".file-tab-close-all")).toBeNull();
  });

  it("renders trailing #actions slot inside the single tab bar", () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(
          FileTabStrip,
          {
            items: [{ id: "chem-editor", title: "分子编辑器", closable: true }],
            activeId: "chem-editor",
          },
          {
            actions: () => h("button", { class: "slot-action-btn" }, "保存"),
          },
        ),
    });
    app.mount(root);
    expect(root.querySelector(".file-tab-actions .slot-action-btn")?.textContent).toBe("保存");
  });

  it("renders #leading slot directly to the left of the close-all control", () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(
          FileTabStrip,
          {
            items: [{ id: "/workspace/a.md", title: "a.md", path: "/workspace/a.md", closable: true }],
            activeId: "/workspace/a.md",
          },
          {
            leading: () => h("button", { class: "file-tab-leading-btn" }, "expand"),
          },
        ),
    });
    app.mount(root);
    const bar = root.querySelector(".file-tab-bar");
    const leading = root.querySelector(".file-tab-leading-btn");
    const closeAll = root.querySelector(".file-tab-close-all");
    expect(bar?.firstElementChild).toBe(leading);
    expect(leading?.nextElementSibling).toBe(closeAll);
  });
});
