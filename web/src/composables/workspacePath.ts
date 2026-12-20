import type { FileScope } from "@/composables/useFilePreview";
import { compareText } from "@/lib/formatNumber";

export const WORKSPACE_ROOT = "/workspace";
export const SHARED_ROOT = "/shared";
export const PUBLIC_ROOT = "/public";
export const DATA_ROOT = "/data";

function targetUnderRoot(input: string, root: string, rootName: string): string {
  let raw = String(input || "").trim().replace(/\\/g, "/").replace(/^\/+/, "");
  if (raw === rootName || raw.startsWith(`${rootName}/`)) {
    raw = raw.slice(rootName.length).replace(/^\/+/, "");
  }
  const parts = raw.split("/").filter((part) => part && part !== ".");
  if (!parts.length || parts.some((part) => part === "..")) return "";
  return `${root}/${parts.join("/")}`;
}

function placeInRootDir(relative: string, dir: string, root: string): string {
  const name = relative.split("/").filter(Boolean).pop() || "";
  const prefix =
    dir === root || !dir.startsWith(`${root}/`)
      ? ""
      : dir.slice(root.length + 1).replace(/\/+$/, "");
  if (prefix && name) return `${prefix}/${name}`;
  return name || prefix;
}

/**
 * 发布框填写的是共享区内部路径。
 * `LICENSE`、`/shared/LICENSE`、`shared/LICENSE` 都落到共享区根下的 LICENSE；
 * `sh/LICENSE` 才会在共享区里新建 `sh` 目录。
 */
export function sharedPublishTarget(input: string): string {
  return targetUnderRoot(input, SHARED_ROOT, "shared");
}

/** 换共享区里的目标文件夹，保留路径最后一段名称。 */
export function placeInSharedDir(relative: string, dir: string): string {
  return placeInRootDir(relative, dir, SHARED_ROOT);
}

/**
 * 复制到工作区时填写的是工作区内部路径。
 * `report.md`、`/workspace/report.md`、`workspace/report.md` 都落到工作区根下的 report.md。
 */
export function workspaceCopyTarget(input: string): string {
  return targetUnderRoot(input, WORKSPACE_ROOT, "workspace");
}

/** 换工作区里的目标文件夹，保留路径最后一段名称。 */
export function placeInWorkspaceDir(relative: string, dir: string): string {
  return placeInRootDir(relative, dir, WORKSPACE_ROOT);
}

/** A path ticked in the multi-select workspace picker. */
export interface PickedEntry {
  path: string;
  is_dir: boolean;
}

/** Dot entries (`.home`, `.venvs`, `.gitkeep`…) are sandbox/system files, never listed to users. */
export function isVisibleWorkspaceName(name: string): boolean {
  return !name.startsWith(".");
}

export type FolderNameError = "empty" | "invalid" | "hidden" | "exists";

/** 校验单层文件夹名称：拒绝空值、路径分隔符、`.`/`..`、点开头隐藏名与当前目录重名。 */
export function validateFolderName(
  raw: string,
  existingNames: Iterable<string> = [],
): FolderNameError | null {
  const name = raw.trim();
  if (!name) return "empty";
  if (name === "." || name === ".." || /[\\/\0]/.test(name)) return "invalid";
  if (!isVisibleWorkspaceName(name)) return "hidden";
  for (const existing of existingNames) {
    if (existing === name) return "exists";
  }
  return null;
}

/** `/workspace`, `/data`, `/shared` or `/public` when `path` sits under that virtual root. */
export function virtualRootOf(path: string): string | null {
  if (isVirtualDataPath(path)) return DATA_ROOT;
  const roots = [WORKSPACE_ROOT, SHARED_ROOT, PUBLIC_ROOT] as const;
  return roots.find((root) => path === root || path.startsWith(`${root}/`)) ?? null;
}

const MEMBER_DISK_RE = /\/projects\/[^/]+\/members\/[^/]+\/instances\/[^/]+\/workspace\/(.+)$/;
const SHARED_DISK_RE = /\/projects\/[^/]+\/shared\/workspace\/(.+)$/;
const DATA_DISK_RE = /\/users\/[^/]+\/data\/(.+)$/;

/**
 * Storage root is often a directory named `data` (`/data/workspace/projects|users/...`).
 * That host tree is not the cloud disk. A cloud folder named `users`, `projects`,
 * `sessions`, or `data` still starts at the virtual root `/data`.
 */
const HOST_STORAGE_UNDER_DATA = /^\/workspace\/(?:projects|users)(?:\/|$)/;

function isVirtualDataPath(path: string): boolean {
  if (path !== DATA_ROOT && !path.startsWith(`${DATA_ROOT}/`)) return false;
  return !HOST_STORAGE_UNDER_DATA.test(path.slice(DATA_ROOT.length));
}

export function normalizeWorkspacePath(path: string | null | undefined): string {
  const normalized = String(path || "").replace(/\\/g, "/").trim();
  if (!normalized) return WORKSPACE_ROOT;
  if (virtualRootOf(normalized)) return normalized.replace(/\/+/g, "/");
  if (!normalized.startsWith("/")) {
    return `${WORKSPACE_ROOT}/${normalized.replace(/^\/+/, "")}`;
  }

  const publicIndex = normalized.indexOf(`${PUBLIC_ROOT}/`);
  if (publicIndex >= 0) return normalized.slice(publicIndex).replace(/\/+/g, "/");

  const sharedSuffix = suffixAfter(normalized, SHARED_DISK_RE);
  if (sharedSuffix) return `${SHARED_ROOT}/${sharedSuffix}`.replace(/\/+/g, "/");
  const dataSuffix = suffixAfter(normalized, DATA_DISK_RE);
  if (dataSuffix) return `${DATA_ROOT}/${dataSuffix}`.replace(/\/+/g, "/");
  if (/\/users\/[^/]+\/data\/?$/.test(normalized)) return DATA_ROOT;
  const workspaceSuffix =
    suffixAfter(normalized, MEMBER_DISK_RE) ??
    suffixAfter(normalized, /\/projects\/[^/]+\/(.+)$/) ??
    suffixAfter(normalized, /\/users\/[^/]+\/sessions\/[^/]+\/(.+)$/);
  return workspaceSuffix ? `${WORKSPACE_ROOT}/${workspaceSuffix}`.replace(/\/+/g, "/") : normalized;
}

function suffixAfter(path: string, pattern: RegExp): string | null {
  const match = path.match(pattern);
  return match?.[1] ? match[1] : null;
}

/** Directory the file tree should show so `path` is a visible row. */
export function workspaceParentDir(path: string, root = WORKSPACE_ROOT): string {
  const normalized = normalizeWorkspacePath(path);
  const own = virtualRootOf(normalized);
  const prefix = own && own !== WORKSPACE_ROOT ? own : root;
  const rest = normalized.slice(prefix.length).replace(/^\/+/, "");
  const segments = rest.split("/").filter(Boolean);
  if (segments.length <= 1) return prefix;
  return `${prefix}/${segments.slice(0, -1).join("/")}`;
}

/**
 * Relist only when jumping to another folder, or the current list is empty.
 * Clicking a row that is already on screen must not refetch.
 */
export function shouldFetchDirForReveal(input: {
  parentDir: string;
  currentDir: string;
  hasEntries: boolean;
  listingInFlight?: boolean;
}): boolean {
  if (input.parentDir !== input.currentDir) return true;
  if (input.listingInFlight) return false;
  return !input.hasEntries;
}

export interface StaticDirEntry {
  name: string;
  path: string;
  is_dir: boolean;
}

/** 由一组文件路径（如快照产物）推出某一层目录的直接子项；目录在前，各自按名称排序。 */
export function staticDirEntries(files: readonly string[], dir: string): StaticDirEntry[] {
  const base = dir.replace(/\/+$/, "");
  const dirs = new Set<string>();
  const entries: StaticDirEntry[] = [];
  for (const file of files) {
    const path = normalizeWorkspacePath(file);
    if (!path.startsWith(`${base}/`)) continue;
    const [head, ...rest] = path.slice(base.length + 1).split("/");
    if (!head) continue;
    if (!rest.length) entries.push({ name: head, path, is_dir: false });
    else dirs.add(head);
  }
  const byName = (a: StaticDirEntry, b: StaticDirEntry) => compareText(a.name, b.name);
  return [
    ...[...dirs].map((name) => ({ name, path: `${base}/${name}`, is_dir: true })).sort(byName),
    ...entries.sort(byName),
  ];
}

/** Map host absolute paths (e.g. team-run worktrees) to API virtual paths. */
export function toWorkspacePath(path: string, scope?: FileScope): string {
  const normalized = path.replace(/\\/g, "/").trim();
  if (!normalized) return normalized;
  if (virtualRootOf(normalized)) return normalized;
  if (normalized.startsWith("/")) {
    const shared = suffixAfter(normalized, SHARED_DISK_RE);
    if (shared) return `${SHARED_ROOT}/${shared}`;
    const personal = suffixAfter(normalized, DATA_DISK_RE);
    if (personal) return `${DATA_ROOT}/${personal}`;
    const member = suffixAfter(normalized, MEMBER_DISK_RE);
    if (member) return `${WORKSPACE_ROOT}/${member}`;
    if (scope?.sessionId) {
      const marker = `/sessions/${scope.sessionId}/`;
      const idx = normalized.indexOf(marker);
      if (idx >= 0) {
        const rel = normalized.slice(idx + marker.length).replace(/^\/+/, "");
        return rel ? `/workspace/${rel}` : "/workspace";
      }
    }
    if (scope?.projectId) {
      const marker = `/projects/${scope.projectId}/`;
      const idx = normalized.indexOf(marker);
      if (idx >= 0) {
        const rel = normalized.slice(idx + marker.length).replace(/^\/+/, "");
        return rel ? `/workspace/${rel}` : "/workspace";
      }
    }
  }
  if (!normalized.startsWith("/")) {
    return `/workspace/${normalized.replace(/^\/+/, "")}`;
  }
  return normalized;
}
