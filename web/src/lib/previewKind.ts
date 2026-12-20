import {
  getPreviewContribution,
  isRegisteredTextExtension,
  matchPreviewContribution,
} from "@/extensions/registry";

/** Core built-in preview rendering modes derived from file extension. */
export type CorePreviewKind =
  | "markdown"
  | "html"
  | "svg"
  | "image"
  | "pdf"
  | "docx"
  | "excel"
  | "csv"
  | "pptx"
  | "video"
  | "audio"
  | "unsupported_office"
  | "binary"
  | "text";

/** Open preview kind union — domain extensions register custom kinds (e.g. `protein`, `sequence`). */
export type PreviewKind = CorePreviewKind | (string & {});

const MARKDOWN = new Set(["md", "markdown", "mdx"]);
const HTML = new Set(["html", "htm"]);
/** Standalone SVG is previewed as HTML (not `<img>`), so missing xmlns still paints. */
const SVG = new Set(["svg"]);
const IMAGE = new Set(["png", "jpg", "jpeg", "gif", "webp", "bmp"]);
const PDF = new Set(["pdf"]);
const DOCX = new Set(["docx"]);
const EXCEL = new Set(["xlsx", "xls"]);
/** Delimited tables — spreadsheet grid preview (not Office binary). */
const CSV = new Set(["csv", "tsv", "tab"]);
const PPTX = new Set(["pptx"]);
const VIDEO = new Set(["mp4", "webm", "mov"]);
const AUDIO = new Set(["mp3", "wav", "m4a", "ogg", "oga"]);
/** Legacy binary Office — browser engines cannot preview reliably. */
const UNSUPPORTED_OFFICE = new Set(["doc", "ppt", "pps", "pptm", "docm"]);
/**
 * Archives / opaque binaries — do not fetch as text or raw for preview.
 * Compound suffixes like `tar.gz` are returned by extensionFromPath.
 */
const BINARY = new Set([
  "zip",
  "gz",
  "gzip",
  "tgz",
  "bz2",
  "xz",
  "zst",
  "lz4",
  "lzma",
  "7z",
  "rar",
  "tar",
  "tar.gz",
  "tar.bz2",
  "tar.xz",
  "tar.zst",
  "cab",
  "iso",
  "dmg",
  "exe",
  "dll",
  "so",
  "dylib",
  "bin",
  "dat",
  "wasm",
  "class",
  "pyc",
  "pyo",
  "o",
  "a",
  "lib",
  "pkl",
  "pickle",
  "joblib",
  "npy",
  "npz",
  "h5",
  "hdf5",
  "parquet",
  "feather",
  "arrow",
  "sqlite",
  "db",
  "onnx",
  "pt",
  "pth",
  "ckpt",
  "safetensors",
  // Images the browser cannot render as <img>
  "tif",
  "tiff",
  "heic",
  "heif",
  "raw",
  "cr2",
  "nef",
  "orf",
  "arw",
  "psd",
  "ai",
  "eps",
  "ico",
]);

/**
 * Text /preview allow-list. Unknown extensions must not fall through to text
 * (that would decode TIFF / other binaries as UTF-8).
 */
const TEXT = new Set([
  "txt",
  "text",
  "log",
  "out",
  "err",
  "nfo",
  "asc",
  "py",
  "pyi",
  "pyw",
  "ipynb",
  "ts",
  "tsx",
  "js",
  "jsx",
  "mjs",
  "cjs",
  "vue",
  "svelte",
  "astro",
  "go",
  "rs",
  "java",
  "kt",
  "kts",
  "scala",
  "groovy",
  "c",
  "cc",
  "cpp",
  "cxx",
  "h",
  "hh",
  "hpp",
  "hxx",
  "cs",
  "fs",
  "rb",
  "php",
  "swift",
  "dart",
  "lua",
  "pl",
  "pm",
  "r",
  "rmd",
  "rmarkdown",
  "sql",
  "sh",
  "bash",
  "zsh",
  "fish",
  "ps1",
  "bat",
  "cmd",
  "css",
  "scss",
  "sass",
  "less",
  "styl",
  "json",
  "jsonl",
  "jsonc",
  "ndjson",
  "yaml",
  "yml",
  "toml",
  "ini",
  "cfg",
  "conf",
  "env",
  "properties",
  "xml",
  "xsd",
  "xsl",
  "xslt",
  "dtd",
  "graphql",
  "gql",
  "proto",
  "lock",
  "npmrc",
  "editorconfig",
  "gitignore",
  "gitattributes",
  "dockerignore",
  "htaccess",
  "diff",
  "patch",
  "tex",
  "bib",
  "rst",
  "adoc",
  "org",
  "cmake",
  "gradle",
  "sbt",
]);

const TEXT_BASENAMES = new Set([
  "makefile",
  "gnumakefile",
  "dockerfile",
  "jenkinsfile",
  "procfile",
  "gemfile",
  "rakefile",
  "vagrantfile",
  "license",
  "licence",
  "copying",
  "authors",
  "contributors",
  "changelog",
  "readme",
  "notice",
  "todo",
]);

/** Longest-first so `file.tar.gz` → `tar.gz`, not `gz`. */
const COMPOUND_EXTENSIONS = ["tar.gz", "tar.bz2", "tar.xz", "tar.zst"] as const;

export function extensionFromPath(path: string | null | undefined): string {
  const lower = (path || "").toLowerCase();
  for (const compound of COMPOUND_EXTENSIONS) {
    if (lower.endsWith(`.${compound}`)) return compound;
  }
  if (!lower.includes(".")) return "";
  return lower.slice(lower.lastIndexOf(".") + 1);
}

export function previewKindFromPath(path: string | null | undefined): PreviewKind {
  const ext = extensionFromPath(path);
  const base = (path || "").split(/[/\\]/).pop()?.toLowerCase() || "";
  if (!ext) {
    const extMatch = matchPreviewContribution("", base);
    if (extMatch) return extMatch.id;
    return TEXT_BASENAMES.has(base) ? "text" : "binary";
  }
  const extMatch = matchPreviewContribution(ext, base);
  if (extMatch) return extMatch.id;
  if (MARKDOWN.has(ext)) return "markdown";
  if (HTML.has(ext)) return "html";
  if (SVG.has(ext)) return "svg";
  if (IMAGE.has(ext)) return "image";
  if (PDF.has(ext)) return "pdf";
  if (DOCX.has(ext)) return "docx";
  if (EXCEL.has(ext)) return "excel";
  if (CSV.has(ext)) return "csv";
  if (PPTX.has(ext)) return "pptx";
  if (VIDEO.has(ext)) return "video";
  if (AUDIO.has(ext)) return "audio";
  if (UNSUPPORTED_OFFICE.has(ext)) return "unsupported_office";
  if (BINARY.has(ext)) return "binary";
  if (TEXT.has(ext) || isRegisteredTextExtension(ext)) return "text";
  return "binary";
}

/** Kinds the preview pane loads itself as binary from /api/filesystem/raw. */
export function usesRawBinary(kind: PreviewKind): boolean {
  const contrib = getPreviewContribution(kind);
  if (contrib) return contrib.fetchMode === "signed-url" || contrib.fetchMode === "array-buffer";
  return (
    kind === "image" ||
    kind === "pdf" ||
    kind === "docx" ||
    kind === "excel" ||
    kind === "pptx" ||
    kind === "video" ||
    kind === "audio"
  );
}

/** Media that should stream via signed raw URL + HTTP Range (not full blob). */
export function usesStreamableMedia(kind: PreviewKind): boolean {
  return kind === "video" || kind === "audio";
}

/**
 * Preview kinds that can use a signed /raw URL directly as element/viewer src
 * (browser may Range / progressive-load). docx / pptx get one ArrayBuffer instead: their
 * parsers would otherwise re-download the URL on every re-render.
 */
export function usesDirectRawUrl(kind: PreviewKind): boolean {
  const contrib = getPreviewContribution(kind);
  if (contrib) return contrib.fetchMode === "signed-url";
  return (
    kind === "video" ||
    kind === "audio" ||
    kind === "image" ||
    kind === "pdf" ||
    kind === "excel"
  );
}

/** Kinds whose source text is fetched (via `fetchWorkspaceText`) and handed to the pane. */
export function usesTextPreview(kind: PreviewKind): boolean {
  const contrib = getPreviewContribution(kind);
  if (contrib) return contrib.fetchMode === "text" || contrib.fetchMode === "text-head";
  return kind === "markdown" || kind === "text" || kind === "csv";
}

/** Text kinds that should only fetch the leading bytes (e.g. sequence files). */
export function usesHeadTextPreview(kind: PreviewKind): boolean {
  return getPreviewContribution(kind)?.fetchMode === "text-head";
}

/** Preview surfaces that expose selectable text for Composer 划词引用. */
export function isQuotablePreviewKind(kind: PreviewKind): boolean {
  const contrib = getPreviewContribution(kind);
  if (contrib) return Boolean(contrib.quotable);
  return (
    kind === "markdown" ||
    kind === "text" ||
    kind === "pdf" ||
    kind === "docx" ||
    kind === "pptx" ||
    kind === "html"
  );
}

/** Path-row type caption (English, matching common preview chrome). */
export function previewKindLabel(kind: PreviewKind): string {
  const contrib = getPreviewContribution(kind);
  if (contrib) return contrib.label;
  switch (kind) {
    case "markdown":
      return "Markdown";
    case "html":
    case "svg":
      return "HTML";
    case "image":
      return "Image";
    case "pdf":
      return "PDF";
    case "docx":
      return "Word";
    case "excel":
      return "Excel";
    case "csv":
      return "CSV";
    case "pptx":
      return "PowerPoint";
    case "video":
      return "Video";
    case "audio":
      return "Audio";
    case "text":
      return "Text";
    case "unsupported_office":
    case "binary":
    default:
      return "";
  }
}

/** @deprecated Use molstarFormatFromExt — kept for existing call sites. */
export function proteinFormatFromExt(ext: string): string {
  if (ext === "mmcif" || ext === "cif" || ext === "mcif") return "mmcif";
  if (ext === "mol") return "mol";
  if (ext === "sdf" || ext === "sd") return "sdf";
  if (ext === "mol2") return "mol2";
  if (ext === "pdbqt") return "pdbqt";
  if (ext === "gro") return "gro";
  if (ext === "xyz") return "xyz";
  if (ext === "pqr" || ext === "ent") return "pdb";
  return "pdb";
}
