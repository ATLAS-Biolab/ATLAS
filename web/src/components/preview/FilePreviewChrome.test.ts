import { createApp, defineComponent, h } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import { registerComposerInsert } from "@/composables/useComposerInsert";
import { t } from "@/i18n";
import FilePreviewChrome from "./FilePreviewChrome.vue";
import PutOnCanvasButton from "./PutOnCanvasButton.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("FilePreviewChrome", () => {
  it("shows the file name without a change banner", () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(FilePreviewChrome, {
          path: "/workspace/out/timp1-target-assessment.md",
        }),
    });
    app.mount(root);

    expect(root.querySelector(".changed")).toBeNull();
    expect(root.querySelector(".path-dir")?.textContent).toBe(`${t("files.myWorkspace")}/out/`);
    expect(root.querySelector(".path-name")?.textContent).toBe("timp1-target-assessment.md");
    expect(root.querySelector(".path")?.getAttribute("title")).toBe(
      `${t("files.myWorkspace")}/out/timp1-target-assessment.md`,
    );
    expect(root.querySelector(".kind")).toBeNull();
  });

  it("places put-on-canvas after the dropdown button with an edit icon for an image", () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    const Host = defineComponent({
      setup() {
        registerComposerInsert(() => undefined);
        return () =>
          h(
            FilePreviewChrome,
            { path: "shots/panel.png" },
            {
              default: () => [
                h("button", { class: "icon-btn", "data-file-menu": "" }, "files"),
                h(PutOnCanvasButton, { path: "shots/panel.png", buttonClass: "icon-btn sm ghost" }),
                h("button", { class: "icon-btn" }, "download"),
              ],
            },
          );
      },
    });
    app = createApp(Host);
    app.mount(root);

    const row = root.querySelector(".path-row");
    const names = [...(row?.children || [])].map((node) => {
      if (node.hasAttribute("data-file-menu")) return "chevron";
      if (node.classList.contains("image-to-canvas")) return "canvas";
      if (node.classList.contains("icon-btn")) return "tool";
      return "path";
    });
    const btn = root.querySelector(".image-to-canvas");
    expect(btn?.getAttribute("title")).toBe(t("preview.canvas.put"));
    expect(btn?.getAttribute("aria-label")).toBe(t("preview.canvas.put"));
    expect(btn?.textContent?.trim()).toBe("");
    expect(btn?.querySelector("svg")).toBeTruthy();
    expect(names).toEqual(["path", "chevron", "canvas", "tool"]);
  });
});
