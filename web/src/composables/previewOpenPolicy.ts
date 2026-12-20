import { normalizeWorkspacePath } from "@/composables/workspacePath";

/** How agent-driven `preview.open` should treat the current pane. */
export type PreviewOpenDecision = "open" | "refresh" | "reveal";

/**
 * User attention wins: only switch the preview when the pane is empty.
 * Same path refreshes content; a different path is revealed in the file tree.
 */
export function decideAgentPreviewOpen(options: {
  incomingPath: string;
  currentPreviewPath?: string | null;
}): PreviewOpenDecision {
  const incoming = normalizeWorkspacePath(options.incomingPath);
  const currentRaw = String(options.currentPreviewPath || "").trim();
  const current = currentRaw ? normalizeWorkspacePath(currentRaw) : "";
  if (!current) return "open";
  if (current === incoming) return "refresh";
  return "reveal";
}
