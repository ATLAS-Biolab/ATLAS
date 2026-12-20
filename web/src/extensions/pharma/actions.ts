import {
  CHEM_EDITOR_TAB_ID,
  openChemEditor,
  openChemEditorFromWorkspaceFile,
} from "@/composables/useChemEditor";
import { deactivateAllWorkbenchTabs } from "@/extensions/registry";
import {
  getActiveWorkspaceAuthToken,
  getActiveWorkspaceScope,
  hasActiveWorkspaceHost,
  notifyWorkspaceFocusCenter,
} from "@/extensions/workspaceBus";
import type { WorkspaceRawScope } from "@/lib/workspaceRawUrl";

export function isChemEditorFeatureEnabled(): boolean {
  return true;
}

export function openBlankChemEditor(): void {
  if (!isChemEditorFeatureEnabled()) return;
  deactivateAllWorkbenchTabs(CHEM_EDITOR_TAB_ID);
  openChemEditor();
  notifyWorkspaceFocusCenter();
}

export function openChemWorkspaceFile(path: string, explicitScope?: WorkspaceRawScope): void {
  const clean = String(path || "").trim();
  if (!isChemEditorFeatureEnabled() || !clean || !hasActiveWorkspaceHost()) return;
  deactivateAllWorkbenchTabs(CHEM_EDITOR_TAB_ID);
  const scope =
    explicitScope && (explicitScope.projectId || explicitScope.sessionId)
      ? explicitScope
      : getActiveWorkspaceScope();
  const token = getActiveWorkspaceAuthToken();
  void openChemEditorFromWorkspaceFile(clean, scope, token);
  notifyWorkspaceFocusCenter();
}
