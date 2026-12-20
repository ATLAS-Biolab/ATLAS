import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import ReviewAsk from "@/components/ReviewAsk.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

async function mount(handlers: {
  onDirect?: () => void;
  onSubmit?: (focus: string) => void;
  onClose?: () => void;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(ReviewAsk, handlers) });
  app.mount(root);
  await nextTick();
  return root;
}

function item(el: HTMLElement, label: string) {
  return [...el.querySelectorAll("[role='menuitem']")].find((node) =>
    node.textContent?.includes(label),
  ) as HTMLButtonElement;
}

describe("ReviewAsk", () => {
  it("offers a focus field and a direct review", async () => {
    const onDirect = vi.fn();
    const onSubmit = vi.fn();
    const el = await mount({ onDirect, onSubmit });

    expect(item(el, "输入审查目标")).toBeTruthy();
    expect(item(el, "直接审查")).toBeTruthy();

    item(el, "直接审查").click();
    expect(onDirect).toHaveBeenCalledOnce();

    item(el, "输入审查目标").click();
    await nextTick();
    const input = el.querySelector("[data-testid='review-target-input']") as HTMLInputElement;
    expect(input.placeholder).toBe("描述审查重点…");
    input.value = "只核对剂量单位";
    input.dispatchEvent(new Event("input"));
    await nextTick();
    (el.querySelector("[data-testid='review-target-submit']") as HTMLButtonElement).click();
    expect(onSubmit).toHaveBeenCalledWith("只核对剂量单位");
  });
});
