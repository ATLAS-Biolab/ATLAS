import { createApp, defineComponent, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CollapsibleUserBubble from "./CollapsibleUserBubble.vue";
import { countVisualLines } from "@/lib/visualLines";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

beforeEach(() => {
  setLocalePreference("zh-CN");
});

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
  vi.restoreAllMocks();
  __resetLocaleForTests();
});

function mockLineRects(tops: number[], height = 24, width = 200) {
  const rects = tops.map(
    (top) =>
      ({
        top,
        bottom: top + height,
        left: 0,
        right: width,
        width,
        height,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect,
  );
  vi.spyOn(document, "createRange").mockReturnValue({
    selectNodeContents: vi.fn(),
    getClientRects: () => rects as unknown as DOMRectList,
  } as unknown as Range);
}

describe("countVisualLines", () => {
  it("counts wrapped visual lines even with zero explicit newlines", () => {
    const el = document.createElement("div");
    el.textContent = "long wrapped paragraph without newlines";
    mockLineRects([0, 24, 48, 72, 96, 120, 144, 168]);
    expect(countVisualLines(el)).toBe(8);
  });

  it("does not miscount 6 lines with taller inline chips as >6 lines", () => {
    const el = document.createElement("div");
    el.textContent = "1\n2\n3\n4\n5\n6";
    // Each line is 26px (e.g. contains a 26px chip), totaling 156px > 6 * 24px.
    Object.defineProperty(el, "scrollHeight", { value: 156, configurable: true });
    mockLineRects([0, 26, 52, 78, 104, 130], 26);
    expect(countVisualLines(el)).toBe(6);
  });

  it("accounts for empty blank lines between visual line rects", () => {
    const el = document.createElement("div");
    el.textContent = "top\n\n\n\n\n\nbottom";
    // Line 1 at y=0, 5 blank lines (120px gap), line 7 at y=144.
    mockLineRects([0, 144], 24);
    expect(countVisualLines(el)).toBe(7);
  });
});

describe("CollapsibleUserBubble", () => {
  function mountBubble(opts: {
    content: () => ReturnType<typeof h> | string;
    selectionActive?: boolean;
    maxLines?: number;
  }) {
    host = document.createElement("div");
    document.body.appendChild(host);
    const expanded = ref(false);
    const collapsible = ref(false);
    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(
            CollapsibleUserBubble,
            {
              expanded: expanded.value,
              maxLines: opts.maxLines,
              selectionActive: opts.selectionActive,
              "onUpdate:expanded": (val: boolean) => {
                expanded.value = val;
              },
              onCollapsibleChange: (val: boolean) => {
                collapsible.value = val;
              },
            },
            { default: opts.content },
          );
      },
    });
    app = createApp(Wrapper);
    app.mount(host);
    return { host, expanded, collapsible };
  }

  it("keeps short messages (<= 6 lines) uncollapsed", async () => {
    const { host: el, collapsible } = mountBubble({
      content: () => "1\n2\n3\n4\n5\n6",
    });
    await nextTick();
    expect(collapsible.value).toBe(false);
    expect(el.querySelector(".ububble--collapsed")).toBeNull();
    expect(el.querySelector(".ububble-body--collapsed")).toBeNull();
  });

  it("collapses >6-line messages, expands on click, and resets scrollTop on collapse", async () => {
    const { host: el, expanded, collapsible } = mountBubble({
      content: () => "1\n2\n3\n4\n5\n6\n7\n8",
    });
    await nextTick();
    expect(collapsible.value).toBe(true);
    expect(expanded.value).toBe(false);
    const bubble = el.querySelector<HTMLElement>(".ububble")!;
    const body = el.querySelector<HTMLElement>(".ububble-body")!;
    expect(bubble.classList.contains("ububble--collapsed")).toBe(true);
    expect(body.classList.contains("ububble-body--collapsed")).toBe(true);

    bubble.click();
    await nextTick();
    expect(expanded.value).toBe(true);
    expect(bubble.classList.contains("ububble--expanded")).toBe(true);
    expect(body.classList.contains("ububble-body--expanded")).toBe(true);

    body.scrollTop = 120;
    expanded.value = false;
    await nextTick();
    expect(body.scrollTop).toBe(0);
    expect(body.classList.contains("ububble-body--collapsed")).toBe(true);
  });

  it("ignores clicks on inline chips, during selection mode, or with text selected", async () => {
    const { host: el, expanded } = mountBubble({
      content: () =>
        h("div", [
          h("button", { class: "inline-ref", type: "button" }, "@file.md"),
          h("span", "\n2\n3\n4\n5\n6\n7"),
        ]),
    });
    await nextTick();
    const chip = el.querySelector<HTMLButtonElement>(".inline-ref")!;
    chip.click();
    await nextTick();
    expect(expanded.value).toBe(false);

    vi.spyOn(window, "getSelection").mockReturnValue({
      isCollapsed: false,
      toString: () => "selected text",
    } as unknown as Selection);
    el.querySelector<HTMLElement>(".ububble")!.click();
    await nextTick();
    expect(expanded.value).toBe(false);
  });

  it("does not intercept bubble clicks while turn selection mode is active", async () => {
    const { host: el, expanded } = mountBubble({
      content: () => "1\n2\n3\n4\n5\n6\n7",
      selectionActive: true,
    });
    await nextTick();
    el.querySelector<HTMLElement>(".ububble")!.click();
    await nextTick();
    expect(expanded.value).toBe(false);
  });

  it("auto-collapses when clicking or moving focus outside, but stays open inside its own block", async () => {
    host = document.createElement("div");
    const outsideInput = document.createElement("input");
    document.body.appendChild(host);
    document.body.appendChild(outsideInput);

    const expanded = ref(false);
    const Wrapper = defineComponent({
      setup() {
        return () =>
          h("div", { class: "msg-block--user" }, [
            h(
              CollapsibleUserBubble,
              {
                expanded: expanded.value,
                "onUpdate:expanded": (val: boolean) => {
                  expanded.value = val;
                },
              },
              { default: () => "1\n2\n3\n4\n5\n6\n7" },
            ),
            h("button", { class: "msg-copy", type: "button" }, "copy"),
          ]);
      },
    });
    app = createApp(Wrapper);
    app.mount(host);
    await nextTick();

    const bubble = host.querySelector<HTMLElement>(".ububble")!;
    const copyBtn = host.querySelector<HTMLButtonElement>(".msg-copy")!;

    // Click to expand.
    bubble.click();
    await nextTick();
    expect(expanded.value).toBe(true);

    // Pointerdown inside bubble or sibling action bar stays open.
    bubble.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    copyBtn.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    await nextTick();
    expect(expanded.value).toBe(true);

    // Pointerdown outside auto-collapses.
    outsideInput.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    await nextTick();
    expect(expanded.value).toBe(false);

    // Re-expand, then move keyboard focus outside → auto-collapses.
    bubble.click();
    await nextTick();
    expect(expanded.value).toBe(true);
    outsideInput.dispatchEvent(new FocusEvent("focusin", { bubbles: true }));
    await nextTick();
    expect(expanded.value).toBe(false);

    outsideInput.remove();
  });
});
