import { computed, onUnmounted, ref, watch } from "vue";
import { t } from "@/i18n";
import { isProbablyDirectory } from "@/composables/filePathChip";
import { type FileScope, useFilePreview } from "@/composables/useFilePreview";
import { decideAgentPreviewOpen } from "@/composables/previewOpenPolicy";
import { normalizeWorkspacePath } from "@/composables/workspacePath";
import {
  rewriteMovedPath,
  samePreviewPath,
  type WorkspacePreviewTab,
} from "@/lib/previewTabs";
import {
  previewKindFromPath,
  usesHeadTextPreview,
  usesTextPreview,
} from "@/lib/previewKind";
import { fetchWorkspaceText } from "@/lib/workspaceText";
import { addCanvasImage, bindImageCanvas, imageCanvas } from "@/composables/useImageCanvas";
import { IMAGE_CANVAS_TAB_ID } from "@/lib/imageCanvas";
import {
  activateFirstOpenWorkbenchTab,
  closeAllWorkbenchTabs,
  deactivateAllWorkbenchTabs,
  getActiveWorkbenchTab,
  hasOpenWorkbenchTab,
} from "@/extensions/registry";
import {
  emitWorkspaceFileMoved,
  registerWorkspaceHost,
} from "@/extensions/workspaceBus";

export interface WorkspacePreviewTabsOptions {
  currentFileScope: () => FileScope;
  getAuthToken: () => string;
  getChatId: () => string;
  onFocusChat?: () => void;
  onFocusCenter?: () => void;
}

/**
 * Manages workspace preview tabs, file-tree reveal/refresh signals, image canvas
 * handoff, and the workspace host registration consumed by workbench extensions.
 */
export function useWorkspacePreviewTabs(options: WorkspacePreviewTabsOptions) {
  const {
    previewPath,
    previewContent,
    revealPath,
    loading: previewLoading,
    error: previewError,
    loadPreview,
    setRevealPath,
    clearPreview,
  } = useFilePreview();

  const fileTreeRefreshKey = ref(0);
  const previewTabs = ref<WorkspacePreviewTab[]>([]);
  const previewFetchSeq = new Map<string, number>();

  function bumpFileTreeRefresh() {
    fileTreeRefreshKey.value += 1;
  }

  /** 轮次结束后刷新文件树。已打开的预览保持不动。 */
  function refreshWorkspaceAfterQuery() {
    bumpFileTreeRefresh();
  }

  function revealDirectory(path: string) {
    const clean = normalizeWorkspacePath(path).replace(/\/+$/, "") || "/workspace";
    setRevealPath(clean);
    bumpFileTreeRefresh();
  }

  function handleWorkspaceFileSelect(path: string) {
    if (!path) return;
    if (isProbablyDirectory(path)) {
      revealDirectory(path);
      return;
    }
    // Locate in the file tree so workspace shells can switch to the Files tab.
    setRevealPath(path);
    void openPreviewTab(path);
  }

  function handleSelectArtifact(path: string) {
    handleWorkspaceFileSelect(path);
  }

  function openPathPreferArtifact(path: string): "file" {
    handleWorkspaceFileSelect(path);
    return "file";
  }

  function openAgentPreviewPath(path: string) {
    if (!path) return;
    if (isProbablyDirectory(path)) {
      revealDirectory(path);
      return;
    }
    const decision = decideAgentPreviewOpen({
      incomingPath: path,
      currentPreviewPath: previewPath.value,
    });
    if (decision !== "open") {
      setRevealPath(path);
      bumpFileTreeRefresh();
      return;
    }
    void openPreviewTab(path);
  }

  function revealWorkspacePaths(paths: string[]) {
    const clean = paths.map((p) => String(p || "").trim()).filter(Boolean);
    if (!clean.length) return;
    const target = clean[clean.length - 1];
    if (isProbablyDirectory(target)) {
      revealDirectory(target);
      return;
    }
    setRevealPath(target);
    bumpFileTreeRefresh();
  }

  function openGeneratedImageCanvas(path: string) {
    if (!path) return;
    deactivateAllWorkbenchTabs(IMAGE_CANVAS_TAB_ID);
    bindImageCanvas(options.getChatId());
    addCanvasImage(path, "generated");
  }

  watch(
    () => imageCanvas.focus,
    (token, previous) => {
      if (token === previous) return;
      deactivateAllWorkbenchTabs(IMAGE_CANVAS_TAB_ID);
    },
  );

  function findPreviewTab(path: string) {
    return previewTabs.value.find((tab) => samePreviewPath(tab.path, path));
  }

  function applyPreviewPane(tab: WorkspacePreviewTab) {
    previewPath.value = tab.path;
    previewContent.value = tab.content;
    previewError.value = tab.error;
  }

  function activatePreviewTab(path: string) {
    deactivateAllWorkbenchTabs();
    const tab = findPreviewTab(path);
    if (!tab) return;
    applyPreviewPane(tab);
  }

  function relocatePreview(from: string, to: string) {
    previewTabs.value = previewTabs.value.map((tab) => {
      const next = rewriteMovedPath(tab.path, from, to);
      return next === tab.path ? tab : { ...tab, path: next };
    });
    if (previewPath.value) {
      const next = rewriteMovedPath(previewPath.value, from, to);
      if (next !== previewPath.value) previewPath.value = next;
    }
    emitWorkspaceFileMoved(from, to);
  }

  async function openPreviewTab(path: string) {
    deactivateAllWorkbenchTabs();
    const incoming = String(path || "").trim();
    if (!incoming) return;
    let tab = findPreviewTab(incoming);
    if (!tab) {
      tab = { path: incoming, content: "", loading: true, error: "" };
      previewTabs.value.push(tab);
    } else {
      tab.loading = true;
      tab.error = "";
    }
    applyPreviewPane(tab);
    const seq = (previewFetchSeq.get(tab.path) || 0) + 1;
    previewFetchSeq.set(tab.path, seq);
    const kind = previewKindFromPath(tab.path);
    if (!usesTextPreview(kind)) {
      tab.loading = false;
      tab.content = "";
      tab.truncation = null;
      if (previewPath.value && samePreviewPath(previewPath.value, tab.path)) {
        previewContent.value = "";
        previewError.value = "";
      }
      return;
    }
    try {
      const result = await fetchWorkspaceText({
        path: tab.path,
        scope: options.currentFileScope(),
        authToken: options.getAuthToken(),
        mode: usesHeadTextPreview(kind) ? "head" : "auto",
      });
      if (previewFetchSeq.get(tab.path) !== seq) return;
      const current = findPreviewTab(tab.path);
      if (current) {
        current.content = result.text;
        current.truncation = result.truncation;
        if (previewPath.value && samePreviewPath(previewPath.value, current.path)) {
          previewContent.value = current.content;
          previewError.value = "";
        }
      }
    } catch (exc) {
      if (previewFetchSeq.get(tab.path) !== seq) return;
      const current = findPreviewTab(tab.path);
      if (current) {
        current.content = "";
        current.truncation = null;
        const status = (exc as { status?: number }).status;
        current.error =
          (exc instanceof Error && exc.message) ||
          (status
            ? t("common.error.withStatus", { message: t("chat.session.previewFailed"), status })
            : t("chat.session.previewFailed"));
        if (previewPath.value && samePreviewPath(previewPath.value, current.path)) {
          previewContent.value = "";
          previewError.value = current.error;
        }
      }
    } finally {
      if (previewFetchSeq.get(tab.path) === seq) {
        const current = findPreviewTab(tab.path);
        if (current) current.loading = false;
      }
    }
  }

  function closePreviewTab(path: string) {
    const remaining = previewTabs.value.filter((tab) => !samePreviewPath(tab.path, path));
    const hasActiveWorkbench = Boolean(getActiveWorkbenchTab());
    const closingStoredPreview = Boolean(
      previewPath.value && samePreviewPath(previewPath.value, path),
    );
    previewTabs.value = remaining;
    previewFetchSeq.delete(path);
    if (!closingStoredPreview) return;
    if (hasActiveWorkbench) {
      if (remaining[0]) applyPreviewPane(remaining[0]);
      else clearPreview();
      return;
    }
    if (remaining[0]) {
      activatePreviewTab(remaining[0].path);
      return;
    }
    activateFirstOpenWorkbenchTab();
    clearPreview();
  }

  function closeAllPreviewTabs() {
    if (!previewTabs.value.length) return;
    previewTabs.value = [];
    previewFetchSeq.clear();
    if (!getActiveWorkbenchTab()) {
      activateFirstOpenWorkbenchTab();
    }
    clearPreview();
  }

  async function refreshPreviewTabIfOpen(path: string) {
    const tab = findPreviewTab(path);
    if (!tab) return;
    tab.revision = (tab.revision || 0) + 1;
    const kind = previewKindFromPath(tab.path);
    if (!usesTextPreview(kind)) return;
    const seq = (previewFetchSeq.get(tab.path) || 0) + 1;
    previewFetchSeq.set(tab.path, seq);
    try {
      const result = await fetchWorkspaceText({
        path: tab.path,
        scope: options.currentFileScope(),
        authToken: options.getAuthToken(),
        mode: usesHeadTextPreview(kind) ? "head" : "auto",
      });
      if (previewFetchSeq.get(tab.path) !== seq) return;
      const current = findPreviewTab(tab.path);
      if (current) {
        current.content = result.text;
        current.truncation = result.truncation;
        if (previewPath.value && samePreviewPath(previewPath.value, current.path)) {
          previewContent.value = current.content;
          previewError.value = "";
        }
      }
    } catch {
      /* Keep previous cached preview text if background reload fails. */
    }
  }

  function closeAllCloseableTabs() {
    previewTabs.value = [];
    previewFetchSeq.clear();
    closeAllWorkbenchTabs();
    clearPreview();
  }

  function closeCenterPreview() {
    closeAllCloseableTabs();
  }

  const unregisterWorkspaceHost = registerWorkspaceHost({
    getScope: options.currentFileScope,
    getAuthToken: options.getAuthToken,
    onFileSaved: (payload) => {
      bumpFileTreeRefresh();
      void refreshPreviewTabIfOpen(payload.path);
    },
    onFocusChat: options.onFocusChat,
    onFocusCenter: options.onFocusCenter,
  });
  onUnmounted(unregisterWorkspaceHost);

  const hasCenterContent = computed(() =>
    Boolean(previewTabs.value.length || hasOpenWorkbenchTab()),
  );

  return {
    previewPath,
    previewContent,
    revealPath,
    previewLoading,
    previewError,
    loadPreview,
    clearPreview,
    closeCenterPreview,
    fileTreeRefreshKey,
    bumpFileTreeRefresh,
    refreshWorkspaceAfterQuery,
    handleWorkspaceFileSelect,
    handleSelectArtifact,
    openPathPreferArtifact,
    openAgentPreviewPath,
    revealWorkspacePaths,
    openGeneratedImageCanvas,
    hasCenterContent,
    previewTabs,
    relocatePreview,
    closePreviewTab,
    activatePreviewTab,
    openPreviewTab,
    closeAllPreviewTabs,
    closeAllCloseableTabs,
  };
}
