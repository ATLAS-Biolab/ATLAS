/** Typed same-origin iframe bridge for EPAM Ketcher v3 standalone. */
import {
  analyzeKetDocument,
  inspectMolfile3d,
  type ChemContentKind,
  type ChemExportSnapshot,
  type ChemModeHint,
  type MolfileGeometryInfo,
} from "@/lib/chemEditor";
import { exportChemPreviewDataUrl } from "@/lib/ketcherPreview";

export { exportChemPreviewDataUrl };

export interface KetcherConvertResult {
  struct?: string;
}

export interface KetcherApi {
  getKet: () => Promise<string>;
  getSmiles: (extended?: boolean) => Promise<string>;
  getMolfile: (type?: "v2000" | "v3000") => Promise<string>;
  getRxn: (type?: "v2000" | "v3000") => Promise<string>;
  getFasta?: () => Promise<string>;
  getSequence?: (type?: "1-letter" | "3-letter") => Promise<string>;
  containsReaction: () => boolean;
  setMolecule: (structure: string, options?: { needZoom?: boolean }) => Promise<void>;
  setHelm?: (helm: string) => Promise<void>;
  layout?: () => Promise<void>;
  switchToMacromoleculesMode?: () => void;
  switchToMoleculesMode?: () => void;
  structService?: {
    convert: (
      req: { struct: string; output_format: string; input_format?: string },
      options?: Record<string, unknown>,
    ) => Promise<KetcherConvertResult>;
    layout?: (
      req: { struct: string; output_format: string },
      options?: Record<string, unknown>,
    ) => Promise<KetcherConvertResult>;
    toggleExplicitHydrogens?: (
      req: { struct: string; output_format: string },
      options?: Record<string, unknown>,
    ) => Promise<KetcherConvertResult>;
    generateImageAsBase64?: (
      struct: string,
      options?: { outputFormat?: "svg" | "png"; backgroundColor?: string },
    ) => Promise<string>;
  };
  generateImage?: (
    struct: string,
    options?: { outputFormat?: "svg" | "png"; backgroundColor?: string },
  ) => Promise<Blob>;
  indigo?: {
    convert: (
      struct: string,
      options: { outputFormat: string },
    ) => Promise<KetcherConvertResult>;
  };
  changeEvent?: {
    add?: (handler: () => void) => void;
    remove?: (handler: () => void) => void;
  };
  editor?: {
    struct?: () => { isBlank?: () => boolean } | null;
    zoom?: (value?: number) => number;
    zoomAccordingContent?: (struct: unknown) => boolean;
    centerViewportAccordingToStruct?: (struct?: unknown) => void;
    centerStruct?: () => void;
    render?: {
      clientArea?: HTMLElement | null;
      resizeViewBox?: () => void;
    };
  };
}

export interface KetcherWindow extends Window {
  ketcher?: KetcherApi;
  isPolymerEditorTurnedOn?: boolean;
}

const DEFAULT_INIT_TIMEOUT_MS = 45_000;
const FALLBACK_POLL_MS = 200;

function readKetcherWindow(iframe: HTMLIFrameElement): KetcherWindow | null {
  try {
    const win = iframe.contentWindow as KetcherWindow | null;
    return win?.ketcher ? win : null;
  } catch {
    return null;
  }
}

/**
 * Wait until Ketcher inside the same-origin iframe emits `eventType: "init"`
 * (official EPAM standalone handshake) or exposes `contentWindow.ketcher`.
 */
export function waitForKetcherReady(
  iframe: HTMLIFrameElement,
  options: { timeoutMs?: number; signal?: AbortSignal } = {},
): Promise<KetcherWindow> {
  const existing = readKetcherWindow(iframe);
  if (existing) return Promise.resolve(existing);

  const timeoutMs = options.timeoutMs ?? DEFAULT_INIT_TIMEOUT_MS;

  return new Promise((resolve, reject) => {
    if (options.signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }

    let settled = false;
    const cleanup = () => {
      window.removeEventListener("message", onMessage);
      clearInterval(pollTimer);
      clearTimeout(timeoutTimer);
      options.signal?.removeEventListener("abort", onAbort);
    };
    const finish = (win: KetcherWindow) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(win);
    };
    const fail = (err: Error) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(err);
    };

    const onMessage = (event: MessageEvent) => {
      if (event.source !== iframe.contentWindow) return;
      const data = event.data as { eventType?: unknown } | null;
      if (data?.eventType !== "init") return;
      const win = readKetcherWindow(iframe);
      if (win) finish(win);
    };

    const onAbort = () => fail(new DOMException("Aborted", "AbortError"));

    const pollTimer = setInterval(() => {
      const win = readKetcherWindow(iframe);
      if (win) finish(win);
    }, FALLBACK_POLL_MS);

    const timeoutTimer = setTimeout(() => {
      fail(new Error("Ketcher editor timed out during initialization"));
    }, timeoutMs);

    window.addEventListener("message", onMessage);
    options.signal?.addEventListener("abort", onAbort, { once: true });
  });
}

async function tryExtractHelmSummary(ketcher: KetcherApi, ket: string): Promise<string> {
  try {
    if (ketcher.structService?.convert) {
      const res = await ketcher.structService.convert({
        struct: ket,
        output_format: "chemical/x-helm",
      });
      const helm = String(res?.struct || "").trim();
      if (helm) return helm;
    }
  } catch {
    /* Fall through to indigo.convert / sequence. */
  }
  try {
    if (ketcher.indigo?.convert) {
      const res = await ketcher.indigo.convert(ket, { outputFormat: "chemical/x-helm" });
      const helm = String(res?.struct || "").trim();
      if (helm) return helm;
    }
  } catch {
    /* Fall through to 1-letter sequence. */
  }
  try {
    if (ketcher.getSequence) {
      const seq = String((await ketcher.getSequence("1-letter")) || "").trim();
      if (seq) return seq;
    }
  } catch {
    /* Fall through to FASTA. */
  }
  try {
    if (ketcher.getFasta) {
      return String((await ketcher.getFasta()) || "").trim();
    }
  } catch {
    /* Best-effort summary; .ket file still preserves complete structure. */
  }
  return "";
}

async function safeGetSmiles(ketcher: KetcherApi, polymerMode: boolean): Promise<string> {
  if (polymerMode) return "";
  try {
    return String((await ketcher.getSmiles()) || "").trim();
  } catch {
    return "";
  }
}

/**
 * Export the current canvas using KET as the mode-agnostic source of truth,
 * selecting `.mol` (V2000, V3000 fallback), `.rxn` (V3000), or `.ket` (macromolecules/mixed).
 */
export async function exportChemSnapshot(
  win: KetcherWindow,
  options: { includePreview?: boolean } = {},
): Promise<ChemExportSnapshot> {
  const ketcher = win.ketcher;
  if (!ketcher) throw new Error("Ketcher instance is not initialized");

  const polymerMode = Boolean(win.isPolymerEditorTurnedOn);
  const ket = String((await ketcher.getKet()) || "");
  let hasReaction = false;
  try {
    hasReaction = Boolean(ketcher.containsReaction());
  } catch {
    hasReaction = false;
  }

  const { empty, kind } = analyzeKetDocument(ket, { hasReaction, polymerMode });
  if (empty) {
    return {
      kind,
      ket,
      content: "",
      ext: kind === "macromolecule" ? "ket" : kind === "reaction" ? "rxn" : "mol",
      summaryLabel:
        kind === "macromolecule" ? "HELM" : kind === "reaction" ? "Reaction SMILES" : "SMILES",
      summaryValue: "",
      empty: true,
    };
  }

  if (kind === "macromolecule") {
    const helm = await tryExtractHelmSummary(ketcher, ket);
    const snap: ChemExportSnapshot = {
      kind: "macromolecule",
      ket,
      content: ket,
      ext: "ket",
      summaryLabel: "HELM",
      summaryValue: helm,
      empty: false,
    };
    if (options.includePreview) {
      snap.previewDataUrl = await exportChemPreviewDataUrl(win, snap);
    }
    return snap;
  }

  if (kind === "reaction") {
    let rxn = "";
    try {
      rxn = await ketcher.getRxn("v3000");
    } catch {
      rxn = await ketcher.getRxn("v2000").catch(() => ket);
    }
    const smiles = await safeGetSmiles(ketcher, polymerMode);
    const savedAsKet = rxn === ket;
    const snap: ChemExportSnapshot = {
      kind: "reaction",
      ket,
      content: rxn,
      ext: savedAsKet ? "ket" : "rxn",
      summaryLabel: "Reaction SMILES",
      summaryValue: smiles,
      empty: false,
    };
    if (options.includePreview) {
      snap.previewDataUrl = await exportChemPreviewDataUrl(win, snap);
    }
    return snap;
  }

  // Export V2000 by default for universal compatibility (Mol*, RDKit, OpenBabel, PyMOL);
  // fall back to Ketcher auto / V3000 when a structure exceeds V2000 limits (>999 atoms/bonds).
  let mol = "";
  try {
    mol = await ketcher.getMolfile("v2000");
  } catch {
    mol = await ketcher.getMolfile("v3000").catch(() => ketcher.getMolfile());
  }
  const smiles = await safeGetSmiles(ketcher, polymerMode);
  const snap: ChemExportSnapshot = {
    kind: "molecule",
    ket,
    content: mol,
    ext: "mol",
    summaryLabel: "SMILES",
    summaryValue: smiles,
    empty: false,
  };
  if (options.includePreview) {
    snap.previewDataUrl = await exportChemPreviewDataUrl(win, snap);
  }
  return snap;
}

function nextTickDelay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function detectKetcherContentKind(win: KetcherWindow): Promise<ChemContentKind> {
  const ketcher = win.ketcher;
  const polymerMode = Boolean(win.isPolymerEditorTurnedOn);
  if (!ketcher) return polymerMode ? "macromolecule" : "molecule";
  try {
    const ket = String((await ketcher.getKet()) || "");
    let hasReaction = false;
    try {
      hasReaction = Boolean(ketcher.containsReaction());
    } catch {
      hasReaction = false;
    }
    return analyzeKetDocument(ket, { hasReaction, polymerMode }).kind;
  } catch {
    return polymerMode ? "macromolecule" : "molecule";
  }
}

/**
 * Notify `onCleared` whenever the user empties the Ketcher canvas (via the
 * Clear Canvas button in micro/macro mode, Ctrl+A + Delete, Eraser, or Undo).
 */
export function subscribeKetcherCanvasCleared(
  win: KetcherWindow,
  onCleared: () => void,
  isSuppressed: () => boolean,
): () => void {
  const ketcher = win.ketcher;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let disposed = false;

  const checkIfEmpty = async () => {
    if (disposed || isSuppressed() || !win.ketcher) return;
    try {
      const ket = String((await win.ketcher.getKet()) || "");
      const { empty } = analyzeKetDocument(ket, {
        polymerMode: Boolean(win.isPolymerEditorTurnedOn),
      });
      if (!disposed && !isSuppressed() && empty) {
        onCleared();
      }
    } catch {
      /* Ignore transient read failures during mode switches. */
    }
  };

  const onChange = () => {
    if (disposed || isSuppressed()) return;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      void checkIfEmpty();
    }, 80);
  };

  const onDocClick = (event: MouseEvent) => {
    if (disposed || isSuppressed()) return;
    const target = event.target as Element | null;
    if (target?.closest?.('[data-testid="clear-canvas"]')) {
      onCleared();
    }
  };

  try {
    ketcher?.changeEvent?.add?.(onChange);
  } catch {
    /* Optional event hook. */
  }
  try {
    win.document?.addEventListener?.("click", onDocClick, true);
  } catch {
    /* Optional DOM hook. */
  }

  return () => {
    disposed = true;
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    try {
      ketcher?.changeEvent?.remove?.(onChange);
    } catch {
      /* Ignore cleanup errors if iframe was detached. */
    }
    try {
      win.document?.removeEventListener?.("click", onDocClick, true);
    } catch {
      /* Ignore cleanup errors if iframe was detached. */
    }
  };
}

/**
 * Normalize line endings and strip UTF-8 BOM without damaging header-sensitive
 * MDL CTAB formats (.mol / .sdf / .rxn), where line 1 is often an intentionally
 * blank title line and line 4 must remain the counts line.
 */
export function normalizeStructurePayload(content: string, ext?: string): string {
  const raw = String(content || "")
    .replace(/^\uFEFF/, "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n");
  if (!raw.trim()) return "";
  const lowerExt = String(ext || "").toLowerCase();
  const isHeaderSensitive =
    lowerExt === "mol" ||
    lowerExt === "sdf" ||
    lowerExt === "sd" ||
    lowerExt === "rxn" ||
    raw.includes("V2000") ||
    raw.includes("V3000") ||
    raw.includes("$RXN") ||
    /^[ \t]*M  END\b/m.test(raw);
  return isHeaderSensitive ? raw.trimEnd() : raw.trim();
}

/**
 * Sync Ketcher's internal SVG viewBox with the current visible iframe size and
 * pan/zoom the viewport so the loaded structure sits centered in view.
 */
export function centerKetcherView(
  win: KetcherWindow,
  options: { resetZoom?: boolean } = {},
): void {
  const ketcher = win.ketcher;
  if (!ketcher) return;
  if (win.isPolymerEditorTurnedOn) {
    try {
      win.dispatchEvent?.(new Event("resize"));
    } catch {
      /* Ignore synthetic resize errors in non-DOM test mocks. */
    }
    return;
  }
  const editor = ketcher.editor;
  if (!editor) return;
  try {
    const clientArea = editor.render?.clientArea;
    if (clientArea && (clientArea.clientWidth <= 0 || clientArea.clientHeight <= 0)) {
      return;
    }
    const struct = editor.struct?.();
    if (!struct || struct.isBlank?.()) return;
    if (options.resetZoom && editor.zoom) {
      editor.zoom(1);
    }
    editor.render?.resizeViewBox?.();
    if (editor.centerViewportAccordingToStruct) {
      editor.centerViewportAccordingToStruct(struct);
    } else if (editor.centerStruct) {
      editor.centerStruct();
    }
  } catch {
    /* Best-effort viewport centering; structure is already loaded. */
  }
}

async function waitForModeSwitch(
  win: KetcherWindow,
  targetMacro: boolean,
  maxMs = 240,
): Promise<void> {
  const started = Date.now();
  while (Date.now() - started < maxMs) {
    if (Boolean(win.isPolymerEditorTurnedOn) === targetMacro) {
      await nextTickDelay(40);
      return;
    }
    await nextTickDelay(20);
  }
}

const AUTO_2D_CLEAN_TOTAL_BUDGET_MS = 10_000;
const AUTO_2D_CLEAN_MIN_OPTIONAL_STEP_MS = 1_500;
const KET_MIME = "chemical/x-indigo-ket";

export interface LoadStructureResult {
  cleanedFrom3d: boolean;
}

async function withTimeout<T>(promise: Promise<T>, timeoutMs: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | null = null;
  try {
    return await Promise.race([
      promise,
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error("3D-to-2D layout timed out")), timeoutMs);
      }),
    ]);
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/**
 * Stereo-aware 3D -> 2D preparation via Ketcher's Indigo structService within a single
 * shared total timeout budget:
 * 1. `layout` first while full 3D coordinates + explicit chiral H are present
 *    so Indigo perceives R/S & E/Z stereochemistry and generates 2D wedge/hash bonds.
 * 2. If the 3D input contains explicit hydrogens, `toggleExplicitHydrogens` (mode="auto")
 *    folds redundant explicit H while keeping chiral/isotope/charged hydrogens.
 * 3. A fast second `layout` tightens bond spacing after folding explicit H.
 * Always fail-safe: returns `{ struct: molText, cleaned: false }` on any error/timeout.
 */
async function prepare3dMolfileFor2d(
  ketcher: KetcherApi,
  molText: string,
  info: MolfileGeometryInfo,
): Promise<{ struct: string; cleaned: boolean }> {
  const svc = ketcher.structService;
  if (!info.shouldAutoClean2d || !svc?.layout) {
    return { struct: molText, cleaned: false };
  }
  const deadline = Date.now() + AUTO_2D_CLEAN_TOTAL_BUDGET_MS;
  const remainingMs = () => deadline - Date.now();
  try {
    const step1Budget = remainingMs();
    const laidOutRes = await withTimeout(
      svc.layout({ struct: molText, output_format: KET_MIME }, { "request-timeout": step1Budget }),
      step1Budget,
    );
    let current = String(laidOutRes?.struct || "").trim();
    if (!current) return { struct: molText, cleaned: false };

    if (info.hasExplicitHydrogens && svc.toggleExplicitHydrogens) {
      const step2Budget = remainingMs();
      if (step2Budget >= AUTO_2D_CLEAN_MIN_OPTIONAL_STEP_MS) {
        try {
          const foldedRes = await withTimeout(
            svc.toggleExplicitHydrogens(
              { struct: current, output_format: KET_MIME },
              { "request-timeout": step2Budget },
            ),
            step2Budget,
          );
          const folded = String(foldedRes?.struct || "").trim();
          if (folded) {
            current = folded;
            const step3Budget = remainingMs();
            if (step3Budget >= AUTO_2D_CLEAN_MIN_OPTIONAL_STEP_MS) {
              try {
                const relaidRes = await withTimeout(
                  svc.layout(
                    { struct: current, output_format: KET_MIME },
                    { "request-timeout": step3Budget },
                  ),
                  step3Budget,
                );
                const relaid = String(relaidRes?.struct || "").trim();
                if (relaid) current = relaid;
              } catch {
                /* Keep folded structure even if second layout pass fails. */
              }
            }
          }
        } catch {
          /* Keep stereo-aware 2D layout even if hydrogen folding fails. */
        }
      }
    }
    return { struct: current, cleaned: true };
  } catch {
    return { struct: molText, cleaned: false };
  }
}

export async function loadStructureIntoKetcher(
  win: KetcherWindow,
  content: string,
  options: { mode?: ChemModeHint; ext?: string } = {},
): Promise<LoadStructureResult> {
  const ketcher = win.ketcher;
  if (!ketcher) throw new Error("Ketcher instance is not initialized");
  const isMacroNow = Boolean(win.isPolymerEditorTurnedOn);
  if (options.mode === "macro" && !isMacroNow && ketcher.switchToMacromoleculesMode) {
    ketcher.switchToMacromoleculesMode();
    await waitForModeSwitch(win, true);
  } else if (options.mode === "micro" && isMacroNow && ketcher.switchToMoleculesMode) {
    ketcher.switchToMoleculesMode();
    await waitForModeSwitch(win, false);
  }
  const text = normalizeStructurePayload(content, options.ext);
  if (!text) return { cleanedFrom3d: false };
  if (options.ext === "helm" && ketcher.setHelm && !win.isPolymerEditorTurnedOn) {
    await ketcher.setHelm(text);
    centerKetcherView(win, { resetZoom: true });
    return { cleanedFrom3d: false };
  }

  let payload = text;
  let cleanedFrom3d = false;
  if (!win.isPolymerEditorTurnedOn) {
    const geom = inspectMolfile3d(text);
    if (geom.shouldAutoClean2d) {
      if (ketcher.structService?.layout) {
        const prepared = await prepare3dMolfileFor2d(ketcher, text, geom);
        payload = prepared.struct;
        cleanedFrom3d = prepared.cleaned;
      } else if (ketcher.layout) {
        await ketcher.setMolecule(text, { needZoom: true });
        try {
          await withTimeout(ketcher.layout(), AUTO_2D_CLEAN_TOTAL_BUDGET_MS);
          cleanedFrom3d = true;
        } catch {
          /* Best-effort layout fallback. */
        }
        centerKetcherView(win, { resetZoom: true });
        return { cleanedFrom3d };
      }
    }
  }

  await ketcher.setMolecule(payload, { needZoom: true });
  centerKetcherView(win, { resetZoom: true });
  return { cleanedFrom3d };
}
