import { computed, nextTick, ref, type ComputedRef, type Ref } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { useToast } from "@/composables/useToast";
import { isVisibleWorkspaceName, validateFolderName } from "@/composables/workspacePath";

export interface FileEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number | null;
  size_exceeds_limit?: boolean;
  file_count_exceeds_limit?: boolean;
  updated_at?: string;
}

export interface FileTreeNode extends FileEntry {
  depth: number;
  expanded: boolean;
  loading: boolean;
}

export interface FilePanelMutationsOptions {
  activeRoot: Ref<string>;
  currentDir: Ref<string>;
  currentEntries: Ref<FileEntry[]>;
  dirCache: Ref<Map<string, FileEntry[]>>;
  canUpload: ComputedRef<boolean>;
  promptInput: Ref<HTMLInputElement | null>;
  getProjectId: () => string | null | undefined;
  getSessionId: () => string | null | undefined;
  rootLabel: (root: string) => string;
  fetchDir: (path: string) => Promise<FileEntry[]>;
  loadCurrentDir: () => Promise<void>;
  jsonHeaders: (method?: string) => Record<string, string>;
  onMoved: (from: string, to: string) => void;
}

/**
 * Owns workspace entry mutations (move via drag-drop or dialog, delete confirm,
 * and new-folder validation/creation) for FilePanel.
 */
export function useFilePanelMutations(options: FilePanelMutationsOptions) {
  const toast = useToast();

  // --- move & row drag-and-drop ---
  const draggingPath = ref("");
  const dropTargetPath = ref("");
  const moveOpen = ref(false);
  const moveSource = ref("");
  const moveDest = ref("");
  const moveFolders = ref<FileEntry[]>([]);
  const moveLoading = ref(false);
  const moving = ref(false);

  function parentVirtualDir(path: string): string {
    const normalized = path.replace(/\\/g, "/").replace(/\/+$/, "");
    const idx = normalized.lastIndexOf("/");
    if (idx <= 0) return options.activeRoot.value;
    return normalized.slice(0, idx);
  }

  function canMoveInto(dest: string, source: string): boolean {
    if (!options.canUpload.value || !dest || !source) return false;
    if (dest === source || dest.startsWith(`${source}/`)) return false;
    return dest !== parentVirtualDir(source);
  }

  const moveCrumbs = computed(() => {
    const root = options.activeRoot.value;
    const segments = moveDest.value.slice(root.length).split("/").filter(Boolean);
    const result: Array<{ name: string; path: string }> = [
      { name: options.rootLabel(root), path: root },
    ];
    let current = root;
    for (const seg of segments) {
      current = `${current}/${seg}`;
      result.push({ name: seg, path: current });
    }
    return result;
  });

  function onRowDragStart(event: DragEvent, node: FileTreeNode) {
    if (!options.canUpload.value) {
      event.preventDefault();
      return;
    }
    draggingPath.value = node.path;
    dropTargetPath.value = "";
    event.dataTransfer?.setData("application/x-atlas-move", node.path);
    event.dataTransfer?.setData("text/plain", node.path);
    if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
  }

  function onRowDragEnd() {
    draggingPath.value = "";
    dropTargetPath.value = "";
  }

  function onRowDragOver(event: DragEvent, node: FileTreeNode) {
    if (!node.is_dir || !canMoveInto(node.path, draggingPath.value)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    dropTargetPath.value = node.path;
  }

  function onRowDragLeave(event: DragEvent, node: FileTreeNode) {
    const next = event.relatedTarget;
    if (next instanceof Node && (event.currentTarget as Node).contains(next)) return;
    if (dropTargetPath.value === node.path) dropTargetPath.value = "";
  }

  function onRowDrop(event: DragEvent, node: FileTreeNode) {
    event.preventDefault();
    const source = draggingPath.value;
    onRowDragEnd();
    if (node.is_dir && source) void moveEntry(source, node.path);
  }

  function onCrumbDragOver(event: DragEvent, path: string) {
    if (!canMoveInto(path, draggingPath.value)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    dropTargetPath.value = path;
  }

  function onCrumbDrop(event: DragEvent, path: string) {
    event.preventDefault();
    const source = draggingPath.value;
    onRowDragEnd();
    if (source) void moveEntry(source, path);
  }

  function moveChildPath(name: string): string {
    const base = moveDest.value.replace(/\/+$/, "") || options.activeRoot.value;
    return `${base}/${name}`;
  }

  async function loadMoveDir(path: string) {
    moveDest.value = path;
    moveLoading.value = true;
    try {
      const entries = await options.fetchDir(path);
      moveFolders.value = entries.filter((entry) => {
        if (!entry.is_dir || !isVisibleWorkspaceName(entry.name)) return false;
        const child = moveChildPath(entry.name);
        return child !== moveSource.value && !child.startsWith(`${moveSource.value}/`);
      });
    } finally {
      moveLoading.value = false;
    }
  }

  function openMove(node: FileTreeNode) {
    moveSource.value = node.path;
    moveDest.value = parentVirtualDir(node.path);
    moveOpen.value = true;
    void loadMoveDir(moveDest.value);
  }

  async function moveEntry(path: string, destination: string): Promise<boolean> {
    if (!canMoveInto(destination, path) || moving.value) return false;
    moving.value = true;
    try {
      const projectId = options.getProjectId();
      const res = await apiFetch("/api/filesystem/move", {
        method: "POST",
        auth: false,
        headers: options.jsonHeaders("POST"),
        json: {
          path,
          destination,
          project_id: projectId || null,
          session_id: projectId ? null : options.getSessionId() || null,
        },
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        const text = typeof detail?.detail === "string" ? detail.detail : "";
        if (text.includes("already exists")) toast.danger(t("files.moveExists"));
        else if (text.includes("into itself")) toast.danger(t("files.moveIntoSelf"));
        else toast.danger(t("files.moveFailed"));
        return false;
      }
      const body = (await res.json()) as { path?: string };
      options.dirCache.value.clear();
      await options.loadCurrentDir();
      if (body.path) options.onMoved(path, body.path);
      toast.success(t("files.moved"));
      return true;
    } catch {
      toast.danger(t("files.moveFailed"));
      return false;
    } finally {
      moving.value = false;
    }
  }

  async function confirmMove() {
    if (!canMoveInto(moveDest.value, moveSource.value) || moving.value) return;
    const ok = await moveEntry(moveSource.value, moveDest.value);
    if (ok) moveOpen.value = false;
  }

  // --- delete confirm ---
  const deletingPath = ref("");
  const deleteConfirm = ref({ open: false, path: "", name: "", isDir: false });

  function requestDelete(node: FileTreeNode) {
    deleteConfirm.value = { open: true, path: node.path, name: node.name, isDir: node.is_dir };
  }

  async function confirmDelete() {
    const { path } = deleteConfirm.value;
    if (!path || deletingPath.value) return;
    deletingPath.value = path;
    try {
      const projectId = options.getProjectId();
      const res = await apiFetch("/api/filesystem/delete", {
        method: "POST",
        auth: false,
        headers: options.jsonHeaders("POST"),
        json: {
          path,
          project_id: projectId || null,
          session_id: projectId ? null : options.getSessionId() || null,
        },
      });
      if (!res.ok) {
        toast.danger(t("files.deleteFailed"));
        return;
      }
      options.dirCache.value.clear();
      await options.loadCurrentDir();
      deleteConfirm.value = { ...deleteConfirm.value, open: false };
      toast.success(t("common.deleted"));
    } catch {
      toast.danger(t("files.deleteFailed"));
    } finally {
      deletingPath.value = "";
    }
  }

  // --- new folder prompt ---
  const promptOpen = ref(false);
  const promptTitle = ref("");
  const promptDescription = ref("");
  const promptValue = ref("");
  const promptBusy = ref(false);
  const promptSubmitError = ref("");

  const promptValidationError = computed(() => {
    const code = validateFolderName(
      promptValue.value,
      options.currentEntries.value.map((entry) => entry.name),
    );
    if (!code || code === "empty") return "";
    if (code === "hidden") return t("files.folderHiddenName");
    if (code === "exists") return t("files.folderExists");
    return t("files.folderInvalidName");
  });

  const promptError = computed(() => promptValidationError.value || promptSubmitError.value);
  const canSubmitPrompt = computed(
    () =>
      !promptBusy.value &&
      Boolean(promptValue.value.trim()) &&
      !promptValidationError.value,
  );

  function closePrompt() {
    if (promptBusy.value) return;
    promptOpen.value = false;
    promptSubmitError.value = "";
  }

  function createFolder() {
    if (!options.canUpload.value) return;
    promptTitle.value = t("files.newFolder");
    promptDescription.value = "";
    promptValue.value = "";
    promptSubmitError.value = "";
    promptOpen.value = true;
    void nextTick(() => options.promptInput.value?.focus());
  }

  async function doCreateFolder(name: string) {
    const base = options.currentDir.value.replace(/\/+$/, "") || options.activeRoot.value;
    const folderPath = `${base}/${name}`;
    promptBusy.value = true;
    promptSubmitError.value = "";
    try {
      const projectId = options.getProjectId();
      const res = await apiFetch("/api/filesystem/mkdir", {
        method: "POST",
        auth: false,
        headers: options.jsonHeaders("POST"),
        json: {
          path: folderPath,
          project_id: projectId || null,
          session_id: projectId ? null : options.getSessionId() || null,
        },
      });
      if (!res.ok) {
        const payload = await res.json().catch(() => null);
        const detail = typeof payload?.detail === "string" ? payload.detail.trim() : "";
        promptSubmitError.value =
          detail ||
          t("common.error.withStatus", { message: t("common.error.create"), status: res.status });
        return;
      }
      options.dirCache.value.delete(options.currentDir.value);
      promptOpen.value = false;
      await options.loadCurrentDir();
    } catch (exc) {
      promptSubmitError.value =
        exc instanceof Error ? exc.message : t("files.createFolderFailed");
    } finally {
      promptBusy.value = false;
    }
  }

  async function confirmPrompt() {
    if (!canSubmitPrompt.value) return;
    await doCreateFolder(promptValue.value.trim());
  }

  return {
    draggingPath,
    dropTargetPath,
    moveOpen,
    moveSource,
    moveDest,
    moveCrumbs,
    moveFolders,
    moveLoading,
    moving,
    canMoveInto,
    moveChildPath,
    loadMoveDir,
    openMove,
    confirmMove,
    onRowDragStart,
    onRowDragEnd,
    onRowDragOver,
    onRowDragLeave,
    onRowDrop,
    onCrumbDragOver,
    onCrumbDrop,
    deletingPath,
    deleteConfirm,
    requestDelete,
    confirmDelete,
    promptOpen,
    promptTitle,
    promptDescription,
    promptValue,
    promptBusy,
    promptSubmitError,
    promptError,
    canSubmitPrompt,
    closePrompt,
    createFolder,
    confirmPrompt,
  };
}
