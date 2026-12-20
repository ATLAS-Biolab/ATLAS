import { normalizeWorkspacePath } from "@/composables/workspacePath";
import type { TextTruncation } from "@/lib/workspaceText";

/** One open file in the workspace preview strip. */
export type WorkspacePreviewTab = {
  path: string;
  content: string;
  loading: boolean;
  error: string;
  /** Set when a large text file only loaded its leading bytes. */
  truncation?: TextTruncation | null;
  /** Incremented when the file is overwritten in-place so binary viewers remount. */
  revision?: number;
};

/**
 * Where a preview reads file bytes. Omitted → the workspace raw API.
 * A custom source (e.g. a snapshot) owns the lifecycle of the URLs it returns.
 */
export type PreviewFileSource = {
  /** Viewer-ready URL (signed or `blob:`) for binary kinds. */
  url: (path: string) => Promise<string>;
  text: (path: string) => Promise<string>;
};

export type FileTabItem = {
  id: string;
  title: string;
  /** When set, the chip shows a file-type glyph. */
  path?: string;
  closable?: boolean;
  quiet?: boolean;
  loading?: boolean;
};

export function previewTabId(path: string): string {
  return `preview:${path}`;
}

export function fileBasename(path: string): string {
  return path.split("/").filter(Boolean).at(-1) || path;
}

export function filePathParts(path: string): { directory: string; name: string } {
  const normalized = path.replace(/\\/g, "/");
  const idx = normalized.lastIndexOf("/");
  if (idx < 0) return { directory: "", name: normalized || path };
  return {
    directory: normalized.slice(0, idx + 1),
    name: normalized.slice(idx + 1) || normalized,
  };
}

/** Rewrite an open path after `from` was moved to `to`, including descendants. */
export function rewriteMovedPath(path: string, from: string, to: string): string {
  const current = path.replace(/\\/g, "/");
  const source = from.replace(/\\/g, "/").replace(/\/+$/, "");
  const dest = to.replace(/\\/g, "/").replace(/\/+$/, "");
  if (!source || current === source) return current === source ? dest : current;
  if (current.startsWith(`${source}/`)) return `${dest}${current.slice(source.length)}`;
  return current;
}

export function samePreviewPath(a: string, b: string): boolean {
  return normalizeWorkspacePath(a) === normalizeWorkspacePath(b);
}
