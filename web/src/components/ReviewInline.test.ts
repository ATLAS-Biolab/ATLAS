import { createApp, h, nextTick, reactive } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReviewInline from "@/components/ReviewInline.vue";
import type { ReviewMessageView } from "@/composables/useReviewSession";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

async function mount(
  view: ReviewMessageView,
  onStage?: (texts: string[]) => void,
  folded = false,
  hostClass?: string,
) {
  const state = reactive({ view, folded });
  root = document.createElement("div");
  if (hostClass) root.className = hostClass;
  document.body.appendChild(root);
  app = createApp({
    render: () => h(ReviewInline, {
      view: state.view,
      folded: state.folded,
      onStage,
    }),
  });
  app.mount(root);
  await nextTick();
  return { el: root, state };
}

describe("ReviewInline", () => {
  it("shows only the skeleton while the review is still reading", async () => {
    const { el } = await mount({
      querying: true,
      hint: "session_read",
      error: "",
      body: "I'll start by reading the anchor turn.",
      suggestions: [],
    });

    expect(el.querySelector("[data-state='running']")).toBeTruthy();
    expect(el.querySelector(".review-inline-kicker")?.textContent).toBe("审查");
    expect(el.querySelector(".review-inline-live")?.textContent).toContain("正在读回答记录");
    expect(el.textContent).not.toContain("I'll start by reading the anchor turn.");
    expect(el.querySelector(".review-step")).toBeNull();
    expect(el.querySelectorAll(".review-inline-skeleton span")).toHaveLength(3);
    expect(el.querySelector(".review-inline-body")).toBeNull();
  });

  it("folds an earlier result into one row and opens the full card", async () => {
    const { el } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "剂量单位在记录里不一致。",
      suggestions: [],
    }, undefined, true);

    const fold = el.querySelector("[data-testid='review-fold']") as HTMLButtonElement;
    expect(fold).toBeTruthy();
    expect(fold.textContent).toContain("审查结论");
    expect(el.querySelector(".review-inline-body")).toBeNull();
    fold.click();
    await nextTick();
    expect(el.querySelector(".review-inline-body")?.textContent).toContain("剂量单位");
    expect(el.querySelector("[data-testid='review-fold']")).toBeNull();

    const toggle = el.querySelector("[data-testid='review-fold-toggle']") as HTMLButtonElement;
    toggle.click();
    await nextTick();
    expect(el.querySelector(".review-inline-body")).toBeNull();
    expect(el.querySelector("[data-testid='review-fold']")).toBeTruthy();
  });

  it("scrolls the chat so an opened review is fully in view", async () => {
    const { el } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "剂量单位在记录里不一致。",
      suggestions: [],
    }, undefined, true, "chat-scroll");

    const scroller = el;
    const card = el.querySelector("[data-testid='review-inline']") as HTMLElement;
    scroller.getBoundingClientRect = () =>
      ({ top: 0, bottom: 400, left: 0, right: 320, width: 320, height: 400, x: 0, y: 0, toJSON() {} }) as DOMRect;
    card.getBoundingClientRect = () =>
      ({ top: 280, bottom: 760, left: 0, right: 320, width: 320, height: 480, x: 0, y: 280, toJSON() {} }) as DOMRect;
    Object.defineProperty(scroller, "scrollTop", { value: 120, writable: true });
    const scrollTo = vi.fn();
    scroller.scrollTo = scrollTo;

    (el.querySelector("[data-testid='review-fold']") as HTMLButtonElement).click();
    await nextTick();
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));

    // Card is taller than the pane, so the start lands just below the top.
    expect(scrollTo).toHaveBeenCalledWith({ top: 120 + (280 - 16), behavior: "smooth" });
  });

  it("lets the latest result be collapsed and opened again", async () => {
    const { el, state } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "剂量单位在记录里不一致。",
      suggestions: [],
    });

    expect(el.querySelector(".review-inline-body")?.textContent).toContain("剂量单位");
    const toggle = el.querySelector("[data-testid='review-fold-toggle']") as HTMLButtonElement;
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    toggle.click();
    await nextTick();
    expect(el.querySelector(".review-inline-body")).toBeNull();
    expect(el.querySelector("[data-testid='review-fold']")?.textContent).toContain("审查结论");

    (el.querySelector("[data-testid='review-fold']") as HTMLButtonElement).click();
    await nextTick();
    expect(el.querySelector(".review-inline-body")?.textContent).toContain("剂量单位");

    (el.querySelector("[data-testid='review-fold-toggle']") as HTMLButtonElement).click();
    await nextTick();
    state.view = { ...state.view, querying: true, body: "重新核对剂量。" };
    await nextTick();
    expect(el.querySelector("[data-testid='review-fold']")).toBeNull();
    expect(el.querySelector(".review-inline-stop")).toBeTruthy();
  });

  it("does not present an empty card as a conclusion", async () => {
    const { el } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "",
      suggestions: [],
    });

    expect(el.querySelector("[data-testid='review-inline']")).toBeNull();
    expect(el.textContent).not.toContain("审查结论");
  });

  it("switches between the write-up and suggestions, then stages the picked text", async () => {
    const onStage = vi.fn();
    const { el } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "剂量单位在记录里不一致。",
      suggestions: [
        { id: "s1", text: "核对 mg 与 μg", evidence: "原文写的是「10 mg」", sent: false },
        { id: "s3", text: "暴露量无来源", evidence: "", sent: false },
        { id: "s2", text: "补引用", evidence: "", sent: true },
      ],
    }, onStage);

    expect(el.querySelector(".review-inline-body")?.textContent).toContain("剂量单位");
    expect(el.textContent).not.toContain("核对 mg 与 μg");
    expect(el.querySelector(".review-send")).toBeNull();

    const suggestions = [...el.querySelectorAll("[role='tab']")].find((node) =>
      node.textContent?.includes("建议"),
    ) as HTMLButtonElement;
    expect(suggestions.querySelector(".review-switch-count")?.textContent).toBe("2");
    suggestions.click();
    await nextTick();

    expect(el.querySelector(".review-inline-body")).toBeNull();
    expect(el.querySelector(".review-inline-scroll .review-send")).toBeNull();
    expect(el.querySelector(".atlas-pill-switch")).toBeTruthy();
    expect(suggestions.getAttribute("aria-selected")).toBe("true");
    expect(el.textContent).toContain("核对 mg 与 μg");
    expect(el.textContent).toContain("原文写的是「10 mg」");
    expect(el.querySelector(".review-row.is-sent")?.textContent).toContain("已发送");

    // 依据默认折叠，点开后展开；不影响勾选。
    const basis = el.querySelector(".review-basis-toggle") as HTMLButtonElement;
    expect(el.querySelectorAll(".review-basis-toggle")).toHaveLength(1);
    expect(basis.getAttribute("aria-expanded")).toBe("false");
    basis.click();
    await nextTick();
    expect(basis.getAttribute("aria-expanded")).toBe("true");
    expect(el.querySelector(".review-basis")?.getAttribute("data-open")).toBe("true");

    // 只有影响结论的问题才会被列出，所以未发送的建议默认全部选中。
    const send = el.querySelector(".review-send") as HTMLButtonElement;
    expect(send.textContent).toContain("发送 2 条");
    expect(el.querySelectorAll(".review-row.is-picked")).toHaveLength(2);
    const second = el.querySelectorAll<HTMLInputElement>(".review-item-input")[1]!;
    second.click();
    await nextTick();
    expect(send.textContent).toContain("发送 1 条");
    send.click();
    expect(onStage).toHaveBeenCalledWith(["核对 mg 与 μg"]);

    el.querySelectorAll<HTMLInputElement>(".review-item-input")[0]!.click();
    await nextTick();
    expect(send.disabled).toBe(true);
  });

  it("shows only the write-up when the review found nothing", async () => {
    const { el } = await mount({
      querying: false,
      hint: "",
      error: "",
      body: "未发现影响结论的问题。",
      suggestions: [],
    });

    expect(el.querySelector(".review-inline-body")?.textContent).toContain("未发现");
    expect(el.querySelector("[role='tab']")).toBeNull();
    expect(el.querySelector(".review-send")).toBeNull();
  });
});
