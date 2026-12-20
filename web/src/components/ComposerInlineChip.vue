<template>
  <span
    ref="rootRef"
    class="inline-ref"
    :class="{ 'has-preview': Boolean(preview), 'on-dark': tone === 'on-dark' }"
    @mouseenter="showPreview"
    @mouseleave="scheduleHide"
    @focusin="showPreview"
    @focusout="scheduleHide"
  >
    <button
      type="button"
      class="inline-ref-chip"
      :title="preview ? undefined : label"
      @click="$emit('activate')"
    >
      <span class="inline-ref-icon" aria-hidden="true">
        <slot name="icon" />
      </span>
      <span class="inline-ref-label">{{ label }}</span>
    </button>
    <button
      v-if="removable"
      type="button"
      class="inline-ref-x"
      :aria-label="removeLabel"
      @click.stop="$emit('remove')"
    >
      ×
    </button>
  </span>
  <Teleport to="body">
    <div
      v-if="preview && previewOpen"
      class="inline-ref-preview"
      role="tooltip"
      :style="previewStyle"
      @mouseenter="showPreview"
      @mouseleave="scheduleHide"
    >
      <div class="inline-ref-preview-head">
        <span class="inline-ref-preview-icon" aria-hidden="true">
          <slot name="icon" />
        </span>
        <span>{{ previewTitle || label }}</span>
      </div>
      <p class="inline-ref-preview-body">{{ preview }}</p>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { onUnmounted, ref } from "vue";

const props = withDefaults(
  defineProps<{
    label: string;
    preview?: string;
    previewTitle?: string;
    removable?: boolean;
    removeLabel?: string;
    tone?: "default" | "on-dark";
  }>(),
  { tone: "default" },
);

defineEmits<{
  activate: [];
  remove: [];
}>();

const rootRef = ref<HTMLElement | null>(null);
const previewOpen = ref(false);
const previewStyle = ref<Record<string, string>>({});
let hideTimer: number | null = null;

function cancelHide() {
  if (hideTimer == null) return;
  window.clearTimeout(hideTimer);
  hideTimer = null;
}

function placePreview() {
  const el = rootRef.value;
  if (!el) return;
  const rect = el.getBoundingClientRect();
  const width = Math.min(28 * 16, Math.round(window.innerWidth * 0.72));
  const left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - width - 8));
  const spaceAbove = rect.top;
  const spaceBelow = window.innerHeight - rect.bottom;
  const preferAbove = spaceAbove >= 140 || spaceAbove >= spaceBelow;
  previewStyle.value = preferAbove
    ? {
        left: `${left}px`,
        width: `${width}px`,
        bottom: `${Math.round(window.innerHeight - rect.top + 8)}px`,
        top: "auto",
        maxHeight: `${Math.max(96, spaceAbove - 16)}px`,
      }
    : {
        left: `${left}px`,
        width: `${width}px`,
        top: `${Math.round(rect.bottom + 8)}px`,
        bottom: "auto",
        maxHeight: `${Math.max(96, spaceBelow - 16)}px`,
      };
}

function onReposition() {
  if (previewOpen.value) placePreview();
}

function bindReposition(on: boolean) {
  const fn = on ? window.addEventListener : window.removeEventListener;
  fn("scroll", onReposition, true);
  fn("resize", onReposition);
}

function showPreview() {
  if (!props.preview || !rootRef.value) return;
  cancelHide();
  if (!previewOpen.value) {
    previewOpen.value = true;
    bindReposition(true);
  }
  placePreview();
}

function scheduleHide() {
  cancelHide();
  hideTimer = window.setTimeout(() => {
    previewOpen.value = false;
    bindReposition(false);
  }, 120);
}

onUnmounted(() => {
  cancelHide();
  bindReposition(false);
});
</script>

<style scoped>
.inline-ref {
  position: relative;
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  vertical-align: baseline;
  line-height: 1.4;
  white-space: nowrap;
  word-break: normal;
  overflow-wrap: normal;
}
.inline-ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  margin: 0;
  padding: 1px 2px 1px 1px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--ok, #147a6c);
  font: inherit;
  font-size: inherit;
  font-weight: 650;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
}
.inline-ref-chip:hover,
.inline-ref:focus-within .inline-ref-chip {
  background: var(--ok-soft, rgba(20, 122, 108, 0.1));
}
.inline-ref.on-dark .inline-ref-chip {
  padding: 2px 8px 2px 5px;
  border: 0;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
}
.inline-ref.on-dark .inline-ref-chip:hover,
.inline-ref.on-dark:focus-within .inline-ref-chip {
  background: rgba(255, 255, 255, 0.22);
}
.inline-ref-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 16px;
  height: 16px;
}
.inline-ref-icon :deep(.ft-glyph),
.inline-ref-icon :deep(.pack-icon),
.inline-ref-icon :deep(.ico),
.inline-ref-preview-icon :deep(.ft-glyph),
.inline-ref-preview-icon :deep(.pack-icon),
.inline-ref-preview-icon :deep(.ico) {
  width: 16px;
  height: 16px;
}
.inline-ref-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.inline-ref-x {
  flex: none;
  margin: 0;
  padding: 0 4px 0 0;
  border: 0;
  background: transparent;
  color: var(--ok, #147a6c);
  font-size: 14px;
  line-height: 1;
  opacity: 0;
  cursor: pointer;
}
.inline-ref.on-dark .inline-ref-x {
  color: #fff;
}
.inline-ref:hover .inline-ref-x,
.inline-ref:focus-within .inline-ref-x {
  opacity: 0.7;
}
.inline-ref-x:hover {
  opacity: 1;
}
.inline-ref-preview {
  position: fixed;
  z-index: 1100;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  min-width: 12rem;
  padding: 10px 12px 12px;
  border: 1px solid var(--line-2, var(--line));
  border-radius: 12px;
  background: var(--bg, #fff);
  box-shadow: var(--atlas-shadow-md, 0 8px 24px rgba(15, 23, 42, 0.12));
  color: var(--ink);
  text-align: left;
  overflow: hidden;
}
.inline-ref-preview-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--ink);
  font-size: 13px;
  font-weight: 650;
  line-height: 1.3;
}
.inline-ref-preview-icon {
  display: grid;
  place-items: center;
  flex: none;
  width: 16px;
  height: 16px;
}
.inline-ref-preview-body {
  margin: 8px 0 0;
  min-height: 0;
  overflow: auto;
  color: var(--ink-2, var(--ink));
  font-size: 13px;
  font-weight: 400;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
