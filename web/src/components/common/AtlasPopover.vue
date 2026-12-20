<script setup lang="ts">
import { computed, nextTick, onUnmounted, onUpdated, ref, useId, watch } from "vue";

type Side = "top" | "bottom";
type Align = "start" | "center" | "end";
type Variant = "popover" | "tooltip";

const props = withDefaults(
  defineProps<{
    /** popover 为卡片浮层；tooltip 为紧凑深色提示（默认 hover / passive / shrink / 0ms 关闭延迟）。 */
    variant?: Variant;
    /** click 为点击展开；hover 为悬停展开，并留出移入浮层的时间。 */
    trigger?: "click" | "hover";
    side?: Side;
    align?: Align;
    gap?: number;
    /** 悬停多久后展开。卡片网格可略加大，避免扫过时闪一下。 */
    openDelay?: number;
    /** 指针离开后多久收起。 */
    closeDelay?: number;
    maxWidth?: number;
    disabled?: boolean;
    /** 展开前同步判断。返回 false 时不打开，用来跳过没有被截断的内容。 */
    gate?: () => boolean;
    /** 只展示。不接指针，移入浮层不会保持打开，也不会挡住下面的点击。 */
    passive?: boolean;
    /** 按内容收缩宽度，不超过 maxWidth。 */
    shrink?: boolean;
  }>(),
  {
    variant: "popover",
    side: "bottom",
    align: "center",
    gap: 8,
    openDelay: 0,
    maxWidth: 420,
    disabled: false,
    passive: false,
    shrink: false,
  },
);

const isTooltip = computed(() => props.variant === "tooltip");
const effectiveTrigger = computed(() => props.trigger ?? (isTooltip.value ? "hover" : "click"));
const isPassive = computed(() => props.passive || isTooltip.value);
const isShrink = computed(() => props.shrink || isTooltip.value);
const effectiveCloseDelay = computed(() =>
  props.closeDelay !== undefined ? props.closeDelay : isTooltip.value ? 0 : 120,
);

const root = ref<HTMLElement | null>(null);
const panel = ref<HTMLElement | null>(null);
const open = ref(false);
const present = ref(false);
const placed = ref(false);
const placedSide = ref<Side>(props.side);
const progress = ref(0);
const coords = ref({ top: 0, left: 0, width: 280 });
const contentId = `atlas-popover-${useId()}`;

const motion = { value: 0, velocity: 0 };
let frame = 0;
let lastTick = 0;
let openTimer = 0;
let closeTimer = 0;

const describedBy = computed(() => (open.value ? contentId : undefined));
const panelRole = computed(() => (effectiveTrigger.value === "hover" ? "tooltip" : "dialog"));

const panelStyle = computed(() => {
  if (isTooltip.value) {
    return {
      top: `${coords.value.top}px`,
      left: `${coords.value.left}px`,
      width: `${coords.value.width}px`,
      visibility: (placed.value ? "visible" : "hidden") as "visible" | "hidden",
    };
  }
  const amount = Math.max(0, progress.value);
  const revealed = Math.min(1, amount);
  const shift = placedSide.value === "bottom" ? 8 : -8;
  const x = props.align === "start" ? "left" : props.align === "end" ? "right" : "center";
  const y = placedSide.value === "bottom" ? "top" : "bottom";
  return {
    top: `${coords.value.top}px`,
    left: `${coords.value.left}px`,
    width: `${coords.value.width}px`,
    transformOrigin: `${x} ${y}`,
    transform: `translateY(${(1 - revealed) * shift}px) scale(${0.94 + 0.06 * amount})`,
    opacity: String(Math.min(1, revealed)),
    visibility: (placed.value ? "visible" : "hidden") as "visible" | "hidden",
    clipPath: revealed > 0.98 ? "none" : morphClip(revealed),
  };
});

const bodyStyle = computed(() => {
  if (isTooltip.value) return {};
  const revealed = Math.min(1, Math.max(0, progress.value));
  return { opacity: String(Math.min(1, Math.max(0, (revealed - 0.22) / 0.78))) };
});

function morphClip(revealed: number) {
  const inset = 1 - revealed;
  if (placedSide.value === "bottom") {
    return `inset(${(inset * 30).toFixed(2)}% ${(inset * 6).toFixed(2)}% ${(inset * 62).toFixed(2)}% ${(inset * 6).toFixed(2)}% round 12px)`;
  }
  return `inset(${(inset * 62).toFixed(2)}% ${(inset * 6).toFixed(2)}% ${(inset * 30).toFixed(2)}% ${(inset * 6).toFixed(2)}% round 12px)`;
}

function reducedMotion() {
  return (
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function stepSpring(target: number, dt: number, duration: number, bounce: number) {
  const dampingRatio = Math.max(0.05, 1 - bounce);
  const omega = (2 * Math.PI) / Math.max(0.05, duration);
  const accel = -omega * omega * (motion.value - target) - 2 * dampingRatio * omega * motion.velocity;
  motion.velocity += accel * dt;
  motion.value += motion.velocity * dt;
}

function stopSpring() {
  if (frame) cancelAnimationFrame(frame);
  frame = 0;
}

function settle(target: number) {
  motion.value = target;
  motion.velocity = 0;
  progress.value = target;
  if (target === 0) {
    present.value = false;
    placed.value = false;
  }
}

function ensureSpring() {
  if (isTooltip.value || reducedMotion()) {
    stopSpring();
    settle(open.value ? 1 : 0);
    return;
  }
  if (frame) return;
  lastTick = 0;
  frame = requestAnimationFrame(tick);
}

function tick(now: number) {
  const dt = lastTick === 0 ? 0.016 : Math.min(0.032, (now - lastTick) / 1000);
  lastTick = now;
  const target = open.value ? 1 : 0;
  stepSpring(target, dt, open.value ? 0.3 : 0.21, 0.15);
  progress.value = motion.value;
  const settled = Math.abs(motion.value - target) < 0.004 && Math.abs(motion.velocity) < 0.04;
  if (settled) {
    frame = 0;
    settle(target);
    return;
  }
  frame = requestAnimationFrame(tick);
}

function place() {
  const trigger = root.value;
  const el = panel.value;
  if (!trigger || !el) return;
  const rect = trigger.getBoundingClientRect();
  const margin = 8;
  const maxWidth = Math.min(props.maxWidth, Math.max(160, window.innerWidth - margin * 2));
  let width: number;
  if (isShrink.value) {
    el.style.width = "max-content";
    el.style.maxWidth = `${maxWidth}px`;
    const measured = isTooltip.value
      ? Math.ceil(el.getBoundingClientRect().width) || el.scrollWidth
      : el.scrollWidth;
    width = Math.min(maxWidth, Math.max(isTooltip.value ? 0 : 160, measured));
  } else {
    el.style.maxWidth = "";
    width = Math.min(Math.max(rect.width || 280, Math.min(280, maxWidth)), maxWidth);
  }
  el.style.width = `${width}px`;
  const panelHeight = el.offsetHeight || el.scrollHeight;
  const gap = props.gap;
  const spaceBelow = window.innerHeight - rect.bottom - gap - margin;
  const spaceAbove = rect.top - gap - margin;
  let side: Side = props.side;
  if (side === "bottom" && panelHeight > spaceBelow && spaceAbove > spaceBelow) side = "top";
  if (side === "top" && panelHeight > spaceAbove && spaceBelow > spaceAbove) side = "bottom";
  placedSide.value = side;
  let left =
    props.align === "end"
      ? rect.right - width
      : props.align === "center"
        ? rect.left + (rect.width - width) / 2
        : rect.left;
  left = Math.min(Math.max(margin, left), window.innerWidth - width - margin);
  const rawTop = side === "bottom" ? rect.bottom + gap : rect.top - gap - panelHeight;
  const top = Math.min(Math.max(margin, rawTop), Math.max(margin, window.innerHeight - panelHeight - margin));
  const prev = coords.value;
  if (prev.top !== top || prev.left !== left || prev.width !== width) {
    coords.value = { top, left, width };
  }
}

function canOpen() {
  if (props.disabled) return false;
  return props.gate ? props.gate() : true;
}

async function reveal() {
  if (!canOpen()) return;
  open.value = true;
  present.value = true;
  await nextTick();
  if (!open.value || !canOpen()) {
    open.value = false;
    settle(0);
    stopSpring();
    return;
  }
  place();
  placed.value = true;
  ensureSpring();
}

function scheduleOpen() {
  window.clearTimeout(closeTimer);
  window.clearTimeout(openTimer);
  if (props.openDelay <= 0) {
    void reveal();
    return;
  }
  openTimer = window.setTimeout(() => {
    void reveal();
  }, props.openDelay);
}

function scheduleClose() {
  window.clearTimeout(openTimer);
  window.clearTimeout(closeTimer);
  const delay = effectiveTrigger.value === "hover" ? effectiveCloseDelay.value : 0;
  if (delay <= 0) {
    open.value = false;
    ensureSpring();
    return;
  }
  closeTimer = window.setTimeout(() => {
    open.value = false;
    ensureSpring();
  }, delay);
}

function hovering(event: PointerEvent) {
  if (event.pointerType === "touch") return false;
  if (event.pointerType === "pen" && event.buttons !== 0) return false;
  return true;
}

function onEnter(event: PointerEvent) {
  if (effectiveTrigger.value !== "hover" || !hovering(event) || !canOpen()) return;
  scheduleOpen();
}

function onLeave(event: PointerEvent) {
  if (effectiveTrigger.value !== "hover" || !hovering(event)) return;
  scheduleClose();
}

function isFocusVisible(target: EventTarget | null) {
  if (!(target instanceof HTMLElement)) return false;
  try {
    return target.matches(":focus-visible");
  } catch {
    return true;
  }
}

function onFocusIn(event: FocusEvent) {
  if (effectiveTrigger.value !== "hover" || !canOpen()) return;
  if (isTooltip.value && !isFocusVisible(event.target)) return;
  scheduleOpen();
}

function onFocusOut(event: FocusEvent) {
  if (effectiveTrigger.value !== "hover") return;
  const next = event.relatedTarget;
  if (next instanceof Node && (root.value?.contains(next) || panel.value?.contains(next))) return;
  scheduleClose();
}

function onRootClick() {
  if (effectiveTrigger.value !== "click" || !canOpen()) return;
  if (open.value) scheduleClose();
  else scheduleOpen();
}

function onDocPointer(event: PointerEvent) {
  if (!open.value || effectiveTrigger.value !== "click") return;
  const target = event.target;
  if (!(target instanceof Node)) return;
  if (root.value?.contains(target) || panel.value?.contains(target)) return;
  open.value = false;
  ensureSpring();
}

function onKey(event: KeyboardEvent) {
  if (event.key === "Escape" && (open.value || present.value)) {
    open.value = false;
    ensureSpring();
  }
}

function onViewportChange() {
  if (present.value) place();
}

watch(open, (value) => {
  const anchor = root.value?.querySelector("a,button");
  if (anchor instanceof HTMLElement) {
    if (value) anchor.setAttribute("aria-describedby", contentId);
    else anchor.removeAttribute("aria-describedby");
  }
});

function removeGlobalListeners() {
  window.removeEventListener("scroll", onViewportChange, true);
  window.removeEventListener("resize", onViewportChange);
  document.removeEventListener("pointerdown", onDocPointer);
  document.removeEventListener("keydown", onKey);
}

watch(present, (value) => {
  if (value) {
    window.addEventListener("scroll", onViewportChange, true);
    window.addEventListener("resize", onViewportChange);
    document.addEventListener("pointerdown", onDocPointer);
    document.addEventListener("keydown", onKey);
    return;
  }
  removeGlobalListeners();
});

onUpdated(() => {
  if (present.value && isShrink.value) place();
});

watch(
  () => props.disabled,
  (value) => {
    if (!value) return;
    window.clearTimeout(openTimer);
    window.clearTimeout(closeTimer);
    open.value = false;
    settle(0);
    stopSpring();
  },
);

onUnmounted(() => {
  window.clearTimeout(openTimer);
  window.clearTimeout(closeTimer);
  stopSpring();
  removeGlobalListeners();
  present.value = false;
});
</script>

<template>
  <div
    ref="root"
    class="atlas-popover"
    :class="{ 'is-tooltip': isTooltip }"
    @pointerenter="onEnter"
    @pointerleave="onLeave"
    @focusin="onFocusIn"
    @focusout="onFocusOut"
    @click="onRootClick"
  >
    <slot name="trigger" :open="open" :described-by="describedBy" />
  </div>
  <Teleport to="body">
    <div
      v-if="present"
      :id="contentId"
      ref="panel"
      class="atlas-popover-panel"
      :class="{ 'is-passive': isPassive, 'is-tooltip': isTooltip, 'is-placed': placed }"
      :data-side="placedSide"
      :role="panelRole"
      :aria-modal="panelRole === 'dialog' ? false : undefined"
      :style="panelStyle"
      @pointerenter="onEnter"
      @pointerleave="onLeave"
    >
      <div class="atlas-popover-body" :style="bodyStyle">
        <slot />
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.atlas-popover {
  display: block;
  min-width: 0;
  height: 100%;
}

.atlas-popover.is-tooltip {
  display: inline-flex;
  align-items: center;
  flex: none;
  height: auto;
  line-height: 1;
}

.atlas-popover:not(.is-tooltip) > :slotted(*) {
  height: 100%;
  box-sizing: border-box;
}

.atlas-popover-panel {
  position: fixed;
  z-index: 1200;
  box-sizing: border-box;
  padding: 14px 16px;
  border: 1px solid var(--line-strong, var(--line));
  border-radius: 13px;
  background: var(--overlay-bg, var(--bg, #fff));
  color: var(--ink, #18181b);
  box-shadow:
    0 2px 8px rgba(0, 0, 0, 0.06),
    0 14px 28px rgba(0, 0, 0, 0.08);
  pointer-events: auto;
}

.atlas-popover-panel.is-passive {
  pointer-events: none;
}

.atlas-popover-body {
  max-height: min(60vh, 320px);
  overflow: auto;
}

.atlas-popover-panel.is-tooltip {
  padding: 5px 10px;
  border: 0;
  border-radius: var(--r-sm, 7px);
  background: var(--ink, #0b0c0e);
  color: var(--bg, #ffffff);
  font-size: 12px;
  font-weight: 550;
  line-height: 1.3;
  white-space: nowrap;
  box-shadow: var(--shadow-md);
}

.atlas-popover-panel.is-tooltip .atlas-popover-body {
  max-height: none;
  overflow: visible;
}

.atlas-popover-panel.is-tooltip.is-placed {
  animation: atlas-tooltip-in-top 80ms cubic-bezier(0.2, 0, 0, 1) both;
}

.atlas-popover-panel.is-tooltip[data-side="bottom"].is-placed {
  animation-name: atlas-tooltip-in-bottom;
}

@keyframes atlas-tooltip-in-top {
  from {
    opacity: 0;
    transform: translateY(2px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes atlas-tooltip-in-bottom {
  from {
    opacity: 0;
    transform: translateY(-2px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (prefers-reduced-motion: reduce) {
  .atlas-popover-panel.is-tooltip.is-placed {
    animation: none;
  }
}
</style>
