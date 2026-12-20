<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import WorkspacePathPicker from "@/components/WorkspacePathPicker.vue";
import { isMolStructurePath, useMolPreviewPanel } from "@/composables/useMolPreviewPanel";
import { t } from "@/i18n";

const props = defineProps<{
  path?: string | null;
  projectId?: string | null;
  sessionId?: string | null;
}>();

const pathRef = computed(() => props.path ?? null);
const { isMolPreview, overlayPaths, addOverlayPath, removeOverlayPath, clearOverlayPaths } =
  useMolPreviewPanel(pathRef);

watch(
  () => props.path,
  (next, prev) => {
    if (next !== prev) clearOverlayPaths();
  },
);

const menuOpen = ref(false);
const pickerOpen = ref(false);
const pickError = ref("");
const rootRef = ref<HTMLElement | null>(null);

const overlayCount = computed(() => overlayPaths.value.length);

function basename(path: string): string {
  return path.split("/").filter(Boolean).at(-1) || path;
}

function toggleMenu() {
  menuOpen.value = !menuOpen.value;
  pickError.value = "";
}

function closeMenu() {
  menuOpen.value = false;
}

function openPicker() {
  pickError.value = "";
  menuOpen.value = false;
  pickerOpen.value = true;
}

function onPick(path: string) {
  const err = addOverlayPath(path);
  if (err) {
    pickError.value = err;
    return;
  }
  pickerOpen.value = false;
  pickError.value = "";
  // Keep overlay menu closed; do not open Mol* structure panel.
  menuOpen.value = false;
}

function structureFileFilter(entry: { path: string; is_dir: boolean }): boolean {
  return isMolStructurePath(entry.path);
}

function onDocPointerDown(event: PointerEvent) {
  if (!menuOpen.value) return;
  const target = event.target as Node | null;
  if (rootRef.value && target && !rootRef.value.contains(target)) {
    closeMenu();
  }
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointerDown);
});

onBeforeUnmount(() => {
  document.removeEventListener("pointerdown", onDocPointerDown);
});
</script>

<template>
  <div v-if="isMolPreview" ref="rootRef" class="mol-overlay">
    <button
      type="button"
      class="mol-overlay__btn"
      :class="{ active: menuOpen || overlayCount > 0 }"
      :title="t('mol.overlayTitle')"
      :aria-expanded="menuOpen"
      @click="toggleMenu"
    >
      <AtlasIcon name="i-layers" size="sm" />
      <span class="mol-overlay__label">{{ t("mol.overlay") }}</span>
      <span v-if="overlayCount" class="mol-overlay__badge">{{ overlayCount }}</span>
    </button>

    <div v-if="menuOpen" class="mol-overlay__menu" role="dialog" :aria-label="t('mol.overlayDialog')">
      <header class="mol-overlay__head">
        <strong>{{ t("mol.viewTogether") }}</strong>
        <span class="mol-overlay__hint">{{ t("mol.overlayHint") }}</span>
      </header>

      <ul class="mol-overlay__list">
        <li v-if="path" class="mol-overlay__item is-primary">
          <FileTypeGlyph :filename="basename(path)" />
          <span class="mol-overlay__name" :title="path">{{ basename(path) }}</span>
          <span class="mol-overlay__tag">{{ t("mol.primary") }}</span>
        </li>
        <li v-for="item in overlayPaths" :key="item" class="mol-overlay__item">
          <FileTypeGlyph :filename="basename(item)" />
          <span class="mol-overlay__name" :title="item">{{ basename(item) }}</span>
          <button
            type="button"
            class="mol-overlay__remove"
            :title="t('mol.remove')"
            :aria-label="t('mol.removeOverlay')"
            @click="removeOverlayPath(item)"
          >
            <AtlasIcon name="i-x" size="sm" />
          </button>
        </li>
        <li v-if="!overlayPaths.length" class="mol-overlay__empty">{{ t("mol.noOverlay") }}</li>
      </ul>

      <p v-if="pickError" class="mol-overlay__error">{{ pickError }}</p>

      <footer class="mol-overlay__foot">
        <button type="button" class="mol-overlay__action" @click="openPicker">
          <AtlasIcon name="i-plus" size="sm" />
          {{ t("mol.addStructure") }}
        </button>
        <button
          v-if="overlayCount"
          type="button"
          class="mol-overlay__action ghost"
          @click="clearOverlayPaths"
        >
          {{ t("mol.clear") }}
        </button>
      </footer>
    </div>

    <WorkspacePathPicker
      :open="pickerOpen"
      :project-id="projectId"
      :session-id="sessionId"
      select-mode="file"
      :title="t('picker.overlayTitle')"
      description=""
      :file-filter="structureFileFilter"
      @close="pickerOpen = false"
      @select="onPick"
    />
  </div>
</template>

<style scoped>
.mol-overlay {
  position: relative;
  flex: none;
}
.mol-overlay__btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--r-sm, 6px);
  background: transparent;
  color: var(--muted, #6b7079);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
}
.mol-overlay__btn:hover,
.mol-overlay__btn.active {
  background: var(--surface-2, #f2f3f6);
  color: var(--ink, #0b0c0e);
}
.mol-overlay__badge {
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: var(--r-pill, 999px);
  background: var(--blue, #2f5bea);
  color: #fff;
  font-size: 10px;
  font-weight: 700;
  display: inline-grid;
  place-items: center;
}
.mol-overlay__menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 40;
  width: min(280px, 72vw);
  padding: 10px;
  border: 1px solid var(--line, #ebecf0);
  border-radius: var(--r, 10px);
  background: var(--bg, #fff);
  box-shadow: var(--shadow-md, 0 8px 24px rgba(11, 12, 14, 0.12));
  display: grid;
  gap: 8px;
}
.mol-overlay__head {
  display: grid;
  gap: 2px;
}
.mol-overlay__head strong {
  font-size: 12.5px;
  color: var(--ink, #0b0c0e);
}
.mol-overlay__hint {
  font-size: 11px;
  color: var(--muted, #6b7079);
}
.mol-overlay__list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
  max-height: 180px;
  overflow: auto;
}
.mol-overlay__item {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  padding: 0 6px;
  border-radius: var(--r-sm, 6px);
  background: var(--surface, #fbfbfc);
}
.mol-overlay__item.is-primary {
  background: var(--blue-soft, #eef2fe);
}
.mol-overlay__name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--ink-2, #3a3d44);
}
.mol-overlay__tag {
  flex: none;
  font-size: 10px;
  font-weight: 700;
  color: var(--blue, #2f5bea);
}
.mol-overlay__remove {
  flex: none;
  width: 22px;
  height: 22px;
  padding: 0;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted, #6b7079);
  cursor: pointer;
}
.mol-overlay__remove:hover {
  background: var(--surface-2, #f2f3f6);
  color: var(--ink, #0b0c0e);
}
.mol-overlay__empty {
  padding: 8px 6px;
  font-size: 12px;
  color: var(--muted, #6b7079);
}
.mol-overlay__error {
  margin: 0;
  font-size: 11.5px;
  color: var(--err, #cf4034);
}
.mol-overlay__foot {
  display: flex;
  gap: 6px;
}
.mol-overlay__action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--line-2, #dfe1e6);
  border-radius: var(--r-sm, 6px);
  background: var(--bg, #fff);
  color: var(--ink-2, #3a3d44);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
}
.mol-overlay__action:hover {
  background: var(--surface-2, #f2f3f6);
  color: var(--ink, #0b0c0e);
}
.mol-overlay__action.ghost {
  border-color: transparent;
  color: var(--muted, #6b7079);
}
</style>
