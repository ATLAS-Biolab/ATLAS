<template>
  <div
    class="file-tab center-tab"
    :class="{
      active,
      closable: item.closable,
      quiet: item.quiet,
      loading: item.loading,
    }"
    role="tab"
    :tabindex="item.quiet ? -1 : 0"
    :aria-selected="active"
    :title="item.title"
    @click="$emit('activate')"
    @keydown.enter.prevent="$emit('activate')"
    @contextmenu.prevent="$emit('contextmenu', $event)"
  >
    <span ref="titleRef" class="file-tab-title" :data-clipped="clipped || undefined">
      <FileTypeGlyph v-if="item.path" compact :filename="item.title" />
      <span class="file-tab-label">{{ item.title }}</span>
    </span>
    <span
      v-if="item.loading"
      class="file-tab-dot"
      :aria-label="t('common.loadingShort')"
      :title="t('common.loadingShort')"
    />
    <button
      v-if="item.closable"
      type="button"
      class="file-tab-close tab-close"
      :aria-label="t('chat.tabs.closePreview')"
      @click.stop="$emit('close')"
    >
      <AtlasIcon name="i-x" size="sm" />
    </button>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import { t } from "@/i18n";
import type { FileTabItem } from "@/lib/previewTabs";

const props = defineProps<{
  item: FileTabItem;
  active: boolean;
}>();

defineEmits<{
  activate: [];
  close: [];
  contextmenu: [event: MouseEvent];
}>();

const titleRef = ref<HTMLElement | null>(null);
const clipped = ref(false);
let observer: ResizeObserver | null = null;

function updateClipped() {
  const el = titleRef.value;
  if (!el) {
    clipped.value = false;
    return;
  }
  clipped.value = el.scrollWidth > el.clientWidth + 1;
}

onMounted(() => {
  const el = titleRef.value;
  if (!el || typeof ResizeObserver === "undefined") {
    updateClipped();
    return;
  }
  observer = new ResizeObserver(() => updateClipped());
  observer.observe(el);
  void nextTick(updateClipped);
});

onUnmounted(() => {
  observer?.disconnect();
  observer = null;
});

watch(
  () => [props.item.title, props.active, props.item.closable],
  () => void nextTick(updateClipped),
);
</script>

<style scoped>
.file-tab {
  position: relative;
  display: flex;
  flex: none;
  flex-shrink: 0;
  align-items: center;
  box-sizing: border-box;
  width: max-content;
  min-width: 96px;
  max-width: 180px;
  height: 28px;
  padding: 0 10px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1;
  white-space: nowrap;
  border-radius: 12px;
  cursor: pointer;
  user-select: none;
}

.file-tab.closable {
  padding-right: 26px;
}

.file-tab-title {
  display: flex;
  flex: 1 1 auto;
  gap: 5px;
  align-items: center;
  min-width: 0;
  overflow: hidden;
  line-height: 1.4;
}

.file-tab-title[data-clipped] {
  mask-image: linear-gradient(to right, black calc(100% - 16px), transparent);
}

.file-tab-label {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}

.file-tab:hover {
  background: color-mix(in srgb, var(--ink) 5%, transparent);
}

.file-tab.active {
  color: var(--ink);
  background: var(--surface-2);
}

.file-tab.quiet,
.file-tab.quiet:hover {
  width: auto;
  min-width: 0;
  max-width: 170px;
  color: var(--ink);
  background: transparent;
  cursor: default;
}

.file-tab.quiet .file-tab-title,
.file-tab.quiet:hover .file-tab-title,
.file-tab.quiet:focus-within .file-tab-title {
  mask-image: none;
}

.file-tab.quiet .file-tab-title[data-clipped] {
  mask-image: linear-gradient(to right, black calc(100% - 16px), transparent);
}

.file-tab-close {
  position: absolute;
  top: 4px;
  right: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--muted-2);
  background: transparent;
  border: none;
  border-radius: 20px;
  cursor: pointer;
  opacity: 0;
  pointer-events: none;
}

.file-tab-close :deep(.ico) {
  width: 12px;
  height: 12px;
}

.file-tab:hover .file-tab-close,
.file-tab:focus-within .file-tab-close,
.file-tab.active .file-tab-close {
  opacity: 1;
  pointer-events: auto;
}

.file-tab-close:hover {
  color: var(--ink);
  background: color-mix(in srgb, var(--ink) 8%, transparent);
}

.file-tab-dot {
  position: absolute;
  right: 8px;
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--blue, var(--atlas-accent));
  animation: file-tab-pulse 1s ease-in-out infinite;
}

.file-tab.loading:hover .file-tab-dot,
.file-tab.loading.active .file-tab-dot {
  display: none;
}

@keyframes file-tab-pulse {
  50% {
    opacity: 0.35;
  }
}
</style>
