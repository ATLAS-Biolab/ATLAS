import { onUnmounted, ref, type ComputedRef, type Ref } from "vue";
import { t } from "@/i18n";
import type { UploadTrayItem } from "@/components/feedback/AtlasUploadTray.vue";
import { useToast } from "@/composables/useToast";
import { WORKSPACE_ROOT } from "@/composables/workspacePath";
import {
  uploadFileChunked,
  UploadHttpError,
  type UploadTarget,
} from "@/lib/chunkedUpload";
import { formatBytes } from "@/lib/formatNumber";
import { quotaExceededText } from "@/lib/storageQuota";

export interface FilePanelUploadOptions {
  fileInput: Ref<HTMLInputElement | null>;
  canUploadFiles: ComputedRef<boolean>;
  currentDir: Ref<string>;
  getProjectId: () => string | null | undefined;
  getSessionId: () => string | null | undefined;
  isRowDragging: () => boolean;
  onRowDragEnd: () => void;
  jsonHeaders: (method?: string) => Record<string, string>;
  multipartHeaders: () => Record<string, string>;
  reloadCurrentDir: () => Promise<void>;
}

function isAbortError(exc: unknown): boolean {
  return (
    (exc instanceof DOMException && exc.name === "AbortError") ||
    (exc instanceof Error && exc.name === "AbortError")
  );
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

/**
 * Chunked upload orchestration, resumable upload tray state, and OS file drag-and-drop
 * handling for FilePanel.
 */
export function useFilePanelUpload(options: FilePanelUploadOptions) {
  const toast = useToast();
  const uploading = ref(false);
  const uploadCancelling = ref(false);
  const uploadItems = ref<UploadTrayItem[]>([]);
  const uploadTrayOpen = ref(false);
  const isDragOver = ref(false);
  const pendingUpload = ref<{ files: File[]; target: UploadTarget } | null>(null);

  let uploadDismissTimer: number | undefined;
  let uploadAbort: AbortController | null = null;
  let dragEnterCount = 0;

  function openUploadPicker() {
    if (!options.canUploadFiles.value) return;
    options.fileInput.value?.click();
  }

  function closeUploadTray() {
    if (uploading.value) return;
    window.clearTimeout(uploadDismissTimer);
    uploadTrayOpen.value = false;
  }

  function scheduleTrayDismiss() {
    window.clearTimeout(uploadDismissTimer);
    uploadDismissTimer = window.setTimeout(() => {
      if (uploadItems.value.every((item) => item.status === "done")) closeUploadTray();
    }, 4000);
  }

  function beginTray(files: File[]) {
    window.clearTimeout(uploadDismissTimer);
    uploadItems.value = files.map((file, index) => ({
      key: `${index}:${file.name}:${file.size}:${file.lastModified}`,
      name: file.name,
      status: "queued",
      progress: 0,
    }));
    uploadTrayOpen.value = true;
  }

  async function uploadFiles(files: File[], target?: UploadTarget, resume = false) {
    if (!options.canUploadFiles.value || uploading.value || !files.length) return;
    const uploadTarget = target ?? {
      directory: options.currentDir.value,
      projectId: options.getProjectId() || null,
      sessionId: options.getSessionId() || null,
    };
    const directory = uploadTarget.directory.replace(/\\/g, "/").replace(/\/+$/, "");
    if (directory !== WORKSPACE_ROOT && !directory.startsWith(`${WORKSPACE_ROOT}/`)) return;
    if (resume) {
      uploadTrayOpen.value = true;
    } else {
      beginTray(files);
    }
    const itemIndexes = resume
      ? uploadItems.value.flatMap((item, index) => (item.status === "done" ? [] : [index]))
      : files.map((_, index) => index);
    uploading.value = true;
    uploadCancelling.value = false;
    pendingUpload.value = null;
    uploadAbort = new AbortController();
    const signal = uploadAbort.signal;
    let fileIndex = 0;
    try {
      for (; fileIndex < files.length; fileIndex += 1) {
        if (signal.aborted) throw new DOMException("Aborted", "AbortError");
        const file = files[fileIndex]!;
        const item = uploadItems.value[itemIndexes[fileIndex] ?? -1];
        if (item) {
          item.status = "uploading";
          item.progress = 0;
          item.error = undefined;
        }
        await uploadFileChunked({
          file,
          target: uploadTarget,
          headers: (kind) => (kind === "json" ? options.jsonHeaders("POST") : options.multipartHeaders()),
          signal,
          onProgress: (fraction) => {
            if (item) item.progress = Math.round(fraction * 100);
          },
        });
        if (item) {
          item.status = "done";
          item.progress = 100;
        }
      }
      await options.reloadCurrentDir();
      pendingUpload.value = null;
      if (uploadItems.value.every((item) => item.status === "done")) scheduleTrayDismiss();
    } catch (exc) {
      const item = uploadItems.value[itemIndexes[fileIndex] ?? -1];
      if (fileIndex < files.length) {
        pendingUpload.value = { files: files.slice(fileIndex), target: uploadTarget };
        if (item) {
          const aborted = isAbortError(exc) || signal.aborted;
          item.status = aborted ? "paused" : "failed";
          item.error = aborted ? t("files.uploadPaused") : uploadErrorText(exc);
        }
      } else {
        toast.danger(exc instanceof Error ? exc.message : t("files.uploadCompleteFailed"));
      }
    } finally {
      uploading.value = false;
      uploadCancelling.value = false;
      uploadAbort = null;
    }
  }

  async function onFilesSelected(event: Event) {
    const input = event.target as HTMLInputElement;
    const files = Array.from(input.files || []);
    input.value = "";
    if (!files.length) return;
    await uploadFiles(files);
  }

  function cancelUpload() {
    if (!uploading.value || uploadCancelling.value) return;
    uploadCancelling.value = true;
    uploadAbort?.abort();
  }

  function resumeUpload() {
    const pending = pendingUpload.value;
    if (pending) void uploadFiles(pending.files, pending.target, true);
  }

  function onDragEnter() {
    if (options.isRowDragging() || !options.canUploadFiles.value) return;
    dragEnterCount++;
    isDragOver.value = true;
  }

  function onDragOver(event: DragEvent) {
    if (options.isRowDragging()) return;
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
  }

  function onDragLeave() {
    if (options.isRowDragging()) return;
    dragEnterCount--;
    if (dragEnterCount <= 0) {
      dragEnterCount = 0;
      isDragOver.value = false;
    }
  }

  function onDrop(event: DragEvent) {
    if (options.isRowDragging()) {
      options.onRowDragEnd();
      return;
    }
    isDragOver.value = false;
    dragEnterCount = 0;
    if (!options.canUploadFiles.value || uploading.value) return;
    const files = Array.from(event.dataTransfer?.files || []);
    if (files.length) void uploadFiles(files);
  }

  onUnmounted(() => {
    window.clearTimeout(uploadDismissTimer);
  });

  return {
    uploading,
    uploadCancelling,
    uploadItems,
    uploadTrayOpen,
    isDragOver,
    openUploadPicker,
    onFilesSelected,
    cancelUpload,
    resumeUpload,
    closeUploadTray,
    onDragEnter,
    onDragOver,
    onDragLeave,
    onDrop,
  };
}
