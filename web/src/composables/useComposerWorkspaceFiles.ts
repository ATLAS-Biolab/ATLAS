import { computed, ref, type ComputedRef, type Ref } from "vue";
import { apiFetch } from "@/api/client";
import { authHeaders } from "@/composables/useAuth";
import { resolveFileScope } from "@/composables/useFilePreview";
import { t } from "@/i18n";
import {
  cancelChunkedUpload,
  uploadFileChunked,
  UploadHttpError,
  type UploadTarget,
} from "@/lib/chunkedUpload";
import { formatBytes } from "@/lib/formatNumber";
import { quotaExceededText } from "@/lib/storageQuota";

export const COMPOSER_UPLOAD_DIR = "/workspace/attachments";
export const MAX_ATTACHMENTS_PER_QUERY = 20;

export interface UploadScope {
  projectId?: string | null;
  sessionId?: string | null;
}

export type AttachmentKind = "image" | "file";

/** Unified workspace attachment reference carried on WS `query.attachments` and user bubbles. */
export interface WorkspaceAttachmentRef {
  path: string;
  name: string;
  mime_type: string;
  size: number;
  kind: AttachmentKind;
}

export interface DirectoryEntryInfo {
  name: string;
  isDir: boolean;
}

const IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif"]);
const IMAGE_MIME_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
const DEFAULT_MIME_FILENAMES: Record<string, string> = {
  "image/png": "image.png",
  "image/jpeg": "image.jpg",
  "image/webp": "image.webp",
  "image/gif": "image.gif",
  "image/tiff": "image.tiff",
  "image/bmp": "image.bmp",
  "image/svg+xml": "image.svg",
};

const COMPOUND_EXTENSIONS = [
  ".tar.gz",
  ".tar.bz2",
  ".tar.xz",
  ".pdb.gz",
  ".sdf.gz",
  ".fastq.gz",
  ".fq.gz",
  ".vcf.gz",
];

export interface PendingWorkspaceFile {
  key: string;
  /** Final deduplicated filename inside the resolved uploads directory. */
  name: string;
  /** Virtual workspace path (e.g. "/workspace/attachments/plot.png"). */
  path: string;
  /** Parent directory (e.g. "/workspace/attachments" or fallback "/workspace/attachments-1"). */
  directory: string;
  size: number;
  mimeType: string;
  kind: AttachmentKind;
  /** Local object URL for image thumbnails before/after upload; revoked on remove/clear. */
  previewUrl: string | null;
  status: "uploading" | "ready" | "failed";
  /** 0..100 */
  progress: number;
  error: string | null;
}

export interface WorkspaceFileUploadParams {
  file: File;
  filename: string;
  target: UploadTarget;
  signal: AbortSignal;
  onProgress: (fraction: number) => void;
  onSession: (uploadId: string) => void;
}

export interface UseComposerWorkspaceFiles {
  files: Ref<PendingWorkspaceFile[]>;
  hasFiles: ComputedRef<boolean>;
  hasReadyFiles: ComputedRef<boolean>;
  isUploading: ComputedRef<boolean>;
  hasFailed: ComputedRef<boolean>;
  firstError: ComputedRef<string | null>;
  addFiles: (incoming: Iterable<File>) => Promise<void>;
  retry: (key: string) => Promise<void>;
  remove: (key: string) => void;
  clear: (options?: { cancelInFlight?: boolean }) => void;
  serializeAttachments: () => WorkspaceAttachmentRef[];
}

export function isImageFile(file: Pick<File, "name" | "type">): boolean {
  const mime = file.type?.split(";")[0]?.trim().toLowerCase() ?? "";
  if (mime) {
    if (IMAGE_MIME_TYPES.has(mime)) return true;
    if (mime !== "application/octet-stream") return false;
  }
  const lower = file.name.toLowerCase();
  const dot = lower.lastIndexOf(".");
  return dot > 0 && IMAGE_EXTENSIONS.has(lower.slice(dot));
}

function defaultUploadFilename(file: Pick<File, "name" | "type">): string {
  if (file.name.trim()) return file.name;
  const mime = file.type?.split(";")[0]?.trim().toLowerCase() ?? "";
  return DEFAULT_MIME_FILENAMES[mime] ?? "";
}

function guessMimeType(file: File): string {
  if (file.type) return file.type;
  const lower = file.name.toLowerCase();
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".webp")) return "image/webp";
  if (lower.endsWith(".gif")) return "image/gif";
  return "application/octet-stream";
}

export const MAX_UPLOAD_FILENAME_BYTES = 255;
const MAX_PRESERVED_EXT_BYTES = 32;
const utf8Encoder = new TextEncoder();

function utf8ByteLength(text: string): number {
  return utf8Encoder.encode(text).length;
}

/** Truncate on Unicode codepoint boundaries so UTF-8 byte length never exceeds maxBytes. */
function truncateUtf8(text: string, maxBytes: number): string {
  if (maxBytes <= 0) return "";
  if (utf8ByteLength(text) <= maxBytes) return text;
  let used = 0;
  let out = "";
  for (const ch of text) {
    const size = utf8ByteLength(ch);
    if (used + size > maxBytes) break;
    out += ch;
    used += size;
  }
  return out;
}

/** Deterministic 8-hex FNV-1a digest over UTF-8 bytes so distinct overlong names never collide. */
function shortNameHash(text: string): string {
  const bytes = utf8Encoder.encode(text);
  let hash = 0x811c9dc5;
  for (const byte of bytes) {
    hash ^= byte;
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
}

function sanitizeBaseFilename(raw: string): string {
  const leaf = raw.replace(/\\/g, "/").split("/").pop()?.trim() || "";
  if (!leaf || leaf === "." || leaf === ".." || leaf === ".memory") {
    return "file";
  }
  return leaf;
}

function splitNameParts(filename: string): { stem: string; ext: string } {
  const lower = filename.toLowerCase();
  for (const suffix of COMPOUND_EXTENSIONS) {
    if (lower.endsWith(suffix) && filename.length > suffix.length) {
      return {
        stem: filename.slice(0, filename.length - suffix.length),
        ext: filename.slice(filename.length - suffix.length),
      };
    }
  }
  const dot = filename.lastIndexOf(".");
  if (dot > 0) {
    const ext = filename.slice(dot);
    if (utf8ByteLength(ext) <= MAX_PRESERVED_EXT_BYTES) {
      return { stem: filename.slice(0, dot), ext };
    }
  }
  return { stem: filename, ext: "" };
}

function buildBoundedName(stem: string, suffix: string, ext: string, maxBytes: number): string {
  const tail = `${suffix}${ext}`;
  const stemBudget = maxBytes - utf8ByteLength(tail);
  if (stemBudget <= 0) {
    const fallback = `${suffix.replace(/^-+/, "")}${ext}`;
    return utf8ByteLength(fallback) <= maxBytes ? fallback : truncateUtf8(fallback, maxBytes);
  }
  const truncated = utf8ByteLength(stem) > stemBudget;
  const trimmed = truncated
    ? truncateUtf8(stem, stemBudget).replace(/[ ._-]+$/, "")
    : stem;
  const safeStem =
    !trimmed || trimmed === "." || trimmed === ".."
      ? utf8ByteLength("file") <= stemBudget
        ? "file"
        : truncateUtf8("f", stemBudget)
      : trimmed;
  return safeStem ? `${safeStem}${tail}` : `${suffix.replace(/^-+/, "")}${ext}`;
}

/**
 * Resolve a non-colliding filename against existing directory entries.
 * Uses `<stem>-<n><ext>` so paths stay shell-safe without spaces, and keeps the
 * UTF-8 byte length within Linux/NAS `NAME_MAX` (255 bytes) so long macOS/Windows
 * CJK filenames never fail on Linux containers.
 * Matching is case-insensitive to stay safe on both macOS and Linux filesystems.
 */
export function resolveUniqueUploadName(
  rawFilename: string,
  existingNames: ReadonlySet<string>,
): string {
  const base = sanitizeBaseFilename(rawFilename);
  const taken = new Set(Array.from(existingNames, (name) => name.toLowerCase()));
  const { stem, ext } = splitNameParts(base);
  const overlong = utf8ByteLength(base) > MAX_UPLOAD_FILENAME_BYTES;
  const hashSuffix = overlong ? `-${shortNameHash(base)}` : "";
  const initial = overlong
    ? buildBoundedName(stem, hashSuffix, ext, MAX_UPLOAD_FILENAME_BYTES)
    : base;
  if (!taken.has(initial.toLowerCase())) return initial;
  for (let n = 1; n <= 9999; n += 1) {
    const candidate = buildBoundedName(stem, `${hashSuffix}-${n}`, ext, MAX_UPLOAD_FILENAME_BYTES);
    if (!taken.has(candidate.toLowerCase())) return candidate;
  }
  return buildBoundedName(stem, `${hashSuffix}-${Date.now()}`, ext, MAX_UPLOAD_FILENAME_BYTES);
}

export function formatWorkspaceUploadError(exc: unknown): string {
  if (exc instanceof UploadHttpError) {
    const detail = exc.detail as { code?: string; limit_bytes?: number } | string;
    if (typeof detail === "object" && detail) {
      if (detail.code === "upload_too_large") {
        return t("files.uploadTooLarge", { limit: formatBytes(Number(detail.limit_bytes)) });
      }
      if (detail.code === "insufficient_storage") return t("files.uploadNoSpace");
      const quotaText = quotaExceededText(detail);
      if (quotaText) return quotaText;
      if (detail.code === "chunk_checksum_mismatch") return t("files.uploadChecksumFailed");
      if (detail.code === "upload_dir_conflict") return t("files.uploadInitFailed");
    }
    const fallback = {
      init: t("files.uploadInitFailed"),
      chunk: t("files.uploadChunkFailed"),
      complete: t("files.uploadCompleteFailed"),
    }[exc.stage];
    return typeof detail === "string" && detail ? detail : `${fallback} (${exc.status})`;
  }
  if (exc instanceof Error && exc.message) return exc.message;
  return t("chat.composer.attachment.uploadFailed");
}

function isUploadDirConflict(exc: unknown): boolean {
  if (!(exc instanceof UploadHttpError) || exc.status !== 409) return false;
  const detail = exc.detail as { code?: string } | string;
  return typeof detail === "object" && detail !== null && detail.code === "upload_dir_conflict";
}

function isAbortError(exc: unknown): boolean {
  return (
    (exc instanceof DOMException && exc.name === "AbortError") ||
    (exc instanceof Error && exc.name === "AbortError")
  );
}

function normalizedWorkspacePath(directory: string, filename: string): string {
  const base = directory.replace(/\\/g, "/").replace(/\/+$/, "") || COMPOSER_UPLOAD_DIR;
  return `${base}/${filename}`.replace(/\/+/g, "/");
}

function parentAndLeaf(directory: string): { parent: string; leaf: string } {
  const clean = directory.replace(/\\/g, "/").replace(/\/+$/, "");
  const slash = clean.lastIndexOf("/");
  if (slash <= 0) return { parent: "/workspace", leaf: clean.replace(/^\//, "") || "attachments" };
  return { parent: clean.slice(0, slash) || "/workspace", leaf: clean.slice(slash + 1) };
}

function nextFallbackDirectory(current: string, baseLeaf: string, parent: string): string {
  const clean = current.replace(/\\/g, "/").replace(/\/+$/, "");
  const currentLeaf = clean.split("/").pop() || baseLeaf;
  if (currentLeaf === baseLeaf) return `${parent}/${baseLeaf}-1`.replace(/\/+/g, "/");
  const suffix = currentLeaf.startsWith(`${baseLeaf}-`)
    ? Number.parseInt(currentLeaf.slice(baseLeaf.length + 1), 10)
    : 0;
  const nextIdx = Number.isFinite(suffix) && suffix >= 1 ? suffix + 1 : 1;
  return `${parent}/${baseLeaf}-${nextIdx}`.replace(/\/+/g, "/");
}

function multipartAuthHeaders(): Record<string, string> {
  const headers = authHeaders("POST");
  delete headers["Content-Type"];
  return headers;
}

async function defaultListEntries(
  scope: UploadScope,
  directory: string,
): Promise<DirectoryEntryInfo[]> {
  const params = new URLSearchParams({ path: directory });
  if (scope.projectId) params.set("project_id", scope.projectId);
  else if (scope.sessionId) params.set("session_id", scope.sessionId);
  const res = await apiFetch(`/api/filesystem/list?${params.toString()}`);
  if (res.status === 404) return [];
  if (!res.ok) throw new Error(t("chat.composer.attachment.listFailed"));
  const payload = (await res.json()) as {
    items?: Array<{ name?: unknown; is_dir?: unknown }>;
  };
  if (!Array.isArray(payload.items)) return [];
  return payload.items
    .map((entry) => ({
      name: typeof entry?.name === "string" ? entry.name.trim() : "",
      isDir: Boolean(entry?.is_dir),
    }))
    .filter((entry) => Boolean(entry.name));
}

async function defaultDeletePath(scope: UploadScope, path: string): Promise<void> {
  await apiFetch("/api/filesystem/delete", {
    method: "POST",
    json: {
      path,
      project_id: scope.projectId || null,
      session_id: scope.projectId ? null : scope.sessionId || null,
    },
  });
}

async function defaultUpload(
  params: WorkspaceFileUploadParams,
): Promise<{ path: string; size: number }> {
  return uploadFileChunked({
    file: params.file,
    filename: params.filename,
    target: params.target,
    headers: (kind) => (kind === "json" ? authHeaders("POST") : multipartAuthHeaders()),
    signal: params.signal,
    onProgress: params.onProgress,
    onSession: params.onSession,
  });
}

async function defaultCancel(uploadId: string): Promise<void> {
  await cancelChunkedUpload(uploadId, authHeaders("POST"));
}

/**
 * Unified composer attachment pipeline (images + arbitrary files -> `/workspace/attachments/`).
 *
 * - Uploads immediately via chunked `/api/filesystem/uploads/*` with pre-flight
 *   filename deduplication (`<stem>-<n><ext>`).
 * - Lazy directory creation: `/workspace/attachments/` is never pre-created; if the
 *   user already created a directory named `attachments`, it is reused safely; if a
 *   regular file named `attachments` exists, uploads automatically fall back to
 *   `/workspace/attachments-1`, `/workspace/attachments-2`, etc.
 * - Removing an unsent file deletes the uploaded file from workspace (and prunes
 *   `attachments/` only when it was created by this draft batch and is now empty).
 */
export function useComposerWorkspaceFiles(options: {
  scope: () => UploadScope;
  directory?: string;
  maxAttachments?: number;
  onUploaded?: (path: string) => void;
  onError?: (message: string) => void;
  listEntries?: (scope: UploadScope, directory: string) => Promise<DirectoryEntryInfo[]>;
  /** Legacy test hook: returns entry names inside `directory` (all treated as files). */
  listDirectory?: (scope: UploadScope, directory: string) => Promise<string[]>;
  upload?: (params: WorkspaceFileUploadParams) => Promise<{ path: string; size: number }>;
  cancel?: (uploadId: string) => Promise<void>;
  deletePath?: (scope: UploadScope, path: string) => Promise<void>;
}): UseComposerWorkspaceFiles {
  const configuredDir = options.directory ?? COMPOSER_UPLOAD_DIR;
  const maxAttachments = options.maxAttachments ?? MAX_ATTACHMENTS_PER_QUERY;
  const listEntriesImpl: (scope: UploadScope, directory: string) => Promise<DirectoryEntryInfo[]> =
    options.listEntries ??
    (options.listDirectory
      ? async (scope, dir) => {
          // Legacy hook only lists the target upload dir directly; treat parent probe as no conflict.
          if (dir !== configuredDir) return [];
          const names = await options.listDirectory!(scope, dir);
          return names.map((name) => ({ name, isDir: false }));
        }
      : defaultListEntries);
  const uploadImpl = options.upload ?? defaultUpload;
  const cancelImpl = options.cancel ?? defaultCancel;
  const deleteImpl = options.deletePath ?? defaultDeletePath;

  const files = ref<PendingWorkspaceFile[]>([]);
  /** Browser File / AbortController / uploadId stay outside Vue reactivity. */
  const fileMap = new Map<string, File>();
  const controllers = new Map<string, AbortController>();
  const uploadIds = new Map<string, string>();
  /** Tracks whether a target uploads directory existed BEFORE this composer draft batch. */
  const dirPreExisted = new Map<string, boolean>();
  let generation = 0;
  /** Serialize directory lookup + unique name reservation so rapid drops never race. */
  let planQueue: Promise<void> = Promise.resolve();

  function enqueuePlan<T>(task: () => Promise<T>): Promise<T> {
    const run = planQueue.then(task, task);
    planQueue = run.then(
      () => undefined,
      () => undefined,
    );
    return run;
  }

  const hasFiles = computed(() => files.value.length > 0);
  const hasReadyFiles = computed(() => files.value.some((item) => item.status === "ready"));
  const isUploading = computed(() => files.value.some((item) => item.status === "uploading"));
  const hasFailed = computed(() => files.value.some((item) => item.status === "failed"));
  const firstError = computed(
    () => files.value.find((item) => item.status === "failed")?.error ?? null,
  );

  function resolvedScope(): { projectId: string | null; sessionId: string | null } | null {
    const raw = options.scope();
    const scoped = resolveFileScope({
      projectId: raw.projectId,
      sessionId: raw.sessionId,
    });
    // 绝不回退到 user_scope（云盘）：必须落在当前项目或当前会话工作区。
    if (!scoped.projectId && !scoped.sessionId) return null;
    return {
      projectId: scoped.projectId ?? null,
      sessionId: scoped.sessionId ?? null,
    };
  }

  function patch(key: string, changes: Partial<PendingWorkspaceFile>): void {
    files.value = files.value.map((item) =>
      item.key === key ? { ...item, ...changes } : item,
    );
  }

  function hasItem(key: string): boolean {
    return files.value.some((item) => item.key === key);
  }

  function revokePreview(url: string | null): void {
    if (url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      URL.revokeObjectURL(url);
    }
  }

  function createPreview(file: File, kind: AttachmentKind): string | null {
    if (
      kind !== "image" ||
      typeof URL === "undefined" ||
      typeof URL.createObjectURL !== "function"
    ) {
      return null;
    }
    return URL.createObjectURL(file);
  }

  function abortAndCancel(key: string): void {
    const controller = controllers.get(key);
    controllers.delete(key);
    if (controller) controller.abort();
    const uploadId = uploadIds.get(key);
    uploadIds.delete(key);
    if (uploadId) {
      void cancelImpl(uploadId).catch(() => {});
    }
  }

  /**
   * Resolve the concrete attachments directory and existing entry names inside it.
   * Reuses an existing `attachments/` directory safely; falls back to `attachments-1`,
   * `attachments-2`, ... when a regular file occupies `attachments`.
   */
  async function resolveUploadDirectory(
    scope: UploadScope,
    startDir: string = configuredDir,
  ): Promise<{ directory: string; existingNames: string[] }> {
    const { parent, leaf } = parentAndLeaf(configuredDir);
    if (options.listDirectory && !options.listEntries) {
      const entries = await listEntriesImpl(scope, startDir);
      if (!dirPreExisted.has(startDir)) {
        dirPreExisted.set(startDir, entries.length > 0);
      }
      return { directory: startDir, existingNames: entries.map((e) => e.name) };
    }
    const parentEntries = await listEntriesImpl(scope, parent);
    const byLower = new Map(parentEntries.map((e) => [e.name.toLowerCase(), e]));

    let candidate = startDir;
    for (let attempt = 0; attempt < 20; attempt += 1) {
      const candidateLeaf = candidate.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop() || leaf;
      const existing = byLower.get(candidateLeaf.toLowerCase());
      if (!existing) {
        if (!dirPreExisted.has(candidate)) dirPreExisted.set(candidate, false);
        return { directory: candidate, existingNames: [] };
      }
      if (existing.isDir) {
        if (!dirPreExisted.has(candidate)) dirPreExisted.set(candidate, true);
        const inside = await listEntriesImpl(scope, candidate);
        return { directory: candidate, existingNames: inside.map((e) => e.name) };
      }
      candidate = nextFallbackDirectory(candidate, leaf, parent);
    }
    throw new Error(t("chat.composer.attachment.listFailed"));
  }

  async function runUpload(
    key: string,
    file: File,
    filename: string,
    target: UploadTarget,
    batchGen: number,
    conflictRetryDepth = 0,
  ): Promise<void> {
    const controller = new AbortController();
    controllers.set(key, controller);
    try {
      const done = await uploadImpl({
        file,
        filename,
        target,
        signal: controller.signal,
        onSession: (uploadId) => {
          if (batchGen !== generation || controller.signal.aborted || !hasItem(key)) {
            void cancelImpl(uploadId).catch(() => {});
            return;
          }
          uploadIds.set(key, uploadId);
        },
        onProgress: (fraction) => {
          if (batchGen !== generation || !hasItem(key)) return;
          const pct = Math.max(0, Math.min(100, Math.round(fraction * 100)));
          patch(key, { progress: pct });
        },
      });
      if (batchGen !== generation || !hasItem(key)) return;
      controllers.delete(key);
      uploadIds.delete(key);
      fileMap.delete(key);
      const finalPath = done.path || normalizedWorkspacePath(target.directory, filename);
      const finalName = finalPath.split("/").pop() || filename;
      patch(key, {
        name: finalName,
        path: finalPath,
        directory: target.directory,
        size: done.size || file.size,
        status: "ready",
        progress: 100,
        error: null,
      });
      options.onUploaded?.(finalPath);
    } catch (exc) {
      controllers.delete(key);
      if (batchGen !== generation || !hasItem(key) || controller.signal.aborted || isAbortError(exc)) {
        return;
      }
      // 并发下如果刚出现同名普通文件，自动顺延到 attachments-1 / attachments-2 重试。
      if (isUploadDirConflict(exc) && conflictRetryDepth < 5) {
        const { parent, leaf } = parentAndLeaf(configuredDir);
        const fallbackDir = nextFallbackDirectory(target.directory, leaf, parent);
        const staleId = uploadIds.get(key);
        if (staleId) {
          uploadIds.delete(key);
          void cancelImpl(staleId).catch(() => {});
        }
        if (!dirPreExisted.has(fallbackDir)) dirPreExisted.set(fallbackDir, false);
        patch(key, {
          directory: fallbackDir,
          path: normalizedWorkspacePath(fallbackDir, filename),
          progress: 0,
        });
        await runUpload(
          key,
          file,
          filename,
          { ...target, directory: fallbackDir },
          batchGen,
          conflictRetryDepth + 1,
        );
        return;
      }
      // 保留 uploadIds：用户点 × 移除失败项或切会话时，需要通知服务端 cancel 释放配额预留。
      const reason = formatWorkspaceUploadError(exc);
      patch(key, { status: "failed", error: reason });
      options.onError?.(t("chat.composer.attachment.named", { name: filename, reason }));
    }
  }

  async function addFiles(incoming: Iterable<File>): Promise<void> {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    if (files.value.length + list.length > maxAttachments) {
      options.onError?.(
        t("chat.composer.attachment.tooMany", {
          max: maxAttachments,
          current: files.value.length,
          adding: list.length,
        }),
      );
      return;
    }
    const scoped = resolvedScope();
    if (!scoped) {
      options.onError?.(t("chat.composer.attachment.scopeUnavailable"));
      return;
    }
    const batchGen = generation;
    let planned: Array<{ item: PendingWorkspaceFile; file: File; target: UploadTarget }>;
    try {
      planned = await enqueuePlan(async () => {
        if (batchGen !== generation) return [];
        const { directory, existingNames } = await resolveUploadDirectory(scoped);
        if (batchGen !== generation) return [];

        const claimed = new Set<string>(existingNames);
        for (const item of files.value) {
          if (item.status !== "failed" && item.directory === directory) {
            claimed.add(item.name);
          }
        }

        const target: UploadTarget = {
          directory,
          projectId: scoped.projectId,
          sessionId: scoped.sessionId,
        };
        const reserved: Array<{ item: PendingWorkspaceFile; file: File; target: UploadTarget }> = [];
        for (const file of list) {
          const resolvedName = resolveUniqueUploadName(defaultUploadFilename(file), claimed);
          claimed.add(resolvedName);
          const kind: AttachmentKind = isImageFile(file) ? "image" : "file";
          const key = `wf_${Math.random().toString(36).slice(2, 10)}`;
          fileMap.set(key, file);
          reserved.push({
            file,
            target,
            item: {
              key,
              name: resolvedName,
              path: normalizedWorkspacePath(directory, resolvedName),
              directory,
              size: file.size,
              mimeType: guessMimeType(file),
              kind,
              previewUrl: createPreview(file, kind),
              status: "uploading",
              progress: 0,
              error: null,
            },
          });
        }

        files.value = [...files.value, ...reserved.map((entry) => entry.item)];
        return reserved;
      });
    } catch {
      if (batchGen === generation) {
        options.onError?.(t("chat.composer.attachment.listFailed"));
      }
      return;
    }
    if (planned.length === 0) return;
    await Promise.all(
      planned.map((entry) =>
        runUpload(entry.item.key, entry.file, entry.item.name, entry.target, batchGen),
      ),
    );
  }

  async function retry(key: string): Promise<void> {
    const current = files.value.find((item) => item.key === key);
    const file = fileMap.get(key);
    if (!current || current.status !== "failed" || !file) return;
    const scoped = resolvedScope();
    if (!scoped) {
      options.onError?.(t("chat.composer.attachment.scopeUnavailable"));
      return;
    }
    const batchGen = generation;
    let plan: { name: string; target: UploadTarget } | null = null;
    try {
      plan = await enqueuePlan(async () => {
        if (batchGen !== generation || !hasItem(key)) return null;
        const latest = files.value.find((item) => item.key === key);
        if (!latest || latest.status !== "failed") return null;
        const { directory, existingNames } = await resolveUploadDirectory(scoped);
        if (batchGen !== generation || !hasItem(key)) return null;
        const claimed = new Set<string>(existingNames);
        for (const item of files.value) {
          if (item.key !== key && item.status !== "failed" && item.directory === directory) {
            claimed.add(item.name);
          }
        }
        const nextName = resolveUniqueUploadName(defaultUploadFilename(file), claimed);
        const staleUploadId = uploadIds.get(key);
        if (staleUploadId && (nextName !== latest.name || directory !== latest.directory)) {
          uploadIds.delete(key);
          void cancelImpl(staleUploadId).catch(() => {});
        }
        patch(key, {
          name: nextName,
          directory,
          path: normalizedWorkspacePath(directory, nextName),
          status: "uploading",
          progress: 0,
          error: null,
        });
        return {
          name: nextName,
          target: {
            directory,
            projectId: scoped.projectId,
            sessionId: scoped.sessionId,
          },
        };
      });
    } catch {
      if (batchGen === generation && hasItem(key)) {
        const reason = t("chat.composer.attachment.listFailed");
        patch(key, { status: "failed", error: reason });
        options.onError?.(t("chat.composer.attachment.named", { name: current.name, reason }));
      }
      return;
    }
    if (!plan) return;
    await runUpload(key, file, plan.name, plan.target, batchGen);
  }

  async function cleanupRemovedFile(
    scope: UploadScope,
    removedPath: string,
    directory: string,
  ): Promise<void> {
    try {
      await deleteImpl(scope, removedPath);
    } catch {
      return;
    }
    // 仅当 uploads 目录是由本次草稿懒创建、且此刻已无其它待发附件且目录为空时才清理空目录。
    if (dirPreExisted.get(directory) !== false) return;
    if (files.value.some((item) => item.directory === directory)) return;
    try {
      const remaining = await listEntriesImpl(scope, directory);
      if (remaining.length === 0) {
        await deleteImpl(scope, directory);
      }
    } catch {
      // 忽略清理失败：空目录不影响业务。
    }
  }

  function remove(key: string): void {
    const existing = files.value.find((item) => item.key === key);
    abortAndCancel(key);
    fileMap.delete(key);
    if (existing) revokePreview(existing.previewUrl);
    files.value = files.value.filter((item) => item.key !== key);
    if (existing && existing.status === "ready") {
      const scoped = resolvedScope();
      if (scoped) {
        void cleanupRemovedFile(scoped, existing.path, existing.directory);
      }
    }
  }

  function clear(opts?: { cancelInFlight?: boolean }): void {
    generation += 1;
    if (opts?.cancelInFlight !== false) {
      for (const key of [...controllers.keys()]) abortAndCancel(key);
      for (const uploadId of [...uploadIds.values()]) {
        void cancelImpl(uploadId).catch(() => {});
      }
      uploadIds.clear();
    } else {
      controllers.clear();
      uploadIds.clear();
    }
    for (const item of files.value) {
      revokePreview(item.previewUrl);
    }
    fileMap.clear();
    dirPreExisted.clear();
    files.value = [];
  }

  function serializeAttachments(): WorkspaceAttachmentRef[] {
    return files.value
      .filter((item) => item.status === "ready")
      .map((item) => ({
        path: item.path,
        name: item.name,
        mime_type: item.mimeType,
        size: item.size,
        kind: item.kind,
      }));
  }

  return {
    files,
    hasFiles,
    hasReadyFiles,
    isUploading,
    hasFailed,
    firstError,
    addFiles,
    retry,
    remove,
    clear,
    serializeAttachments,
  };
}
