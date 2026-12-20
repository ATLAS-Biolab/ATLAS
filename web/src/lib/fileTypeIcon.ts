/** File-tree / artifact icon + tone + format badge by extension. */
import { getRegisteredFileTypeIcon } from "@/extensions/registry";

export type FileIconTone =
  | "neutral"
  | "doc"
  | "pdf"
  | "word"
  | "excel"
  | "ppt"
  | "image"
  | "code"
  | "data"
  | "media"
  | "web"
  | "science"
  | "archive";

export interface FileTypeIcon {
  name: string;
  tone: FileIconTone;
  /** Short format label shown on the icon (e.g. DOC / XLS / PPT / PDF). */
  badge?: string;
}

const EXT_ICON: Record<string, FileTypeIcon> = {
  // documents
  md: { name: "i-doc", tone: "doc", badge: "MD" },
  markdown: { name: "i-doc", tone: "doc", badge: "MD" },
  mdx: { name: "i-doc", tone: "doc", badge: "MD" },
  txt: { name: "i-doc", tone: "doc", badge: "TXT" },
  rtf: { name: "i-doc", tone: "doc", badge: "RTF" },
  pdf: { name: "i-pdf", tone: "pdf", badge: "PDF" },
  doc: { name: "i-doc", tone: "word", badge: "DOC" },
  docx: { name: "i-doc", tone: "word", badge: "DOC" },
  docm: { name: "i-doc", tone: "word", badge: "DOC" },
  ppt: { name: "i-slides", tone: "ppt", badge: "PPT" },
  pptx: { name: "i-slides", tone: "ppt", badge: "PPT" },
  pps: { name: "i-slides", tone: "ppt", badge: "PPT" },
  xls: { name: "i-table", tone: "excel", badge: "XLS" },
  xlsx: { name: "i-table", tone: "excel", badge: "XLS" },
  csv: { name: "i-table", tone: "excel", badge: "CSV" },
  tsv: { name: "i-table", tone: "excel", badge: "TSV" },

  // web
  html: { name: "i-globe", tone: "web", badge: "HTML" },
  htm: { name: "i-globe", tone: "web", badge: "HTML" },
  css: { name: "i-code", tone: "web", badge: "CSS" },
  scss: { name: "i-code", tone: "web", badge: "CSS" },

  // code
  py: { name: "i-code", tone: "code", badge: "PY" },
  ts: { name: "i-code", tone: "code", badge: "TS" },
  tsx: { name: "i-code", tone: "code", badge: "TSX" },
  js: { name: "i-code", tone: "code", badge: "JS" },
  jsx: { name: "i-code", tone: "code", badge: "JSX" },
  vue: { name: "i-code", tone: "code", badge: "VUE" },
  go: { name: "i-code", tone: "code", badge: "GO" },
  rs: { name: "i-code", tone: "code", badge: "RS" },
  java: { name: "i-code", tone: "code", badge: "JAVA" },
  c: { name: "i-code", tone: "code", badge: "C" },
  cpp: { name: "i-code", tone: "code", badge: "C++" },
  h: { name: "i-code", tone: "code", badge: "H" },
  sh: { name: "i-terminal", tone: "code", badge: "SH" },
  bash: { name: "i-terminal", tone: "code", badge: "SH" },
  zsh: { name: "i-terminal", tone: "code", badge: "SH" },
  r: { name: "i-rlang", tone: "code", badge: "R" },
  rmd: { name: "i-rlang", tone: "code", badge: "RMD" },
  rmarkdown: { name: "i-rlang", tone: "code", badge: "RMD" },
  sql: { name: "i-db", tone: "data", badge: "SQL" },

  // data / config
  json: { name: "i-json", tone: "data", badge: "JSON" },
  jsonl: { name: "i-json", tone: "data", badge: "JSON" },
  yaml: { name: "i-layers", tone: "data", badge: "YML" },
  yml: { name: "i-layers", tone: "data", badge: "YML" },
  toml: { name: "i-layers", tone: "data", badge: "TOML" },
  xml: { name: "i-xml", tone: "data", badge: "XML" },
  xsd: { name: "i-xml", tone: "data", badge: "XSD" },
  xsl: { name: "i-xml", tone: "data", badge: "XSL" },
  xslt: { name: "i-xml", tone: "data", badge: "XSL" },
  parquet: { name: "i-db", tone: "data", badge: "PQ" },

  // images
  png: { name: "i-image", tone: "image", badge: "PNG" },
  jpg: { name: "i-image", tone: "image", badge: "JPG" },
  jpeg: { name: "i-image", tone: "image", badge: "JPG" },
  gif: { name: "i-image", tone: "image", badge: "GIF" },
  webp: { name: "i-image", tone: "image", badge: "WEBP" },
  svg: { name: "i-image", tone: "image", badge: "SVG" },
  bmp: { name: "i-image", tone: "image", badge: "BMP" },
  ico: { name: "i-image", tone: "image", badge: "ICO" },

  // media
  mp4: { name: "i-video", tone: "media", badge: "MP4" },
  webm: { name: "i-video", tone: "media", badge: "WEBM" },
  mov: { name: "i-video", tone: "media", badge: "MOV" },
  mkv: { name: "i-video", tone: "media", badge: "MKV" },
  avi: { name: "i-video", tone: "media", badge: "AVI" },
  mp3: { name: "i-audio", tone: "media", badge: "MP3" },
  wav: { name: "i-audio", tone: "media", badge: "WAV" },
  m4a: { name: "i-audio", tone: "media", badge: "M4A" },
  ogg: { name: "i-audio", tone: "media", badge: "OGG" },
  oga: { name: "i-audio", tone: "media", badge: "OGG" },
  flac: { name: "i-audio", tone: "media", badge: "FLAC" },

  // archives
  zip: { name: "i-archive", tone: "archive", badge: "ZIP" },
  gz: { name: "i-archive", tone: "archive", badge: "GZ" },
  tgz: { name: "i-archive", tone: "archive", badge: "TGZ" },
  tar: { name: "i-archive", tone: "archive", badge: "TAR" },
  "7z": { name: "i-archive", tone: "archive", badge: "7Z" },
  rar: { name: "i-archive", tone: "archive", badge: "RAR" },
};

/** Formats that should always show a text badge (Office + PDF first). */
const BADGE_TONES = new Set<FileIconTone>([
  "pdf",
  "word",
  "excel",
  "ppt",
  "archive",
  "media",
  "web",
  "science",
]);

export function extensionOf(filename: string): string {
  const base = filename.split(/[/\\]/).pop() || "";
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1) return "";
  return base.slice(dot + 1).toLowerCase();
}

/** Split basename into `{ stem, ext }` so long filenames truncate before the extension. */
export function splitDisplayFilename(filename: string): { stem: string; ext: string } {
  const base = filename.split(/[/\\]/).pop() || filename;
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1 || base.length - dot > 12) {
    return { stem: base, ext: "" };
  }
  return { stem: base.slice(0, dot), ext: base.slice(dot) };
}

export function fileTypeIcon(filename: string): FileTypeIcon {
  const ext = extensionOf(filename);
  return getRegisteredFileTypeIcon(ext) || EXT_ICON[ext] || { name: "i-file", tone: "neutral" };
}

/** Approved colored SVGs for common file formats; other types keep their sprite glyph. */
export function fileTypeArtwork(filename: string): string | null {
  const info = fileTypeIcon(filename);
  let art: string | null = null;
  if (info.name === "i-pdf") art = "pdf";
  else if (info.name === "i-slides") art = "ppt";
  else if (info.name === "i-table") art = "sheet";
  else if (info.name === "i-globe") art = "html";
  else if (info.name === "i-json") art = "json";
  else if (info.name === "i-image") art = "image";
  else if (info.name === "i-code") art = "code";
  else if (info.name === "i-terminal") art = "terminal";
  else if (info.name === "i-rlang") art = "r";
  else if (info.name === "i-db") art = "db";
  else if (info.name === "i-xml") art = "xml";
  else if (info.name === "i-layers") art = "layers";
  else if (info.name === "i-video") art = "video";
  else if (info.name === "i-audio") art = "audio";
  else if (info.name === "i-archive") art = "archive";
  else if (info.name === "i-mol") art = "mol";
  else if (info.name === "i-flask") art = "fasta";
  else if (info.name === "i-doc" && info.tone === "word") art = "word";
  else if (info.name === "i-doc" && info.badge === "MD") art = "md";
  else if (info.name === "i-doc" && (info.badge === "TXT" || info.badge === "RTF")) art = "text";
  else if (info.name === "i-file") art = "file";
  return art ? `/file-icons/${art}.svg` : null;
}

/** Badge text when the format should be labeled on the icon. */
export function fileTypeBadge(filename: string): string | null {
  const info = fileTypeIcon(filename);
  if (!info.badge) return null;
  if (BADGE_TONES.has(info.tone)) return info.badge;
  // Also label common office-adjacent text formats
  if (info.tone === "doc" && ["MD", "RTF", "TXT"].includes(info.badge)) return info.badge;
  return null;
}

/** CSS modifier class for FilePanel / artifact lists: `ft-pdf`, `ft-word`, … */
export function fileTypeToneClass(filename: string): string {
  return `ft-${fileTypeIcon(filename).tone}`;
}
