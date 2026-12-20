import { computed, nextTick, onMounted, onUnmounted, ref, watch, type ComputedRef, type CSSProperties, type Ref } from "vue";
import { useWorkspaceLayout } from "@/composables/useWorkspaceLayout";
import { workspaceDrawerDuration } from "@/composables/useWorkspaceDrawer";
import { benchCenterOpenWidth, benchPaneGridTemplate } from "@/lib/benchPaneGrid";

const LEFT_SHARE_DEFAULT = 0.25;
const LEFT_MIN_WITHOUT_PREVIEW = 240;
const CHAT_MIN_WITHOUT_PREVIEW = 440;
const LEFT_TOP_MIN_PX = 200;
const LEFT_BOT_MIN_PX = 200;

const CHAT_FAB_SIZE = 50;
const CHAT_FAB_RIGHT = 24;
const CHAT_FAB_BOTTOM = 60;
const CHAT_FLY_MS = 1100;
const CHAT_FLY_EASE_OUT = "cubic-bezier(0.33, 0.02, 0.15, 1)";
const CHAT_FLY_EASE_IN = "cubic-bezier(0.22, 1, 0.32, 1)";

export interface BenchLayoutOptions {
  centerVisible: ComputedRef<boolean>;
  selectedProjectId: ComputedRef<string | null>;
  panesRef: Ref<HTMLElement | null>;
  leftPaneRef: Ref<HTMLElement | null>;
  chatColRef: Ref<HTMLElement | null>;
}

function prefersReducedMotion(): boolean {
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function fabDestination() {
  return {
    left: window.innerWidth - CHAT_FAB_RIGHT - CHAT_FAB_SIZE,
    top: window.innerHeight - CHAT_FAB_BOTTOM - CHAT_FAB_SIZE,
  };
}

function chatFlyFrames(dx: number, dy: number, sx: number, sy: number): Keyframe[] {
  const midSx = Math.min(1, sx * 3.4);
  const midSy = Math.min(1, sy * 3.4);
  return [
    {
      transform: "translate(0px, 0px) scale(1, 1)",
      borderRadius: "0px",
      boxShadow: "0 0 0 rgb(0 0 0 / 0)",
      offset: 0,
    },
    {
      transform: "translate(6px, 14px) scale(0.97, 0.97)",
      borderRadius: "14px",
      boxShadow: "0 10px 28px rgb(15 23 42 / 0.12)",
      offset: 0.16,
    },
    {
      transform: `translate(${dx * 0.22}px, ${dy * 0.68}px) scale(${midSx}, ${midSy})`,
      borderRadius: "22px",
      boxShadow: "0 16px 40px rgb(15 23 42 / 0.18)",
      offset: 0.52,
    },
    {
      transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`,
      borderRadius: "50%",
      boxShadow: "0 8px 20px rgb(15 23 42 / 0.22)",
      offset: 1,
    },
  ];
}

function reverseChatFlyFrames(dx: number, dy: number, sx: number, sy: number): Keyframe[] {
  return chatFlyFrames(dx, dy, sx, sy)
    .map((frame) => ({ ...frame, offset: 1 - Number(frame.offset ?? 0) }))
    .sort((a, b) => Number(a.offset) - Number(b.offset));
}

function clampLeftSplitTop(topPx: number, height: number): number {
  if (height <= 0) return topPx;
  const reserved = LEFT_TOP_MIN_PX + LEFT_BOT_MIN_PX;
  if (height <= reserved) {
    return height * (LEFT_TOP_MIN_PX / reserved);
  }
  return Math.min(height - LEFT_BOT_MIN_PX, Math.max(LEFT_TOP_MIN_PX, topPx));
}

/**
 * Owns ProjectWorkspaceShell's responsive narrow breakpoints, 3-column split-pane
 * resize/animation, and chat-column collapse/expand FLIP bubble motion.
 */
export function useBenchLayout(options: BenchLayoutOptions) {
  const { centerVisible, panesRef, leftPaneRef, chatColRef } = options;
  const {
    leftWidth,
    rightWidth,
    leftSplitRatio,
    rightRailVisible,
    setLeftWidth,
    setRightWidth,
    setLeftSplitRatio,
  } = useWorkspaceLayout();
  // 对话列折叠只在当前停留期间有效；重新进入项目始终打开工作空间/计算 + 对话。
  rightRailVisible.value = true;

  const isNarrow = ref(false);
  const mobilePane = ref<"left" | "center" | "chat">("chat");
  const mobilePaneCount = computed(() => (centerVisible.value ? 3 : 2));
  const mobilePaneIndex = computed(() => {
    if (mobilePane.value === "left") return 0;
    if (!centerVisible.value) return 1;
    return mobilePane.value === "center" ? 1 : 2;
  });

  const gridCenterOpen = ref(centerVisible.value);
  const centerAnimating = ref(false);
  let centerAnimTimer: number | null = null;
  let centerAnimFrame = 0;

  const panesWidth = ref(0);
  /** Ratio override while preview is closed; not persisted. */
  const leftShareOverride = ref<number | null>(null);
  const activeResize = ref<"left" | "right" | "left-split" | null>(null);

  const collapsingChat = ref(false);
  const expandingChat = ref(false);
  const chatFlyStyle = ref<CSSProperties | undefined>();
  const chatBubbleSkipEnter = ref(false);
  const chatBubbleHint = ref(false);
  let collapseFlyTimer: number | null = null;
  let collapseAnimation: Animation | null = null;
  let chatBubbleHintTimer: number | null = null;
  let narrowQuery: MediaQueryList | null = null;
  let panesObserver: ResizeObserver | null = null;

  function clearCenterAnimation() {
    if (centerAnimTimer != null) {
      window.clearTimeout(centerAnimTimer);
      centerAnimTimer = null;
    }
    if (centerAnimFrame) {
      cancelAnimationFrame(centerAnimFrame);
      centerAnimFrame = 0;
    }
  }

  function playCenterToggle(open: boolean) {
    const duration = workspaceDrawerDuration();
    if (isNarrow.value || duration <= 0 || panesWidth.value < 12) {
      clearCenterAnimation();
      gridCenterOpen.value = open;
      centerAnimating.value = false;
      return;
    }
    if (gridCenterOpen.value === open && !centerAnimating.value) return;
    centerAnimating.value = true;
    clearCenterAnimation();
    void nextTick(() => {
      centerAnimFrame = requestAnimationFrame(() => {
        gridCenterOpen.value = open;
        centerAnimFrame = 0;
      });
    });
    centerAnimTimer = window.setTimeout(() => {
      centerAnimating.value = false;
      centerAnimTimer = null;
    }, duration + 40);
  }

  function panesUsableWidth(): number {
    if (panesWidth.value > 0) return panesWidth.value;
    return typeof window === "undefined" ? 1280 : window.innerWidth;
  }

  function clampLeftShare(share: number, containerWidth = panesUsableWidth()): number {
    const usable = Math.max(1, containerWidth);
    const min = Math.min(0.5, LEFT_MIN_WITHOUT_PREVIEW / usable);
    const max = Math.max(0.5, 1 - CHAT_MIN_WITHOUT_PREVIEW / usable);
    return Math.min(max, Math.max(min, share));
  }

  const layoutLeftShare = computed(() =>
    clampLeftShare(leftShareOverride.value ?? LEFT_SHARE_DEFAULT),
  );

  const leftPaneStyle = computed(
    () =>
      ({
        "--left-top-share": String(leftSplitRatio.value),
        "--left-bot-share": String(1 - leftSplitRatio.value),
      }) as CSSProperties,
  );

  const panesStyle = computed<CSSProperties>(() => {
    const chatVisible = rightRailVisible.value;
    const template = benchPaneGridTemplate({
      narrow: isNarrow.value,
      leftVisible: true,
      centerOpen: gridCenterOpen.value,
      chatVisible,
      panesWidth: panesWidth.value,
      leftWidth: leftWidth.value,
      rightWidth: rightWidth.value,
      leftShare: layoutLeftShare.value,
    });
    if (!template) return {};
    const style: Record<string, string> = { gridTemplateColumns: template };
    if (chatVisible) {
      style["--center-pane-w"] = `${benchCenterOpenWidth({
        panesWidth: panesWidth.value,
        leftWidth: leftWidth.value,
        rightWidth: rightWidth.value,
      })}px`;
      style["--ws-drawer-dur"] = `${workspaceDrawerDuration()}ms`;
    }
    return style as CSSProperties;
  });

  function clearChatBubbleHint() {
    if (chatBubbleHintTimer != null) {
      window.clearTimeout(chatBubbleHintTimer);
      chatBubbleHintTimer = null;
    }
    chatBubbleHint.value = false;
  }

  function revealChatBubbleHint() {
    clearChatBubbleHint();
    chatBubbleHint.value = true;
    chatBubbleHintTimer = window.setTimeout(() => {
      chatBubbleHint.value = false;
      chatBubbleHintTimer = null;
    }, 2400);
  }

  function clearCollapseFly() {
    if (collapseFlyTimer != null) {
      window.clearTimeout(collapseFlyTimer);
      collapseFlyTimer = null;
    }
    collapseAnimation?.cancel();
    collapseAnimation = null;
    const el = chatColRef.value;
    if (el) {
      el.getAnimations().forEach((anim) => anim.cancel());
    }
    collapsingChat.value = false;
    expandingChat.value = false;
    chatFlyStyle.value = undefined;
  }

  const showChatBubble = computed(
    () =>
      !isNarrow.value &&
      centerVisible.value &&
      !rightRailVisible.value &&
      !collapsingChat.value &&
      !expandingChat.value,
  );

  const chatColumnShown = computed(() =>
    isNarrow.value
      ? mobilePane.value === "chat"
      : rightRailVisible.value || collapsingChat.value || expandingChat.value,
  );

  function finishCollapseFly() {
    collapsingChat.value = false;
    chatFlyStyle.value = undefined;
    collapseAnimation = null;
    collapseFlyTimer = null;
    void nextTick(() => {
      chatColRef.value?.getAnimations().forEach((anim) => anim.cancel());
      chatBubbleSkipEnter.value = false;
      revealChatBubbleHint();
    });
  }

  function finishExpandFly() {
    expandingChat.value = false;
    chatFlyStyle.value = undefined;
    collapseAnimation = null;
    collapseFlyTimer = null;
    chatBubbleSkipEnter.value = false;
    void nextTick(() => {
      chatColRef.value?.getAnimations().forEach((anim) => anim.cancel());
    });
  }

  function playChatFly(el: HTMLElement, keyframes: Keyframe[], easing: string, onDone: () => void) {
    collapseAnimation = el.animate(keyframes, {
      duration: CHAT_FLY_MS,
      easing,
      fill: "both",
    });
    collapseAnimation.onfinish = () => onDone();
    collapseFlyTimer = window.setTimeout(() => onDone(), CHAT_FLY_MS + 80);
  }

  function collapseChat() {
    const el = chatColRef.value;
    const rect = el?.getBoundingClientRect();
    if (
      !el ||
      prefersReducedMotion() ||
      !rect ||
      rect.width < 12 ||
      rect.height < 12 ||
      typeof el.animate !== "function"
    ) {
      rightRailVisible.value = false;
      revealChatBubbleHint();
      return;
    }

    clearCollapseFly();
    chatBubbleSkipEnter.value = true;
    collapsingChat.value = true;
    chatFlyStyle.value = {
      position: "fixed",
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
      zIndex: "190",
      margin: "0",
      overflow: "hidden",
      transformOrigin: "top left",
    };
    rightRailVisible.value = false;

    const dest = fabDestination();
    const dx = dest.left - rect.left;
    const dy = dest.top - rect.top;
    const sx = CHAT_FAB_SIZE / rect.width;
    const sy = CHAT_FAB_SIZE / rect.height;

    void nextTick(() => {
      if (!collapsingChat.value || !chatColRef.value) return;
      playChatFly(chatColRef.value, chatFlyFrames(dx, dy, sx, sy), CHAT_FLY_EASE_OUT, () => {
        if (collapsingChat.value) finishCollapseFly();
      });
    });
  }

  function expandChat() {
    clearChatBubbleHint();
    if (prefersReducedMotion()) {
      clearCollapseFly();
      chatBubbleSkipEnter.value = false;
      rightRailVisible.value = true;
      return;
    }

    clearCollapseFly();
    chatBubbleSkipEnter.value = true;
    expandingChat.value = true;
    rightRailVisible.value = true;
    chatFlyStyle.value = {
      transformOrigin: "top left",
      overflow: "hidden",
      zIndex: "190",
    };

    void nextTick(() => {
      const el = chatColRef.value;
      if (!expandingChat.value || !el || typeof el.animate !== "function") {
        finishExpandFly();
        return;
      }
      const last = el.getBoundingClientRect();
      if (last.width < 12 || last.height < 12) {
        finishExpandFly();
        return;
      }
      const dest = fabDestination();
      const dx = dest.left - last.left;
      const dy = dest.top - last.top;
      const sx = CHAT_FAB_SIZE / last.width;
      const sy = CHAT_FAB_SIZE / last.height;
      playChatFly(el, reverseChatFlyFrames(dx, dy, sx, sy), CHAT_FLY_EASE_IN, () => {
        if (expandingChat.value) finishExpandFly();
      });
    });
  }

  let resizeState: {
    side: "left" | "right" | "left-split";
    startX: number;
    startY: number;
    startWidth: number;
    startShare: number;
    startTopPx: number;
    railHeight: number;
  } | null = null;

  function onResizeMove(event: PointerEvent) {
    if (!resizeState) return;
    event.preventDefault();
    if (resizeState.side === "left-split") {
      const height = resizeState.railHeight;
      if (height <= 0) return;
      const topPx = clampLeftSplitTop(
        resizeState.startTopPx + (event.clientY - resizeState.startY),
        height,
      );
      setLeftSplitRatio(topPx / height);
      return;
    }
    const delta = event.clientX - resizeState.startX;
    if (resizeState.side === "left") {
      if (centerVisible.value) setLeftWidth(resizeState.startWidth + delta);
      else {
        const usable = panesUsableWidth();
        leftShareOverride.value = clampLeftShare(resizeState.startShare + delta / usable, usable);
      }
    } else {
      setRightWidth(resizeState.startWidth - delta);
    }
  }

  function stopResize() {
    resizeState = null;
    activeResize.value = null;
    document.body.classList.remove("atlas-resizing", "atlas-resizing-col", "atlas-resizing-row");
    window.removeEventListener("pointermove", onResizeMove);
    window.removeEventListener("pointerup", stopResize);
    window.removeEventListener("pointercancel", stopResize);
  }

  function beginResizeListeners() {
    document.body.classList.add("atlas-resizing");
    window.addEventListener("pointermove", onResizeMove);
    window.addEventListener("pointerup", stopResize);
    window.addEventListener("pointercancel", stopResize);
  }

  function startResize(side: "left" | "right", event: PointerEvent) {
    event.preventDefault();
    (event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId);
    resizeState = {
      side,
      startX: event.clientX,
      startY: event.clientY,
      startWidth: side === "left" ? leftWidth.value : rightWidth.value,
      startShare: layoutLeftShare.value,
      startTopPx: 0,
      railHeight: 0,
    };
    activeResize.value = side;
    document.body.classList.add("atlas-resizing-col");
    beginResizeListeners();
  }

  function startLeftSplitResize(event: PointerEvent) {
    event.preventDefault();
    (event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId);
    const height = leftPaneRef.value?.clientHeight ?? 0;
    resizeState = {
      side: "left-split",
      startX: event.clientX,
      startY: event.clientY,
      startWidth: 0,
      startShare: leftSplitRatio.value,
      startTopPx: leftSplitRatio.value * height,
      railHeight: height,
    };
    activeResize.value = "left-split";
    document.body.classList.add("atlas-resizing-row");
    beginResizeListeners();
  }

  watch(centerVisible, (open) => {
    leftShareOverride.value = null;
    if (!open) {
      if (!rightRailVisible.value) rightRailVisible.value = true;
      if (mobilePane.value === "center") mobilePane.value = "chat";
    }
    playCenterToggle(open);
  });

  watch(options.selectedProjectId, () => {
    rightRailVisible.value = true;
  });

  function syncNarrow(matches: boolean) {
    if (matches && (collapsingChat.value || expandingChat.value)) clearCollapseFly();
    isNarrow.value = matches;
  }

  function onNarrowChange(event: MediaQueryListEvent) {
    syncNarrow(event.matches);
  }

  onMounted(() => {
    narrowQuery = window.matchMedia("(max-width: 960px)");
    syncNarrow(narrowQuery.matches);
    narrowQuery.addEventListener("change", onNarrowChange);
    const panes = panesRef.value;
    if (panes && typeof ResizeObserver !== "undefined") {
      panesWidth.value = panes.clientWidth;
      panesObserver = new ResizeObserver((entries) => {
        const width = entries[0]?.contentRect.width;
        if (typeof width === "number" && width > 0) panesWidth.value = width;
      });
      panesObserver.observe(panes);
    }
  });

  onUnmounted(() => {
    stopResize();
    narrowQuery?.removeEventListener("change", onNarrowChange);
    panesObserver?.disconnect();
    panesObserver = null;
    clearCenterAnimation();
    clearCollapseFly();
    clearChatBubbleHint();
  });

  function showCenterPane() {
    if (isNarrow.value) mobilePane.value = "center";
  }

  function showChatPane() {
    if (isNarrow.value) {
      mobilePane.value = "chat";
    } else if (!rightRailVisible.value) {
      expandChat();
    }
  }

  return {
    isNarrow,
    mobilePane,
    mobilePaneCount,
    mobilePaneIndex,
    gridCenterOpen,
    centerAnimating,
    activeResize,
    leftPaneStyle,
    panesStyle,
    collapsingChat,
    expandingChat,
    chatFlyStyle,
    chatBubbleSkipEnter,
    chatBubbleHint,
    showChatBubble,
    chatColumnShown,
    collapseChat,
    expandChat,
    startResize,
    startLeftSplitResize,
    showCenterPane,
    showChatPane,
  };
}
