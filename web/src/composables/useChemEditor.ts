/** Session-scoped reactive state and workspace I/O for the Ketcher editor tab. */
import { reactive } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import {
  build2dCopyFilename,
  CHEM_EDITOR_TAB_ID,
  defaultChemFilename,
  guessChemModeFromPath,
  inspectMolfile3d,
  isAutoChemFilename,
  isReadOnlyWorkspacePath,
  splitSdfRecords,
  type ChemContentKind,
  type ChemModeHint,
  type SdfRecord,
} from "@/lib/chemEditor";
import { fileBasename, rewriteMovedPath } from "@/lib/previewTabs";
import { quotaExceededText } from "@/lib/storageQuota";
import { fetchWorkspaceText } from "@/lib/workspaceText";
import type { WorkspaceRawScope } from "@/lib/workspaceRawUrl";

export { CHEM_EDITOR_TAB_ID };

export interface PendingChemLoad {
  seq: number;
  content: string;
  mode?: ChemModeHint;
  ext?: string;
}

let loadSeq = 0;
let openFileReqSeq = 0;
/** Tracks auto-generated filenames already written in this session to prevent same-second collisions. */
const recentAutoNames = new Set<string>();

export const chemEditor = reactive({
  sessionId: "",
  tabOpen: false,
  active: false,
  focusNonce: 0,
  sourcePath: null as string | null,
  savedPath: null as string | null,
  filename: "",
  readOnlySource: false,
  sourceIs3d: false,
  dirty: false,
  lastSavedKetHash: "",
  loadError: "",
  loadingFile: false,
  sdfRecords: [] as SdfRecord[],
  sdfIndex: 0,
  sdfTotal: 0,
  sdfTruncated: false,
  pendingLoad: null as PendingChemLoad | null,
});

function extractExt(path: string | null | undefined): string {
  const base = String(path || "").split(/[/\\]/).pop()?.toLowerCase() || "";
  const dot = base.lastIndexOf(".");
  return dot >= 0 ? base.slice(dot + 1) : "";
}

function resetDocumentState(): void {
  chemEditor.sourcePath = null;
  chemEditor.savedPath = null;
  chemEditor.filename = "";
  chemEditor.readOnlySource = false;
  chemEditor.sourceIs3d = false;
  chemEditor.dirty = false;
  chemEditor.lastSavedKetHash = "";
  chemEditor.loadError = "";
  chemEditor.loadingFile = false;
  chemEditor.sdfRecords = [];
  chemEditor.sdfIndex = 0;
  chemEditor.sdfTotal = 0;
  chemEditor.sdfTruncated = false;
  chemEditor.pendingLoad = null;
}

export function bindChemEditor(sessionId: string): void {
  const next = sessionId || "";
  if (chemEditor.sessionId === next) return;
  chemEditor.sessionId = next;
  chemEditor.tabOpen = false;
  chemEditor.active = false;
  recentAutoNames.clear();
  resetDocumentState();
}

export function recordChemSavedFilename(filename: string): void {
  const clean = String(filename || "").trim();
  if (clean && isAutoChemFilename(clean)) {
    recentAutoNames.add(clean);
  }
}

export function nextAutoChemFilename(kind: ChemContentKind, now = new Date()): string {
  return defaultChemFilename(kind, now, recentAutoNames);
}

/**
 * Detach an auto-named scratch drawing from its previously saved path so the
 * next Save / Send to chat writes a fresh timestamped file instead of
 * overwriting an earlier structure. Explicitly user-named / opened workspace
 * files are left untouched.
 */
export function detachChemScratchDocument(): boolean {
  const isScratch = !chemEditor.filename.trim() || isAutoChemFilename(chemEditor.filename);
  if (!isScratch) return false;
  if (!chemEditor.savedPath && !chemEditor.sourcePath && !chemEditor.filename) return false;
  if (chemEditor.filename) recordChemSavedFilename(chemEditor.filename);
  chemEditor.sourcePath = null;
  chemEditor.savedPath = null;
  chemEditor.filename = "";
  chemEditor.readOnlySource = false;
  chemEditor.sourceIs3d = false;
  chemEditor.lastSavedKetHash = "";
  chemEditor.dirty = false;
  return true;
}

/**
 * Called by ChatPanel once a message referencing structure files is submitted:
 * detaches matching auto-named scratch files so subsequent turns never mutate
 * structures already committed to chat history.
 */
export function markChemPathsCommitted(paths: Iterable<string>): void {
  const committed = new Set(Array.from(paths, (p) => String(p || "").trim()).filter(Boolean));
  if (committed.size === 0) return;
  const activePath = chemEditor.savedPath || chemEditor.sourcePath;
  if (activePath && committed.has(activePath)) {
    detachChemScratchDocument();
  }
}

export function activateChemEditor(): void {
  chemEditor.tabOpen = true;
  chemEditor.active = true;
  chemEditor.focusNonce += 1;
}

export function deactivateChemEditor(): void {
  chemEditor.active = false;
}

export function closeChemEditorTab(): void {
  if (chemEditor.filename) recordChemSavedFilename(chemEditor.filename);
  chemEditor.tabOpen = false;
  chemEditor.active = false;
  openFileReqSeq += 1;
  resetDocumentState();
}

export function relocateChemEditorPath(from: string, to: string): void {
  if (chemEditor.sourcePath) {
    const next = rewriteMovedPath(chemEditor.sourcePath, from, to);
    if (next !== chemEditor.sourcePath) {
      chemEditor.sourcePath = next;
      if (!chemEditor.sourceIs3d) {
        chemEditor.filename = fileBasename(next);
      }
      chemEditor.readOnlySource = chemEditor.sourceIs3d || isReadOnlyWorkspacePath(next);
    }
  }
  if (chemEditor.savedPath) {
    const next = rewriteMovedPath(chemEditor.savedPath, from, to);
    if (next !== chemEditor.savedPath) {
      chemEditor.savedPath = next;
      if (!chemEditor.sourcePath) chemEditor.filename = fileBasename(next);
    }
  }
}

/** Open or focus the structure editor tab without discarding existing canvas work. */
export function openChemEditor(): void {
  // Leave filename blank on fresh open so save/send resolves both exact mode prefix and timestamp.
  activateChemEditor();
}

export function openChemEditorWithStructure(options: {
  content?: string;
  path?: string | null;
  mode?: ChemModeHint;
  ext?: string;
}): void {
  const path = options.path ? String(options.path).trim() : null;
  const content = String(options.content || "");
  const ext = (options.ext || extractExt(path)).toLowerCase();

  chemEditor.loadError = "";
  chemEditor.sdfRecords = [];
  chemEditor.sdfIndex = 0;
  chemEditor.sdfTotal = 0;
  chemEditor.sdfTruncated = false;

  if ((ext === "sdf" || ext === "sd") && content.trim()) {
    const split = splitSdfRecords(content);
    chemEditor.sdfRecords = split.records;
    chemEditor.sdfTotal = split.total;
    chemEditor.sdfTruncated = split.truncated;
    chemEditor.sdfIndex = 0;
    const isMulti = split.total > 1;
    const first = split.records[0];
    const is3d = Boolean(first && inspectMolfile3d(first.molblock).is3d);
    // Multi-molecule SDF libraries and 3D conformers must never be overwritten with a flat 2D molfile.
    chemEditor.sourcePath = isMulti ? null : path;
    chemEditor.sourceIs3d = is3d;
    chemEditor.readOnlySource = isMulti || is3d || isReadOnlyWorkspacePath(path);
    const stem = path ? fileBasename(path).replace(/\.(sdf|sd)$/i, "") : "molecule";
    chemEditor.filename = isMulti
      ? `${stem}_1.mol`
      : is3d && path
        ? build2dCopyFilename(path)
        : path
          ? fileBasename(path)
          : defaultChemFilename("molecule");
    chemEditor.savedPath = null;
    if (first) {
      chemEditor.pendingLoad = {
        seq: ++loadSeq,
        content: first.molblock,
        mode: "micro",
        ext: "mol",
      };
    }
    activateChemEditor();
    return;
  }

  const is3d = inspectMolfile3d(content).is3d;
  chemEditor.sourcePath = path;
  chemEditor.savedPath = null;
  chemEditor.sourceIs3d = is3d;
  chemEditor.readOnlySource = is3d || isReadOnlyWorkspacePath(path);
  chemEditor.filename =
    is3d && path
      ? build2dCopyFilename(path)
      : path
        ? fileBasename(path)
        : defaultChemFilename(options.mode === "macro" ? "macromolecule" : "molecule");
  const mode = options.mode || guessChemModeFromPath(path, content);
  if (content.trim()) {
    chemEditor.pendingLoad = {
      seq: ++loadSeq,
      content,
      mode,
      ext,
    };
  }
  activateChemEditor();
}

export function selectChemSdfRecord(index: number): void {
  const record = chemEditor.sdfRecords[index];
  if (!record) return;
  chemEditor.sdfIndex = index;
  chemEditor.sourceIs3d = inspectMolfile3d(record.molblock).is3d;
  const baseStem = chemEditor.filename
    .replace(/_\d+\.mol$/i, "")
    .replace(/\.[^.]+$/, "") || "molecule";
  chemEditor.filename = `${baseStem}_${index + 1}.mol`;
  chemEditor.pendingLoad = {
    seq: ++loadSeq,
    content: record.molblock,
    mode: "micro",
    ext: "mol",
  };
}

export async function openChemEditorFromWorkspaceFile(
  path: string,
  scope: WorkspaceRawScope,
  authToken: string,
): Promise<void> {
  const clean = String(path || "").trim();
  if (!clean) return;
  const reqSeq = ++openFileReqSeq;
  chemEditor.loadingFile = true;
  chemEditor.loadError = "";
  activateChemEditor();
  try {
    const result = await fetchWorkspaceText({
      path: clean,
      scope,
      authToken,
      mode: "auto",
    });
    if (reqSeq !== openFileReqSeq) return;
    openChemEditorWithStructure({ path: clean, content: result.text });
  } catch (exc) {
    if (reqSeq !== openFileReqSeq) return;
    chemEditor.loadError =
      (exc instanceof Error && exc.message) || t("preview.chemEditor.loadFileFailed");
  } finally {
    if (reqSeq === openFileReqSeq) {
      chemEditor.loadingFile = false;
    }
  }
}

export async function writeWorkspaceStructureFile(options: {
  path: string;
  content: string;
  scope: WorkspaceRawScope;
}): Promise<{ path: string }> {
  const body: Record<string, unknown> = {
    path: options.path,
    content: options.content,
  };
  if (options.scope.projectId) body.project_id = options.scope.projectId;
  else if (options.scope.sessionId) body.session_id = options.scope.sessionId;

  const res = await apiFetch("/api/filesystem/write", {
    method: "POST",
    json: body,
  });
  if (!res.ok) {
    const payload = (await res.json().catch(() => ({}))) as { detail?: unknown };
    if (res.status === 507) {
      const quotaMsg = quotaExceededText(payload.detail);
      if (quotaMsg) throw new Error(quotaMsg);
    }
    const detail = typeof payload.detail === "string" ? payload.detail : "";
    throw new Error(detail || t("preview.chemEditor.saveFailed"));
  }
  const data = (await res.json().catch(() => ({}))) as { path?: string };
  return { path: String(data.path || options.path) };
}
