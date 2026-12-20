<template>
  <div
    class="file-tab-bar"
    :data-overflow="overflowAttr || undefined"
  >
    <slot name="leading" />
    <button
      v-if="canCloseAll"
      type="button"
      class="file-tab-close-all"
      :title="t('chat.tabs.closeAllPreviews')"
      :aria-label="t('chat.tabs.closeAllPreviews')"
      @click="$emit('close-all')"
    >
      <AtlasIcon name="i-close-all" size="sm" class="file-tab-close-all-icon" />
    </button>
    <div class="file-tab-main">
      <nav
        ref="stripRef"
        class="file-tab-strip"
        :aria-label="ariaLabel || t('chat.tabs.label')"
        role="tablist"
        @wheel="onWheel"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerUp"
        @click.capture="onClickCapture"
        @scroll.passive="updateOverflow"
      >
        <template v-for="(item, index) in items" :key="item.id">
          <span
            v-if="index > 0"
            class="file-tab-slot"
            :class="{ hidden: isActive(item.id) || isActive(items[index - 1]?.id) }"
            aria-hidden="true"
          />
          <FileTabChip
            :item="item"
            :active="isActive(item.id)"
            @activate="$emit('activate', item.id)"
            @close="$emit('close', item.id)"
            @contextmenu="$emit('context-menu', $event, item.id)"
          />
        </template>
      </nav>
      <div
        ref="railRef"
        class="file-tab-rail"
        aria-hidden="true"
        @pointerdown.prevent="onRailPointerDown"
      >
        <div class="file-tab-thumb" :style="thumbStyle" />
      </div>
    </div>
    <div v-if="$slots.actions" class="file-tab-actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTabChip from "@/components/preview/FileTabChip.vue";
import { t } from "@/i18n";
import type { FileTabItem } from "@/lib/previewTabs";

const props = defineProps<{
  items: FileTabItem[];
  activeId: string;
  ariaLabel?: string;
}>();

defineEmits<{
  activate: [id: string];
  close: [id: string];
  "close-all": [];
  "context-menu": [event: MouseEvent, id: string];
}>();

const canCloseAll = computed(() =>
  props.items.some((item) => Boolean(item.closable && item.path)),
);

const stripRef = ref<HTMLElement | null>(null);
const railRef = ref<HTMLElement | null>(null);
const overflowAttr = ref("");
const thumbStyle = ref<{ width: string; left: string }>({ width: "0px", left: "0px" });
let resizeObserver: ResizeObserver | null = null;
let pan: { pointerId: number; x: number; left: number; moved: boolean } | null = null;
let railPan: { pointerId: number } | null = null;
let suppressClick = false;

function isActive(id: string | undefined): boolean {
  return Boolean(id) && id === props.activeId;
}

function updateThumb() {
  const el = stripRef.value;
  const rail = railRef.value;
  if (!el || !rail || el.scrollWidth <= el.clientWidth + 1) {
    thumbStyle.value = { width: "0px", left: "0px" };
    return;
  }
  const railW = rail.clientWidth;
  const thumbW = Math.max(28, (el.clientWidth / el.scrollWidth) * railW);
  const maxScroll = el.scrollWidth - el.clientWidth;
  const left = maxScroll <= 0 ? 0 : (el.scrollLeft / maxScroll) * (railW - thumbW);
  thumbStyle.value = { width: `${thumbW}px`, left: `${left}px` };
}

function updateOverflow() {
  const el = stripRef.value;
  if (!el) {
    overflowAttr.value = "";
    return;
  }
  const start = el.scrollLeft > 1;
  const end = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
  overflowAttr.value = start && end ? "start end" : start ? "start" : end ? "end" : "";
  updateThumb();
}

function scrollActiveIntoView() {
  const strip = stripRef.value;
  const chip = strip?.querySelector<HTMLElement>(".file-tab.active");
  if (!strip || !chip) return;
  const fade = 24;
  const chipRect = chip.getBoundingClientRect();
  const stripRect = strip.getBoundingClientRect();
  if (chipRect.left < stripRect.left + fade) {
    strip.scrollLeft += chipRect.left - stripRect.left - fade;
  } else if (chipRect.right > stripRect.right - fade) {
    strip.scrollLeft += chipRect.right - stripRect.right + fade;
  }
  updateOverflow();
}

function onWheel(event: WheelEvent) {
  const el = stripRef.value;
  if (!el || el.scrollWidth <= el.clientWidth + 1) return;
  const absX = Math.abs(event.deltaX);
  const absY = Math.abs(event.deltaY);
  if (absX > absY) return;
  if (absY < 0.5) return;
  event.preventDefault();
  el.scrollLeft += event.deltaY;
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || event.pointerType === "touch") return;
  const el = stripRef.value;
  if (!el || el.scrollWidth <= el.clientWidth + 1) return;
  const target = event.target as HTMLElement | null;
  if (target?.closest(".file-tab-close")) return;
  pan = { pointerId: event.pointerId, x: event.clientX, left: el.scrollLeft, moved: false };
}

function onPointerMove(event: PointerEvent) {
  if (!pan || pan.pointerId !== event.pointerId || !stripRef.value) return;
  const dx = event.clientX - pan.x;
  if (!pan.moved && Math.abs(dx) < 5) return;
  if (!pan.moved) {
    pan.moved = true;
    stripRef.value.setPointerCapture(event.pointerId);
  }
  stripRef.value.scrollLeft = pan.left - dx;
}

function onPointerUp(event: PointerEvent) {
  if (railPan && railPan.pointerId === event.pointerId) {
    const rail = railRef.value;
    if (rail?.hasPointerCapture(event.pointerId)) rail.releasePointerCapture(event.pointerId);
    window.removeEventListener("pointermove", onRailPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
    window.removeEventListener("pointercancel", onPointerUp);
    railPan = null;
    return;
  }
  if (!pan || pan.pointerId !== event.pointerId) return;
  if (pan.moved) suppressClick = true;
  const el = stripRef.value;
  if (el?.hasPointerCapture(event.pointerId)) el.releasePointerCapture(event.pointerId);
  pan = null;
}

function scrollStripToRailX(clientX: number) {
  const el = stripRef.value;
  const rail = railRef.value;
  if (!el || !rail) return;
  const rect = rail.getBoundingClientRect();
  const thumbW = Math.max(28, (el.clientWidth / el.scrollWidth) * rect.width);
  const maxThumb = Math.max(1, rect.width - thumbW);
  const x = Math.min(maxThumb, Math.max(0, clientX - rect.left - thumbW / 2));
  const maxScroll = el.scrollWidth - el.clientWidth;
  el.scrollLeft = (x / maxThumb) * maxScroll;
}

function onRailPointerMove(event: PointerEvent) {
  if (!railPan || railPan.pointerId !== event.pointerId) return;
  scrollStripToRailX(event.clientX);
}

function onRailPointerDown(event: PointerEvent) {
  if (event.button !== 0) return;
  const rail = railRef.value;
  if (!rail) return;
  railPan = { pointerId: event.pointerId };
  rail.setPointerCapture(event.pointerId);
  scrollStripToRailX(event.clientX);
  window.addEventListener("pointermove", onRailPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerUp);
}

function onClickCapture(event: MouseEvent) {
  if (!suppressClick) return;
  suppressClick = false;
  event.preventDefault();
  event.stopPropagation();
}

watch(
  () => [props.activeId, props.items.length] as const,
  () => void nextTick(() => {
    scrollActiveIntoView();
    updateOverflow();
  }),
);

onMounted(() => {
  const el = stripRef.value;
  if (el && typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver(() => updateOverflow());
    resizeObserver.observe(el);
  }
  void nextTick(() => {
    scrollActiveIntoView();
    updateOverflow();
  });
});

onUnmounted(() => {
  resizeObserver?.disconnect();
  resizeObserver = null;
  window.removeEventListener("pointermove", onRailPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", onPointerUp);
});
</script>

<style scoped>
.file-tab-bar {
  position: relative;
  display: flex;
  flex: none;
  flex-direction: row;
  align-items: stretch;
  align-self: stretch;
  min-width: 0;
}

.file-tab-main {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}

.file-tab-actions {
  position: relative;
  z-index: 20;
  display: flex;
  flex: none;
  align-items: center;
}

.file-tab-close-all,
.file-tab-bar :deep(.file-tab-leading-btn) {
  display: grid;
  flex: none;
  place-items: center;
  align-self: center;
  width: 28px;
  height: 28px;
  margin: 0 0 0 6px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink);
  opacity: 0.72;
  cursor: pointer;
}

.file-tab-close-all:not(:first-child) {
  margin-left: 2px;
}

.file-tab-close-all:hover,
.file-tab-bar :deep(.file-tab-leading-btn):hover {
  background: color-mix(in srgb, var(--ink) 8%, transparent);
  opacity: 1;
}

.file-tab-close-all-icon {
  display: block;
  width: 16px;
  height: 16px;
  fill: currentColor;
}

.file-tab-strip {
  box-sizing: border-box;
  display: flex;
  flex: none;
  flex-wrap: nowrap;
  align-items: center;
  min-width: 0;
  height: 32px;
  padding: 2px 8px 2px 4px;
  overflow-x: auto;
  overflow-y: hidden;
  overscroll-behavior-x: contain;
  scrollbar-width: none;
  touch-action: pan-x;
}

.file-tab-strip::-webkit-scrollbar {
  display: none;
  height: 0;
}

.file-tab-bar[data-overflow="end"] .file-tab-strip {
  mask-image: linear-gradient(to right, black calc(100% - 24px), transparent);
}

.file-tab-bar[data-overflow="start"] .file-tab-strip {
  mask-image: linear-gradient(to right, transparent, black 24px);
}

.file-tab-bar[data-overflow="start end"] .file-tab-strip {
  mask-image: linear-gradient(to right, transparent, black 24px, black calc(100% - 24px), transparent);
}

.file-tab-rail {
  position: absolute;
  left: 14px;
  right: 14px;
  bottom: 1px;
  height: 4px;
  overflow: visible;
  pointer-events: none;
  opacity: 0;
}

.file-tab-bar[data-overflow]:hover .file-tab-rail {
  opacity: 1;
  pointer-events: auto;
}

.file-tab-thumb {
  position: absolute;
  top: 0;
  height: 3px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ink) 12%, transparent);
}

.file-tab-bar[data-overflow]:hover .file-tab-thumb:hover,
.file-tab-rail:active .file-tab-thumb {
  background: color-mix(in srgb, var(--ink) 20%, transparent);
}

.file-tab-slot {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 10px;
  height: 28px;
}

.file-tab-slot::before {
  content: "";
  width: 1px;
  height: 14px;
  background: var(--line, var(--atlas-border));
}

.file-tab-slot.hidden::before {
  background: transparent;
}
</style>
