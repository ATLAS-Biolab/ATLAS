<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import ChemSavePopover from "@/components/chem/ChemSavePopover.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import {
  attachChemStructureToComposer,
  canInsertIntoComposer,
} from "@/composables/useComposerInsert";
import {
  chemEditor,
  detachChemScratchDocument,
  nextAutoChemFilename,
  recordChemSavedFilename,
  selectChemSdfRecord,
  writeWorkspaceStructureFile,
} from "@/composables/useChemEditor";
import { t } from "@/i18n";
import {
  alignAutoChemFilename,
  build2dCopyFilename,
  buildChemComposerSummary,
  buildChemTargetPath,
  chemExtForKind,
  DEFAULT_STRUCTURES_DIR,
  hashKetSnapshot,
  isAutoChemFilename,
  isReadOnlyWorkspacePath,
  KETCHER_IFRAME_URL,
  type ChemExportSnapshot,
} from "@/lib/chemEditor";
import {
  centerKetcherView,
  detectKetcherContentKind,
  exportChemSnapshot,
  loadStructureIntoKetcher,
  subscribeKetcherCanvasCleared,
  waitForKetcherReady,
  type KetcherWindow,
} from "@/lib/ketcherBridge";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { fileBasename } from "@/lib/previewTabs";

const props = withDefaults(
  defineProps<{
    projectId?: string | null;
    sessionId?: string | null;
    readonly?: boolean;
    /** Optional mount target inside parent FileTabStrip so actions share the single tab row. */
    toolbarTarget?: HTMLElement | null;
  }>(),
  {
    projectId: null,
    sessionId: null,
    readonly: false,
    toolbarTarget: null,
  },
);

const emit = defineEmits<{
  saved: [payload: { path: string; overwritten: boolean }];
  "sent-to-chat": [payload: { path: string }];
}>();

const stageRef = ref<HTMLElement | null>(null);
const iframeRef = ref<HTMLIFrameElement | null>(null);
const frameKey = ref(0);
const ready = ref(false);
const initError = ref("");
const busy = ref(false);
const applyingLoad = ref(false);
const toast = ref<{ kind: "ok" | "err"; text: string } | null>(null);
const copyBadge = ref("");
const sentBadge = ref(false);
const savePopoverOpen = ref(false);
const saveError = ref("");

let ketcherWin: KetcherWindow | null = null;
let initAbort: AbortController | null = null;
let unsubCanvasClear: (() => void) | null = null;
let stageResizeObserver: ResizeObserver | null = null;
let lastVisibleWidth = 0;
let wasHidden = false;
let toastTimer: ReturnType<typeof setTimeout> | null = null;
let copyTimer: ReturnType<typeof setTimeout> | null = null;
let sentTimer: ReturnType<typeof setTimeout> | null = null;
let recenterRaf: number | null = null;
let appliedLoadSeq = 0;

const editorLoading = computed(() => !ready.value || chemEditor.loadingFile || applyingLoad.value);

const canOverwrite = computed(
  () =>
    !props.readonly &&
    Boolean(chemEditor.sourcePath) &&
    !chemEditor.readOnlySource &&
    chemEditor.sdfRecords.length <= 1,
);

const canSendToChat = computed(() => !props.readonly && canInsertIntoComposer());
const hasMultiSdf = computed(() => chemEditor.sdfRecords.length > 1);

const saveTargetDirDisplay = computed(() => {
  if (canOverwrite.value && chemEditor.sourcePath) {
    const normalized = chemEditor.sourcePath.replace(/\\/g, "/");
    const slash = normalized.lastIndexOf("/");
    const dir = slash > 0 ? normalized.slice(0, slash) : "/workspace";
    return displayWorkspacePath(dir);
  }
  return displayWorkspacePath(DEFAULT_STRUCTURES_DIR);
});

function showToast(kind: "ok" | "err", text: string, durationMs = 3200): void {
  toast.value = { kind, text };
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.value = null;
    toastTimer = null;
  }, durationMs);
}

function closeSavePopover(): void {
  if (!savePopoverOpen.value) return;
  savePopoverOpen.value = false;
  saveError.value = "";
}

async function toggleSavePopover(): Promise<void> {
  if (!ready.value || busy.value || applyingLoad.value || props.readonly) return;
  if (savePopoverOpen.value) {
    closeSavePopover();
    return;
  }
  const kind = ketcherWin ? await detectKetcherContentKind(ketcherWin) : "molecule";
  if (!chemEditor.filename.trim()) {
    chemEditor.filename = nextAutoChemFilename(kind);
  } else if (isAutoChemFilename(chemEditor.filename)) {
    chemEditor.filename = alignAutoChemFilename(chemEditor.filename, kind, chemExtForKind(kind));
  }
  saveError.value = "";
  savePopoverOpen.value = true;
}

function scheduleRecenter(resetZoom = false): void {
  if (typeof window.requestAnimationFrame !== "function") {
    if (ketcherWin && chemEditor.active) centerKetcherView(ketcherWin, { resetZoom });
    return;
  }
  if (recenterRaf !== null) {
    window.cancelAnimationFrame(recenterRaf);
    recenterRaf = null;
  }
  recenterRaf = window.requestAnimationFrame(() => {
    recenterRaf = null;
    if (!ketcherWin || !chemEditor.active) return;
    centerKetcherView(ketcherWin, { resetZoom });
    const width = stageRef.value?.clientWidth || 0;
    if (width > 0) lastVisibleWidth = width;
  });
}

async function applyPendingLoadIfReady(): Promise<void> {
  const pending = chemEditor.pendingLoad;
  if (
    !pending ||
    !ketcherWin ||
    !chemEditor.active ||
    applyingLoad.value ||
    pending.seq === appliedLoadSeq
  ) {
    return;
  }
  appliedLoadSeq = pending.seq;
  applyingLoad.value = true;
  try {
    // Wait for Vue to unhide the tab (v-show) so Ketcher's canvas has live dimensions.
    await nextTick();
    if (!ketcherWin || chemEditor.pendingLoad?.seq !== pending.seq) return;
    ketcherWin.ketcher?.editor?.render?.resizeViewBox?.();
    const loadResult = await loadStructureIntoKetcher(ketcherWin, pending.content, {
      mode: pending.mode,
      ext: pending.ext,
    });
    if (!ketcherWin || chemEditor.pendingLoad?.seq !== pending.seq) return;
    scheduleRecenter(true);
    const ket = await ketcherWin.ketcher?.getKet().catch(() => "");
    chemEditor.lastSavedKetHash = hashKetSnapshot(ket || "");
    chemEditor.dirty = false;
    if (loadResult.cleanedFrom3d) {
      showToast("ok", t("preview.chemEditor.cleaned3dNotice"), 4500);
    }
  } catch (exc) {
    showToast(
      "err",
      (exc instanceof Error && exc.message) || t("preview.chemEditor.loadFileFailed"),
    );
  } finally {
    applyingLoad.value = false;
    if (
      ketcherWin &&
      chemEditor.active &&
      chemEditor.pendingLoad &&
      chemEditor.pendingLoad.seq !== appliedLoadSeq
    ) {
      void applyPendingLoadIfReady();
    }
  }
}

async function initFrame(): Promise<void> {
  const frame = iframeRef.value;
  if (!frame) return;
  initAbort?.abort();
  unsubCanvasClear?.();
  unsubCanvasClear = null;
  initAbort = new AbortController();
  ready.value = false;
  initError.value = "";
  ketcherWin = null;
  try {
    const win = await waitForKetcherReady(frame, { signal: initAbort.signal });
    ketcherWin = win;
    ready.value = true;
    unsubCanvasClear = subscribeKetcherCanvasCleared(
      win,
      () => {
        detachChemScratchDocument();
      },
      () => applyingLoad.value || busy.value,
    );
    await applyPendingLoadIfReady();
  } catch (exc) {
    if (exc instanceof DOMException && exc.name === "AbortError") return;
    initError.value = t("preview.chemEditor.initFailed");
  }
}

function reloadEditor(): void {
  frameKey.value += 1;
}

async function captureNonEmptySnapshot(
  options: { includePreview?: boolean; silentError?: boolean } = {},
): Promise<{ snapshot: ChemExportSnapshot | null; error?: string }> {
  if (!ketcherWin) {
    const msg = t("preview.chemEditor.notReady");
    if (!options.silentError) showToast("err", msg);
    return { snapshot: null, error: msg };
  }
  const snapshot = await exportChemSnapshot(ketcherWin, {
    includePreview: options.includePreview,
  });
  if (snapshot.empty) {
    const msg = t("preview.chemEditor.emptyCanvas");
    if (!options.silentError) showToast("err", msg);
    return { snapshot: null, error: msg };
  }
  return { snapshot };
}

function isProtected3dOverwrite(targetPath: string): boolean {
  if (!chemEditor.sourceIs3d || !chemEditor.sourcePath) return false;
  const norm = (p: string) => p.replace(/\\/g, "/").replace(/\/+/g, "/").trim().toLowerCase();
  return norm(targetPath) === norm(chemEditor.sourcePath);
}

function resolveDesiredPath(
  snapshot: ChemExportSnapshot,
  options: { autoDisambiguate3d?: boolean } = {},
): string {
  const trimmed = chemEditor.filename.trim();
  let rawName = trimmed || nextAutoChemFilename(snapshot.kind);
  let targetPath = buildChemTargetPath(rawName, {
    sourcePath: chemEditor.sourcePath,
    saveAs: !canOverwrite.value,
    targetExt: snapshot.ext,
    kind: snapshot.kind,
  });
  if (options.autoDisambiguate3d && isProtected3dOverwrite(targetPath) && chemEditor.sourcePath) {
    rawName = build2dCopyFilename(rawName, fileBasename(chemEditor.sourcePath));
    targetPath = buildChemTargetPath(rawName, {
      sourcePath: chemEditor.sourcePath,
      saveAs: true,
      targetExt: snapshot.ext,
      kind: snapshot.kind,
    });
  }
  return targetPath;
}

async function persistSnapshot(
  snapshot: ChemExportSnapshot,
  targetPathOverride?: string,
): Promise<{ path: string; overwritten: boolean }> {
  const targetPath = targetPathOverride || resolveDesiredPath(snapshot);
  const overwritten = Boolean(
    canOverwrite.value && chemEditor.sourcePath && targetPath === chemEditor.sourcePath,
  );
  const result = await writeWorkspaceStructureFile({
    path: targetPath,
    content: snapshot.content,
    scope: { projectId: props.projectId, sessionId: props.sessionId },
  });
  const savedName = fileBasename(result.path);
  recordChemSavedFilename(savedName);
  chemEditor.filename = savedName;
  chemEditor.savedPath = result.path;
  // Transition the editor document to the newly written editable copy (e.g. 2D copy of a 3D source).
  chemEditor.sourcePath = result.path;
  chemEditor.sourceIs3d = false;
  chemEditor.readOnlySource = isReadOnlyWorkspacePath(result.path);
  chemEditor.lastSavedKetHash = hashKetSnapshot(snapshot.ket);
  chemEditor.dirty = false;
  emit("saved", { path: result.path, overwritten });
  return { path: result.path, overwritten };
}

async function confirmSave(): Promise<void> {
  if (busy.value || applyingLoad.value || props.readonly) return;
  busy.value = true;
  saveError.value = "";
  try {
    const { snapshot, error } = await captureNonEmptySnapshot({ silentError: true });
    if (!snapshot) {
      saveError.value = error || t("preview.chemEditor.emptyCanvas");
      return;
    }
    const targetPath = resolveDesiredPath(snapshot);
    if (isProtected3dOverwrite(targetPath)) {
      saveError.value = t("preview.chemEditor.save3dConflict");
      return;
    }
    const saved = await persistSnapshot(snapshot, targetPath);
    closeSavePopover();
    showToast(
      "ok",
      t("preview.chemEditor.savedNotice", { path: displayWorkspacePath(saved.path) }),
    );
  } catch (exc) {
    saveError.value =
      (exc instanceof Error && exc.message) || t("preview.chemEditor.saveFailed");
  } finally {
    busy.value = false;
  }
}

async function handleCopySummary(): Promise<void> {
  if (busy.value || applyingLoad.value) return;
  closeSavePopover();
  busy.value = true;
  try {
    const { snapshot } = await captureNonEmptySnapshot();
    if (!snapshot) return;
    const text = snapshot.summaryValue || snapshot.content;
    if (!text) {
      showToast("err", t("preview.chemEditor.copyUnavailable"));
      return;
    }
    await navigator.clipboard.writeText(text);
    copyBadge.value = t("preview.chemEditor.copiedNotice", { label: snapshot.summaryLabel });
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      copyBadge.value = "";
      copyTimer = null;
    }, 1800);
  } catch {
    showToast("err", t("preview.chemEditor.copyFailed"));
  } finally {
    busy.value = false;
  }
}

async function handleSendToChat(): Promise<void> {
  if (busy.value || applyingLoad.value || !canSendToChat.value) return;
  closeSavePopover();
  busy.value = true;
  try {
    const { snapshot } = await captureNonEmptySnapshot({ includePreview: true });
    if (!snapshot) return;
    const currentHash = hashKetSnapshot(snapshot.ket);
    const desiredPath = resolveDesiredPath(snapshot, { autoDisambiguate3d: true });
    let targetPath = chemEditor.savedPath || (canOverwrite.value ? chemEditor.sourcePath : null);
    if (!targetPath || targetPath !== desiredPath || currentHash !== chemEditor.lastSavedKetHash) {
      const saved = await persistSnapshot(snapshot, desiredPath);
      targetPath = saved.path;
    }
    const label = fileBasename(targetPath);
    const summary = buildChemComposerSummary(snapshot);
    const result = attachChemStructureToComposer({
      path: targetPath,
      label,
      previewDataUrl: snapshot.previewDataUrl || "",
      summary: summary || undefined,
      kind: snapshot.kind,
    });
    if (result === "unavailable") {
      showToast("err", t("preview.chemEditor.composerUnavailable"));
      return;
    }
    sentBadge.value = true;
    if (sentTimer) clearTimeout(sentTimer);
    sentTimer = setTimeout(() => {
      sentBadge.value = false;
      sentTimer = null;
    }, 1400);
    emit("sent-to-chat", { path: targetPath });
  } catch (exc) {
    showToast("err", (exc instanceof Error && exc.message) || t("preview.chemEditor.saveFailed"));
  } finally {
    busy.value = false;
  }
}

function onSdfSelect(event: Event): void {
  const target = event.target as HTMLSelectElement | null;
  if (!target) return;
  selectChemSdfRecord(Number(target.value));
}

onMounted(() => {
  void initFrame();
  if (stageRef.value && typeof ResizeObserver !== "undefined") {
    stageResizeObserver = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect?.width ?? stageRef.value?.clientWidth ?? 0;
      if (width <= 0) {
        wasHidden = true;
        return;
      }
      if (wasHidden) {
        wasHidden = false;
        if (ketcherWin && chemEditor.active && Math.abs(width - lastVisibleWidth) > 8) {
          scheduleRecenter(false);
        }
      }
      lastVisibleWidth = width;
    });
    stageResizeObserver.observe(stageRef.value);
  }
});

watch(
  frameKey,
  () => {
    void initFrame();
  },
  { flush: "post" },
);

watch(
  () => chemEditor.pendingLoad?.seq,
  () => {
    void applyPendingLoadIfReady();
  },
  { flush: "post" },
);

watch(
  () => chemEditor.loadError,
  (err) => {
    if (err) showToast("err", err);
  },
);

watch(
  () => [chemEditor.active, chemEditor.focusNonce] as const,
  ([active]) => {
    if (!active) {
      closeSavePopover();
      return;
    }
    if (chemEditor.pendingLoad && chemEditor.pendingLoad.seq !== appliedLoadSeq) {
      void applyPendingLoadIfReady();
      return;
    }
    if (ketcherWin) {
      const width = stageRef.value?.clientWidth || 0;
      if (width > 0 && lastVisibleWidth > 0 && Math.abs(width - lastVisibleWidth) > 8) {
        scheduleRecenter(false);
      }
    }
  },
  { flush: "post" },
);

onUnmounted(() => {
  initAbort?.abort();
  initAbort = null;
  unsubCanvasClear?.();
  unsubCanvasClear = null;
  stageResizeObserver?.disconnect();
  stageResizeObserver = null;
  if (recenterRaf !== null && typeof window.cancelAnimationFrame === "function") {
    window.cancelAnimationFrame(recenterRaf);
    recenterRaf = null;
  }
  if (toastTimer) clearTimeout(toastTimer);
  if (copyTimer) clearTimeout(copyTimer);
  if (sentTimer) clearTimeout(sentTimer);
  toastTimer = null;
  copyTimer = null;
  sentTimer = null;
  ketcherWin = null;
});
</script>

<template>
  <section class="chem-editor" data-testid="chem-editor">
    <div v-show="!toolbarTarget" class="chem-bar-fallback">
      <Teleport :to="toolbarTarget || 'body'" :disabled="!toolbarTarget">
        <div class="chem-bar-actions" data-testid="chem-editor-actions">
        <button
          type="button"
          class="chem-btn chem-btn--ghost"
          :class="{ 'chem-btn--ok': Boolean(copyBadge) }"
          :disabled="editorLoading || busy"
          :title="t('preview.chemEditor.copySummaryHint')"
          data-testid="chem-copy-btn"
          @click="handleCopySummary"
        >
          <AtlasIcon :name="copyBadge ? 'i-check' : 'i-copy'" size="sm" />
          <span>{{ copyBadge || t("preview.chemEditor.copy") }}</span>
        </button>

        <ChemSavePopover
          v-if="!readonly"
          :open="savePopoverOpen"
          :filename="chemEditor.filename"
          :target-dir-display="saveTargetDirDisplay"
          :source-is-3d="chemEditor.sourceIs3d"
          :read-only-source="chemEditor.readOnlySource"
          :disabled="editorLoading"
          :busy="busy"
          :error="saveError"
          @toggle="toggleSavePopover"
          @close="closeSavePopover"
          @confirm="confirmSave"
          @update:filename="(val) => (chemEditor.filename = val)"
        />

        <button
          v-if="canSendToChat"
          type="button"
          class="chem-btn chem-btn--primary"
          :disabled="editorLoading || busy"
          data-testid="chem-send-btn"
          @click="handleSendToChat"
        >
          <AtlasIcon v-if="sentBadge" name="i-check" size="sm" />
          <span>
            {{ sentBadge ? t("preview.chemEditor.sentShort") : t("preview.chemEditor.sendToChat") }}
          </span>
        </button>
      </div>
      </Teleport>
    </div>

    <div v-if="hasMultiSdf" class="chem-sdf-strip">
      <label class="chem-sdf-label" for="chem-sdf-select">
        {{ t("preview.chemEditor.sdfRecord") }}
      </label>
      <select
        id="chem-sdf-select"
        class="chem-sdf-select"
        :value="chemEditor.sdfIndex"
        :disabled="busy"
        @change="onSdfSelect"
      >
        <option v-for="rec in chemEditor.sdfRecords" :key="rec.index" :value="rec.index">
          {{ `#${rec.index + 1} · ${rec.title}` }}
        </option>
      </select>
      <span v-if="chemEditor.sdfTruncated" class="chem-sdf-hint">
        {{
          t("preview.chemEditor.sdfTruncated", {
            shown: chemEditor.sdfRecords.length,
            total: chemEditor.sdfTotal,
          })
        }}
      </span>
    </div>

    <div ref="stageRef" class="chem-stage">
      <Transition name="chem-toast">
        <div
          v-if="toast"
          class="chem-toast"
          :class="`chem-toast--${toast.kind}`"
          role="status"
          data-testid="chem-toast"
        >
          {{ toast.text }}
        </div>
      </Transition>
      <div v-if="initError" class="chem-error">
        <p>{{ initError }}</p>
        <button type="button" class="chem-btn chem-btn--ghost" @click="reloadEditor">
          {{ t("preview.chemEditor.retry") }}
        </button>
      </div>
      <template v-else>
        <div v-if="editorLoading" class="chem-loading">
          <PreviewLoading />
        </div>
        <iframe
          :key="frameKey"
          ref="iframeRef"
          class="chem-iframe"
          :class="{ 'chem-iframe--hidden': editorLoading }"
          :src="KETCHER_IFRAME_URL"
          :title="t('preview.chemEditor.title')"
          allow="clipboard-read; clipboard-write"
        />
      </template>
    </div>
  </section>
</template>

<style scoped>
.chem-editor {
  flex: 1;
  min-width: 0;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--atlas-surface, var(--surface, #fff));
  overflow: hidden;
}

.chem-bar-fallback {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  padding: 4px 10px;
  border-bottom: 1px solid var(--line, var(--atlas-border, #e5e7eb));
}

.chem-bar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}

.chem-sdf-strip {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 4px 10px;
  border-bottom: 1px solid var(--line, var(--atlas-border, #e5e7eb));
  background: var(--atlas-surface, var(--surface, #fff));
}

.chem-sdf-label,
.chem-sdf-hint {
  font-size: 11.5px;
  color: var(--muted, var(--atlas-fg-muted, #6b7280));
}

.chem-sdf-select {
  height: 26px;
  max-width: 220px;
  padding: 0 6px;
  border: 1px solid var(--line, var(--atlas-border, #d1d5db));
  border-radius: 6px;
  background: var(--bg, var(--atlas-bg, #fff));
  color: var(--ink, var(--atlas-fg, #111827));
  font-size: 12px;
}

.chem-btn {
  height: 26px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  border: 1px solid transparent;
  transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease, opacity 0.15s ease;
}

.chem-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chem-btn--ghost {
  background: transparent;
  border-color: var(--line, var(--atlas-border, #d1d5db));
  color: var(--ink, var(--atlas-fg, #111827));
}

.chem-btn--ghost:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink, var(--atlas-fg, #111827)) 7%, transparent);
}

.chem-btn--ok {
  border-color: color-mix(in srgb, #16a34a 45%, transparent);
  color: #16a34a;
}

.chem-btn--primary {
  background: var(--blue, var(--atlas-accent, #2563eb));
  color: #fff;
}

.chem-btn--primary:hover:not(:disabled) {
  filter: brightness(1.06);
}

.chem-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  /* Ketcher's native canvas is light-themed; frame it cleanly in both light and dark modes. */
  background: #ffffff;
  border-top: 1px solid var(--line, color-mix(in srgb, #000 8%, transparent));
}

.chem-toast {
  position: absolute;
  top: 10px;
  right: 12px;
  z-index: 25;
  max-width: min(360px, calc(100% - 24px));
  padding: 6px 12px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.4;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16);
  pointer-events: none;
  word-break: break-all;
}

.chem-toast--ok {
  background: rgba(20, 83, 45, 0.92);
  color: #f0fdf4;
}

.chem-toast--err {
  background: rgba(153, 27, 27, 0.94);
  color: #fef2f2;
}

.chem-toast-enter-active,
.chem-toast-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}

.chem-toast-enter-from,
.chem-toast-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.chem-iframe {
  display: block;
  width: 100%;
  height: 100%;
  border: 0;
  background: #ffffff;
}

.chem-iframe--hidden {
  visibility: hidden;
}

.chem-loading {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  flex-direction: column;
  background: var(--bg, var(--atlas-surface, #fff));
}

.chem-error {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 20px;
  color: var(--ink, var(--atlas-fg, #111827));
  background: var(--atlas-surface, var(--surface, #fff));
  font-size: 13px;
}
</style>
