import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import WorkspaceUploadSplitButton from "./WorkspaceUploadSplitButton.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

async function flush() {
  for (let i = 0; i < 4; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

describe("WorkspaceUploadSplitButton", () => {
  beforeEach(() => {
    setLocalePreference("zh-CN");
  });

  afterEach(() => {
    app?.unmount();
    host?.remove();
    document.body.querySelectorAll(".ws-split-menu").forEach((el) => el.remove());
    app = null;
    host = null;
    __resetLocaleForTests();
  });

  function mount(handlers: { onUpload?: () => void; onCreateFolder?: () => void } = {}) {
    host = document.createElement("div");
    document.body.appendChild(host);
    app = createApp({
      render: () =>
        h(WorkspaceUploadSplitButton, {
          onUpload: handlers.onUpload,
          onCreateFolder: handlers.onCreateFolder,
        }),
    });
    app.mount(host);
  }

  it("emits upload directly when clicking the primary button", async () => {
    const onUpload = vi.fn();
    mount({ onUpload });
    await flush();

    (host?.querySelector(".ws-split-main") as HTMLButtonElement).click();
    await flush();

    expect(onUpload).toHaveBeenCalledTimes(1);
    expect(document.body.querySelector(".ws-split-menu")).toBeNull();
  });

  it("opens dropdown menu via caret and dispatches upload or create-folder", async () => {
    const onUpload = vi.fn();
    const onCreateFolder = vi.fn();
    mount({ onUpload, onCreateFolder });
    await flush();

    const caret = host?.querySelector(".ws-split-caret") as HTMLButtonElement;
    caret.click();
    await flush();

    const menu = document.body.querySelector(".ws-split-menu");
    expect(menu).not.toBeNull();
    const items = [...(menu?.querySelectorAll('[role="menuitem"]') ?? [])] as HTMLButtonElement[];
    expect(items.map((el) => el.textContent?.trim())).toEqual(["上传文件", "创建文件夹"]);

    items[1].click();
    await flush();
    expect(onCreateFolder).toHaveBeenCalledTimes(1);
    expect(document.body.querySelector(".ws-split-menu")).toBeNull();

    caret.click();
    await flush();
    const uploadItem = document.body.querySelectorAll(
      '.ws-split-menu [role="menuitem"]',
    )[0] as HTMLButtonElement;
    uploadItem.click();
    await flush();
    expect(onUpload).toHaveBeenCalledTimes(1);
    expect(document.body.querySelector(".ws-split-menu")).toBeNull();
  });

  it("closes dropdown on Escape key or outside pointerdown", async () => {
    mount();
    await flush();

    const caret = host?.querySelector(".ws-split-caret") as HTMLButtonElement;
    caret.click();
    await flush();
    expect(document.body.querySelector(".ws-split-menu")).not.toBeNull();

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flush();
    expect(document.body.querySelector(".ws-split-menu")).toBeNull();

    caret.click();
    await flush();
    expect(document.body.querySelector(".ws-split-menu")).not.toBeNull();

    document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    await flush();
    expect(document.body.querySelector(".ws-split-menu")).toBeNull();
  });
});
