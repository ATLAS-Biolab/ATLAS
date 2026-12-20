import { createApp, h, nextTick, ref } from "vue";
import { createPinia } from "pinia";
import { afterEach, describe, expect, it } from "vitest";
import MarkdownMessage from "./MarkdownMessage.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

function mountMarkdown(vnode: ReturnType<typeof h>): HTMLElement {
  const el = document.createElement("div");
  document.body.appendChild(el);
  root = el;
  app = createApp({ render: () => vnode });
  app.use(createPinia());
  app.mount(el);
  return el;
}

describe("MarkdownMessage file chips", () => {
  it("emits open-file when a file chip is clicked", async () => {
    const opened: Array<{ path: string; line?: number; isDir?: boolean }> = [];
    const el = mountMarkdown(
      h(MarkdownMessage, {
        content: "相关处理在 `/workspace/src/transform.ts:374`。",
        onOpenFile: (payload: { path: string; line?: number; isDir?: boolean }) =>
          opened.push(payload),
      }),
    );
    await nextTick();
    const chip = el.querySelector<HTMLButtonElement>(".file-chip");
    expect(chip).not.toBeNull();
    expect(chip?.querySelector(".file-chip-icon")).toBeNull();
    chip?.click();
    expect(opened).toEqual([{ path: "/workspace/src/transform.ts", line: 374, isDir: false }]);
  });

  it("does not emit open-file when interactive=false", async () => {
    const opened: Array<{ path: string }> = [];
    const el = mountMarkdown(
      h(MarkdownMessage, {
        content: "相关处理在 `/workspace/src/transform.ts:374`。",
        interactive: false,
        onOpenFile: (payload: { path: string }) => opened.push(payload),
      }),
    );
    await nextTick();
    expect(el.querySelector(".file-chip")).toBeNull();
    expect(el.querySelector(".md-static")).not.toBeNull();
    expect(opened).toEqual([]);
  });

  it("does not turn directory paths into clickable chips", async () => {
    const opened: Array<{ path: string; isDir?: boolean }> = [];
    const el = mountMarkdown(
      h(MarkdownMessage, {
        content: "存放在 `/workspace/figures` 与 `/workspace/.fonts`",
        onOpenFile: (payload: { path: string; isDir?: boolean }) => opened.push(payload),
      }),
    );
    await nextTick();
    expect(el.querySelector(".file-chip")).toBeNull();
    expect(el.textContent).toContain("/workspace/figures");
    expect(el.textContent).toContain("/workspace/.fonts");
    expect(opened).toEqual([]);
  });

  it("defers streaming markdown re-renders while document is hidden and flushes once on resume", async () => {
    let hidden = false;
    const origHidden = Object.getOwnPropertyDescriptor(Document.prototype, "hidden");
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => hidden,
    });
    try {
      const content = ref("初始段落");
      const el = document.createElement("div");
      document.body.appendChild(el);
      root = el;
      app = createApp({ render: () => h(MarkdownMessage, { content: content.value }) });
      app.use(createPinia());
      app.mount(el);
      await nextTick();
      expect(el.textContent).toContain("初始段落");

      // Switch tab to background and stream 100 chunks.
      hidden = true;
      for (let i = 1; i <= 100; i += 1) {
        content.value = `初始段落\n\n第 ${i} 段更新`;
        await nextTick();
      }
      // Still showing pre-background DOM (skipped 100 full re-parses while hidden).
      expect(el.textContent).not.toContain("第 100 段更新");

      // Return tab to foreground: single flush renders the final content immediately.
      hidden = false;
      document.dispatchEvent(new Event("visibilitychange"));
      await nextTick();
      expect(el.textContent).toContain("第 100 段更新");
    } finally {
      if (origHidden) Object.defineProperty(Document.prototype, "hidden", origHidden);
    }
  });
});
