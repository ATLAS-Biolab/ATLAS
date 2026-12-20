import { createApp, h } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import SkeletonLoader from "./SkeletonLoader.vue";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
});

function mount(props: Record<string, unknown> = {}) {
  host = document.createElement("div");
  document.body.appendChild(host);
  app = createApp({
    render: () => h(SkeletonLoader, props),
  });
  app.mount(host);
  const root = host.querySelector<HTMLElement>(".skeleton-loader");
  if (!root) throw new Error("missing skeleton");
  return root;
}

describe("SkeletonLoader", () => {
  it("renders the default three text bars", () => {
    const root = mount();
    const bars = [...root.querySelectorAll(".skeleton-loader__group span")];
    expect(bars).toHaveLength(3);
    expect(bars.map((bar) => (bar as HTMLElement).style.width)).toEqual(["72%", "100%", "54%"]);
    expect(root.getAttribute("aria-hidden")).toBe("true");
    expect(root.getAttribute("role")).toBeNull();
    expect(root.querySelector(".skeleton-loader__sheet")).toBeNull();
  });

  it("repeats groups and announces a label", () => {
    const root = mount({ count: 2, label: "加载中" });
    expect(root.querySelectorAll(".skeleton-loader__group")).toHaveLength(2);
    expect(root.querySelectorAll(".skeleton-loader__group span")).toHaveLength(6);
    expect(root.getAttribute("role")).toBe("status");
    expect(root.getAttribute("aria-label")).toBe("加载中");
    expect(root.getAttribute("aria-hidden")).toBeNull();
  });

  it("fills a content pane with a sheet of bars", () => {
    const root = mount({ layout: "fill", count: 6, widths: ["40%", "100%"] });
    expect(root.classList.contains("skeleton-loader--fill")).toBe(true);
    expect(root.querySelector(".skeleton-loader__sheet")).not.toBeNull();
    expect(root.querySelectorAll(".skeleton-loader__group")).toHaveLength(6);
    expect(root.querySelectorAll(".skeleton-loader__group span")).toHaveLength(12);
  });
});
