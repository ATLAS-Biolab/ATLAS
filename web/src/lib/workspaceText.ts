/**
 * Text-kind previews (markdown / code / CSV / sequence) read source bytes from
 * /api/filesystem/raw and decode in the browser. Size tiers live here only.
 */
import { apiFetch } from "@/api/client";
import type { WorkspaceRawScope } from "@/lib/workspaceRawUrl";

/** Files up to this size are fetched whole. */
export const TEXT_FULL_MAX_BYTES = 10 * 1024 * 1024;
/** Larger files (and sequence files) only fetch this many leading bytes. */
export const TEXT_HEAD_BYTES = 2 * 1024 * 1024;
/** Above this many characters code is shown as plain text (Shiki runs on the main thread). */
export const TEXT_HIGHLIGHT_MAX_CHARS = 1024 * 1024;

export type TextTruncation = { shownBytes: number; totalBytes: number };
export type WorkspaceText = { text: string; truncation: TextTruncation | null };
/** auto: whole file when ≤ TEXT_FULL_MAX_BYTES; head: leading bytes only; full: whole file. */
export type TextLoadMode = "auto" | "head" | "full";

export function rawFileUrl(path: string, scope: WorkspaceRawScope = {}): string {
  const params = new URLSearchParams({ path });
  if (scope.projectId) params.set("project_id", scope.projectId);
  else if (scope.sessionId) params.set("session_id", scope.sessionId);
  return `/api/filesystem/raw?${params.toString()}`;
}

/** UTF-8 (BOM aware) first; GB18030 covers GBK exports such as Excel-saved CSV. */
export function decodeTextBytes(bytes: Uint8Array, truncated = false): string {
  const stream = { stream: truncated };
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder("utf-16le").decode(bytes, stream);
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return new TextDecoder("utf-16be").decode(bytes, stream);
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes, stream);
  } catch {
    return new TextDecoder("gb18030").decode(bytes, stream);
  }
}

function totalFromContentRange(header: string | null): number | null {
  const match = /\/(\d+)\s*$/.exec(header || "");
  return match ? Number(match[1]) : null;
}

export type WorkspaceTextError = Error & { status: number };

/** Message is the API `detail` (may be empty); callers pick their own fallback copy. */
async function errorFromResponse(res: Response): Promise<WorkspaceTextError> {
  const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
  const detail = typeof body.detail === "string" ? body.detail : "";
  return Object.assign(new Error(detail), { status: res.status });
}

async function readRange(
  url: string,
  headers: Record<string, string>,
  range: string | null,
  signal?: AbortSignal,
): Promise<{ bytes: Uint8Array; total: number }> {
  const res = await apiFetch(url, {
    auth: false,
    headers: range ? { ...headers, Range: range } : headers,
    signal,
  });
  // 416: the file is empty, so no byte range is satisfiable.
  if (res.status === 416) return { bytes: new Uint8Array(0), total: 0 };
  if (!res.ok) throw await errorFromResponse(res);
  const bytes = new Uint8Array(await res.arrayBuffer());
  const total =
    res.status === 206 ? totalFromContentRange(res.headers.get("content-range")) : null;
  return { bytes, total: total ?? bytes.byteLength };
}

function concatBytes(head: Uint8Array, tail: Uint8Array): Uint8Array {
  const out = new Uint8Array(head.byteLength + tail.byteLength);
  out.set(head, 0);
  out.set(tail, head.byteLength);
  return out;
}

export async function fetchWorkspaceText(options: {
  path: string;
  scope?: WorkspaceRawScope;
  authToken: string;
  mode?: TextLoadMode;
  signal?: AbortSignal;
}): Promise<WorkspaceText> {
  const mode = options.mode ?? "auto";
  const url = rawFileUrl(options.path, options.scope);
  const headers = { Authorization: `Bearer ${options.authToken}` };
  if (mode === "full") {
    const { bytes } = await readRange(url, headers, null, options.signal);
    return { text: decodeTextBytes(bytes), truncation: null };
  }

  const head = await readRange(url, headers, `bytes=0-${TEXT_HEAD_BYTES - 1}`, options.signal);
  let bytes = head.bytes;
  if (bytes.byteLength < head.total && mode === "auto" && head.total <= TEXT_FULL_MAX_BYTES) {
    const tail = await readRange(url, headers, `bytes=${bytes.byteLength}-`, options.signal);
    bytes = concatBytes(bytes, tail.bytes);
  }
  const truncated = bytes.byteLength < head.total;
  return {
    text: decodeTextBytes(bytes, truncated),
    truncation: truncated ? { shownBytes: bytes.byteLength, totalBytes: head.total } : null,
  };
}
