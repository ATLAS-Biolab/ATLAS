<template>
  <div
    ref="rootRef"
    class="ububble"
    :class="{
      'ububble--collapsed': isCollapsed,
      'ububble--expanded': isExpanded,
    }"
    :style="{ '--ububble-collapse-lines': String(maxLines) }"
    :tabindex="isExpanded ? -1 : undefined"
    :title="isCollapsed ? t('chat.expandMessage') : undefined"
    @click="onBubbleClick"
  >
    <div
      ref="bodyRef"
      class="ububble-body"
      :class="{
        'ububble-body--collapsed': isCollapsed,
        'ububble-body--expanded': isExpanded,
      }"
    >
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t } from "@/i18n";
import { countVisualLines, USER_BUBBLE_COLLAPSE_LINES } from "@/lib/visualLines";

const props = withDefaults(
  defineProps<{
    expanded?: boolean;
    maxLines?: number;
    /** Selection mode (snapshot/fork picking) owns bubble clicks. */
    selectionActive?: boolean;
  }>(),
  {
    expanded: false,
    maxLines: USER_BUBBLE_COLLAPSE_LINES,
    selectionActive: false,
  },
);

const emit = defineEmits<{
  "update:expanded": [value: boolean];
  "collapsible-change": [value: boolean];
}>();

const rootRef = ref<HTMLElement | null>(null);
const bodyRef = ref<HTMLElement | null>(null);
const collapsible = ref(false);

const isCollapsed = computed(() => collapsible.value && !props.expanded);
const isExpanded = computed(() => collapsible.value && props.expanded);

let resizeObserver: ResizeObserver | null = null;
let mutationObserver: MutationObserver | null = null;
let lastObservedWidth = -1;
let outsideListenersAttached = false;

function isInsideOwnBlock(target: EventTarget | null): boolean {
  if (!(target instanceof Node) || !rootRef.value) return false;
  const scope = rootRef.value.closest(".msg-block--user") ?? rootRef.value;
  return scope.contains(target);
}

function collapseIfOutside(target: EventTarget | null) {
  if (!isExpanded.value) return;
  if (isInsideOwnBlock(target)) return;
  emit("update:expanded", false);
}

function onOutsidePointerDown(event: PointerEvent) {
  collapseIfOutside(event.target);
}

function onOutsideFocusIn(event: FocusEvent) {
  collapseIfOutside(event.target);
}

function setOutsideListeners(active: boolean) {
  if (active === outsideListenersAttached) return;
  outsideListenersAttached = active;
  if (active) {
    document.addEventListener("pointerdown", onOutsidePointerDown, true);
    document.addEventListener("focusin", onOutsideFocusIn, true);
  } else {
    document.removeEventListener("pointerdown", onOutsidePointerDown, true);
    document.removeEventListener("focusin", onOutsideFocusIn, true);
  }
}

function measureUnclampedLines(el: HTMLElement): number {
  const hadCollapsed = el.classList.contains("ububble-body--collapsed");
  if (hadCollapsed) el.classList.remove("ububble-body--collapsed");
  try {
    return countVisualLines(el);
  } finally {
    if (hadCollapsed) el.classList.add("ububble-body--collapsed");
  }
}

function measure() {
  const el = bodyRef.value;
  if (!el) return;
  let next: boolean;
  if (isCollapsed.value && el.scrollHeight > el.clientHeight + 2) {
    next = true;
  } else {
    next = measureUnclampedLines(el) > props.maxLines;
  }
  if (next !== collapsible.value) {
    collapsible.value = next;
    emit("collapsible-change", next);
  }
}

function hasActiveTextSelection(): boolean {
  const sel = window.getSelection();
  return Boolean(sel && !sel.isCollapsed && sel.toString().length > 0);
}

function onBubbleClick(event: MouseEvent) {
  if (!isCollapsed.value || props.selectionActive) return;
  const target = event.target;
  if (target instanceof Element && target.closest("a, button, .inline-ref")) return;
  if (hasActiveTextSelection()) return;
  event.stopPropagation();
  emit("update:expanded", true);
}

watch(isExpanded, (expanded) => {
  setOutsideListeners(expanded);
  if (expanded) {
    void nextTick(() => {
      rootRef.value?.focus({ preventScroll: true });
    });
  } else if (bodyRef.value) {
    bodyRef.value.scrollTop = 0;
  }
});

watch(
  () => props.maxLines,
  () => {
    void nextTick(measure);
  },
);

onMounted(() => {
  measure();
  if (typeof ResizeObserver !== "undefined" && rootRef.value) {
    resizeObserver = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? -1;
      // 仅在宽度变化时重测，避免展开/折叠引起的高度变化触发二次重测循环。
      if (width === lastObservedWidth) return;
      lastObservedWidth = width;
      measure();
    });
    resizeObserver.observe(rootRef.value);
  }
  if (typeof MutationObserver !== "undefined" && bodyRef.value) {
    mutationObserver = new MutationObserver(() => {
      measure();
    });
    mutationObserver.observe(bodyRef.value, {
      childList: true,
      characterData: true,
      subtree: true,
    });
  }
});

onBeforeUnmount(() => {
  setOutsideListeners(false);
  resizeObserver?.disconnect();
  mutationObserver?.disconnect();
  if (collapsible.value) {
    emit("collapsible-change", false);
  }
});
</script>

<style scoped>
.ububble {
  display: block;
  align-self: flex-end;
  width: fit-content;
  max-width: 100%;
  box-sizing: border-box;
  overflow: visible;
  background: #f3f4f6;
  color: var(--ink);
  padding: 9px 16px;
  border-radius: 22px;
  font-size: 15px;
  font-weight: 500;
  line-height: 1.6;
  box-shadow: var(--shadow-sm);
  word-break: break-word;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
[data-theme="dark"] .ububble {
  background: #262626;
  color: #f4f4f5;
  box-shadow: none;
}
.ububble--collapsed {
  cursor: pointer;
}
.ububble:focus,
.ububble:focus-visible {
  outline: none;
}
.ububble-body {
  min-width: 0;
}
.ububble-body--collapsed {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: var(--ububble-collapse-lines, 6);
  line-clamp: var(--ububble-collapse-lines, 6);
  overflow: hidden;
  /* 最后一行柔和渐隐，提示点击可展开；使用 mask 同时适配浅色与深色气泡背景。 */
  mask-image: linear-gradient(
    to bottom,
    #000 0%,
    #000 calc(100% - 1.6em),
    rgb(0 0 0 / 0.32) 100%
  );
  -webkit-mask-image: linear-gradient(
    to bottom,
    #000 0%,
    #000 calc(100% - 1.6em),
    rgb(0 0 0 / 0.32) 100%
  );
}
.ububble-body--expanded {
  max-height: min(calc(16 * 1.6em), 50vh);
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 6px;
  margin-right: -6px;
  scrollbar-width: thin;
  scrollbar-color: var(--md-scroll-thumb, rgba(0, 0, 0, 0.18)) transparent;
}
.ububble-body--expanded::-webkit-scrollbar {
  width: 5px;
}
.ububble-body--expanded::-webkit-scrollbar-track {
  background: transparent;
}
.ububble-body--expanded::-webkit-scrollbar-thumb {
  background: var(--md-scroll-thumb, rgba(0, 0, 0, 0.18));
  border-radius: 999px;
}
.ububble-body--expanded::-webkit-scrollbar-thumb:hover {
  background: var(--md-scroll-thumb-hover, rgba(0, 0, 0, 0.3));
}
.ububble :deep(.inline-ref) {
  margin-right: 0.35em;
  vertical-align: -0.12em;
}
.ububble::selection,
.ububble :deep(*::selection) {
  background: var(--blue);
  color: #fff;
}
.ububble::-moz-selection,
.ububble :deep(*::-moz-selection) {
  background: var(--blue);
  color: #fff;
}
[data-theme="dark"] .ububble::selection,
[data-theme="dark"] .ububble :deep(*::selection) {
  background: rgba(255, 255, 255, 0.22);
  color: #fff;
}
[data-theme="dark"] .ububble::-moz-selection,
[data-theme="dark"] .ububble :deep(*::-moz-selection) {
  background: rgba(255, 255, 255, 0.22);
  color: #fff;
}
</style>
