/**
 * Resumable chunked upload to /api/filesystem/uploads.
 * Callers own UI text; failures surface as UploadHttpError with the API status/detail.
 */

/** 32 MiB stays under the 64 MiB server cap and cuts round-trips on large files. */
export const UPLOAD_CHUNK_SIZE = 32 * 1024 * 1024;
/** Overlap chunk RTT; throughput still capped by public bandwidth. */
export const UPLOAD_CONCURRENCY = 3;
/** Retry delays per chunk; one entry per retry. */
export const UPLOAD_RETRY_DELAYS_MS = [1000, 2000, 4000];
/** Matches the server staging TTL (storage.upload_staging_ttl_seconds). */
const RESUME_TTL_MS = 24 * 3600 * 1000;
const RESUME_STORAGE_KEY = "atlas.uploads.resume.v1";

export type UploadTarget = {
  directory: string;
  projectId?: string | null;
  sessionId?: string | null;
};

export type UploadStage = "init" | "chunk" | "complete";

export class UploadHttpError extends Error {
  constructor(
    readonly stage: UploadStage,
    readonly status: number,
    readonly detail: unknown,
  ) {
    super(typeof detail === "string" && detail ? detail : `${stage} failed (${status})`);
    this.name = "UploadHttpError";
  }
}

export type ChunkedUploadOptions = {
  file: File;
  /** Override target filename (e.g. deduplicated name when the original exists). */
  filename?: string;
  target: UploadTarget;
  headers: (kind: "json" | "multipart") => Record<string, string>;
  signal: AbortSignal;
  onProgress?: (fraction: number) => void;
  /** Reports the live upload id so the caller can cancel it server-side. */
  onSession?: (uploadId: string) => void;
  fetchImpl?: typeof fetch;
  storage?: Pick<Storage, "getItem" | "setItem">;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  hashChunk?: (bytes: ArrayBuffer) => Promise<string | null>;
  now?: () => number;
};

type ResumeEntry = { uploadId: string; savedAt: number };
type UploadStatus = { total_size: number; chunk_size: number; total_chunks: number; received: number[] };

function scopeFields(target: UploadTarget) {
  return {
    project_id: target.projectId || null,
    session_id: target.projectId ? null : target.sessionId || null,
  };
}

export function resumeKey(
  file: File,
  target: UploadTarget,
  chunkSize = UPLOAD_CHUNK_SIZE,
  filename = file.name,
): string {
  const scope = scopeFields(target);
  return JSON.stringify([
    scope.project_id,
    scope.session_id,
    `${target.directory.replace(/\/+$/, "")}/${filename}`,
    file.size,
    file.lastModified,
    chunkSize,
  ]);
}

function readResume(storage: ChunkedUploadOptions["storage"], now: number): Record<string, ResumeEntry> {
  try {
    const parsed = JSON.parse(storage?.getItem(RESUME_STORAGE_KEY) || "{}") as Record<string, ResumeEntry>;
    return Object.fromEntries(
      Object.entries(parsed).filter(([, entry]) => entry?.uploadId && now - entry.savedAt < RESUME_TTL_MS),
    );
  } catch {
    return {};
  }
}

function writeResume(storage: ChunkedUploadOptions["storage"], entries: Record<string, ResumeEntry>) {
  try {
    storage?.setItem(RESUME_STORAGE_KEY, JSON.stringify(entries));
  } catch {
    // Quota / private mode: resume is best-effort.
  }
}

function defaultStorage(): ChunkedUploadOptions["storage"] {
  try {
    return globalThis.localStorage;
  } catch {
    return undefined;
  }
}

/** Forget the resume record of a cancelled upload. */
export function forgetUpload(uploadId: string, storage = defaultStorage(), now = Date.now()): void {
  const entries = readResume(storage, now);
  for (const [key, entry] of Object.entries(entries)) {
    if (entry.uploadId === uploadId) delete entries[key];
  }
  writeResume(storage, entries);
}

/** SHA-256 hex, or null where WebCrypto is unavailable (plain-HTTP deployments). */
export async function sha256Hex(bytes: ArrayBuffer): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return null;
  const digest = new Uint8Array(await subtle.digest("SHA-256", bytes));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

function abortError(): DOMException {
  return new DOMException("Aborted", "AbortError");
}

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(abortError());
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortError());
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function isRetryable(exc: unknown): boolean {
  if (exc instanceof UploadHttpError) {
    return exc.status >= 500 || exc.status === 408 || exc.status === 429 || exc.status === 422;
  }
  // fetch rejects with TypeError on network failure.
  return exc instanceof TypeError;
}

async function httpError(stage: UploadStage, res: Response): Promise<UploadHttpError> {
  const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
  return new UploadHttpError(stage, res.status, body.detail ?? "");
}

export async function uploadFileChunked(opts: ChunkedUploadOptions): Promise<{ path: string; size: number }> {
  const { file, target, signal } = opts;
  const uploadName = opts.filename || file.name;
  const fetchImpl = opts.fetchImpl ?? fetch;
  const storage = opts.storage ?? defaultStorage();
  const sleep = opts.sleep ?? abortableSleep;
  const hashChunk = opts.hashChunk ?? sha256Hex;
  const now = opts.now ?? Date.now;
  const chunkSize = UPLOAD_CHUNK_SIZE;
  const totalChunks = Math.max(1, Math.ceil(file.size / chunkSize));
  const key = resumeKey(file, target, chunkSize, uploadName);
  const chunkLength = (index: number) => Math.min(file.size, (index + 1) * chunkSize) - index * chunkSize;

  let uploadId: string | null = null;
  let received = new Set<number>();
  const saved = readResume(storage, now())[key];
  if (saved) {
    const res = await fetchImpl(`/api/filesystem/uploads/${encodeURIComponent(saved.uploadId)}`, {
      headers: opts.headers("json"),
      signal,
    });
    const status = res.ok ? ((await res.json()) as UploadStatus) : null;
    if (status && status.total_size === file.size && status.chunk_size === chunkSize) {
      uploadId = saved.uploadId;
      received = new Set(status.received);
    }
  }
  if (!uploadId) {
    const res = await fetchImpl("/api/filesystem/uploads/init", {
      method: "POST",
      headers: opts.headers("json"),
      body: JSON.stringify({
        directory: target.directory,
        filename: uploadName,
        total_size: file.size,
        chunk_size: chunkSize,
        total_chunks: totalChunks,
        ...scopeFields(target),
      }),
      signal,
    });
    if (!res.ok) throw await httpError("init", res);
    uploadId = ((await res.json()) as { upload_id: string }).upload_id;
    writeResume(storage, { ...readResume(storage, now()), [key]: { uploadId, savedAt: now() } });
  }
  const liveId = uploadId;
  opts.onSession?.(liveId);

  let doneBytes = 0;
  for (const index of received) doneBytes += chunkLength(index);
  const report = () => opts.onProgress?.(file.size ? doneBytes / file.size : 1);
  report();

  async function sendChunk(index: number) {
    const start = index * chunkSize;
    const bytes = await file.slice(start, start + chunkLength(index)).arrayBuffer();
    const digest = await hashChunk(bytes);
    for (let attempt = 0; ; attempt += 1) {
      const form = new FormData();
      form.set("upload_id", liveId);
      form.set("index", String(index));
      if (digest) form.set("sha256", digest);
      form.set("chunk", new File([bytes], "chunk"), "chunk");
      try {
        const res = await fetchImpl("/api/filesystem/uploads/chunk", {
          method: "POST",
          headers: opts.headers("multipart"),
          body: form,
          signal,
        });
        if (!res.ok) throw await httpError("chunk", res);
        return;
      } catch (exc) {
        if (signal.aborted) throw abortError();
        if (attempt >= UPLOAD_RETRY_DELAYS_MS.length || !isRetryable(exc)) throw exc;
        await sleep(UPLOAD_RETRY_DELAYS_MS[attempt]!, signal);
      }
    }
  }

  const pending = Array.from({ length: totalChunks }, (_, i) => i).filter((i) => !received.has(i));
  let failed: unknown = null;
  async function worker() {
    while (failed === null && !signal.aborted) {
      const index = pending.shift();
      if (index === undefined) return;
      try {
        await sendChunk(index);
        doneBytes += chunkLength(index);
        report();
      } catch (exc) {
        failed ??= exc;
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(UPLOAD_CONCURRENCY, Math.max(1, pending.length)) }, worker));
  if (signal.aborted) throw abortError();
  if (failed !== null) throw failed;

  const res = await fetchImpl("/api/filesystem/uploads/complete", {
    method: "POST",
    headers: opts.headers("json"),
    body: JSON.stringify({ upload_id: liveId }),
    signal,
  });
  if (!res.ok) throw await httpError("complete", res);
  const entries = readResume(storage, now());
  delete entries[key];
  writeResume(storage, entries);
  return (await res.json()) as { path: string; size: number };
}

export async function cancelChunkedUpload(
  uploadId: string,
  headers: Record<string, string>,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  forgetUpload(uploadId);
  await fetchImpl("/api/filesystem/uploads/cancel", {
    method: "POST",
    headers,
    body: JSON.stringify({ upload_id: uploadId }),
  });
}
