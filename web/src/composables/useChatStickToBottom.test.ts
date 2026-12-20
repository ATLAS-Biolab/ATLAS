import { effectScope, nextTick, ref } from "vue";
import { describe, expect, it, vi } from "vitest";
import {
  STICK_FOLLOW_THRESHOLD_PX,
  useChatStickToBottom,
} from "./useChatStickToBottom";

type ScrollState = {
  clientHeight: number;
  scrollHeight: number;
  scrollTop: number;
};

function makeList(init: ScrollState) {
  const el = document.createElement("div");
  const state = { ...init };
  Object.defineProperty(el, "clientHeight", { get: () => state.clientHeight });
  Object.defineProperty(el, "scrollHeight", { get: () => state.scrollHeight });
  Object.defineProperty(el, "scrollTop", {
    get: () => state.scrollTop,
    set: (value: number) => {
      state.scrollTop = value;
    },
  });
  return { el, state };
}

async function flushFollow() {
  await nextTick();
  await nextTick();
  await new Promise<void>((resolve) => {
    requestAnimationFrame(() => resolve());
  });
}

function withStick(el: HTMLElement, onPinned?: () => void) {
  const scope = effectScope();
  const stick = scope.run(() =>
    useChatStickToBottom({ listRef: ref(el), onPinned }),
  );
  if (!stick) throw new Error("effect scope failed");
  return {
    stick,
    stop() {
      stick.dispose();
      scope.stop();
    },
  };
}

describe("useChatStickToBottom", () => {
  it("scrolls to the latest turn while follow is pinned", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 1552,
    });
    const { stick, stop } = withStick(el);
    stick.scrollToBottom();
    await flushFollow();
    expect(state.scrollTop).toBe(2000);
    expect(stick.autoFollow.value).toBe(true);
    stop();
  });

  it("lets an upward wheel cancel a pending stream follow", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2400,
      scrollTop: 2000,
    });
    const { stick, stop } = withStick(el);
    stick.scrollToBottom();
    stick.onWheel({ deltaY: -40 } as WheelEvent);
    expect(stick.autoFollow.value).toBe(false);
    await flushFollow();
    expect(state.scrollTop).toBe(2000);
    expect(stick.autoFollow.value).toBe(false);

    state.scrollHeight = 2800;
    stick.scrollToBottom();
    await flushFollow();
    expect(state.scrollTop).toBe(2000);
    stop();
  });

  it("does not re-pin after a tiny upward wheel still inside the pin epsilon", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 2000 - 400 - 2,
    });
    const { stick, stop } = withStick(el);
    stick.scrollToBottom();
    stick.onWheel({ deltaY: -8 } as WheelEvent);
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(false);
    await flushFollow();
    expect(state.scrollTop).toBe(1598);
    stop();
  });

  it("does not re-pin while still inside the bottom hysteresis band", () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 2000 - 400 - 10,
    });
    const { stick, stop } = withStick(el);
    stick.onWheel({ deltaY: -24 } as WheelEvent);
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(false);
    expect(state.scrollTop).toBe(1590);
    stop();
  });

  it("unpins after the user leaves the follow threshold", () => {
    const { el } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 2000 - 400 - STICK_FOLLOW_THRESHOLD_PX - 1,
    });
    const { stick, stop } = withStick(el);
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(false);
    stop();
  });

  it("stays pinned when a transcript swap moves the viewport without a gesture", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 1600,
    });
    const { stick, stop } = withStick(el);
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(true);
    state.scrollTop = 400;
    state.scrollHeight = 3000;
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(true);
    stick.scrollToBottom();
    await flushFollow();
    expect(state.scrollTop).toBe(3000);
    stop();
  });

  it("re-pins when the user scrolls back to the true bottom", () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 800,
    });
    const { stick, stop } = withStick(el);
    stick.releaseFollow();
    state.scrollTop = 2000 - 400;
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(true);
    stop();
  });

  it("force-follow jumps to bottom after the user has unpinned", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 1800,
      scrollTop: 200,
    });
    const { stick, stop } = withStick(el);
    stick.releaseFollow();
    stick.scrollToBottom(true);
    await flushFollow();
    expect(stick.autoFollow.value).toBe(true);
    expect(state.scrollTop).toBe(1800);
    stop();
  });

  it("restores a pinned viewport when a resize clamps scroll to the top", () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 1600,
    });
    const { stick, stop } = withStick(el);
    stick.handleScroll();
    state.scrollTop = 0;
    stick.handleScroll();
    expect(state.scrollTop).toBe(1600);
    expect(stick.autoFollow.value).toBe(true);
    stop();
  });

  it("restores a reading position when a resize clamps scroll to the top", () => {
    const now = vi.spyOn(performance, "now");
    now.mockReturnValue(0);
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2400,
      scrollTop: 900,
    });
    const { stick, stop } = withStick(el);
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    stick.handleScroll();
    expect(stick.autoFollow.value).toBe(false);
    now.mockReturnValue(1000);
    state.scrollTop = 0;
    stick.handleScroll();
    expect(state.scrollTop).toBe(900);
    expect(stick.autoFollow.value).toBe(false);
    now.mockRestore();
    stop();
  });

  it("still lets the user scroll to the top", () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2400,
      scrollTop: 900,
    });
    const { stick, stop } = withStick(el);
    stick.handleScroll();
    state.scrollTop = 0;
    stick.onWheel({ deltaY: -20 } as WheelEvent);
    stick.handleScroll();
    expect(state.scrollTop).toBe(0);
    stop();
  });

  it("keeps the visible turn in place when the column reflows", () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2400,
      scrollTop: 900,
    });
    const turn = document.createElement("div");
    turn.className = "turn";
    turn.dataset.turnId = "t1";
    let offsetTop = 880;
    Object.defineProperty(turn, "offsetTop", { get: () => offsetTop });
    Object.defineProperty(turn, "offsetHeight", { get: () => 120 });
    el.appendChild(turn);
    const now = vi.spyOn(performance, "now");
    now.mockReturnValue(0);
    const { stick, stop } = withStick(el);
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    stick.handleScroll();
    now.mockReturnValue(1000);
    offsetTop = 1200;
    stick.holdPositionOnResize();
    expect(state.scrollTop).toBe(1220);
    now.mockRestore();
    stop();
  });

  it("does not keep live thinking bodies glued when follow is released", () => {
    const { el } = makeList({
      clientHeight: 400,
      scrollHeight: 800,
      scrollTop: 400,
    });
    const body = document.createElement("div");
    body.className = "trace-body--follow";
    Object.defineProperty(body, "scrollHeight", { get: () => 900 });
    let innerTop = 12;
    Object.defineProperty(body, "scrollTop", {
      get: () => innerTop,
      set: (value: number) => {
        innerTop = value;
      },
    });
    el.appendChild(body);
    const { stick, stop } = withStick(el);
    stick.releaseFollow();
    stick.scrollLiveFollowBodies();
    expect(innerTop).toBe(12);
    stop();
  });

  it("pins synchronously before paint when scrollToBottom uses immediate mode", async () => {
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2400,
      scrollTop: 0,
    });
    const { stick, stop } = withStick(el);
    stick.scrollToBottom(true, { immediate: true });
    // Already pinned synchronously without waiting for nextTick / rAF (zero top flash).
    expect(state.scrollTop).toBe(2400);
    // Late layout growth before the trailing rAF still settles at the bottom.
    state.scrollHeight = 2700;
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    expect(state.scrollTop).toBe(2700);
    stop();
  });

  it("syncScrollPosition updates turn anchor after prepend so resize does not snap back", () => {
    const now = vi.spyOn(performance, "now");
    now.mockReturnValue(0);
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 4000,
      scrollTop: 150,
    });
    const oldTurn = document.createElement("div");
    oldTurn.className = "turn";
    oldTurn.dataset.turnId = "t_old";
    let oldOffset = 140;
    Object.defineProperty(oldTurn, "offsetTop", { get: () => oldOffset });
    Object.defineProperty(oldTurn, "offsetHeight", { get: () => 200 });
    el.appendChild(oldTurn);

    const { stick, stop } = withStick(el);
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    stick.handleScroll();
    // Simulate older history prepend shifting oldTurn down by 1200px.
    oldOffset = 1340;
    stick.syncScrollPosition(1350);
    expect(state.scrollTop).toBe(1350);

    // Resize reflow shifts oldTurn another +100px; rememberAnchor() must have run with
    // suspend=false so holdPositionOnResize tracks oldTurn at 1440 + 10 = 1450!
    now.mockReturnValue(1000);
    oldOffset = 1440;
    stick.holdPositionOnResize();
    expect(state.scrollTop).toBe(1450);
    now.mockRestore();
    stop();
  });

  it("coalesces burst scrollToBottom calls into a single rAF while visible", async () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    const { el, state } = makeList({
      clientHeight: 400,
      scrollHeight: 2000,
      scrollTop: 1600,
    });
    const { stick, stop } = withStick(el);
    for (let i = 0; i < 200; i += 1) {
      state.scrollHeight = 2000 + i * 10;
      stick.scrollToBottom();
    }
    await nextTick();
    await nextTick();
    expect(rafSpy).toHaveBeenCalledTimes(1);
    rafCallbacks[0]?.(16);
    expect(state.scrollTop).toBe(2000 + 199 * 10);
    rafSpy.mockRestore();
    stop();
  });

  it("queues zero rAF callbacks while document is hidden and performs one catch-up on resume", async () => {
    let hidden = true;
    const origHidden = Object.getOwnPropertyDescriptor(Document.prototype, "hidden");
    Object.defineProperty(document, "hidden", {
      configurable: true,
      get: () => hidden,
    });
    const rafCallbacks: FrameRequestCallback[] = [];
    const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      rafCallbacks.push(cb);
      return rafCallbacks.length;
    });
    try {
      const { el, state } = makeList({
        clientHeight: 400,
        scrollHeight: 2000,
        scrollTop: 1600,
      });
      const { stick, stop } = withStick(el);
      for (let i = 0; i < 1000; i += 1) {
        state.scrollHeight = 2000 + i * 12;
        stick.scrollToBottom();
      }
      await nextTick();
      await nextTick();
      // Zero rAF callbacks queued while tab is in the background!
      expect(rafSpy).toHaveBeenCalledTimes(0);

      // Return to foreground: single immediate catch-up + 1 trailing settle rAF.
      hidden = false;
      document.dispatchEvent(new Event("visibilitychange"));
      expect(state.scrollTop).toBe(2000 + 999 * 12);
      expect(rafSpy).toHaveBeenCalledTimes(1);
      rafCallbacks[0]?.(16);
      expect(state.scrollTop).toBe(2000 + 999 * 12);
      stop();
    } finally {
      rafSpy.mockRestore();
      if (origHidden) Object.defineProperty(Document.prototype, "hidden", origHidden);
    }
  });

  it("stays pinned to bottom when async images expand .chat-flow after initial pin", () => {
    const callbacks: ResizeObserverCallback[] = [];
    const observed: Element[] = [];
    class FakeResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        callbacks.push(cb);
      }
      observe(target: Element) {
        observed.push(target);
      }
      unobserve() {}
      disconnect() {}
    }
    const emitResize = (items: Array<{ target: Element; width: number; height: number }>) => {
      const entries = items.map(
        ({ target, width, height }) =>
          ({ target, contentRect: { width, height } }) as unknown as ResizeObserverEntry,
      );
      for (const cb of callbacks) cb(entries, {} as ResizeObserver);
    };
    vi.stubGlobal("ResizeObserver", FakeResizeObserver);
    try {
      const { el, state } = makeList({
        clientHeight: 600,
        scrollHeight: 1200,
        scrollTop: 0,
      });
      const flow = document.createElement("div");
      flow.className = "chat-flow";
      el.appendChild(flow);

      const { stick, stop } = withStick(el);
      expect(observed).toContain(el);
      expect(observed).toContain(flow);

      // Initial history mount pins to bottom (scrollHeight=1200 -> scrollTop=1200, clamped to 600).
      stick.scrollToBottom(true, { immediate: true });
      state.scrollTop = 600;
      emitResize([
        { target: el, width: 700, height: 600 },
        { target: flow, width: 700, height: 1200 },
      ]);

      // Async workspace images finish loading 150ms later, expanding .chat-flow by +1000px
      // while pinBottomNow's internal 120ms scrollLock may still be active!
      state.scrollHeight = 2200;
      emitResize([{ target: flow, width: 700, height: 2200 }]);
      expect(state.scrollTop).toBe(1600);

      // If an external lock (e.g. older-history restore or smooth scrollToMessage) is active,
      // content resize must NOT fight it.
      stick.beginScrollLock();
      state.scrollHeight = 2800;
      emitResize([{ target: flow, width: 700, height: 2800 }]);
      expect(state.scrollTop).toBe(1600);
      stick.endScrollLock();

      // If the user explicitly scrolled up, subsequent image loads do NOT yank back to bottom.
      stick.onWheel({ deltaY: -40 } as WheelEvent);
      state.scrollTop = 400;
      state.scrollHeight = 3200;
      emitResize([{ target: flow, width: 700, height: 3200 }]);
      expect(state.scrollTop).toBe(400);
      stop();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
