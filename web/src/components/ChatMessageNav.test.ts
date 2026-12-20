import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ChatMessageNav, { type ChatMessageNavItem } from "./ChatMessageNav.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function makeItems(count: number, withTimestamps = true): ChatMessageNavItem[] {
  const base = new Date(2026, 10, 21, 19, 0, 0).getTime();
  return Array.from({ length: count }, (_, idx) => ({
    id: `msg-${idx + 1}`,
    index: idx + 1,
    preview: `用户消息 ${idx + 1}`,
    detail: `完整内容第 ${idx + 1} 条测试消息`,
    createdAt: withTimestamps ? new Date(base + idx * 5 * 60_000).toISOString() : undefined,
  }));
}

async function mountNav(options: {
  items: ChatMessageNavItem[];
  activeId: string | null;
  onNavigate?: (id: string) => void;
}) {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(ChatMessageNav, {
        items: options.items,
        activeId: options.activeId,
        variant: "rail",
        onNavigate: options.onNavigate,
      }),
  });
  app.mount(root);
  await nextTick();
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.useRealTimers();
  __resetLocaleForTests();
});

describe("ChatMessageNav rail grouping", () => {
  it("renders horizontal dashes with hover peek when fewer than 20 messages", async () => {
    setLocalePreference("zh-CN");
    const onNavigate = vi.fn();
    const el = await mountNav({ items: makeItems(6), activeId: "msg-6", onNavigate });

    expect(el.querySelectorAll(".chat-message-nav__rail-row--group")).toHaveLength(0);
    const dashes = el.querySelectorAll<HTMLButtonElement>(".chat-message-nav__rail-row--dash");
    expect(dashes).toHaveLength(6);
    expect(dashes[5].classList.contains("is-active")).toBe(true);

    dashes[2].dispatchEvent(new MouseEvent("mouseenter", { bubbles: false }));
    await nextTick();
    expect(el.querySelector(".chat-message-nav__rail-peek")?.textContent).toContain("第 3 条");

    dashes[2].click();
    expect(onNavigate).toHaveBeenCalledWith("msg-3");
  });

  it("collapses every 20 messages into a circular dot and keeps trailing remainder as dashes", async () => {
    setLocalePreference("zh-CN");
    const el = await mountNav({ items: makeItems(43), activeId: "msg-25" });

    const groups = el.querySelectorAll<HTMLButtonElement>(".chat-message-nav__rail-row--group");
    const dashes = el.querySelectorAll<HTMLButtonElement>(".chat-message-nav__rail-row--dash");
    expect(groups).toHaveLength(2);
    expect(dashes).toHaveLength(3);
    expect(groups[0].classList.contains("is-active")).toBe(false);
    expect(groups[1].classList.contains("is-active")).toBe(true);
    expect(dashes[0].classList.contains("is-after-group")).toBe(true);
    expect(dashes[1].classList.contains("is-after-group")).toBe(false);
  });

  it("opens a 20-message popover on dot hover and navigates when clicking an item", async () => {
    setLocalePreference("zh-CN");
    const onNavigate = vi.fn();
    const el = await mountNav({ items: makeItems(40), activeId: "msg-12", onNavigate });

    const groups = el.querySelectorAll<HTMLButtonElement>(".chat-message-nav__rail-row--group");
    expect(groups).toHaveLength(2);
    expect(el.querySelectorAll(".chat-message-nav__rail-row--dash")).toHaveLength(0);

    groups[0].dispatchEvent(new MouseEvent("mouseenter", { bubbles: false }));
    await nextTick();

    expect(groups[0].classList.contains("is-open")).toBe(true);
    const popover = el.querySelector(".chat-message-nav__group-popover");
    expect(popover).not.toBeNull();
    expect(popover?.querySelector(".chat-message-nav__group-title")?.textContent).toContain("1 – 20");
    expect(popover?.querySelector(".chat-message-nav__group-meta")?.textContent).toContain("20 条对话");

    const rows = popover?.querySelectorAll<HTMLButtonElement>(".chat-message-nav__group-item") ?? [];
    expect(rows).toHaveLength(20);
    expect(rows[0].querySelector(".chat-message-nav__group-time")?.textContent).toBe("19:00");
    expect(rows[11].classList.contains("is-active")).toBe(true);

    rows[4].click();
    await nextTick();
    expect(onNavigate).toHaveBeenCalledWith("msg-5");
    expect(groups[0].classList.contains("is-open")).toBe(false);
    expect(groups[0].getAttribute("aria-expanded")).toBe("false");
    expect(
      el.querySelector(".chat-message-nav__group-popover:not(.chat-message-nav-group-leave-active)"),
    ).toBeNull();
  });

  it("falls back to #index when messages have no timestamps and supports click-pin + Escape close", async () => {
    setLocalePreference("zh-CN");
    const el = await mountNav({ items: makeItems(20, false), activeId: "msg-1" });

    const dot = el.querySelector<HTMLButtonElement>(".chat-message-nav__rail-row--group");
    expect(dot).not.toBeNull();
    dot!.click();
    await nextTick();

    const rows = el.querySelectorAll<HTMLButtonElement>(".chat-message-nav__group-item");
    expect(rows).toHaveLength(20);
    expect(rows[0].querySelector(".chat-message-nav__group-time")?.textContent).toBe("#1");

    // Pinned popover stays open after mouseleave
    vi.useFakeTimers();
    el.querySelector(".chat-message-nav--rail")?.dispatchEvent(
      new MouseEvent("mouseleave", { bubbles: false }),
    );
    vi.advanceTimersByTime(300);
    await nextTick();
    expect(dot!.getAttribute("aria-expanded")).toBe("true");
    expect(
      el.querySelector(".chat-message-nav__group-popover:not(.chat-message-nav-group-leave-active)"),
    ).not.toBeNull();

    // Escape closes the pinned popover
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await nextTick();
    expect(dot!.getAttribute("aria-expanded")).toBe("false");
    expect(
      el.querySelector(".chat-message-nav__group-popover:not(.chat-message-nav-group-leave-active)"),
    ).toBeNull();
  });
});
