/** Pure formatting & classification helpers for the Compute panel & Job Detail dialog. */

import type { HpcJobFileEntry, HpcJobItem, HpcJobQueueInfo } from "@/composables/useHpcJobs";
import { isActiveHpcJob } from "@/composables/useHpcJobs";
import { HIDDEN_JOB_INPUT_KEYS, formatJobInputValue } from "@/lib/jobHover";

const COMMAND_KEYS = new Set(["mode", "command", "input_files"]);
const EXTRA_HIDDEN_KEYS = new Set(["stage_dir", "workspace_kind", "workspace_id"]);
const LONG_SCALAR_THRESHOLD = 88;

const SECONDARY_DIR_RE =
  /(^|\/)(processed|lightning_logs|msa|embeddings|__pycache__|tmp|temp|cache|checkpoints|logs)(\/|$)/i;

const STRUCTURE_EXTS = new Set([
  ".cif",
  ".mmcif",
  ".pdb",
  ".pdbqt",
  ".sdf",
  ".mol",
  ".mol2",
  ".xyz",
  ".gro",
  ".xtc",
  ".dcd",
]);
const DATA_EXTS = new Set([".json", ".csv", ".tsv", ".parquet", ".xlsx"]);
const DOC_EXTS = new Set([".md", ".txt", ".log", ".html", ".pdf", ".fasta", ".fa", ".seq"]);
const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".svg", ".webp"]);
const CODE_EXTS = new Set([".py", ".sh", ".yaml", ".yml", ".toml", ".ini", ".xml"]);

export interface JobInputFileMapping {
  alias: string;
  path: string;
  clickable: boolean;
}

export interface JobFormParam {
  key: string;
  kind: "scalar" | "path" | "paths" | "block";
  value: string;
  paths?: string[];
}

export function isWorkspaceVirtualPath(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed || /[\r\n]/.test(trimmed)) return false;
  return (
    trimmed === "/workspace" ||
    trimmed.startsWith("/workspace/") ||
    trimmed === "/data" ||
    trimmed.startsWith("/data/")
  );
}

export function isCommandModeJob(job: Pick<HpcJobItem, "input"> | null | undefined): boolean {
  const input = job?.input;
  if (!input || typeof input !== "object") return false;
  if (String(input.mode || "").toLowerCase() === "command") return true;
  return typeof input.command === "string" && input.command.trim().length > 0;
}

export function extractJobCommand(job: Pick<HpcJobItem, "input"> | null | undefined): string {
  const raw = job?.input?.command;
  return typeof raw === "string" ? raw.trim() : "";
}

function extractPathString(raw: unknown): string {
  if (typeof raw === "string") return raw.trim();
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    const candidate = (raw as Record<string, unknown>).path ?? (raw as Record<string, unknown>).src;
    if (typeof candidate === "string") return candidate.trim();
  }
  return "";
}

export function extractInputFileMappings(
  job: Pick<HpcJobItem, "input"> | null | undefined,
): JobInputFileMapping[] {
  const raw = job?.input?.input_files;
  if (!raw || typeof raw !== "object") return [];
  if (Array.isArray(raw)) {
    return raw
      .map((item, idx) => {
        const path = extractPathString(item);
        if (!path) return null;
        const alias = path.split("/").filter(Boolean).pop() || `file_${idx + 1}`;
        return { alias, path, clickable: isWorkspaceVirtualPath(path) };
      })
      .filter((entry): entry is JobInputFileMapping => entry !== null);
  }
  return Object.entries(raw as Record<string, unknown>)
    .map(([alias, val]) => {
      const path = extractPathString(val);
      if (!path) return null;
      return { alias, path, clickable: isWorkspaceVirtualPath(path) };
    })
    .filter((entry): entry is JobInputFileMapping => entry !== null);
}

function normalizeParamEntry(key: string, value: unknown): JobFormParam | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    if (isWorkspaceVirtualPath(trimmed)) {
      return { key, kind: "path", value: trimmed };
    }
    if (trimmed.includes("\n") || trimmed.length > LONG_SCALAR_THRESHOLD) {
      return { key, kind: "block", value: trimmed };
    }
    return { key, kind: "scalar", value: trimmed };
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return { key, kind: "scalar", value: String(value) };
  }
  if (Array.isArray(value)) {
    const cleaned = value.filter((item) => item !== null && item !== undefined && item !== "");
    if (!cleaned.length) return null;
    if (cleaned.every((item) => typeof item === "string" && isWorkspaceVirtualPath(item))) {
      const paths = (cleaned as string[]).map((item) => item.trim());
      return { key, kind: "paths", value: paths.join("\n"), paths };
    }
    if (
      cleaned.every(
        (item) => typeof item === "string" || typeof item === "number" || typeof item === "boolean",
      )
    ) {
      const joined = cleaned.map((item) => String(item).trim()).join(", ");
      const kind =
        joined.includes("\n") || joined.length > LONG_SCALAR_THRESHOLD ? "block" : "scalar";
      return { key, kind, value: joined };
    }
    try {
      return { key, kind: "block", value: JSON.stringify(cleaned, null, 2) };
    } catch {
      return { key, kind: "block", value: formatJobInputValue(cleaned) };
    }
  }
  if (typeof value === "object") {
    if (!Object.keys(value as Record<string, unknown>).length) return null;
    try {
      return { key, kind: "block", value: JSON.stringify(value, null, 2) };
    } catch {
      return { key, kind: "block", value: formatJobInputValue(value) };
    }
  }
  const fallback = formatJobInputValue(value);
  return fallback ? { key, kind: "scalar", value: fallback } : null;
}

export function jobFormParameters(
  job: Pick<HpcJobItem, "input"> | null | undefined,
): JobFormParam[] {
  const input = job?.input;
  if (!input || typeof input !== "object" || Array.isArray(input)) return [];
  const commandMode = isCommandModeJob(job);
  const result: JobFormParam[] = [];
  for (const [key, value] of Object.entries(input)) {
    if (HIDDEN_JOB_INPUT_KEYS.has(key) || EXTRA_HIDDEN_KEYS.has(key)) continue;
    if (commandMode && COMMAND_KEYS.has(key)) continue;
    const entry = normalizeParamEntry(key, value);
    if (entry) result.push(entry);
  }
  return result;
}

export function jobWorkdirLabel(outputDir: string | undefined): string {
  const clean = (outputDir || "").trim().replace(/\/+$/, "");
  if (!clean || clean === "/workspace" || clean === "/data") return "";
  return clean.split("/").filter(Boolean).pop() || "";
}

export function jobQueuePosition(queue: HpcJobQueueInfo | null | undefined): number | null {
  if (typeof queue?.position === "number" && Number.isFinite(queue.position) && queue.position >= 1) {
    return Math.round(queue.position);
  }
  return null;
}

export function hasQueueRank(queue: HpcJobQueueInfo | null | undefined): boolean {
  return jobQueuePosition(queue) !== null;
}

export function parseTimestampMs(iso: string | undefined): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
}

export function jobDurationMs(job: HpcJobItem, nowMs: number = Date.now()): number | null {
  const start = parseTimestampMs(job.started_at) ?? parseTimestampMs(job.submitted_at);
  if (start === null) return null;
  if (isActiveHpcJob(job)) {
    return Math.max(0, nowMs - start);
  }
  const end = parseTimestampMs(job.finished_at) ?? parseTimestampMs(job.updated_at);
  if (end === null || end < start) return null;
  return end - start;
}

export function formatByteSize(bytes: number | null | undefined): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`;
}

export function fileKindIcon(name: string, ext?: string): string {
  const lowerExt = (ext || (name.includes(".") ? `.${name.split(".").pop()}` : "")).toLowerCase();
  if (lowerExt === ".url") return "i-link";
  if (STRUCTURE_EXTS.has(lowerExt)) return "i-mol";
  if (lowerExt === ".json") return "i-json";
  if (lowerExt === ".csv" || lowerExt === ".tsv" || lowerExt === ".xlsx") return "i-table";
  if (lowerExt === ".pdf") return "i-pdf";
  if (IMAGE_EXTS.has(lowerExt)) return "i-image";
  if (DOC_EXTS.has(lowerExt)) return "i-doc";
  if (CODE_EXTS.has(lowerExt)) return "i-code";
  return "i-file";
}

function fileRelevanceRank(file: HpcJobFileEntry): number {
  const name = file.name.toLowerCase();
  const ext = (file.ext || "").toLowerCase();
  if (STRUCTURE_EXTS.has(ext)) return 0;
  if (DATA_EXTS.has(ext)) return 1;
  if (ext === ".url") return 2;
  if (IMAGE_EXTS.has(ext) || ext === ".pdf" || ext === ".html" || ext === ".md") return 3;
  if (name === "job.log") return 4;
  if (DOC_EXTS.has(ext) || CODE_EXTS.has(ext)) return 5;
  return 6;
}

export function fileParentDir(relPath: string): string {
  const idx = relPath.lastIndexOf("/");
  return idx > 0 ? relPath.slice(0, idx) : "";
}

export function splitOutputFiles(files: HpcJobFileEntry[]): {
  primary: HpcJobFileEntry[];
  secondary: HpcJobFileEntry[];
} {
  const primary: HpcJobFileEntry[] = [];
  const secondary: HpcJobFileEntry[] = [];
  for (const file of files) {
    const parent = fileParentDir(file.rel_path);
    const isSecondary =
      (parent && SECONDARY_DIR_RE.test(parent)) ||
      file.name.toLowerCase().endsWith(".npz") ||
      file.name.toLowerCase().endsWith(".pkl") ||
      file.name.toLowerCase().endsWith(".pt");
    if (isSecondary) {
      secondary.push(file);
    } else {
      primary.push(file);
    }
  }
  const byRelevance = (a: HpcJobFileEntry, b: HpcJobFileEntry) => {
    const diff = fileRelevanceRank(a) - fileRelevanceRank(b);
    if (diff !== 0) return diff;
    if (a.rel_path < b.rel_path) return -1;
    if (a.rel_path > b.rel_path) return 1;
    return 0;
  };
  primary.sort(byRelevance);
  secondary.sort(byRelevance);
  return { primary, secondary };
}
