import type { MentionKind } from "@/composables/useComposerContext";

export function isWorkspaceDirectory(item: {
  kind?: MentionKind | string;
  is_dir?: boolean;
}): boolean {
  return item.kind === "workspace_path" && item.is_dir === true;
}

/** `/workspace` or `/data`. A name that only starts with the root (`/database`) does not count. */
export function mentionDiskOf(path: string | null | undefined): "workspace" | "data" | null {
  const trimmed = String(path || "").replace(/\\/g, "/").replace(/\/+$/, "");
  if (trimmed === "/data" || trimmed.startsWith("/data/")) return "data";
  if (trimmed === "/workspace" || trimmed.startsWith("/workspace/")) return "workspace";
  return null;
}

/** `/workspace/a/b` → `/workspace/a`；上一层已是该盘根则返回 null。 */
export function parentWorkspaceDir(
  path: string | null | undefined,
  root = "/workspace",
): string | null {
  if (!path) return null;
  const trimmed = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const disk = root.replace(/\/+$/, "");
  if (trimmed === disk || !trimmed.startsWith(`${disk}/`)) return null;
  const parent = trimmed.slice(0, trimmed.lastIndexOf("/"));
  return parent === disk ? null : parent;
}
