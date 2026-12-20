import { computed, getCurrentInstance, nextTick, onUnmounted, ref, watch, type Ref } from "vue";

/** Distance at which we consider the viewport truly pinned to the latest turn. */
export const STICK_PIN_EPSILON_PX = 4;
/** Leave follow only after the user has clearly left the bottom (hysteresis vs pin). */
export const STICK_FOLLOW_THRESHOLD_PX = 48;

const DEFAULT_UNLOCK_MS = 120;

export function useChatStickToBottom(options: {
  listRef: Ref<HTMLElement | null>;
  onPinned?: () => void;
}) {
  const autoFollow = ref(true);
  const showScrollToBottom = computed(() => !autoFollow.value);

  let scrollLock = false;
  let externalScrollLock = false;
  let scrollUnlockTimer: number | null = null;
  let externalUnlockTimer: number | null = null;
  let pendingScrollRaf: number | null = null;
  let pendingScrollNextTick = false;
  let pendingScrollForce = false;
  let pendingScrollWhileHidden = false;
  let followGen = 0;
  let touchStartY = 0;
  /** Wheel-up unpins even inside the pin epsilon; ignore follow-up scroll events until the user moves down. */
  let holdUnpin = false;
  /** Ignore scroll events caused by our own position restore. */
  let suspend = false;
  /** Last user gesture that is allowed to move the viewport, including fling and scrollbar drags. */
  let gestureAt = 0;
  let previousTop = 0;
  let previousPinned = true;
  let anchorEl: HTMLElement | null = null;
  let anchorViewportOffset = 0;

  const GESTURE_MS = 300;

  function markGesture() {
    gestureAt = performance.now();
  }

  function gesturedRecently(): boolean {
    return performance.now() - gestureAt < GESTURE_MS;
  }

  function rememberAnchor() {
    const el = options.listRef.value;
    if (!el || suspend) return;
    const nodes = el.querySelectorAll<HTMLElement>(".turn[data-turn-id]");
    for (const node of nodes) {
      const viewportOffset = node.offsetTop - el.scrollTop;
      if (viewportOffset + node.offsetHeight > 1) {
        anchorEl = node;
        anchorViewportOffset = viewportOffset;
        return;
      }
    }
  }

  function recoveredTop(el: HTMLElement): number | null {
    const max = Math.max(0, el.scrollHeight - el.clientHeight);
    if (previousPinned) return max;
    if (anchorEl && el.contains(anchorEl)) {
      return Math.min(max, Math.max(0, anchorEl.offsetTop - anchorViewportOffset));
    }
    if (previousTop > STICK_FOLLOW_THRESHOLD_PX && el.scrollTop < 8) {
      return Math.min(previousTop, max);
    }
    return null;
  }

  function writeScroll(top: number) {
    const el = options.listRef.value;
    if (!el) return;
    suspend = true;
    beginPinLock();
    el.scrollTop = top;
    endPinLock();
    suspend = false;
  }

  /** Keep the visible turn put when the pane is resized or text reflows. */
  function holdPositionOnResize() {
    const el = options.listRef.value;
    if (!el || suspend || gesturedRecently()) return;
    if (!previousPinned && previousTop <= STICK_FOLLOW_THRESHOLD_PX && !anchorEl) return;
    const top = recoveredTop(el);
    if (top == null || Math.abs(top - el.scrollTop) <= 1) return;
    writeScroll(top);
    previousTop = el.scrollTop;
    rememberAnchor();
  }

  function distanceFromBottom(): number {
    const el = options.listRef.value;
    if (!el) return 0;
    return el.scrollHeight - el.scrollTop - el.clientHeight;
  }

  function isNearBottom(threshold = STICK_FOLLOW_THRESHOLD_PX): boolean {
    return distanceFromBottom() <= threshold;
  }

  function cancelPendingScrollRaf() {
    if (pendingScrollRaf !== null && typeof window !== "undefined") {
      window.cancelAnimationFrame(pendingScrollRaf);
    }
    pendingScrollRaf = null;
    pendingScrollNextTick = false;
  }

  function invalidatePendingFollow() {
    followGen += 1;
    pendingScrollForce = false;
    pendingScrollWhileHidden = false;
    cancelPendingScrollRaf();
  }

  function releaseFollow() {
    autoFollow.value = false;
    previousPinned = false;
    invalidatePendingFollow();
    holdUnpin = true;
  }

  function isScrollLocked(): boolean {
    return scrollLock || externalScrollLock;
  }

  function beginPinLock() {
    scrollLock = true;
    if (scrollUnlockTimer !== null) {
      window.clearTimeout(scrollUnlockTimer);
      scrollUnlockTimer = null;
    }
  }

  function endPinLock(delayMs = 0) {
    if (delayMs <= 0) {
      scrollLock = false;
      if (scrollUnlockTimer !== null) {
        window.clearTimeout(scrollUnlockTimer);
        scrollUnlockTimer = null;
      }
      return;
    }
    if (scrollUnlockTimer !== null) window.clearTimeout(scrollUnlockTimer);
    scrollUnlockTimer = window.setTimeout(() => {
      scrollLock = false;
      scrollUnlockTimer = null;
    }, delayMs);
  }

  function beginScrollLock() {
    externalScrollLock = true;
    if (externalUnlockTimer !== null) {
      window.clearTimeout(externalUnlockTimer);
      externalUnlockTimer = null;
    }
  }

  function endScrollLock(delayMs = 0) {
    if (delayMs <= 0) {
      externalScrollLock = false;
      if (externalUnlockTimer !== null) {
        window.clearTimeout(externalUnlockTimer);
        externalUnlockTimer = null;
      }
      return;
    }
    if (externalUnlockTimer !== null) window.clearTimeout(externalUnlockTimer);
    externalUnlockTimer = window.setTimeout(() => {
      externalScrollLock = false;
      externalUnlockTimer = null;
    }, delayMs);
  }

  function handleScroll() {
    if (suspend) return;
    const el = options.listRef.value;
    if (
      el &&
      !gesturedRecently() &&
      el.scrollTop < 8 &&
      previousTop > STICK_FOLLOW_THRESHOLD_PX
    ) {
      const top = recoveredTop(el);
      if (top != null && Math.abs(top - el.scrollTop) > 1) {
        writeScroll(top);
        previousTop = el.scrollTop;
        rememberAnchor();
        return;
      }
    }
    const dist = distanceFromBottom();
    // Replacing a transcript (session switch) moves scrollTop without a gesture.
    // That must not cancel a pending stick-to-bottom.
    if (dist > STICK_FOLLOW_THRESHOLD_PX) {
      if (!gesturedRecently()) return;
      autoFollow.value = false;
      invalidatePendingFollow();
      holdUnpin = false;
      previousTop = el?.scrollTop ?? previousTop;
      previousPinned = false;
      rememberAnchor();
      return;
    }
    if (dist <= 1) {
      autoFollow.value = true;
      holdUnpin = false;
      previousTop = el?.scrollTop ?? previousTop;
      previousPinned = true;
      rememberAnchor();
      return;
    }
    if (holdUnpin || isScrollLocked()) {
      if (!isScrollLocked()) {
        previousTop = el?.scrollTop ?? previousTop;
        rememberAnchor();
      }
      return;
    }
    if (dist <= STICK_PIN_EPSILON_PX) autoFollow.value = true;
    previousTop = el?.scrollTop ?? previousTop;
    previousPinned = autoFollow.value;
    rememberAnchor();
  }

  function onWheel(event: WheelEvent) {
    markGesture();
    if (event.deltaY < 0) {
      releaseFollow();
      return;
    }
    if (event.deltaY > 0) {
      holdUnpin = false;
      if (isNearBottom(STICK_PIN_EPSILON_PX)) autoFollow.value = true;
    }
  }

  function onTouchStart(event: TouchEvent) {
    markGesture();
    touchStartY = event.touches[0]?.clientY ?? 0;
  }

  function onTouchMove(event: TouchEvent) {
    markGesture();
    const y = event.touches[0]?.clientY ?? 0;
    const dy = y - touchStartY;
    if (dy > 4) releaseFollow();
    else if (dy < -4) {
      holdUnpin = false;
      if (isNearBottom(STICK_PIN_EPSILON_PX)) autoFollow.value = true;
    }
    touchStartY = y;
  }

  function scrollLiveFollowBodies() {
    if (!autoFollow.value) return;
    const root = options.listRef.value;
    if (!root) return;
    for (const node of root.querySelectorAll<HTMLElement>(".trace-body--follow")) {
      node.scrollTop = node.scrollHeight;
    }
  }

  function pinBottomNow(el: HTMLElement) {
    beginPinLock();
    el.scrollTop = el.scrollHeight;
    previousTop = el.scrollTop;
    previousPinned = true;
    rememberAnchor();
    scrollLiveFollowBodies();
    endPinLock(DEFAULT_UNLOCK_MS);
  }

  /** Sync scroll position after external anchor restore (e.g. prepending older history). */
  function syncScrollPosition(top: number) {
    const el = options.listRef.value;
    if (!el) return;
    suspend = true;
    el.scrollTop = top;
    previousTop = el.scrollTop;
    previousPinned = isNearBottom(STICK_PIN_EPSILON_PX);
    suspend = false;
    // Must run after `suspend = false`, otherwise rememberAnchor() returns early.
    rememberAnchor();
  }

  function scrollToBottom(force = false, opts?: { immediate?: boolean }) {
    if (!force && !autoFollow.value) return;
    if (force) {
      autoFollow.value = true;
      holdUnpin = false;
      previousPinned = true;
      anchorEl = null;
      anchorViewportOffset = 0;
    }
    const gen = followGen;
    options.onPinned?.();

    if (typeof document !== "undefined" && document.hidden) {
      pendingScrollWhileHidden = true;
      pendingScrollForce = pendingScrollForce || force;
      cancelPendingScrollRaf();
      return;
    }

    if (opts?.immediate) {
      cancelPendingScrollRaf();
      pendingScrollForce = false;
      pendingScrollWhileHidden = false;
      const el = options.listRef.value;
      if (el) pinBottomNow(el);
      pendingScrollRaf = window.requestAnimationFrame(() => {
        pendingScrollRaf = null;
        if (gen !== followGen) return;
        if (!force && !autoFollow.value) return;
        const current = options.listRef.value;
        if (!current) return;
        pinBottomNow(current);
      });
      return;
    }

    pendingScrollForce = pendingScrollForce || force;
    if (pendingScrollNextTick || pendingScrollRaf !== null) return;
    pendingScrollNextTick = true;
    nextTick(() => {
      nextTick(() => {
        pendingScrollNextTick = false;
        if (gen !== followGen) {
          pendingScrollForce = false;
          return;
        }
        if (typeof document !== "undefined" && document.hidden) {
          pendingScrollWhileHidden = true;
          return;
        }
        const useForce = pendingScrollForce;
        pendingScrollForce = false;
        if (!useForce && !autoFollow.value) return;
        if (pendingScrollRaf !== null) return;
        pendingScrollRaf = window.requestAnimationFrame(() => {
          pendingScrollRaf = null;
          if (gen !== followGen) return;
          if (!useForce && !autoFollow.value) return;
          const el = options.listRef.value;
          if (!el) return;
          pinBottomNow(el);
        });
      });
    });
  }

  function handleVisibilityChange() {
    if (typeof document === "undefined" || document.hidden) return;
    if (!pendingScrollWhileHidden) return;
    const useForce = pendingScrollForce;
    pendingScrollWhileHidden = false;
    pendingScrollForce = false;
    if (!useForce && !autoFollow.value) return;
    scrollToBottom(useForce, { immediate: true });
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", handleVisibilityChange);
  }

  function dispose() {
    cancelPendingScrollRaf();
    pendingScrollForce = false;
    pendingScrollWhileHidden = false;
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    }
    if (scrollUnlockTimer !== null) {
      window.clearTimeout(scrollUnlockTimer);
      scrollUnlockTimer = null;
    }
    if (externalUnlockTimer !== null) {
      window.clearTimeout(externalUnlockTimer);
      externalUnlockTimer = null;
    }
    scrollLock = false;
    externalScrollLock = false;
  }

  watch(
    () => options.listRef.value,
    (el, _prev, onCleanup) => {
      if (!el) return;
      const onPointer = (event: PointerEvent) => {
        if (event.type === "pointerdown" || event.buttons > 0) markGesture();
      };
      const onKeyDown = (event: KeyboardEvent) => {
        if (event.altKey || event.metaKey || event.ctrlKey) return;
        if (
          event.key === "ArrowUp" ||
          event.key === "ArrowDown" ||
          event.key === "PageUp" ||
          event.key === "PageDown" ||
          event.key === "Home" ||
          event.key === "End" ||
          event.key === " "
        ) {
          markGesture();
        }
      };
      el.addEventListener("pointerdown", onPointer);
      el.addEventListener("pointermove", onPointer);
      el.addEventListener("keydown", onKeyDown);
      let observer: ResizeObserver | null = null;
      if (typeof ResizeObserver !== "undefined") {
        let seenWidth = -1;
        let seenHeight = -1;
        let seenFlowHeight = -1;
        const flow = el.querySelector<HTMLElement>(".chat-flow");
        observer = new ResizeObserver((entries) => {
          let changed = false;
          for (const entry of entries) {
            const box = entry.contentRect;
            if (entry.target === el) {
              if (
                seenWidth >= 0 &&
                (Math.abs(box.width - seenWidth) > 0.5 || Math.abs(box.height - seenHeight) > 0.5)
              ) {
                changed = true;
              }
              seenWidth = box.width;
              seenHeight = box.height;
            } else if (entry.target === flow) {
              if (
                (seenFlowHeight >= 0 && Math.abs(box.height - seenFlowHeight) > 0.5) ||
                (seenFlowHeight < 0 && previousPinned && distanceFromBottom() > 1)
              ) {
                changed = true;
              }
              seenFlowHeight = box.height;
            }
          }
          // Re-pin bottom (or hold reading anchor) when async images / Mermaid SVGs
          // expand `.chat-flow` after mount, without fighting external scroll locks.
          if (changed && !externalScrollLock) holdPositionOnResize();
        });
        observer.observe(el);
        if (flow) observer.observe(flow);
      }
      onCleanup(() => {
        el.removeEventListener("pointerdown", onPointer);
        el.removeEventListener("pointermove", onPointer);
        el.removeEventListener("keydown", onKeyDown);
        observer?.disconnect();
      });
    },
    { immediate: true },
  );

  if (getCurrentInstance()) onUnmounted(dispose);

  return {
    autoFollow,
    showScrollToBottom,
    isNearBottom,
    isScrollLocked,
    handleScroll,
    onWheel,
    onTouchStart,
    onTouchMove,
    scrollToBottom,
    syncScrollPosition,
    scrollLiveFollowBodies,
    holdPositionOnResize,
    releaseFollow,
    beginScrollLock,
    endScrollLock,
    dispose,
  };
}
