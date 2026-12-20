<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import AtlasFileUpload, { type AtlasFileUploadItem } from "@/components/common/AtlasFileUpload.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import FilePanel from "@/components/FilePanel.vue";
import FilePreviewStage from "@/components/preview/FilePreviewStage.vue";
import PreviewToolbarActions from "@/components/preview/PreviewToolbarActions.vue";
import { isProbablyDirectory } from "@/composables/filePathChip";
import { useWorkspaceDownload } from "@/composables/useWorkspaceDownload";
import { DATA_ROOT } from "@/composables/workspacePath";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { t } from "@/i18n";
import { uploadFileChunked, UploadHttpError } from "@/lib/chunkedUpload";
import { formatBytes } from "@/lib/formatNumber";
import { previewKindFromPath, usesHeadTextPreview, usesTextPreview } from "@/lib/previewKind";
import { fileBasename, rewriteMovedPath, samePreviewPath, type WorkspacePreviewTab } from "@/lib/previewTabs";
import { quotaExceededText } from "@/lib/storageQuota";
import { fetchWorkspaceText } from "@/lib/workspaceText";
import { useAuthStore } from "@/stores/auth";

const LIST_MIN = 280;
const PREVIEW_MIN = 360;
const PREVIEW_RATIO = 0.56;
const NARROW_QUERY = "(max-width: 1100px)";

const query = ref("");
const previewTabs = ref<WorkspacePreviewTab[]>([]);
const previewPath = ref<string | null>(null);
const bodyRef = ref<HTMLElement | null>(null);
const previewWidth = ref(0);
const resizing = ref(false);
const narrow = ref(window.matchMedia(NARROW_QUERY).matches);
let resizeState: { axis: "col" | "row"; start: number; startSize: number } | null = null;
const auth = useAuthStore();
const { downloading, downloadWorkspaceFile } = useWorkspaceDownload();
const fetchSeq = new Map<string, number>();
const filePanelRef = ref<{
  createFolder: () => void;
  canUpload: boolean;
  currentDir: string;
  refreshTree: () => Promise<void>;
} | null>(null);
const cloudDir = ref(DATA_ROOT);

type CloudUploadItem = AtlasFileUploadItem & { file: File; directory: string };
const uploadOpen = ref(false);
const uploadItems = ref<CloudUploadItem[]>([]);
const uploadAbort = new Map<string, AbortController>();
let uploadSeq = 0;
let uploadPumping = false;

function openCreateFolder() {
  filePanelRef.value?.createFolder();
}

function openUpload() {
  uploadOpen.value = true;
}

function jsonHeaders(method = "GET"): Record<string, string> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (auth.authSessionId) headers.Authorization = `Bearer ${auth.authSessionId}`;
  if (auth.csrfToken && method !== "GET") headers["X-CSRF-Token"] = auth.csrfToken;
  return headers;
}

function multipartHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  if (auth.authSessionId) headers.Authorization = `Bearer ${auth.authSessionId}`;
  if (auth.csrfToken) headers["X-CSRF-Token"] = auth.csrfToken;
  return headers;
}

function isCloudDir(directory: string): boolean {
  return directory === DATA_ROOT || directory.startsWith(`${DATA_ROOT}/`);
}

function uploadErrorText(exc: unknown): string {
  if (!(exc instanceof UploadHttpError)) return t("files.uploadInterrupted");
  const detail = exc.detail as { code?: string; limit_bytes?: number } | string;
  if (typeof detail === "object" && detail) {
    if (detail.code === "upload_too_large") {
      return t("files.uploadTooLarge", { limit: formatBytes(Number(detail.limit_bytes)) });
    }
    if (detail.code === "insufficient_storage") return t("files.uploadNoSpace");
    const quotaText = quotaExceededText(detail);
    if (quotaText) return quotaText;
    if (detail.code === "chunk_checksum_mismatch") return t("files.uploadChecksumFailed");
  }
  const fallback = {
    init: t("files.uploadInitFailed"),
    chunk: t("files.uploadChunkFailed"),
    complete: t("files.uploadCompleteFailed"),
  }[exc.stage];
  return typeof detail === "string" && detail ? detail : `${fallback} (${exc.status})`;
}

function onUploadAdd(files: File[]) {
  const directory = cloudDir.value || DATA_ROOT;
  if (!isCloudDir(directory)) return;
  const added = files.map((file) => ({
    id: `up-${++uploadSeq}`,
    name: file.name,
    size: file.size,
    type: file.type,
    progress: 0,
    status: "queued" as const,
    file,
    directory,
  }));
  uploadItems.value.push(...added);
  void pumpUploads();
}

function onUploadRemove(id: string) {
  uploadAbort.get(id)?.abort();
  uploadAbort.delete(id);
  uploadItems.value = uploadItems.value.filter((item) => item.id !== id);
}

function onUploadRetry(id: string) {
  const item = uploadItems.value.find((entry) => entry.id === id);
  if (!item) return;
  item.status = "queued";
  item.progress = 0;
  item.error = undefined;
  void pumpUploads();
}

async function uploadOne(item: CloudUploadItem) {
  item.status = "uploading";
  item.progress = 0;
  item.error = undefined;
  const controller = new AbortController();
  uploadAbort.set(item.id, controller);
  try {
    await uploadFileChunked({
      file: item.file,
      target: { directory: item.directory, projectId: null, sessionId: null },
      headers: (kind) => (kind === "json" ? jsonHeaders("POST") : multipartHeaders()),
      signal: controller.signal,
      onProgress: (fraction) => {
        if (uploadItems.value.some((entry) => entry.id === item.id)) {
          item.progress = Math.round(fraction * 100);
        }
      },
    });
    if (!uploadItems.value.some((entry) => entry.id === item.id)) return;
    item.status = "success";
    item.progress = 100;
    try {
      await filePanelRef.value?.refreshTree();
    } catch {
      // 列表刷新失败不影响这次上传已经完成。
    }
  } catch (exc) {
    if (!uploadItems.value.some((entry) => entry.id === item.id)) return;
    item.status = "error";
    item.error = uploadErrorText(exc);
  } finally {
    uploadAbort.delete(item.id);
  }
}

async function pumpUploads() {
  if (uploadPumping) return;
  uploadPumping = true;
  try {
    for (;;) {
      const next = uploadItems.value.find((item) => item.status === "queued");
      if (!next) return;
      await uploadOne(next);
    }
  } finally {
    uploadPumping = false;
    if (uploadItems.value.some((item) => item.status === "queued")) void pumpUploads();
  }
}

function findTab(path: string): WorkspacePreviewTab | undefined {
  return previewTabs.value.find((tab) => samePreviewPath(tab.path, path));
}

function contentSpan(el: HTMLElement, axis: "x" | "y"): number {
  const style = getComputedStyle(el);
  if (axis === "x") {
    return el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
  }
  return el.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
}

function clampSize(size: number): number {
  const el = bodyRef.value;
  if (!el) return size;
  if (narrow.value) {
    const total = contentSpan(el, "y");
    return Math.min(Math.max(size, 180), Math.max(180, total - 200));
  }
  const total = contentSpan(el, "x");
  return Math.min(Math.max(size, PREVIEW_MIN), Math.max(PREVIEW_MIN, total - LIST_MIN));
}

function defaultPreviewSize(): number {
  const el = bodyRef.value;
  if (!el) return narrow.value ? 280 : 640;
  if (narrow.value) return clampSize(Math.round(contentSpan(el, "y") * 0.46));
  return clampSize(Math.round(contentSpan(el, "x") * PREVIEW_RATIO));
}

function ensurePreviewSize() {
  previewWidth.value = clampSize(previewWidth.value || defaultPreviewSize());
}

const previewStyle = computed(() => {
  const size = `${previewWidth.value}px`;
  if (narrow.value) return { height: size, "--preview-size": size };
  return { width: size, "--preview-size": size };
});

function startResize(event: PointerEvent) {
  event.preventDefault();
  (event.currentTarget as HTMLElement | null)?.setPointerCapture?.(event.pointerId);
  const pane = (event.currentTarget as HTMLElement | null)?.parentElement;
  const axis = narrow.value ? "row" : "col";
  const rendered = pane
    ? axis === "row"
      ? pane.getBoundingClientRect().height
      : pane.getBoundingClientRect().width
    : previewWidth.value;
  resizeState = {
    axis,
    start: axis === "row" ? event.clientY : event.clientX,
    startSize: rendered || defaultPreviewSize(),
  };
  previewWidth.value = resizeState.startSize;
  resizing.value = true;
  document.body.classList.add("atlas-resizing", axis === "row" ? "atlas-resizing-row" : "atlas-resizing-col");
  window.addEventListener("pointermove", onResizeMove);
  window.addEventListener("pointerup", stopResize);
  window.addEventListener("pointercancel", stopResize);
}

function onResizeMove(event: PointerEvent) {
  if (!resizeState) return;
  event.preventDefault();
  const delta = (resizeState.axis === "row" ? event.clientY : event.clientX) - resizeState.start;
  previewWidth.value = clampSize(resizeState.startSize - delta);
}

function stopResize() {
  if (!resizeState && !resizing.value) return;
  resizeState = null;
  resizing.value = false;
  document.body.classList.remove("atlas-resizing", "atlas-resizing-col", "atlas-resizing-row");
  window.removeEventListener("pointermove", onResizeMove);
  window.removeEventListener("pointerup", stopResize);
  window.removeEventListener("pointercancel", stopResize);
}

function onResizeKey(event: KeyboardEvent) {
  const step = event.shiftKey ? 48 : 16;
  const grow = narrow.value ? event.key === "ArrowUp" : event.key === "ArrowLeft";
  const shrink = narrow.value ? event.key === "ArrowDown" : event.key === "ArrowRight";
  if (!grow && !shrink) return;
  event.preventDefault();
  ensurePreviewSize();
  previewWidth.value = clampSize(previewWidth.value + (grow ? step : -step));
}

function onWindowResize() {
  const next = window.matchMedia(NARROW_QUERY).matches;
  if (next !== narrow.value) {
    narrow.value = next;
    if (previewTabs.value.length) previewWidth.value = defaultPreviewSize();
    return;
  }
  if (previewTabs.value.length && previewWidth.value) {
    previewWidth.value = clampSize(previewWidth.value);
  }
}

function onMoved(from: string, to: string) {
  previewTabs.value = previewTabs.value.map((tab) => {
    const next = rewriteMovedPath(tab.path, from, to);
    return next === tab.path ? tab : { ...tab, path: next };
  });
  if (previewPath.value) {
    const next = rewriteMovedPath(previewPath.value, from, to);
    if (next !== previewPath.value) previewPath.value = next;
  }
}

async function openFile(path: string) {
  const incoming = path.trim();
  if (!incoming || isProbablyDirectory(incoming)) return;
  if (!previewTabs.value.length) ensurePreviewSize();
  let tab = findTab(incoming);
  if (!tab) {
    previewTabs.value.push({ path: incoming, content: "", loading: true, error: "" });
    tab = previewTabs.value[previewTabs.value.length - 1];
  } else {
    tab.loading = true;
    tab.error = "";
  }
  if (!tab) return;
  previewPath.value = tab.path;
  const seq = (fetchSeq.get(tab.path) || 0) + 1;
  fetchSeq.set(tab.path, seq);
  const kind = previewKindFromPath(tab.path);
  if (!usesTextPreview(kind)) {
    tab.loading = false;
    tab.content = "";
    tab.truncation = null;
    return;
  }
  try {
    const result = await fetchWorkspaceText({
      path: tab.path,
      authToken: auth.authSessionId || "",
      mode: usesHeadTextPreview(kind) ? "head" : "auto",
    });
    if (fetchSeq.get(tab.path) !== seq) return;
    const current = findTab(tab.path);
    if (!current) return;
    current.content = result.text;
    current.truncation = result.truncation;
    current.error = "";
  } catch (exc) {
    if (fetchSeq.get(tab.path) !== seq) return;
    const current = findTab(tab.path);
    if (!current) return;
    current.content = "";
    current.truncation = null;
    current.error = (exc instanceof Error && exc.message) || t("common.error.preview");
  } finally {
    if (fetchSeq.get(tab.path) === seq) {
      const current = findTab(tab.path);
      if (current) current.loading = false;
    }
  }
}

function activatePreviewTab(path: string) {
  const tab = findTab(path);
  if (tab) previewPath.value = tab.path;
}

function closePreviewTab(path: string) {
  const remaining = previewTabs.value.filter((tab) => !samePreviewPath(tab.path, path));
  previewTabs.value = remaining;
  fetchSeq.delete(path);
  if (previewPath.value && samePreviewPath(previewPath.value, path)) {
    previewPath.value = remaining[0]?.path ?? null;
  }
}

function closeAllPreviewTabs() {
  previewTabs.value = [];
  previewPath.value = null;
  fetchSeq.clear();
}

function downloadPreviewTab(path: string) {
  void downloadWorkspaceFile(path, {}, fileBasename(path));
}

onMounted(() => {
  narrow.value = window.matchMedia(NARROW_QUERY).matches;
  window.addEventListener("resize", onWindowResize);
});

onUnmounted(() => {
  stopResize();
  window.removeEventListener("resize", onWindowResize);
  for (const controller of uploadAbort.values()) controller.abort();
  uploadAbort.clear();
  uploadItems.value = [];
});
</script>

<template>
  <main class="main files-page">
    <div class="scroll files-scroll">
      <div class="pagehead files-head">
        <div class="pagehead-row">
          <div class="pagehead-copy">
            <h1>{{ t("portal.files.title") }}</h1>
          </div>
          <div class="pagehead-actions">
            <button type="button" class="btn pill" @click="openCreateFolder">
              <AtlasIcon name="i-folder" size="sm" />
              {{ t("files.newFolder") }}
            </button>
            <button type="button" class="btn primary pill" @click="openUpload">
              <AtlasIcon name="i-upload" size="sm" />
              {{ t("files.uploadFiles") }}
            </button>
          </div>
        </div>
      </div>

      <div
        ref="bodyRef"
        class="files-body"
        :class="{ 'has-preview': previewTabs.length, 'is-narrow': narrow }"
      >
        <section class="explorer" :aria-label="t('portal.files.title')">
          <AtlasSearch v-model="query" class="files-search" :placeholder="t('portal.files.search')" />
          <FilePanel
            ref="filePanelRef"
            user-disk
            :name-query="query"
            :preview-path="previewPath"
            @select-file="openFile"
            @dir-change="cloudDir = $event"
            @moved="onMoved"
          />
        </section>

        <Transition name="preview-pane">
        <section
          v-if="previewTabs.length"
          class="preview-col"
          :class="{ 'is-resizing': resizing }"
          :style="previewStyle"
        >
          <button
            type="button"
            class="split-resize"
            :class="narrow ? 'split-resize--row' : 'split-resize--col'"
            role="separator"
            :aria-orientation="narrow ? 'horizontal' : 'vertical'"
            :aria-valuenow="previewWidth"
            :aria-label="t('portal.files.resizePreview')"
            @pointerdown="startResize"
            @keydown="onResizeKey"
          />
          <FilePreviewStage
            :tabs="previewTabs"
            :active-path="previewPath"
            @activate="activatePreviewTab"
            @close="closePreviewTab"
            @close-all="closeAllPreviewTabs"
            @open-artifact="openFile"
          >
            <template #tools="{ tab }">
              <PreviewToolbarActions
                :path="tab.path"
                :content="tab.content"
                button-class="icon-btn sm ghost"
                :in-session="false"
                :downloading="downloading"
                @download="downloadPreviewTab"
              />
            </template>
          </FilePreviewStage>
        </section>
        </Transition>
      </div>
    </div>
    <BaseDialog :open="uploadOpen" :title="t('files.uploadFiles')" @close="uploadOpen = false">
      <AtlasFileUpload
        :items="uploadItems"
        :description="t('files.uploadDropHint', { path: displayWorkspacePath(cloudDir) })"
        @add="onUploadAdd"
        @remove="onUploadRemove"
        @retry="onUploadRetry"
      />
    </BaseDialog>
  </main>
</template>

<style scoped>
.files-page {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.files-scroll {
  overflow: hidden;
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.files-page .files-head {
  flex: none;
  max-width: 1440px;
}
.files-body {
  flex: 1;
  min-height: 0;
  display: flex;
  width: 100%;
  max-width: 1440px;
  margin: 0 auto;
  padding: 14px 28px 18px;
}

.explorer {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  overflow: hidden;
}
.files-search {
  flex: none;
  width: min(520px, 100%);
  max-width: 520px;
}
.explorer :deep(.file-panel) {
  flex: 1;
  height: auto;
  padding: 0;
  border: 0;
  box-shadow: none;
  background: transparent;
}
.explorer :deep(.panel-head) {
  display: none;
}
.explorer :deep(.breadcrumb-bar) {
  align-self: flex-start;
  width: fit-content;
  max-width: 100%;
  padding: 6px 8px;
  margin-bottom: 2px;
  background: var(--surface-2, var(--atlas-surface-hover));
  border-color: var(--line, var(--atlas-border));
  font-size: 13px;
}

.files-body.has-preview:not(.is-narrow) .explorer {
  padding-right: 8px;
}
.preview-col {
  position: relative;
  flex: none;
  align-self: stretch;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding-left: 8px;
  overflow: hidden;
}
.preview-col :deep(.file-preview-stage) {
  flex: 1;
  min-height: 0;
}
.files-body:not(.is-narrow) .preview-pane-enter-active,
.files-body:not(.is-narrow) .preview-pane-leave-active {
  overflow: hidden;
  transition:
    width 720ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 720ms cubic-bezier(0.22, 1, 0.36, 1);
}
.files-body:not(.is-narrow) .preview-pane-enter-from,
.files-body:not(.is-narrow) .preview-pane-leave-to {
  width: 0 !important;
  padding-left: 0 !important;
  opacity: 0.45;
}
.files-body:not(.is-narrow) .preview-pane-enter-active :deep(.file-preview-stage),
.files-body:not(.is-narrow) .preview-pane-leave-active :deep(.file-preview-stage) {
  width: var(--preview-size);
  min-width: var(--preview-size);
}
.files-body.is-narrow .preview-pane-enter-active,
.files-body.is-narrow .preview-pane-leave-active {
  overflow: hidden;
  transition:
    height 720ms cubic-bezier(0.22, 1, 0.36, 1),
    opacity 720ms cubic-bezier(0.22, 1, 0.36, 1);
}
.files-body.is-narrow .preview-pane-enter-from,
.files-body.is-narrow .preview-pane-leave-to {
  height: 0 !important;
  padding-top: 0 !important;
  opacity: 0.45;
}
.preview-col.is-resizing,
.preview-col.is-resizing.preview-pane-enter-active,
.preview-col.is-resizing.preview-pane-leave-active {
  transition: none !important;
}
@media (prefers-reduced-motion: reduce) {
  .preview-pane-enter-active,
  .preview-pane-leave-active {
    transition: none !important;
  }
}

.split-resize {
  padding: 0;
  border: 0;
  background: transparent;
  z-index: 5;
  touch-action: none;
}
.split-resize::before {
  content: "";
  position: absolute;
  background: var(--line);
  transition:
    width var(--dur-1, 150ms) var(--ease, ease),
    height var(--dur-1, 150ms) var(--ease, ease),
    background var(--dur-1, 150ms) var(--ease, ease);
}
.split-resize--col {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -4px;
  width: 8px;
  cursor: col-resize;
}
.split-resize--col::before {
  top: 0;
  bottom: 0;
  left: 50%;
  width: 1px;
  transform: translateX(-50%);
}
.split-resize--row {
  position: absolute;
  left: 0;
  right: 0;
  top: -4px;
  height: 8px;
  cursor: row-resize;
}
.split-resize--row::before {
  left: 0;
  right: 0;
  top: 50%;
  height: 1px;
  transform: translateY(-50%);
}
.split-resize--col:hover::before,
.split-resize--col:focus-visible::before,
.preview-col.is-resizing .split-resize--col::before {
  width: 5px;
  border-radius: 999px;
  background: var(--blue, var(--atlas-accent));
}
.split-resize--row:hover::before,
.split-resize--row:focus-visible::before,
.preview-col.is-resizing .split-resize--row::before {
  height: 5px;
  border-radius: 999px;
  background: var(--blue, var(--atlas-accent));
}
:global(body.atlas-resizing-col),
:global(body.atlas-resizing-col *) {
  cursor: col-resize !important;
  user-select: none !important;
}
:global(body.atlas-resizing-row),
:global(body.atlas-resizing-row *) {
  cursor: row-resize !important;
  user-select: none !important;
}

.files-body.is-narrow {
  flex-direction: column;
  padding: 12px 16px 16px;
}
.files-body.is-narrow .explorer {
  flex: 1 1 auto;
}
.files-body.is-narrow .preview-col {
  width: auto !important;
  padding-left: 0;
  padding-top: 8px;
}
</style>
