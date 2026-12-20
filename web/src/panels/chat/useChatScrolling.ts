import { nextTick, onUnmounted, ref, watch, type ComputedRef, type Ref } from "vue";
import { useChatStickToBottom } from "@/composables/useChatStickToBottom";
import type { DisplayMessage } from "@/types/message";

export type ScrollShade = "none" | "top" | "bottom" | "both";

export interface ChatScrollingOptions {
  listRef: Ref<HTMLElement | null>;
  messages: ComputedRef<DisplayMessage[]>;
  historyLoading: ComputedRef<boolean>;
  historyLoadingOlder: ComputedRef<boolean>;
  historyHasMore: ComputedRef<boolean>;
  userNavItems: ComputedRef<Array<{ id: string }>>;
  onLoadOlder: () => void;
}

/** Prefetch earlier page well before hitting the top ceiling for seamless scrolling. */
const OLDER_PREFETCH_THRESHOLD_PX = 360;

type OlderScrollAnchor = {
  turnId: string;
  offsetTop: number;
  scrollTop: number;
  scrollHeight: number;
};

/**
 * Manages scroll shade gradients, stick-to-bottom tracking, older-history scroll
 * anchor restoration, and IntersectionObserver scroll-spy for the message nav rail.
 */
export function useChatScrolling(options: ChatScrollingOptions) {
  const { listRef } = options;

  const shade = ref<ScrollShade>("none");
  const activeUserMessageId = ref<string | null>(null);

  let scrollSpyObserver: IntersectionObserver | null = null;
  let olderScrollAnchor: OlderScrollAnchor | null = null;
  let olderRestoreFrame: number | null = null;

  function syncShade() {
    const el = listRef.value;
    if (!el || el.scrollHeight - el.clientHeight <= 2) {
      shade.value = "none";
      return;
    }
    const top = el.scrollTop > 2;
    const bottom = el.scrollTop + el.clientHeight < el.scrollHeight - 2;
    shade.value = top && bottom ? "both" : bottom ? "bottom" : top ? "top" : "none";
  }

  watch(
    listRef,
    (el, _prev, onCleanup) => {
      if (!el || typeof ResizeObserver === "undefined") {
        syncShade();
        return;
      }
      const observer = new ResizeObserver(() => syncShade());
      observer.observe(el);
      const flow = el.querySelector(".chat-flow");
      if (flow) observer.observe(flow);
      syncShade();
      onCleanup(() => observer.disconnect());
    },
    { immediate: true },
  );

  function lastUserNavId(): string | null {
    const items = options.userNavItems.value;
    return items[items.length - 1]?.id ?? null;
  }

  function markLatestUserMessage() {
    const lastId = lastUserNavId();
    if (lastId) activeUserMessageId.value = lastId;
  }

  const {
    autoFollow,
    showScrollToBottom,
    isScrollLocked,
    handleScroll,
    onWheel,
    onTouchStart,
    onTouchMove,
    scrollToBottom,
    syncScrollPosition,
    releaseFollow,
    beginScrollLock,
    endScrollLock,
  } = useChatStickToBottom({
    listRef,
    onPinned: markLatestUserMessage,
  });

  function requestOlder() {
    if (
      options.historyLoading.value ||
      options.historyLoadingOlder.value ||
      !options.historyHasMore.value
    ) {
      return;
    }
    options.onLoadOlder();
  }

  function onScroll() {
    syncShade();
    handleScroll();
    if (isScrollLocked() || autoFollow.value) return;
    const el = listRef.value;
    if (
      !el ||
      options.historyLoading.value ||
      options.historyLoadingOlder.value ||
      !options.historyHasMore.value
    ) {
      return;
    }
    if (el.scrollTop <= OLDER_PREFETCH_THRESHOLD_PX) requestOlder();
  }

  function hasOlderScrollAnchor(): boolean {
    return olderScrollAnchor !== null;
  }

  function cancelOlderRestore() {
    if (olderRestoreFrame !== null) {
      window.cancelAnimationFrame(olderRestoreFrame);
      olderRestoreFrame = null;
      endScrollLock();
    }
    olderScrollAnchor = null;
  }

  function firstVisibleAnchoredTurn(container: HTMLElement): HTMLElement | null {
    const turns = container.querySelectorAll<HTMLElement>(".turn[data-turn-id]");
    for (const node of turns) {
      if (node.offsetTop + node.offsetHeight > container.scrollTop + 1) return node;
    }
    return turns[0] ?? null;
  }

  function captureOlderScrollAnchor() {
    const el = listRef.value;
    if (!el) {
      olderScrollAnchor = null;
      return;
    }
    const turn = firstVisibleAnchoredTurn(el);
    olderScrollAnchor = {
      turnId: turn?.dataset.turnId || "",
      offsetTop: turn?.offsetTop ?? 0,
      scrollTop: el.scrollTop,
      scrollHeight: el.scrollHeight,
    };
  }

  function measureAnchorOffset(el: HTMLElement, anchor: OlderScrollAnchor): number | null {
    if (!anchor.turnId) return null;
    const node = el.querySelector(
      `.turn[data-turn-id="${CSS.escape(anchor.turnId)}"]`,
    ) as HTMLElement | null;
    return node ? node.offsetTop : null;
  }

  function applyOlderScrollAnchor() {
    const el = listRef.value;
    const anchor = olderScrollAnchor;
    if (!el || !anchor) return;
    const nodeOffset = measureAnchorOffset(el, anchor);
    if (nodeOffset !== null) {
      syncScrollPosition(Math.max(0, nodeOffset - (anchor.offsetTop - anchor.scrollTop)));
      return;
    }
    // Fallback when the top turn merged across a page boundary and changed data-turn-id.
    const delta = el.scrollHeight - anchor.scrollHeight;
    if (delta !== 0) {
      syncScrollPosition(Math.max(0, anchor.scrollTop + delta));
    }
  }

  function restoreOlderScrollAnchor() {
    if (olderRestoreFrame !== null) {
      window.cancelAnimationFrame(olderRestoreFrame);
      olderRestoreFrame = null;
    }
    beginScrollLock();
    applyOlderScrollAnchor();
    const el = listRef.value;
    const anchor = olderScrollAnchor;
    const settledHeight = el?.scrollHeight ?? 0;
    const settledNodeOffset = el && anchor ? measureAnchorOffset(el, anchor) : null;
    olderRestoreFrame = window.requestAnimationFrame(() => {
      olderRestoreFrame = null;
      const currentEl = listRef.value;
      const currentAnchor = olderScrollAnchor;
      if (currentEl && currentAnchor) {
        const nextHeight = currentEl.scrollHeight;
        const nextNodeOffset = measureAnchorOffset(currentEl, currentAnchor);
        // Only re-adjust when late layout actually shifted, preserving trackpad inertia.
        if (nextNodeOffset !== null && settledNodeOffset !== null) {
          const diff = nextNodeOffset - settledNodeOffset;
          if (Math.abs(diff) > 1) syncScrollPosition(Math.max(0, currentEl.scrollTop + diff));
        } else {
          const diff = nextHeight - settledHeight;
          if (Math.abs(diff) > 1) syncScrollPosition(Math.max(0, currentEl.scrollTop + diff));
        }
      }
      olderScrollAnchor = null;
      // Keep scrollLock briefly across the browser's async post-mutation scroll event.
      endScrollLock(120);
    });
  }

  // Capture right BEFORE Vue patches the DOM for a prepended older page so we keep
  // the reader's live scrollTop (including any movement while the fetch was in flight).
  watch(
    () =>
      [
        options.messages.value[0]?.id ?? "",
        options.messages.value.length,
        options.historyLoadingOlder.value,
        options.historyHasMore.value,
      ] as const,
    ([headId, len, loading, hasMore], [prevHeadId, prevLen, prevLoading, prevHasMore]) => {
      const prepended = Boolean(prevHeadId) && headId !== prevHeadId && len > prevLen;
      const finishedLoading = prevLoading && !loading;
      if (
        (prepended && (loading || prevLoading)) ||
        (finishedLoading && (prepended || hasMore !== prevHasMore))
      ) {
        captureOlderScrollAnchor();
      }
    },
    { flush: "pre" },
  );

  watch(
    () =>
      [
        options.messages.value[0]?.id ?? "",
        options.messages.value.length,
        options.historyLoadingOlder.value,
        options.historyHasMore.value,
      ] as const,
    ([headId, len, loading, hasMore], [prevHeadId, prevLen, prevLoading, prevHasMore]) => {
      if (!olderScrollAnchor) return;
      const prepended = Boolean(prevHeadId) && headId !== prevHeadId && len > prevLen;
      const finishedLoading = prevLoading && !loading;
      if (
        (prepended && (loading || prevLoading)) ||
        (finishedLoading && (prepended || hasMore !== prevHasMore))
      ) {
        restoreOlderScrollAnchor();
      }
    },
    { flush: "post" },
  );

  function handleScrollToBottomClick() {
    scrollToBottom(true, { immediate: true });
  }

  function messageSelector(messageId: string): string {
    return `[data-message-id="${CSS.escape(messageId)}"]`;
  }

  function scrollToMessage(messageId: string) {
    releaseFollow();
    void nextTick(() => {
      const container = listRef.value;
      const el = container?.querySelector(messageSelector(messageId)) as HTMLElement | null;
      if (!el || !container) return;
      beginScrollLock();
      el.scrollIntoView({ block: "start", behavior: "smooth" });
      activeUserMessageId.value = messageId;
      endScrollLock(480);
    });
  }

  function teardownScrollSpy() {
    scrollSpyObserver?.disconnect();
    scrollSpyObserver = null;
  }

  function setupScrollSpy() {
    teardownScrollSpy();
    const container = listRef.value;
    if (!container) return;

    const userEls = container.querySelectorAll('[data-message-id][data-is-user="true"]');
    if (userEls.length === 0) {
      activeUserMessageId.value = null;
      return;
    }

    scrollSpyObserver = new IntersectionObserver(
      (entries) => {
        if (autoFollow.value) {
          markLatestUserMessage();
          return;
        }
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio);
        if (visible.length === 0) return;
        const id = visible[0]?.target.getAttribute("data-message-id");
        if (id) activeUserMessageId.value = id;
      },
      {
        root: container,
        threshold: [0, 0.1, 0.25, 0.5, 0.75, 1],
        rootMargin: "-15% 0px -55% 0px",
      },
    );

    userEls.forEach((el) => scrollSpyObserver?.observe(el));

    const ids = new Set(
      [...userEls].map((el) => el.getAttribute("data-message-id")).filter(Boolean),
    );
    if (
      autoFollow.value ||
      !activeUserMessageId.value ||
      !ids.has(activeUserMessageId.value)
    ) {
      const lastId =
        lastUserNavId() ?? userEls[userEls.length - 1]?.getAttribute("data-message-id");
      if (lastId) activeUserMessageId.value = lastId;
    }
  }

  watch(
    () => options.userNavItems.value.map((item) => item.id).join("|"),
    () => {
      void nextTick(() => setupScrollSpy());
    },
  );

  onUnmounted(() => {
    cancelOlderRestore();
    teardownScrollSpy();
  });

  return {
    shade,
    activeUserMessageId,
    showScrollToBottom,
    onScroll,
    onWheel,
    onTouchStart,
    onTouchMove,
    requestOlder,
    scrollToBottom,
    scrollToMessage,
    handleScrollToBottomClick,
    setupScrollSpy,
    teardownScrollSpy,
    cancelOlderRestore,
    hasOlderScrollAnchor,
  };
}
