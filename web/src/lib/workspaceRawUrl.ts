/** Mint short-lived /api/filesystem/raw URLs for preview + download (no full-file blob). */
import { apiFetch } from "@/api/client";
import { onAuthSessionChanged } from "@/stores/auth";

export interface WorkspaceRawScope {
  projectId?: string | null;
  sessionId?: string | null;
}

export interface MintRawUrlOptions extends WorkspaceRawScope {
  path: string;
  authToken: string;
  csrfToken?: string | null;
  /** Force Content-Disposition: attachment (zip / save-as). */
  download?: boolean;
  /** Optional 64-hex SHA-256 pin; server returns 409 file_modified if disk bytes changed. */
  expectedSha256?: string | null;
  signal?: AbortSignal;
}

export class RawUrlMintError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "RawUrlMintError";
    this.status = status;
    this.code = code;
  }
}

type MintPayload = { url?: string; expires_at?: number };

/**
 * A fresh token changes the URL, which defeats the browser cache. Reuse a minted raw URL
 * while it still has this long to live, so reopening a file revalidates (ETag → 304).
 */
const RAW_URL_REUSE_MIN_REMAINING_MS = 5 * 60 * 1000;
const mintedRawUrls = new Map<string, { url: string; expiresAtMs: number }>();
let cacheEpoch = 0;

const IMAGE_DIMS_STORAGE_KEY = "atlas.workspaceImageDims.v1";
const IMAGE_DIMS_MAX_ENTRIES = 200;
let imageDimsLoaded = false;
const workspaceImageDims = new Map<string, [number, number]>();

function imageDimsCacheKey(scope: WorkspaceRawScope, path: string): string {
  const s = scopedBody(scope);
  return [s.project_id || "", s.session_id || "", path].join("\0");
}

function ensureImageDimsLoaded(): void {
  if (imageDimsLoaded) return;
  imageDimsLoaded = true;
  if (typeof sessionStorage === "undefined") return;
  try {
    const raw = sessionStorage.getItem(IMAGE_DIMS_STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return;
    for (const entry of parsed) {
      if (
        Array.isArray(entry) &&
        entry.length === 3 &&
        typeof entry[0] === "string" &&
        typeof entry[1] === "number" &&
        typeof entry[2] === "number" &&
        entry[1] > 0 &&
        entry[2] > 0
      ) {
        workspaceImageDims.set(entry[0], [entry[1], entry[2]]);
      }
    }
  } catch {
    // Ignore unavailable or corrupted sessionStorage.
  }
}

function persistImageDims(): void {
  if (typeof sessionStorage === "undefined") return;
  try {
    const entries = Array.from(workspaceImageDims.entries()).map(([k, [w, h]]) => [k, w, h]);
    sessionStorage.setItem(IMAGE_DIMS_STORAGE_KEY, JSON.stringify(entries));
  } catch {
    // Ignore quota / privacy mode errors.
  }
}

/** Return remembered intrinsic dimensions `{ width, height }` for a workspace image if seen before. */
export function peekWorkspaceImageSize(
  scope: WorkspaceRawScope,
  path: string,
): { width: number; height: number } | null {
  ensureImageDimsLoaded();
  const hit = workspaceImageDims.get(imageDimsCacheKey(scope, path));
  if (!hit) return null;
  return { width: hit[0], height: hit[1] };
}

/** Remember intrinsic dimensions so refresh / session re-entry reserves exact aspect-ratio space. */
export function rememberWorkspaceImageSize(
  scope: WorkspaceRawScope,
  path: string,
  width: number,
  height: number,
): void {
  const w = Math.round(width);
  const h = Math.round(height);
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return;
  ensureImageDimsLoaded();
  const key = imageDimsCacheKey(scope, path);
  const prev = workspaceImageDims.get(key);
  if (prev && prev[0] === w && prev[1] === h) return;
  if (prev) workspaceImageDims.delete(key);
  workspaceImageDims.set(key, [w, h]);
  while (workspaceImageDims.size > IMAGE_DIMS_MAX_ENTRIES) {
    const oldest = workspaceImageDims.keys().next().value;
    if (oldest === undefined) break;
    workspaceImageDims.delete(oldest);
  }
  persistImageDims();
}

function scopedBody(scope: WorkspaceRawScope): {
  project_id: string | null;
  session_id: string | null;
} {
  return {
    project_id: scope.projectId || null,
    session_id: scope.projectId ? null : scope.sessionId || null,
  };
}

function rawUrlCacheKey(options: MintRawUrlOptions): string {
  const scope = scopedBody(options);
  return [
    options.authToken,
    options.path,
    scope.project_id || "",
    scope.session_id || "",
    options.download ? "1" : "0",
    options.expectedSha256 || "",
  ].join("\0");
}

function reusableRawUrl(key: string): string | null {
  const hit = mintedRawUrls.get(key);
  if (!hit) return null;
  if (hit.expiresAtMs - Date.now() > RAW_URL_REUSE_MIN_REMAINING_MS) return hit.url;
  mintedRawUrls.delete(key);
  return null;
}

function rememberRawUrl(key: string, data: MintPayload): void {
  if (!data.url || !data.expires_at) return;
  const now = Date.now();
  for (const [k, v] of mintedRawUrls) if (v.expiresAtMs <= now) mintedRawUrls.delete(k);
  mintedRawUrls.set(key, { url: data.url, expiresAtMs: data.expires_at * 1000 });
}

/** Clear cached signed raw URLs (invoked on logout, auth invalidation, account switch, and tests). */
export function clearMintedRawUrls(): void {
  cacheEpoch += 1;
  mintedRawUrls.clear();
  workspaceImageDims.clear();
  imageDimsLoaded = false;
  if (typeof sessionStorage !== "undefined") {
    try {
      sessionStorage.removeItem(IMAGE_DIMS_STORAGE_KEY);
    } catch {
      // Ignore storage errors.
    }
  }
}

onAuthSessionChanged(clearMintedRawUrls);

/** Synchronously return a still-fresh cached signed raw URL if present. */
export function peekCachedRawUrl(options: MintRawUrlOptions): string | null {
  const pinnedSha = options.expectedSha256?.trim() || "";
  if (pinnedSha) return null;
  return reusableRawUrl(rawUrlCacheKey(options));
}

async function readMintPayload(res: Response, label: string): Promise<MintPayload & { url: string }> {
  if (!res.ok) {
    let code: string | undefined;
    try {
      const errBody = (await res.json()) as { detail?: unknown; code?: unknown };
      if (typeof errBody.code === "string") {
        code = errBody.code;
      } else if (
        errBody.detail &&
        typeof errBody.detail === "object" &&
        "code" in errBody.detail &&
        typeof (errBody.detail as { code?: unknown }).code === "string"
      ) {
        code = (errBody.detail as { code: string }).code;
      }
    } catch {
      // Non-JSON error body; rely on HTTP status.
    }
    throw new RawUrlMintError(`${label} mint failed (${res.status})`, res.status, code);
  }
  const data = (await res.json()) as MintPayload;
  if (!data.url) throw new Error(`${label} mint missing url`);
  return { ...data, url: data.url };
}

/** GET mint — no CSRF; preferred for image hydration. */
export async function mintRawUrlGet(options: MintRawUrlOptions): Promise<string> {
  const pinnedSha = options.expectedSha256?.trim() || "";
  const key = rawUrlCacheKey(options);
  const epoch = cacheEpoch;
  if (!pinnedSha) {
    const cached = reusableRawUrl(key);
    if (cached) return cached;
  }
  const params = new URLSearchParams({ path: options.path });
  const scope = scopedBody(options);
  if (scope.project_id) params.set("project_id", scope.project_id);
  else if (scope.session_id) params.set("session_id", scope.session_id);
  if (options.download) params.set("download", "true");
  if (pinnedSha) params.set("expected_sha256", pinnedSha);
  const res = await apiFetch(`/api/filesystem/raw-url?${params.toString()}`, {
    auth: false,
    headers: { Authorization: `Bearer ${options.authToken}` },
    signal: options.signal,
  });
  const data = await readMintPayload(res, "raw-url");
  if (!pinnedSha && epoch === cacheEpoch) rememberRawUrl(key, data);
  return data.url;
}

/** POST mint — for UI actions that already carry CSRF. */
export async function mintRawUrlPost(options: MintRawUrlOptions): Promise<string> {
  const pinnedSha = options.expectedSha256?.trim() || "";
  const key = rawUrlCacheKey(options);
  const epoch = cacheEpoch;
  if (!pinnedSha) {
    const cached = reusableRawUrl(key);
    if (cached) return cached;
  }
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${options.authToken}`,
  };
  if (options.csrfToken) headers["X-CSRF-Token"] = options.csrfToken;
  const scope = scopedBody(options);
  const res = await apiFetch("/api/filesystem/raw-url", {
    method: "POST",
    auth: false,
    headers,
    signal: options.signal,
    body: JSON.stringify({
      path: options.path,
      project_id: scope.project_id,
      session_id: scope.session_id,
      download: Boolean(options.download),
      ...(pinnedSha ? { expected_sha256: pinnedSha } : {}),
    }),
  });
  const data = await readMintPayload(res, "raw-url");
  if (!pinnedSha && epoch === cacheEpoch) rememberRawUrl(key, data);
  return data.url;
}

/** GET mint for folder zip download — streams application/zip from /zip. */
export async function mintZipUrlGet(options: MintRawUrlOptions): Promise<string> {
  const params = new URLSearchParams({ path: options.path });
  const scope = scopedBody(options);
  if (scope.project_id) params.set("project_id", scope.project_id);
  else if (scope.session_id) params.set("session_id", scope.session_id);
  const res = await apiFetch(`/api/filesystem/zip-url?${params.toString()}`, {
    auth: false,
    headers: { Authorization: `Bearer ${options.authToken}` },
    signal: options.signal,
  });
  return (await readMintPayload(res, "zip-url")).url;
}

/** Navigate via temporary <a> — browser streams to disk (no JS blob). */
export function triggerBrowserDownload(url: string, filename?: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  if (filename) anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}
