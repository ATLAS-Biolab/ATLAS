import type { WorkspaceRawScope } from "@/lib/workspaceRawUrl";

export interface WorkspaceFileSavedPayload {
  path: string;
  overwritten: boolean;
}

export interface WorkspaceHostAdapter {
  getScope: () => WorkspaceRawScope;
  getAuthToken: () => string;
  onFileSaved?: (payload: WorkspaceFileSavedPayload) => void;
  onFocusChat?: () => void;
  onFocusCenter?: () => void;
}

type SessionChangedListener = (sessionId: string) => void;
type FileMovedListener = (from: string, to: string) => void;
type CardCommitListener = (paths: string[]) => void;
type CardOpenHandler = (path: string, kind?: string) => boolean;

const sessionListeners = new Set<SessionChangedListener>();
const fileMovedListeners = new Set<FileMovedListener>();
const cardCommitListeners = new Set<CardCommitListener>();
const cardOpenHandlers = new Set<CardOpenHandler>();
let activeHost: WorkspaceHostAdapter | null = null;

/** Register the active workspace session host (called by useAgentSession). */
export function registerWorkspaceHost(adapter: WorkspaceHostAdapter): () => void {
  activeHost = adapter;
  return () => {
    if (activeHost === adapter) activeHost = null;
  };
}

export function hasActiveWorkspaceHost(): boolean {
  return activeHost !== null;
}

export function getActiveWorkspaceScope(): WorkspaceRawScope {
  return activeHost?.getScope() ?? {};
}

export function getActiveWorkspaceAuthToken(): string {
  return activeHost?.getAuthToken() ?? "";
}

export function notifyWorkspaceFileSaved(payload: WorkspaceFileSavedPayload): void {
  activeHost?.onFileSaved?.(payload);
}

export function notifyWorkspaceFocusChat(): void {
  activeHost?.onFocusChat?.();
}

export function notifyWorkspaceFocusCenter(): void {
  activeHost?.onFocusCenter?.();
}

/** Subscribe to active session switches (extensions bind session-scoped state here). */
export function onWorkspaceSessionChanged(listener: SessionChangedListener): () => void {
  sessionListeners.add(listener);
  return () => sessionListeners.delete(listener);
}

export function emitWorkspaceSessionChanged(sessionId: string): void {
  for (const listener of sessionListeners) {
    listener(sessionId);
  }
}

/** Subscribe to workspace file/folder renames and moves. */
export function onWorkspaceFileMoved(listener: FileMovedListener): () => void {
  fileMovedListeners.add(listener);
  return () => fileMovedListeners.delete(listener);
}

export function emitWorkspaceFileMoved(from: string, to: string): void {
  for (const listener of fileMovedListeners) {
    listener(from, to);
  }
}

/** Subscribe to composer rich-card attachment commits (when the user sends a turn). */
export function onWorkspaceCardCommit(listener: CardCommitListener): () => void {
  cardCommitListeners.add(listener);
  return () => cardCommitListeners.delete(listener);
}

export function emitWorkspaceCardCommit(paths: string[]): void {
  if (!paths.length) return;
  for (const listener of cardCommitListeners) {
    listener(paths);
  }
}

/** Register a handler for opening a composer rich-card attachment; return true if handled. */
export function onWorkspaceCardOpen(handler: CardOpenHandler): () => void {
  cardOpenHandlers.add(handler);
  return () => cardOpenHandlers.delete(handler);
}

export function dispatchWorkspaceCardOpen(path: string, kind?: string): boolean {
  for (const handler of cardOpenHandlers) {
    if (handler(path, kind)) return true;
  }
  return false;
}

export function resetWorkspaceBus(): void {
  sessionListeners.clear();
  fileMovedListeners.clear();
  cardCommitListeners.clear();
  cardOpenHandlers.clear();
  activeHost = null;
}
