export interface DataTransferEntryLike {
  isDirectory?: boolean;
  name?: string;
}

export interface DataTransferItemLike {
  kind: string;
  getAsFile(): File | null;
  webkitGetAsEntry?: () => DataTransferEntryLike | null;
}

export interface DataTransferFilesLike {
  files?: ArrayLike<File> | null;
  items?: ArrayLike<DataTransferItemLike> | null;
}

export interface ClipboardDataLike extends DataTransferFilesLike {
  getData(format: string): string;
}

export type ComposerPasteAction =
  | { kind: "files"; files: File[] }
  | { kind: "text"; text: string }
  | { kind: "noop" };

export interface ClassifyPasteOptions {
  allowAttachments: boolean;
}

interface ExtractedDataTransferFiles {
  files: File[];
  directoryNames: string[];
}

interface ParsedHtmlClipboard {
  hasImage: boolean;
  text: string;
  imgSrcs: string[];
}

/**
 * 剪贴板里可能作为伴随渲染快照出现的全部图片扩展名（含 macOS Keynote/Office 的 TIFF/BMP 等）。
 * 注意：不同于 useComposerWorkspaceFiles 中“可渲染缩略图且后端支持的图片类型”，这里必须覆盖 TIFF/BMP 等，
 * 避免 macOS Office 复制文字附带 image.tiff 时被误判成“非图片真实文件”而上传。
 */
const CLIPBOARD_IMAGE_EXTENSIONS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".gif",
  ".bmp",
  ".tif",
  ".tiff",
  ".heic",
  ".heif",
  ".avif",
  ".ico",
  ".svg",
]);

const STANDALONE_IMAGE_URL_RE = /^(?:https?:\/\/|file:\/\/|data:image\/)\S+$/i;

function normalizeLineEndings(text: string): string {
  return text.replace(/\r\n?/g, "\n");
}

function normalizedMime(type: string | undefined): string {
  return type?.split(";")[0]?.trim().toLowerCase() ?? "";
}

export function isClipboardImageFile(file: Pick<File, "name" | "type">): boolean {
  const mime = normalizedMime(file.type);
  if (mime.startsWith("image/")) return true;
  if (mime && mime !== "application/octet-stream") return false;
  const lower = file.name.trim().toLowerCase();
  const dot = lower.lastIndexOf(".");
  return dot > 0 && CLIPBOARD_IMAGE_EXTENSIONS.has(lower.slice(dot));
}

function extractFilesWithMeta(
  dataTransfer: DataTransferFilesLike | null | undefined,
): ExtractedDataTransferFiles {
  if (!dataTransfer) return { files: [], directoryNames: [] };
  const items = Array.from(dataTransfer.items ?? []);
  if (items.length > 0) {
    const files: File[] = [];
    const directoryNames: string[] = [];
    let sawFileItem = false;
    for (const item of items) {
      if (item.kind !== "file") continue;
      sawFileItem = true;
      const entry = item.webkitGetAsEntry?.();
      if (entry?.isDirectory) {
        if (entry.name?.trim()) directoryNames.push(entry.name.trim());
        continue;
      }
      const file = item.getAsFile();
      if (file) files.push(file);
    }
    if (files.length > 0 || sawFileItem) {
      return { files, directoryNames };
    }
  }
  return {
    files: Array.from(dataTransfer.files ?? []),
    directoryNames: [],
  };
}

/** 从剪贴板或拖拽 DataTransfer 提取真实文件并跳过目录条目。 */
export function extractDataTransferFiles(
  dataTransfer: DataTransferFilesLike | null | undefined,
): File[] {
  return extractFilesWithMeta(dataTransfer).files;
}

function basenameFromClipboardLine(line: string): string {
  let cleaned = line.trim();
  if (/^file:\/\//i.test(cleaned)) {
    cleaned = cleaned.replace(/^file:\/+/i, "/");
    try {
      cleaned = decodeURIComponent(cleaned);
    } catch {
      // 保留原样
    }
  }
  const normalized = cleaned.replace(/\\/g, "/").replace(/\/+$/, "");
  const slash = normalized.lastIndexOf("/");
  return slash >= 0 ? normalized.slice(slash + 1) : normalized;
}

function plainMatchesNames(plain: string, expectedNames: readonly string[]): boolean {
  const names = expectedNames.map((name) => name.trim().toLowerCase()).filter(Boolean);
  if (names.length === 0 || names.length !== expectedNames.length) return false;
  const lines = plain
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  if (lines.length !== names.length) return false;
  const lineBases = lines.map((line) => basenameFromClipboardLine(line).toLowerCase()).sort();
  const sortedNames = [...names].sort();
  return lineBases.every((base, index) => base === sortedNames[index]);
}

function parseHtmlClipboard(html: string): ParsedHtmlClipboard {
  if (!html.trim()) return { hasImage: false, text: "", imgSrcs: [] };
  if (typeof DOMParser === "undefined") {
    const hasImage = /<img\b/i.test(html);
    const text = normalizeLineEndings(
      html
        .replace(/<(style|script|noscript|title)[^>]*>[\s\S]*?<\/\1>/gi, "")
        .replace(/<br\s*\/?>/gi, "\n")
        .replace(/<[^>]+>/g, ""),
    )
      .replace(/\u00a0/g, " ")
      .trim();
    return { hasImage, text, imgSrcs: [] };
  }
  const doc = new DOMParser().parseFromString(html, "text/html");
  const body = doc.body;
  if (!body) return { hasImage: false, text: "", imgSrcs: [] };
  body.querySelectorAll("style, script, noscript, title, meta, link").forEach((el) => el.remove());
  const imgSrcs: string[] = [];
  const imgs = body.querySelectorAll("img");
  imgs.forEach((img) => {
    const attrSrc = img.getAttribute("src")?.trim();
    if (attrSrc) imgSrcs.push(attrSrc);
    const resolvedSrc = img.src?.trim();
    if (resolvedSrc && resolvedSrc !== attrSrc) imgSrcs.push(resolvedSrc);
  });
  body.querySelectorAll("br").forEach((br) => br.replaceWith("\n"));
  const text = normalizeLineEndings(body.textContent ?? "")
    .replace(/\u00a0/g, " ")
    .trim();
  return { hasImage: imgs.length > 0, text, imgSrcs };
}

function plainMatchesImageReference(
  trimmedPlain: string,
  htmlInfo: ParsedHtmlClipboard,
  files: readonly File[],
): boolean {
  if (!trimmedPlain || trimmedPlain.includes("\n")) return false;
  if (htmlInfo.imgSrcs.includes(trimmedPlain)) return true;
  if (STANDALONE_IMAGE_URL_RE.test(trimmedPlain)) return true;
  return plainMatchesNames(
    trimmedPlain,
    files.map((file) => file.name),
  );
}

/**
 * 结合多格式载荷特征判定 Composer 粘贴意图（附件 vs 文本 vs 拦截忽略）：
 * - PPT/WPS/Keynote/Excel/Word/思维导图复制文字时会同时写入 text/plain + text/html + 渲染快照 image.png，
 *   此类伴随图片必须让位给文本，避免“复制文字变图片”；
 * - 同时保住 macOS Finder 复制真实文件（含单/多张图片，无 text/html 且 text/plain 为文件名列表）
 *   以及浏览器右键「复制图片」（text/html 仅含 <img> 无正文文本）的附件上传路径。
 */
export function classifyComposerPaste(
  clipboardData: ClipboardDataLike | null | undefined,
  options: ClassifyPasteOptions,
): ComposerPasteAction {
  if (!clipboardData) return { kind: "noop" };

  const rawPlain = clipboardData.getData("text/plain") ?? "";
  const plain = normalizeLineEndings(rawPlain);
  const trimmedPlain = plain.trim();
  const html = clipboardData.getData("text/html") ?? "";
  const hasHtml = html.trim().length > 0;

  const { files, directoryNames } = options.allowAttachments
    ? extractFilesWithMeta(clipboardData)
    : { files: [], directoryNames: [] };

  if (files.length > 0) {
    if (files.some((file) => !isClipboardImageFile(file))) {
      return { kind: "files", files };
    }

    if (!trimmedPlain) {
      return { kind: "files", files };
    }

    const expectedNames = [...files.map((file) => file.name), ...directoryNames];
    if (!hasHtml && plainMatchesNames(plain, expectedNames)) {
      return { kind: "files", files };
    }

    if (hasHtml) {
      const htmlInfo = parseHtmlClipboard(html);
      if (
        htmlInfo.hasImage &&
        !htmlInfo.text &&
        plainMatchesImageReference(trimmedPlain, htmlInfo, files)
      ) {
        return { kind: "files", files };
      }
    }

    return { kind: "text", text: plain };
  }

  if (plain.length > 0) {
    return { kind: "text", text: plain };
  }

  if (hasHtml) {
    const htmlInfo = parseHtmlClipboard(html);
    if (htmlInfo.text.length > 0) {
      return { kind: "text", text: htmlInfo.text };
    }
  }

  return { kind: "noop" };
}
