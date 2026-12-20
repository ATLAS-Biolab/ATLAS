import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import ComposerInlineChip from "./ComposerInlineChip.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mount(props: InstanceType<typeof ComposerInlineChip>["$props"]): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(ComposerInlineChip, props, {
        icon: () => h("span", { class: "test-icon" }, "i"),
      }),
  });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("ComposerInlineChip", () => {
  it("shows the compact label and keeps the excerpt for hover", async () => {
    const el = mount({
      label: "note.md 视角：平台",
      preview: "视角：平台通用能力建设",
      previewTitle: "note.md",
      removable: true,
      removeLabel: "移除引用",
    });
    await nextTick();
    expect(el.querySelector(".inline-ref-label")?.textContent).toBe("note.md 视角：平台");
    expect(el.querySelector(".inline-ref")?.classList.contains("has-preview")).toBe(true);
    expect(el.querySelector(".inline-ref-x")?.getAttribute("aria-label")).toBe("移除引用");
    el.querySelector(".inline-ref")?.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
    await nextTick();
    const card = document.body.querySelector(".inline-ref-preview");
    expect(card?.querySelector(".inline-ref-preview-head")?.textContent).toContain("note.md");
    expect(card?.querySelector(".inline-ref-preview-body")?.textContent).toBe(
      "视角：平台通用能力建设",
    );
  });

  it("omits the hover card and remove control when not quoted", async () => {
    const el = mount({ label: "@sales-db" });
    await nextTick();
    expect(el.querySelector(".inline-ref-preview")).toBeNull();
    expect(el.querySelector(".inline-ref-x")).toBeNull();
  });

  it("marks sent chips for the glass tone on a dark bubble", async () => {
    const el = mount({ label: "@visualizer-design-guide", tone: "on-dark" });
    await nextTick();
    expect(el.querySelector(".inline-ref")?.classList.contains("on-dark")).toBe(true);
  });
});
