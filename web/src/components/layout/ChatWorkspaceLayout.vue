<template>
  <main class="assistant">
    <div
      ref="mainRef"
      class="assistant-main"
      :class="{
        'with-preview': present,
        'preview-expanded': expanded && present,
      }"
      :style="drawerStyle"
    >
      <section class="assistant-left">
        <header class="assistant-bar">
          <slot name="bar" />
        </header>
        <slot name="chat" />
      </section>

      <Transition name="ws-drawer" :duration="WS_DRAWER_MS" @after-leave="onAfterLeave">
        <div
          v-if="open"
          class="ws-drawer"
          :class="{ 'is-expanded': expanded, 'is-fullbleed': fullBleed }"
        >
          <button
            v-if="!fullBleed && !expanded"
            type="button"
            class="pane-resize"
            :class="{ 'is-active': previewResizing }"
            :aria-label="t('chat.assistant.resizeSplit')"
            @pointerdown="startPreviewResize"
          />

          <section class="assistant-preview">
            <header class="ws-pane-head">
              <button
                v-if="expanded"
                type="button"
                class="icon-btn sm ghost"
                :title="t('common.back')"
                @click="emit('update:expanded', false)"
              >
                <AtlasIcon name="i-arrow-left" size="sm" />
              </button>
              <slot name="head" />
              <button
                type="button"
                class="icon-btn sm ghost"
                :title="t('chat.assistant.closeWorkspace')"
                @click="emit('close')"
              >
                <AtlasIcon name="i-panel-right" size="sm" />
              </button>
            </header>

            <div
              class="ws-split"
              :class="{
                'ws-split--compact': treeCollapsed && !hideTree,
                'ws-split--hpc': hideTree,
              }"
            >
              <aside
                v-if="!treeCollapsed && !hideTree"
                class="ws-tree"
                :style="{ width: `${treeWidth}px` }"
                :aria-label="t('chat.assistant.fileList')"
              >
                <slot name="tree" :in-menu="false" :close-menu="closeFileMenu" />
              </aside>

              <button
                v-if="!treeCollapsed && !hideTree"
                type="button"
                class="tree-resize"
                :class="{ 'is-active': treeResizing }"
                :aria-label="t('chat.assistant.resizeTree')"
                @pointerdown="startTreeResize"
              />

              <div class="ws-preview">
                <slot
                  name="preview"
                  :tree-compact="treeCollapsed"
                  :file-menu-open="fileMenuOpen"
                  :toggle-file-menu="toggleFileMenu"
                  :expand-tree="expandTree"
                />
                <div
                  v-if="treeCollapsed && fileMenuOpen && !hideTree"
                  class="ws-file-menu"
                  data-file-menu
                >
                  <div class="ws-file-menu-label">
                    {{ t("chat.bench.tabFiles") }}
                    <AtlasIcon name="i-chevron" size="sm" />
                  </div>
                  <div class="ws-file-menu-body">
                    <slot name="tree" :in-menu="true" :close-menu="closeFileMenu" />
                  </div>
                </div>
              </div>
            </div>
          </section>
        </div>
      </Transition>
    </div>
    <slot />
  </main>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import {
  workspaceDrawerDuration,
  workspaceDrawerStyle,
  workspacePreviewBounds,
} from "@/composables/useWorkspaceDrawer";
import { t } from "@/i18n";

/**
 * 会话页布局：左侧对话列 + 右侧可拖拽的工作空间抽屉（文件树 | 预览）。
 * 门户会话页与只读快照页共用，保证两边的分栏、拖拽、放大与窄屏行为一致。
 */
const props = withDefaults(
  defineProps<{
    open: boolean;
    expanded?: boolean;
    /** 右侧显示非文件内容（如算力面板）时隐藏文件树与其拖拽条。 */
    hideTree?: boolean;
    /** 没有打开的预览标签页：此时没有工具栏和文件菜单入口，文件树不收起。 */
    previewEmpty?: boolean;
  }>(),
  { expanded: false, hideTree: false, previewEmpty: false },
);

const emit = defineEmits<{
  close: [];
  "update:expanded": [value: boolean];
  "after-leave": [];
}>();

const WS_DRAWER_MS = workspaceDrawerDuration();
const PREVIEW_WIDTH_KEY = "atlas.assistant.previewWidth.v2";
const TREE_WIDTH_KEY = "atlas.assistant.treeWidth.v1";
const PREVIEW_DEFAULT = 820;
const TREE_DEFAULT = 200;
const TREE_MIN = 148;
const TREE_MAX = 320;
const TREE_COLLAPSE = 132;
const CHAT_MIN_WIDTH = 420;
/** 文件树旁的预览至少留这么宽，否则文件树收进折叠菜单，把宽度让给预览。 */
const PREVIEW_CONTENT_MIN = 360;

const leaving = ref(false);
const present = computed(() => props.open || leaving.value);
const fileMenuOpen = ref(false);
const viewportWidth = ref(typeof window !== "undefined" ? window.innerWidth : 1280);
const mainRef = ref<HTMLElement | null>(null);
const paneWidth = ref(0);
let paneObserver: ResizeObserver | null = null;
const previewWidth = ref(PREVIEW_DEFAULT);
const treeWidth = ref(TREE_DEFAULT);
const treeCompact = ref(false);
const previewResizing = ref(false);
const treeResizing = ref(false);
const fullBleed = computed(() => viewportWidth.value <= 767);
const drawerWidth = computed(() =>
  fullBleed.value || props.expanded ? measuredPaneWidth() : previewWidth.value,
);
const treeCollapsed = computed(
  () =>
    !props.previewEmpty &&
    (treeCompact.value || drawerWidth.value - treeWidth.value < PREVIEW_CONTENT_MIN),
);

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function measuredPaneWidth(): number {
  return paneWidth.value > 0 ? paneWidth.value : viewportWidth.value;
}

function getPreviewBounds() {
  const previewMin = viewportWidth.value <= 1023 ? 320 : 400;
  return workspacePreviewBounds(measuredPaneWidth(), {
    chatMin: CHAT_MIN_WIDTH,
    previewMin,
    fullBleed: fullBleed.value,
  });
}

function readStoredWidth(key: string, fallback: number): number {
  try {
    const raw = localStorage.getItem(key);
    const parsed = raw ? Number(raw) : fallback;
    return Number.isFinite(parsed) ? parsed : fallback;
  } catch {
    return fallback;
  }
}

function applyPreviewWidth(width: number) {
  const { min, max } = getPreviewBounds();
  previewWidth.value = clamp(width, min, max);
}

function applyTreeWidth(width: number) {
  if (width < TREE_COLLAPSE) {
    treeCompact.value = true;
    fileMenuOpen.value = false;
    return;
  }
  treeCompact.value = false;
  treeWidth.value = clamp(width, TREE_MIN, TREE_MAX);
}

const drawerStyle = computed(() =>
  workspaceDrawerStyle(previewWidth.value, CHAT_MIN_WIDTH, {
    fullBleed: fullBleed.value,
    expanded: props.expanded,
  }),
);

let previewResizeState: { startX: number; startWidth: number } | null = null;
let treeResizeState: { startX: number; startWidth: number } | null = null;

function beginColumnDrag(event: PointerEvent) {
  event.preventDefault();
  (event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId);
  document.body.classList.add("atlas-resizing", "atlas-resizing-col");
}

function endColumnDrag() {
  document.body.classList.remove("atlas-resizing", "atlas-resizing-col");
}

function startPreviewResize(event: PointerEvent) {
  if (fullBleed.value) return;
  beginColumnDrag(event);
  previewResizeState = { startX: event.clientX, startWidth: previewWidth.value };
  previewResizing.value = true;
  window.addEventListener("pointermove", onPreviewResizeMove);
  window.addEventListener("pointerup", stopPreviewResize);
  window.addEventListener("pointercancel", stopPreviewResize);
}

function onPreviewResizeMove(event: PointerEvent) {
  if (!previewResizeState) return;
  event.preventDefault();
  applyPreviewWidth(previewResizeState.startWidth - (event.clientX - previewResizeState.startX));
}

function stopPreviewResize() {
  previewResizeState = null;
  previewResizing.value = false;
  endColumnDrag();
  window.removeEventListener("pointermove", onPreviewResizeMove);
  window.removeEventListener("pointerup", stopPreviewResize);
  window.removeEventListener("pointercancel", stopPreviewResize);
}

function startTreeResize(event: PointerEvent) {
  beginColumnDrag(event);
  treeResizeState = {
    startX: event.clientX,
    startWidth: treeWidth.value,
  };
  treeResizing.value = true;
  window.addEventListener("pointermove", onTreeResizeMove);
  window.addEventListener("pointerup", stopTreeResize);
  window.addEventListener("pointercancel", stopTreeResize);
}

function onTreeResizeMove(event: PointerEvent) {
  if (!treeResizeState) return;
  event.preventDefault();
  applyTreeWidth(treeResizeState.startWidth + (event.clientX - treeResizeState.startX));
}

function stopTreeResize() {
  treeResizeState = null;
  treeResizing.value = false;
  endColumnDrag();
  window.removeEventListener("pointermove", onTreeResizeMove);
  window.removeEventListener("pointerup", stopTreeResize);
  window.removeEventListener("pointercancel", stopTreeResize);
}

function onViewportResize() {
  viewportWidth.value = window.innerWidth;
  applyPreviewWidth(previewWidth.value);
}

function syncPaneWidth() {
  const w = mainRef.value?.clientWidth ?? 0;
  if (w > 0) paneWidth.value = w;
  applyPreviewWidth(previewWidth.value);
}

function toggleFileMenu() {
  fileMenuOpen.value = !fileMenuOpen.value;
}

/** 从收起态重新展开左侧文件树；窄屏/移动端放不下双栏时退回弹出文件列表菜单。 */
function expandTree() {
  const maxDrawer =
    fullBleed.value || props.expanded ? measuredPaneWidth() : getPreviewBounds().max;
  if (fullBleed.value || maxDrawer < TREE_MIN + PREVIEW_CONTENT_MIN) {
    toggleFileMenu();
    return;
  }
  treeCompact.value = false;
  fileMenuOpen.value = false;
  if (!props.expanded && previewWidth.value - treeWidth.value < PREVIEW_CONTENT_MIN) {
    const needed = treeWidth.value + PREVIEW_CONTENT_MIN;
    if (maxDrawer >= needed) {
      applyPreviewWidth(needed);
    } else {
      applyPreviewWidth(maxDrawer);
      treeWidth.value = clamp(maxDrawer - PREVIEW_CONTENT_MIN, TREE_MIN, TREE_MAX);
    }
  } else if (drawerWidth.value - treeWidth.value < PREVIEW_CONTENT_MIN) {
    treeWidth.value = clamp(drawerWidth.value - PREVIEW_CONTENT_MIN, TREE_MIN, TREE_MAX);
  }
}

/** Outside-press close; the menu and its toggle (`data-file-menu`) keep it open so row clicks can land. */
function closeFileMenu(event?: PointerEvent) {
  const target = event?.target;
  if (target instanceof Element && target.closest("[data-file-menu]")) return;
  fileMenuOpen.value = false;
}

function onAfterLeave() {
  leaving.value = false;
  emit("after-leave");
}

onMounted(() => {
  applyTreeWidth(readStoredWidth(TREE_WIDTH_KEY, TREE_DEFAULT));
  paneWidth.value = mainRef.value?.clientWidth || viewportWidth.value;
  applyPreviewWidth(readStoredWidth(PREVIEW_WIDTH_KEY, PREVIEW_DEFAULT));
  window.addEventListener("resize", onViewportResize);
  if (!mainRef.value || typeof ResizeObserver === "undefined") return;
  paneObserver = new ResizeObserver(() => syncPaneWidth());
  paneObserver.observe(mainRef.value);
});

onUnmounted(() => {
  paneObserver?.disconnect();
  paneObserver = null;
  window.removeEventListener("resize", onViewportResize);
  window.removeEventListener("pointerdown", closeFileMenu);
  stopPreviewResize();
  stopTreeResize();
});

watch(
  () => props.open,
  (open, wasOpen) => {
    if (!open) fileMenuOpen.value = false;
    if (wasOpen && !open) leaving.value = true;
    if (open) leaving.value = false;
  },
);

watch(
  () => props.hideTree,
  () => {
    fileMenuOpen.value = false;
  },
);

watch(previewWidth, (width) => {
  if (fullBleed.value) return;
  localStorage.setItem(PREVIEW_WIDTH_KEY, String(width));
});

watch(treeWidth, (width) => {
  if (treeCompact.value) return;
  localStorage.setItem(TREE_WIDTH_KEY, String(width));
});

watch(fileMenuOpen, (open) => {
  window.removeEventListener("pointerdown", closeFileMenu);
  if (!open) return;
  requestAnimationFrame(() => {
    window.addEventListener("pointerdown", closeFileMenu);
  });
});
</script>

<style scoped>
.assistant {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--bg);
}

/* left column header */
.assistant-left {
  flex: 1 1 var(--ws-chat-min, 420px);
  min-width: var(--ws-chat-min, 420px);
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  position: relative;
  z-index: 1;
}
.assistant-bar {
  position: relative;
  z-index: 20;
  height: 44px;
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
  border-bottom: none;
  background: var(--bg);
  /* 顶栏宽度随抽屉变化，调用方按 @container assistant-bar 收起次要信息 */
  container: assistant-bar / inline-size;
}
.assistant-bar :deep(.spacer) {
  flex: 1;
}
.icon-btn {
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  display: grid;
  place-items: center;
  background: transparent;
  color: var(--ink-2);
  cursor: pointer;
}
.icon-btn:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}
.icon-btn :deep(.ico.fill) {
  width: 14px;
  height: 14px;
}
/* focus body: left | resize | right */
.assistant-main {
  position: relative;
  flex: 1;
  display: flex;
  gap: 0;
  min-height: 0;
  min-width: 0;
  background: var(--bg);
}
.pane-resize {
  flex: none;
  position: relative;
  width: 8px;
  margin: 0 -8px 0 0;
  padding: 0;
  border: 0;
  background: transparent;
  z-index: 6;
  cursor: col-resize;
  touch-action: none;
}
.pane-resize::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 1px;
  background: var(--line);
  transition: width var(--dur-1) var(--ease), background var(--dur-1) var(--ease);
}
.pane-resize:hover::before,
.pane-resize:focus-visible::before,
.pane-resize.is-active::before {
  width: 5px;
  border-radius: 999px;
  background: var(--blue);
}

/* 对话列（调用方给 ChatPanel 加 .assistant-chat）：隐藏标题栏，居中限宽 */
.assistant-left :deep(.assistant-chat) {
  --assistant-col: 768px;
  --assistant-pad-x: 16px;
  --assistant-pad-rail: 44px;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  overflow: hidden;
}
.assistant-left :deep(.assistant-chat .chat-pane-head) {
  display: none;
}
.assistant-left :deep(.assistant-chat .chat-scroll) {
  padding: 18px var(--assistant-pad-x) 16px;
}
.assistant-left :deep(.assistant-chat.chat--message-nav-rail .chat-scroll) {
  padding-right: var(--assistant-pad-rail);
}
/* Column constraint: turns, empty state, scroll anchors */
.assistant-left :deep(.assistant-chat .chat-flow > .turn),
.assistant-left :deep(.assistant-chat .chat-flow > .turn-outcome),
.assistant-left :deep(.assistant-chat .chat-flow > .chat-scroll-anchor),
.assistant-left :deep(.assistant-chat .chat-empty) {
  width: 100%;
  max-width: var(--assistant-col);
  margin-inline: auto;
  box-sizing: border-box;
}
.assistant-left :deep(.assistant-chat.chat--message-nav-rail .turn) {
  padding-right: 0;
}
.assistant-left :deep(.assistant-chat .composer) {
  padding: 0 var(--assistant-pad-x) 14px;
}
.assistant-left :deep(.assistant-chat.chat--message-nav-rail .composer) {
  padding-right: var(--assistant-pad-rail);
}
.assistant-left :deep(.assistant-chat .composer-dock) {
  width: 100%;
  max-width: none;
  padding: 0 var(--assistant-pad-x) 8px;
  box-sizing: border-box;
}
.assistant-left :deep(.assistant-chat.chat--message-nav-rail .composer-dock) {
  padding-right: var(--assistant-pad-rail);
}
/* Center composer + dock column the same way as .turn */
.assistant-left :deep(.assistant-chat .composer-box),
.assistant-left :deep(.assistant-chat .composer-stack),
.assistant-left :deep(.assistant-chat .composer-dock-col) {
  width: 100%;
  max-width: var(--assistant-col);
  margin-inline: auto;
  box-sizing: border-box;
}
.assistant-left :deep(.assistant-chat.chat--message-nav-rail .chat-message-nav--rail) {
  right: max(16px, calc((100% - min(100%, var(--assistant-col))) / 2 - 12px));
}
.ws-drawer {
  /* 开合只过渡 width；静止时内栏跟抽屉同宽，避免 min-width 向左盖住聊天 */
  --ws-drawer-dur: 720ms;
  --ws-drawer-ease: cubic-bezier(0.22, 1, 0.36, 1);
  display: flex;
  justify-content: flex-end;
  flex: 0 1 auto;
  width: min(var(--ws-drawer-w, 820px), calc(100% - var(--ws-chat-min, 420px)));
  max-width: calc(100% - var(--ws-chat-min, 420px));
  min-width: 0;
  min-height: 0;
}
.ws-drawer-enter-active,
.ws-drawer-leave-active {
  overflow: hidden;
  will-change: width;
  transition: width var(--ws-drawer-dur) var(--ws-drawer-ease);
}
.ws-drawer-enter-from,
.ws-drawer-leave-to {
  width: 0 !important;
}
.ws-drawer.is-expanded,
.ws-drawer.is-fullbleed {
  flex: 1 1 auto;
  width: auto;
  max-width: none;
  justify-content: stretch;
}
.ws-drawer.is-expanded .assistant-preview,
.ws-drawer.is-fullbleed .assistant-preview {
  width: auto;
  min-width: 0;
  flex: 1 1 auto;
}
.ws-drawer-leave-active.is-expanded {
  will-change: opacity, transform;
  transition:
    opacity var(--ws-drawer-dur) var(--ws-drawer-ease),
    transform var(--ws-drawer-dur) var(--ws-drawer-ease);
}
.ws-drawer-leave-to.is-expanded {
  width: auto !important;
  max-width: none !important;
  opacity: 0;
  transform: translateX(28px);
}
.ws-drawer-enter-from .assistant-preview,
.ws-drawer-leave-to .assistant-preview {
  opacity: 0.55;
}
.ws-drawer-enter-active .assistant-preview,
.ws-drawer-leave-active .assistant-preview {
  width: var(--ws-drawer-w, 820px);
  min-width: var(--ws-drawer-w, 820px);
  flex: none;
  transition: opacity var(--ws-drawer-dur) var(--ws-drawer-ease);
}
.assistant-preview {
  position: relative;
  flex: 1 1 auto;
  width: 100%;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--bg);
}

.ws-pane-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 10px 0 12px;
  height: 44px;
  border-bottom: 1px solid var(--line);
  background: var(--bg);
}
.ws-pane-head :deep(.ws-mode-switch),
.ws-pane-head :deep(.ws-mode-tabs) {
  margin-right: auto;
}
.ws-pane-head :deep(.ws-mode-switch) {
  align-self: center;
}
.ws-pane-head :deep(.ws-mode-tabs) {
  align-self: stretch;
}
.ws-preview :deep(.hpc-status-panel) {
  padding-left: 12px;
  padding-right: 10px;
}

.ws-split {
  flex: 1;
  min-height: 0;
  display: flex;
  position: relative;
}
.ws-split--hpc {
  display: block;
}
.ws-split--compact .ws-preview {
  width: 100%;
}

.ws-tree {
  flex: none;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--line);
  background: var(--bg);
}
.ws-tree :deep(.panel),
.ws-tree :deep(.artifact-list-panel),
.ws-file-menu-body :deep(.panel),
.ws-file-menu-body :deep(.artifact-list-panel) {
  flex: 1;
  min-height: 0;
  border: 0;
  box-shadow: none;
  background: transparent;
}
/* 隐藏文件树标题栏（上传/返回）与目录返回行 */
.ws-tree :deep(.panel > header),
.ws-tree :deep(.artifact-list-panel > header),
.ws-file-menu-body :deep(.panel > header),
.ws-file-menu-body :deep(.artifact-list-panel > header),
.ws-tree :deep(.wtree-row.back),
.ws-file-menu-body :deep(.wtree-row.back) {
  display: none;
}
.ws-tree :deep(.ws-tree),
.ws-tree :deep(.filter-bar),
.ws-file-menu-body :deep(.ws-tree),
.ws-file-menu-body :deep(.filter-bar) {
  padding-inline: 6px;
}

.tree-resize {
  flex: none;
  position: relative;
  width: 8px;
  margin: 0 -4px;
  padding: 0;
  border: 0;
  background: transparent;
  z-index: 4;
  cursor: col-resize;
  touch-action: none;
}
.tree-resize::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 50%;
  width: 1px;
  transform: translateX(-50%);
  background: var(--line);
  transition: width var(--dur-1) var(--ease), background var(--dur-1) var(--ease);
}
.tree-resize:hover::before,
.tree-resize:focus-visible::before,
.tree-resize.is-active::before {
  width: 5px;
  border-radius: 999px;
  background: var(--blue);
}

.assistant-main.preview-expanded .assistant-left,
.assistant-main.preview-expanded .pane-resize {
  display: none;
}
.assistant-main.preview-expanded .ws-drawer,
.assistant-main.preview-expanded .assistant-preview {
  flex: 1 1 auto;
  width: auto;
  max-width: none;
  border-left: 0;
}

.ws-preview {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  position: relative;
}
.ws-preview :deep(.preview-pane),
.ws-preview :deep(.hpc-status-panel),
.ws-preview :deep(.file-preview-stage) {
  border: 0;
  flex: 1;
  min-width: 0;
  min-height: 0;
}
.ws-preview :deep(.hpc-status-panel > header) {
  display: none;
}
/* 调用方用 .ws-file-stage 包住文件预览舞台 */
.ws-preview :deep(.ws-file-stage) {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  position: relative;
  overflow: hidden;
}

.ws-file-menu {
  position: absolute;
  top: 40px;
  left: 10px;
  right: 10px;
  max-height: min(360px, 55vh);
  display: flex;
  flex-direction: column;
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: var(--r-md, 10px);
  box-shadow: var(--shadow-lg, 0 12px 32px rgba(0, 0, 0, 0.16));
  overflow: hidden;
  z-index: 8;
}
.ws-file-menu-label {
  flex: none;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 10px 12px 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
}
.ws-file-menu-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding-bottom: 8px;
}

@media (max-width: 767px) {
  .assistant-left {
    min-width: 0;
  }
  .ws-drawer,
  .ws-drawer.is-fullbleed {
    position: absolute;
    inset: 0;
    z-index: 8;
    width: 100%;
    max-width: none;
    justify-content: stretch;
  }
  .ws-drawer .assistant-preview,
  .ws-drawer.is-fullbleed .assistant-preview {
    width: 100%;
    min-width: 0;
    flex: 1 1 auto;
    border-left: 0;
  }
  .ws-drawer-enter-active,
  .ws-drawer-leave-active {
    will-change: transform;
    transition: transform var(--ws-drawer-dur) var(--ws-drawer-ease);
  }
  .ws-drawer-enter-from,
  .ws-drawer-leave-to {
    width: 100% !important;
    max-width: none !important;
    transform: translateX(100%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ws-drawer-enter-active,
  .ws-drawer-leave-active,
  .ws-drawer-leave-active.is-expanded {
    transition: none;
  }
}

:global(body.atlas-resizing),
:global(body.atlas-resizing *) {
  user-select: none !important;
}
:global(body.atlas-resizing-col),
:global(body.atlas-resizing-col *) {
  cursor: col-resize !important;
}
</style>
