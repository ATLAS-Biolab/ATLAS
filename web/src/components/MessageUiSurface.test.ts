import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import MessageUiSurface from "./MessageUiSurface.vue";
import { registerAllExtensions } from "@/extensions/bootstrap";
import type { UiBlock } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mountSurface(block: UiBlock, extra: Record<string, unknown> = {}): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(MessageUiSurface, { block, ...extra }) });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("MessageUiSurface", () => {
  it("routes feedback.form directly to ChatUiFeedbackForm synchronously", async () => {
    const feedback: string[] = [];
    const el = mountSurface(
      {
        kind: "feedback.form",
        payload: {
          prompt: "确认参数",
          questions: [{ label: "模式", type: "single_select", options: ["快速"], default: "快速" }],
        },
      },
      { variant: "dock", onFeedback: (v: string) => feedback.push(v) },
    );
    await nextTick();
    expect(el.querySelector(".ui-block.interactive.dock.feedback.form")).not.toBeNull();
    (el.querySelector(".form-submit") as HTMLButtonElement).click();
    expect(feedback).toEqual(["模式: 快速"]);
  });

  it("routes molecule directly to pharma extension without ChatUiBlock wrapper", async () => {
    registerAllExtensions();
    const el = mountSurface({
      kind: "molecule",
      title: "2D structure",
      payload: {
        smiles: "c1ccccc1",
        svg: "<svg xmlns='http://www.w3.org/2000/svg'><rect width='10' height='10'/></svg>",
      },
    });
    await vi.waitFor(() => {
      expect(el.querySelector(".molecule .svg svg")).not.toBeNull();
    });
    expect(el.querySelector(".ui-surface--frameless.kind-molecule")).not.toBeNull();
    expect(el.querySelector(".smiles")?.textContent).toBe("c1ccccc1");
  });

  it("renders info callout synchronously and falls back to outer block.title", async () => {
    const el = mountSurface({
      kind: "info",
      title: "Quota Alert",
      payload: { level: "warning", body: "Historical prompt" },
    });
    await nextTick();
    expect(el.querySelector(".info-callout.level-warning strong")?.textContent).toBe("Quota Alert");
    expect(el.querySelector(".info-callout.level-warning p")?.textContent).toBe("Historical prompt");
  });

  it("renders legacy feedback.plan_confirm read-only via Markdown fallback", async () => {
    const el = mountSurface({
      kind: "feedback.plan_confirm",
      payload: { plan_markdown: "### 历史计划\n\n- 步骤 1" },
    });
    await vi.waitFor(() => {
      expect(el.querySelector(".markdown-body")?.textContent).toContain("历史计划");
    });
    expect(el.querySelector(".markdown-body")?.textContent).toContain("步骤 1");
    expect(el.querySelector("pre")).toBeNull();
  });

  it("lazily renders legacy persisted chat_ui blocks via ChatUiBlock fallback", async () => {
    const el = mountSurface({
      kind: "table",
      title: "Historical Results",
      payload: {
        columns: ["Compound", "IC50"],
        rows: [{ Compound: "A-1", IC50: "12 nM" }],
      },
    });
    await vi.waitFor(() => {
      expect(el.querySelector("table td")?.textContent).toBe("A-1");
    });
    expect(el.querySelector(".ui-title")?.textContent).toBe("Historical Results");
  });
});
