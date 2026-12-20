<template>
  <div class="file-preview-chrome">
    <div v-if="path" class="path-row">
      <div ref="pathRef" class="path" :data-clipped="pathClipped || undefined" :title="shownPath">
        <span class="path-text">
          <span class="path-dir">{{ parts.directory }}</span>
          <span class="path-name">{{ parts.name }}</span>
        </span>
      </div>
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { filePathParts } from "@/lib/previewTabs";

const props = defineProps<{
  path: string | null;
}>();

const pathRef = ref<HTMLElement | null>(null);
const pathClipped = ref(false);
let observer: ResizeObserver | null = null;

const shownPath = computed(() => displayWorkspacePath(props.path || ""));
const parts = computed(() => filePathParts(shownPath.value));

function updateClipped() {
  const el = pathRef.value;
  if (!el) {
    pathClipped.value = false;
    return;
  }
  pathClipped.value = el.scrollWidth > el.clientWidth + 1;
}

onMounted(() => {
  const el = pathRef.value;
  if (el && typeof ResizeObserver !== "undefined") {
    observer = new ResizeObserver(() => updateClipped());
    observer.observe(el);
  }
  void nextTick(updateClipped);
});

onUnmounted(() => {
  observer?.disconnect();
  observer = null;
});

watch(
  () => props.path,
  () => void nextTick(updateClipped),
);
</script>

<style scoped>
.file-preview-chrome {
  flex: none;
  min-width: 0;
}

.path-row {
  display: flex;
  flex: none;
  gap: 4px;
  align-items: center;
  box-sizing: border-box;
  height: 28px;
  padding: 0 6px 0 12px;
  border-bottom: 1px solid var(--line, var(--atlas-border));
}

.path {
  display: flex;
  flex: 1 1 auto;
  justify-content: flex-end;
  min-width: 0;
  margin-right: 12px;
  overflow: hidden;
  font-size: 12px;
  white-space: nowrap;
}

.path[data-clipped] {
  mask-image: linear-gradient(to right, transparent, black 28px);
}

.path-text {
  flex: none;
  margin-right: auto;
}

.path-dir {
  color: var(--muted-2);
}

.path-name {
  color: var(--ink);
}

.path-row :deep(.preview-tool),
.path-row :deep(.icon-btn),
.path-row :deep(.path-tool) {
  flex: none;
  width: 24px;
  height: 24px;
  padding: 0;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.path-row :deep(.preview-tool:hover:not(:disabled)),
.path-row :deep(.icon-btn:hover:not(:disabled)),
.path-row :deep(.path-tool:hover:not(:disabled)) {
  background: color-mix(in srgb, var(--ink) 5%, transparent);
  color: var(--ink);
}
.path-row :deep(.preview-tool:disabled),
.path-row :deep(.icon-btn:disabled),
.path-row :deep(.path-tool:disabled) {
  opacity: 0.35;
  cursor: default;
}
</style>
