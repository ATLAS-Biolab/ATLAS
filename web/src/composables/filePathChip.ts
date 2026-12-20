import { normalizeWorkspacePath, virtualRootOf, WORKSPACE_ROOT } from "@/composables/workspacePath";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";

export interface FilePathRef {
  path: string;
  line?: number;
  name: string;
  /** Directory paths are not rendered as clickable chips. */
  isDir: boolean;
}

/** Match /workspace|/shared|/public path with optional trailing slash and :line / #Lline. */
const FILE_REF_RE =
  /^(\/(?:workspace|shared|public)(?:\/[^\s`"'<>\]:#]+)+\/?)(?::(\d+)|#L(\d+))?$/i;

/** Same pattern for scanning inside longer strings / hrefs. */
const FILE_REF_FIND_RE =
  /(\/(?:workspace|shared|public)(?:\/[^\s`"'<>\]:#]+)+\/?)(?::(\d+)|#L(\d+))?/i;

export function fileBasename(path: string): string {
  const parts = path.replace(/\\/g, "/").replace(/\/+$/, "").split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

/**
 * Extensionless basenames that are still files (not directories).
 * Used so Makefile / .gitignore stay openable while `.fonts` stays a dir.
 */
const KNOWN_EXTENSIONLESS_FILES = new Set([
  "makefile",
  "dockerfile",
  "license",
  "licence",
  "readme",
  "changelog",
  "gemfile",
  "rakefile",
  "procfile",
  ".gitignore",
  ".gitattributes",
  ".gitmodules",
  ".dockerignore",
  ".env",
  ".editorconfig",
  ".npmrc",
  ".nvmrc",
  ".eslintignore",
  ".prettierignore",
  ".bashrc",
  ".zshrc",
  ".profile",
  ".ds_store",
  ".htaccess",
  ".keep",
  ".gitkeep",
]);

/**
 * Heuristic: trailing slash, or basename without a real file extension.
 * Leading-dot names like `.fonts` / `.vscode` count as directories unless listed above.
 */
export function isProbablyDirectory(path: string): boolean {
  const raw = String(path || "").replace(/\\/g, "/").trim();
  if (!raw) return false;
  if (raw.endsWith("/")) return true;
  const base = fileBasename(raw);
  if (!base || base === "workspace" || base === "shared" || base === "public") return true;
  if (KNOWN_EXTENSIONLESS_FILES.has(base.toLowerCase())) return false;
  // Strip one leading dot so ".fonts" is extensionless, while ".eslintrc.js" is a file.
  const name = base.startsWith(".") ? base.slice(1) : base;
  return !name.includes(".");
}

/** Files get clickable chips; directories stay plain text (preview cannot open them). */
export function shouldRenderFilePathChip(ref: FilePathRef): boolean {
  return !ref.isDir;
}

export function parseFilePathRef(raw: string | null | undefined): FilePathRef | null {
  const text = String(raw || "").trim();
  if (!text) return null;

  let candidate = text;
  try {
    if (candidate.includes("%")) candidate = decodeURIComponent(candidate);
  } catch {
    // keep raw
  }
  candidate = candidate.replace(/\\/g, "/");

  let match = candidate.match(FILE_REF_RE);
  if (!match) {
    match = candidate.match(FILE_REF_FIND_RE);
  }
  if (!match) return null;

  const matchedPath = match[1];
  const trailingSlash = matchedPath.endsWith("/");
  const path = normalizeWorkspacePath(matchedPath.replace(/\/+$/, "") || WORKSPACE_ROOT);
  if (!virtualRootOf(path)) return null;

  const lineRaw = match[2] || match[3];
  const line = lineRaw ? Number(lineRaw) : undefined;
  const hasLine = Boolean(line && Number.isFinite(line) && line > 0);
  const name = fileBasename(path);
  const isDir = !hasLine && (trailingSlash || isProbablyDirectory(path));

  return {
    path,
    line: hasLine ? line : undefined,
    name,
    isDir,
  };
}

export function isFilePathRef(raw: string | null | undefined): boolean {
  return parseFilePathRef(raw) !== null;
}

export function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** Render clickable path chip HTML (name + optional line, no type icon). */
export function renderFilePathChip(ref: FilePathRef): string {
  const lineAttr = ref.line ? ` data-line="${ref.line}"` : "";
  const dirAttr = ref.isDir ? ` data-dir="1"` : "";
  const lineHtml = ref.line
    ? `<span class="file-chip-line">(line ${ref.line})</span>`
    : "";
  const shown = displayWorkspacePath(ref.path);
  const title = ref.line ? `${shown}:${ref.line}` : shown;
  return (
    `<button type="button" class="file-chip" data-path="${escapeHtmlAttr(ref.path)}"${lineAttr}${dirAttr}` +
    ` title="${escapeHtmlAttr(title)}">` +
    `<span class="file-chip-name">${escapeHtmlAttr(ref.name)}</span>` +
    `${lineHtml}` +
    `</button>`
  );
}
