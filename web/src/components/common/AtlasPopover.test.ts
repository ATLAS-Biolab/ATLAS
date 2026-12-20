import { createApp, h, nextTick, reactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AtlasPopover from "./AtlasPopover.vue";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

beforeEach(() => {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("prefers-reduced-motion"),
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {
      return false;
    },
  })) as typeof window.matchMedia;
});

afterEach(() => {
  app?.unmount();
  host?.remove();
  document.body.querySelectorAll(".atlas-popover-panel").forEach((node) => node.remove());
  app = null;
  host = null;
  vi.useRealTimers();
});

function mountPopover(props: Record<string, unknown> = {}) {
  host = document.createElement("div");
  document.body.appendChild(host);
  app = createApp({
    render: () =>
      h(AtlasPopover, { trigger: "hover", openDelay: 0, ...props }, {
        trigger: () => h("button", { type: "button" }, "卡片"),
        default: () => h("p", "完整说明，不会被截断。"),
      }),
  });
  app.mount(host);
  return host.querySelector<HTMLElement>(".atlas-popover");
}

describe("AtlasPopover", () => {
  it("shows the full content on hover and keeps it through the leave grace", async () => {
    vi.useFakeTimers();
    const trigger = mountPopover({ closeDelay: 120 });
    trigger?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")?.textContent).toContain("完整说明，不会被截断。");

    trigger?.dispatchEvent(new PointerEvent("pointerleave", { bubbles: true, pointerType: "mouse" }));
    expect(document.body.querySelector("[role=tooltip]")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(200);
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();
  });

  it("does not open when disabled or from a touch hover", async () => {
    const trigger = mountPopover({ disabled: true });
    trigger?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();

    app?.unmount();
    host?.remove();
    const fine = mountPopover();
    fine?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "touch" }));
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();
  });

  it("closes immediately and drops a pending hover when disabled", async () => {
    vi.useFakeTimers();
    const state = reactive({
      disabled: false,
      openDelay: 0,
      closeDelay: 500,
      trigger: "hover" as const,
    });
    host = document.createElement("div");
    document.body.appendChild(host);
    app = createApp({
      setup() {
        return () =>
          h(AtlasPopover, state, {
            trigger: () => h("button", { type: "button" }, "卡片"),
            default: () => h("p", "完整说明"),
          });
      },
    });
    app.mount(host);
    const trigger = host.querySelector<HTMLElement>(".atlas-popover");
    trigger?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeTruthy();

    state.disabled = true;
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();

    state.disabled = false;
    state.openDelay = 300;
    await nextTick();
    trigger?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    state.disabled = true;
    await nextTick();
    await vi.advanceTimersByTimeAsync(400);
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();
  });

  it("toggles from a click and closes on escape", async () => {
    const trigger = mountPopover({ trigger: "click" });
    trigger?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await nextTick();
    expect(document.body.querySelector("[role=dialog]")?.textContent).toContain("完整说明，不会被截断。");
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await nextTick();
    expect(document.body.querySelector("[role=dialog]")).toBeNull();
  });

  it("opens and closes tooltip variant immediately on hover with tight width", async () => {
    window.matchMedia = (() => ({
      matches: false,
      media: "",
      onchange: null,
      addListener() {},
      removeListener() {},
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;

    host = document.createElement("div");
    document.body.appendChild(host);
    app = createApp({
      render: () =>
        h(AtlasPopover, { variant: "tooltip", gap: 6 }, {
          trigger: () => h("button", { type: "button", "aria-label": "复制" }, "C"),
          default: () => "复制",
        }),
    });
    app.mount(host);
    const trigger = host.querySelector<HTMLElement>(".atlas-popover.is-tooltip");
    expect(trigger).not.toBeNull();

    trigger?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await nextTick();
    await nextTick();
    const tip = document.body.querySelector<HTMLElement>(".atlas-popover-panel.is-tooltip");
    expect(tip).not.toBeNull();
    expect(tip?.getAttribute("role")).toBe("tooltip");
    expect(tip?.classList.contains("is-passive")).toBe(true);
    expect(tip?.classList.contains("is-placed")).toBe(true);
    expect(tip?.textContent?.trim()).toBe("复制");
    expect(Number.parseFloat(tip?.style.width || "0")).toBeLessThan(160);

    // Close immediately on leave (default closeDelay=0, no timer needed).
    trigger?.dispatchEvent(new PointerEvent("pointerleave", { bubbles: true, pointerType: "mouse" }));
    await nextTick();
    expect(document.body.querySelector(".atlas-popover-panel.is-tooltip")).toBeNull();
  });
});
