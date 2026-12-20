/** Pure multi-level tree utilities for skill package companion files. */

import { compareText } from "@/lib/formatNumber";

export interface SkillTreeFileInput {
  path: string;
  size?: number | null;
  previewable?: boolean;
}

export interface SkillTreeNode {
  kind: "dir" | "file";
  /** POSIX path relative to skill package root (folder path for dirs). */
  path: string;
  name: string;
  size?: number | null;
  previewable: boolean;
  fileCount: number;
  hasFlag: boolean;
  children: SkillTreeNode[];
}

export interface FlatSkillTreeRow {
  kind: "dir" | "file";
  path: string;
  name: string;
  depth: number;
  size?: number | null;
  previewable: boolean;
  fileCount: number;
  hasFlag: boolean;
  open: boolean;
}

interface MutableDir {
  path: string;
  name: string;
  dirs: Map<string, MutableDir>;
  files: SkillTreeNode[];
}

function finalizeDir(dir: MutableDir): SkillTreeNode {
  const childDirs = [...dir.dirs.values()]
    .sort((a, b) => compareText(a.name, b.name))
    .map(finalizeDir);
  const childFiles = [...dir.files].sort((a, b) => compareText(a.name, b.name));
  const children = [...childDirs, ...childFiles];
  let fileCount = childFiles.length;
  let hasFlag = childFiles.some((f) => f.hasFlag);
  for (const sub of childDirs) {
    fileCount += sub.fileCount;
    if (sub.hasFlag) hasFlag = true;
  }
  return {
    kind: "dir",
    path: dir.path,
    name: dir.name,
    previewable: false,
    fileCount,
    hasFlag,
    children,
  };
}

/** Build a deterministic multi-level directory tree (dirs first, sorted by name). */
export function buildSkillFileTree(
  files: readonly SkillTreeFileInput[],
  flaggedPaths?: ReadonlySet<string>,
): SkillTreeNode[] {
  const root: MutableDir = { path: "", name: "", dirs: new Map(), files: [] };
  for (const item of files) {
    const clean = item.path.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
    if (!clean) continue;
    const parts = clean.split("/").filter(Boolean);
    if (!parts.length) continue;
    let cursor = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      const dirPath = cursor.path ? `${cursor.path}/${seg}` : seg;
      let next = cursor.dirs.get(seg);
      if (!next) {
        next = { path: dirPath, name: seg, dirs: new Map(), files: [] };
        cursor.dirs.set(seg, next);
      }
      cursor = next;
    }
    const fileName = parts[parts.length - 1];
    cursor.files.push({
      kind: "file",
      path: item.path,
      name: fileName,
      size: item.size ?? null,
      previewable: item.previewable !== false,
      fileCount: 1,
      hasFlag: Boolean(flaggedPaths?.has(item.path)),
      children: [],
    });
  }
  return finalizeDir(root).children;
}

/** Filter a tree by substring match on full path or segment name. */
export function filterSkillFileTree(
  nodes: readonly SkillTreeNode[],
  query: string,
): SkillTreeNode[] {
  const q = query.trim().toLowerCase();
  if (!q) return [...nodes];
  const result: SkillTreeNode[] = [];
  for (const node of nodes) {
    if (node.kind === "file") {
      if (node.path.toLowerCase().includes(q) || node.name.toLowerCase().includes(q)) {
        result.push(node);
      }
      continue;
    }
    if (node.name.toLowerCase().includes(q)) {
      result.push(node);
      continue;
    }
    const filteredChildren = filterSkillFileTree(node.children, q);
    if (filteredChildren.length) {
      let fileCount = 0;
      let hasFlag = false;
      for (const child of filteredChildren) {
        fileCount += child.fileCount;
        if (child.hasFlag) hasFlag = true;
      }
      result.push({
        ...node,
        fileCount,
        hasFlag,
        children: filteredChildren,
      });
    }
  }
  return result;
}

/** Flatten visible rows honoring collapsed/expanded folder paths. */
export function flattenVisibleSkillTree(
  nodes: readonly SkillTreeNode[],
  expandedDirs: ReadonlySet<string>,
  expandAll = false,
  depth = 0,
): FlatSkillTreeRow[] {
  const rows: FlatSkillTreeRow[] = [];
  for (const node of nodes) {
    const open = node.kind === "dir" && (expandAll || expandedDirs.has(node.path));
    rows.push({
      kind: node.kind,
      path: node.path,
      name: node.name,
      depth,
      size: node.size,
      previewable: node.previewable,
      fileCount: node.fileCount,
      hasFlag: node.hasFlag,
      open,
    });
    if (open && node.children.length) {
      rows.push(...flattenVisibleSkillTree(node.children, expandedDirs, expandAll, depth + 1));
    }
  }
  return rows;
}

/** Return all ancestor directory paths for a given file path (outermost to innermost). */
export function ancestorFolderPaths(filePath?: string | null): string[] {
  const clean = (filePath ?? "").replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
  if (!clean) return [];
  const parts = clean.split("/").filter(Boolean);
  const dirs: string[] = [];
  for (let i = 0; i < parts.length - 1; i++) {
    dirs.push(parts.slice(0, i + 1).join("/"));
  }
  return dirs;
}

export function formatSkillFileSize(bytes?: number | null): string {
  if (bytes == null || Number.isNaN(bytes)) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
