/** Pure helpers for the Ketcher chemical structure editor (micro + macromolecules). */
import { tokenizeV30 } from "@/lib/molfileCompat";

export const CHEM_EDITOR_TAB_ID = "chem-editor";
export const DEFAULT_STRUCTURES_DIR = "/workspace/structures";
export const KETCHER_IFRAME_URL =
  "/vendor/ketcher/index.html?hiddenControls=help,about,fullscreen,save";

/** Extensions that can be opened in Ketcher for 2D / macromolecule editing. */
export const CHEM_EDITABLE_EXTENSIONS = new Set([
  "mol",
  "sdf",
  "sd",
  "ket",
  "rxn",
  "cdxml",
  "smi",
  "smiles",
  "helm",
]);

/** Pure 2D / reaction / macromolecule formats not handled by Mol* 3D preview. */
export const CHEM_2D_ONLY_EXTENSIONS = new Set([
  "ket",
  "rxn",
  "cdxml",
  "smi",
  "smiles",
  "helm",
]);

export type ChemContentKind = "molecule" | "reaction" | "macromolecule";
export type ChemModeHint = "micro" | "macro";
export type ChemFileExt = "mol" | "rxn" | "ket";

export interface ChemExportSnapshot {
  kind: ChemContentKind;
  ket: string;
  content: string;
  ext: ChemFileExt;
  summaryLabel: "SMILES" | "Reaction SMILES" | "HELM";
  summaryValue: string;
  /** Optional 2D SVG/PNG data URL preview rendered from Ketcher for composer cards. */
  previewDataUrl?: string;
  empty: boolean;
}

export interface SdfRecord {
  index: number;
  title: string;
  molblock: string;
}

export interface SdfSplitResult {
  records: SdfRecord[];
  total: number;
  truncated: boolean;
}

export const DEFAULT_MAX_SDF_RECORDS = 200;
export const MAX_AUTO_2D_CLEAN_ATOMS = 200;
const Z_3D_THRESHOLD = 0.01;

export interface MolfileGeometryInfo {
  isMolfile: boolean;
  is3d: boolean;
  atomCount: number;
  hasExplicitHydrogens: boolean;
  /** True when the molfile is a 3D small molecule eligible for automatic 2D cleaning. */
  shouldAutoClean2d: boolean;
}

function unwrapV30AtomLines(lines: string[]): string[] {
  const out: string[] = [];
  let inAtomBlock = false;
  let buf = "";
  for (const line of lines) {
    if (!line.startsWith("M  V30 ")) continue;
    const body = line.slice(7);
    const trimmed = body.trim();
    if (trimmed === "BEGIN ATOM") {
      inAtomBlock = true;
      buf = "";
      continue;
    }
    if (trimmed === "END ATOM") {
      if (buf.trim()) out.push(buf.trim());
      buf = "";
      inAtomBlock = false;
      continue;
    }
    if (!inAtomBlock) continue;
    const rightTrimmed = body.trimEnd();
    if (rightTrimmed.endsWith("-")) {
      buf += rightTrimmed.slice(0, -1);
    } else {
      out.push(`${buf}${body}`.trim());
      buf = "";
    }
  }
  return out;
}

/**
 * Inspect an MDL V2000/V3000 Molfile (or single SDF record body) to detect
 * whether it carries 3D atomic coordinates (`|z| > 0.01`) and explicit hydrogens.
 * Native 2D files (`z == 0`), reactions (`$RXN`), KET, SMILES, and HELM return `is3d = false`.
 */
export function inspectMolfile3d(text: string): MolfileGeometryInfo {
  const empty: MolfileGeometryInfo = {
    isMolfile: false,
    is3d: false,
    atomCount: 0,
    hasExplicitHydrogens: false,
    shouldAutoClean2d: false,
  };
  const normalized = String(text || "")
    .replace(/^\uFEFF/, "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n");
  if (!normalized.trim()) return empty;
  if (normalized.trimStart().startsWith("$RXN")) return empty;

  const endIdx = normalized.indexOf("M  END");
  const head = endIdx >= 0 ? normalized.slice(0, endIdx) : normalized;
  const lines = head.split("\n");

  if (/M\s+V30\s+BEGIN\s+CTAB/.test(head)) {
    const atomLines = unwrapV30AtomLines(lines);
    let atomCount = 0;
    let is3d = false;
    let hasExplicitHydrogens = false;
    for (const raw of atomLines) {
      const tokens = tokenizeV30(raw);
      if (tokens.length < 5) continue;
      atomCount += 1;
      const symbol = (tokens[1] || "").trim();
      const z = Number(tokens[4]);
      if (Number.isFinite(z) && Math.abs(z) > Z_3D_THRESHOLD) is3d = true;
      if (symbol === "H") hasExplicitHydrogens = true;
    }
    if (atomCount === 0) return empty;
    return {
      isMolfile: true,
      is3d,
      atomCount,
      hasExplicitHydrogens,
      shouldAutoClean2d: is3d && atomCount <= MAX_AUTO_2D_CLEAN_ATOMS,
    };
  }

  // V2000 counts line is line index 3 (4th line) in standard MDL Molfile format.
  let countsIdx = -1;
  if (lines.length >= 4 && /V2000\s*$/.test(lines[3] || "")) {
    countsIdx = 3;
  } else {
    countsIdx = lines.findIndex((line) => /V2000\s*$/.test(line));
  }
  if (countsIdx < 0) return empty;
  const countsLine = lines[countsIdx] || "";
  const declaredAtoms = Number.parseInt(countsLine.slice(0, 3).trim(), 10);
  if (!Number.isFinite(declaredAtoms) || declaredAtoms <= 0) return empty;

  let atomCount = 0;
  let is3d = false;
  let hasExplicitHydrogens = false;
  for (let i = 0; i < declaredAtoms; i += 1) {
    const atomLine = lines[countsIdx + 1 + i];
    if (!atomLine || atomLine.length < 32) break;
    const x = Number.parseFloat(atomLine.slice(0, 10).trim());
    const y = Number.parseFloat(atomLine.slice(10, 20).trim());
    const z = Number.parseFloat(atomLine.slice(20, 30).trim());
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) continue;
    atomCount += 1;
    if (Math.abs(z) > Z_3D_THRESHOLD) is3d = true;
    const symbol = atomLine.slice(31, 34).trim();
    if (symbol === "H") hasExplicitHydrogens = true;
  }
  if (atomCount === 0) return empty;
  return {
    isMolfile: true,
    is3d,
    atomCount,
    hasExplicitHydrogens,
    shouldAutoClean2d: is3d && atomCount <= MAX_AUTO_2D_CLEAN_ATOMS,
  };
}

/** Suggest a non-overwriting 2D `.mol` copy filename for a 3D `.mol`/`.sdf` source. */
export function build2dCopyFilename(sourceName: string, avoidName?: string): string {
  const base = String(sourceName || "").replace(/\\/g, "/").split("/").pop()?.trim() || "molecule";
  const avoid = new Set<string>([base.toLowerCase()]);
  if (avoidName?.trim()) {
    avoid.add(avoidName.replace(/\\/g, "/").split("/").pop()!.trim().toLowerCase());
  }
  const stem = base.replace(/\.(mol|sdf|sd)$/i, "").replace(/_2d(?:_copy(?:_\d+)?)?$/i, "") || "molecule";
  const candidate = `${stem}_2d.mol`;
  if (!avoid.has(candidate.toLowerCase())) return candidate;
  const copyCandidate = `${stem}_2d_copy.mol`;
  if (!avoid.has(copyCandidate.toLowerCase())) return copyCandidate;
  for (let i = 2; i <= 999; i += 1) {
    const next = `${stem}_2d_copy_${i}.mol`;
    if (!avoid.has(next.toLowerCase())) return next;
  }
  return `${stem}_2d_${Date.now()}.mol`;
}

function extractExt(path: string | null | undefined): string {
  const clean = String(path || "").trim().toLowerCase();
  const base = clean.split(/[/\\]/).pop() || "";
  const dot = base.lastIndexOf(".");
  return dot >= 0 ? base.slice(dot + 1) : "";
}

export function isChemEditablePath(path: string | null | undefined): boolean {
  return CHEM_EDITABLE_EXTENSIONS.has(extractExt(path));
}

export function isChem2dOnlyExtension(ext: string): boolean {
  return CHEM_2D_ONLY_EXTENSIONS.has(ext.toLowerCase());
}

/** Matches core/filesystem/access.py read-only virtual roots. */
export function isReadOnlyWorkspacePath(path: string | null | undefined): boolean {
  const normalized = String(path || "").replace(/\\/g, "/").trim();
  if (!normalized) return false;
  return (
    normalized === "/public" ||
    normalized.startsWith("/public/") ||
    normalized === "/shared" ||
    normalized.startsWith("/shared/") ||
    normalized === "/skills" ||
    normalized.startsWith("/skills/")
  );
}

const MACRO_NODE_TYPES = new Set([
  "monomer",
  "ambiguousmonomer",
  "peptide",
  "rna",
  "dna",
  "chem",
  "rnapreset",
  "polymer",
  "nucleotide",
  "nucleoside",
  "phosphate",
  "sugar",
  "base",
]);

function ketObjectHasMacromolecule(parsed: Record<string, unknown>): boolean {
  for (const [key, value] of Object.entries(parsed)) {
    if (key.startsWith("monomerTemplate-")) return true;
    if (!value || typeof value !== "object") continue;
    const rec = value as Record<string, unknown>;
    const type = typeof rec.type === "string" ? rec.type.toLowerCase() : "";
    if (MACRO_NODE_TYPES.has(type)) return true;
    if (typeof rec.templateId === "string" && rec.templateId.length > 0) return true;
  }
  return false;
}

function ketObjectHasReaction(parsed: Record<string, unknown>): boolean {
  for (const value of Object.values(parsed)) {
    if (!value || typeof value !== "object") continue;
    const rec = value as Record<string, unknown>;
    const type = typeof rec.type === "string" ? rec.type.toLowerCase() : "";
    if (type === "rxnarrow" || type === "rxnplus") return true;
  }
  return false;
}

/**
 * Inspect KET JSON (common across micro and macromolecules modes) to determine
 * whether the canvas is empty and which export format preserves full semantics.
 */
export function analyzeKetDocument(
  ketRaw: string,
  options: { hasReaction?: boolean; polymerMode?: boolean } = {},
): { empty: boolean; kind: ChemContentKind } {
  const trimmed = String(ketRaw || "").trim();
  if (!trimmed) {
    return { empty: true, kind: options.polymerMode ? "macromolecule" : "molecule" };
  }
  let parsed: Record<string, unknown>;
  try {
    const raw = JSON.parse(trimmed);
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      return { empty: true, kind: options.polymerMode ? "macromolecule" : "molecule" };
    }
    parsed = raw as Record<string, unknown>;
  } catch {
    return { empty: true, kind: options.polymerMode ? "macromolecule" : "molecule" };
  }

  const root = parsed.root as { nodes?: unknown; connections?: unknown } | undefined;
  const nodes = Array.isArray(root?.nodes) ? root.nodes : [];
  const hasMacro = ketObjectHasMacromolecule(parsed);
  if (nodes.length === 0 && !hasMacro) {
    return { empty: true, kind: options.polymerMode ? "macromolecule" : "molecule" };
  }
  // Mixed micro + macro (e.g. ADC linker-payload) must also save as .ket to avoid losing monomers.
  if (hasMacro || options.polymerMode) {
    return { empty: false, kind: "macromolecule" };
  }
  if (options.hasReaction || ketObjectHasReaction(parsed)) {
    return { empty: false, kind: "reaction" };
  }
  return { empty: false, kind: "molecule" };
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

const AUTO_CHEM_FILENAME_RE =
  /^(?:molecule|reaction|macromolecule)_(\d{8}_\d{6}(?:_\d+)?)(?:\.[a-z0-9]+)?$/i;

export function chemExtForKind(kind: ChemContentKind): ChemFileExt {
  if (kind === "reaction") return "rxn";
  if (kind === "macromolecule") return "ket";
  return "mol";
}

export function isAutoChemFilename(name: string | null | undefined): boolean {
  return AUTO_CHEM_FILENAME_RE.test(String(name || "").trim());
}

/**
 * Align an auto-generated timestamp filename's prefix and extension to the
 * actual structure kind (`molecule_` / `reaction_` / `macromolecule_`).
 * User-chosen filenames preserve their stem and only align extension if needed.
 */
export function alignAutoChemFilename(
  raw: string,
  kind: ChemContentKind,
  targetExt: ChemFileExt,
): string {
  const match = String(raw || "").trim().match(AUTO_CHEM_FILENAME_RE);
  if (!match) return sanitizeChemFilename(raw, targetExt);
  return `${kind}_${match[1]}.${targetExt}`;
}

export function defaultChemFilename(
  kind: ChemContentKind,
  now = new Date(),
  excludeNames?: ReadonlySet<string>,
): string {
  const stamp =
    `${now.getFullYear()}${pad2(now.getMonth() + 1)}${pad2(now.getDate())}_` +
    `${pad2(now.getHours())}${pad2(now.getMinutes())}${pad2(now.getSeconds())}`;
  const ext = chemExtForKind(kind);
  const candidate = `${kind}_${stamp}.${ext}`;
  if (!excludeNames || excludeNames.size === 0) return candidate;
  const taken = new Set(Array.from(excludeNames, (item) => item.toLowerCase()));
  if (!taken.has(candidate.toLowerCase())) return candidate;
  for (let suffix = 2; suffix <= 9999; suffix += 1) {
    const next = `${kind}_${stamp}_${suffix}.${ext}`;
    if (!taken.has(next.toLowerCase())) return next;
  }
  return `${kind}_${stamp}_${Date.now()}.${ext}`;
}

export function sanitizeChemFilename(raw: string, targetExt: ChemFileExt): string {
  const stripped = String(raw || "")
    .replace(/\\/g, "/")
    .split("/")
    .pop()!
    .replace(/[\0<>:"|?*]/g, "_")
    .replace(/^\.+/, "")
    .trim();
  const base = stripped || `structure.${targetExt}`;
  const dot = base.lastIndexOf(".");
  if (dot <= 0) return `${base}.${targetExt}`;
  const stem = base.slice(0, dot).trim() || "structure";
  const currentExt = base.slice(dot + 1).toLowerCase();
  // Preserve explicit compatible extension when user renamed stem only; align when switching format.
  if (currentExt === targetExt) return `${stem}.${targetExt}`;
  if (targetExt === "mol" && (currentExt === "mol" || currentExt === "sdf")) {
    return `${stem}.${currentExt}`;
  }
  return `${stem}.${targetExt}`;
}

export function buildChemTargetPath(
  filename: string,
  options: {
    sourcePath?: string | null;
    saveAs?: boolean;
    targetExt: ChemFileExt;
    kind?: ChemContentKind;
  },
): string {
  const cleanName = options.kind
    ? alignAutoChemFilename(filename, options.kind, options.targetExt)
    : sanitizeChemFilename(filename, options.targetExt);
  const src = String(options.sourcePath || "").replace(/\\/g, "/").trim();
  if (!options.saveAs && src && !isReadOnlyWorkspacePath(src)) {
    const slash = src.lastIndexOf("/");
    const dir = slash > 0 ? src.slice(0, slash) : "/workspace";
    return `${dir}/${cleanName}`.replace(/\/+/g, "/");
  }
  return `${DEFAULT_STRUCTURES_DIR}/${cleanName}`.replace(/\/+/g, "/");
}

export function buildChemComposerSummary(
  snapshot: Pick<ChemExportSnapshot, "summaryLabel" | "summaryValue">,
): string {
  const val = String(snapshot.summaryValue || "").trim();
  if (!val) return "";
  return `${snapshot.summaryLabel}: ${val}`;
}

/** Deterministic FNV-1a 32-bit hash of normalized KET JSON for cross-mode dirty detection. */
export function hashKetSnapshot(ket: string): string {
  const normalized = String(ket || "").trim();
  let hash = 0x811c9dc5;
  for (let i = 0; i < normalized.length; i += 1) {
    hash ^= normalized.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
}

export function guessChemModeFromPath(
  path: string | null | undefined,
  content?: string,
): ChemModeHint {
  const ext = extractExt(path);
  if (ext === "helm") return "macro";
  if (ext === "ket" && content) {
    const analysis = analyzeKetDocument(content);
    if (analysis.kind === "macromolecule") return "macro";
  }
  if (content && /^(PEPTIDE|RNA|DNA|CHEM)\d+\{/m.test(content.trim())) {
    return "macro";
  }
  return "micro";
}

/**
 * Split a multi-molecule SDF text on `$$$$` record delimiters so large libraries
 * never freeze the Ketcher canvas.
 */
export function splitSdfRecords(
  sdfText: string,
  maxRecords = DEFAULT_MAX_SDF_RECORDS,
): SdfSplitResult {
  const normalized = String(sdfText || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!normalized.trim()) {
    return { records: [], total: 0, truncated: false };
  }
  // Match horizontal whitespace only so blank title lines on the next SDF record are preserved.
  const chunks = normalized.split(/^\$\$\$\$[ \t]*$/m);
  const nonEmpty: string[] = [];
  for (const chunk of chunks) {
    // Strip only the single delimiter newline after `$$$$`; a blank line 1 is an untitled Molfile header.
    const body = (chunk.startsWith("\n") ? chunk.slice(1) : chunk).trimEnd();
    if (!body.trim()) continue;
    nonEmpty.push(body);
  }
  const total = nonEmpty.length;
  const truncated = total > maxRecords;
  const slice = truncated ? nonEmpty.slice(0, maxRecords) : nonEmpty;
  const records: SdfRecord[] = slice.map((body, idx) => {
    const firstLine = (body.split("\n", 1)[0] || "").trim();
    const title = firstLine || `#${idx + 1}`;
    // Strip SDF property tags after M  END so Ketcher loads clean molblock quickly.
    const endIdx = body.indexOf("M  END");
    const molblock = endIdx >= 0 ? `${body.slice(0, endIdx + "M  END".length)}\n` : `${body}\n`;
    return { index: idx, title, molblock };
  });
  return { records, total, truncated };
}
