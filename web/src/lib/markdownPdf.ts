import "katex/dist/katex.min.css";
import {
  hydrateWorkspaceImages,
  revokeObjectUrls,
  waitForImages,
} from "@/composables/hydrateWorkspaceImages";
import { renderMarkdown, renderMermaidIn } from "@/composables/useMarkdownRender";
import { t } from "@/i18n";

const PRINT_FRAME_ATTR = "data-atlas-pdf-frame";
const CLEANUP_FALLBACK_MS = 60_000;
const FONTS_READY_TIMEOUT_MS = 3_000;
const IMAGES_READY_TIMEOUT_MS = 8_000;

/** Self-contained A4 print stylesheet — vector text, anti-slicing pagination, light code palette. */
export const PRINT_CSS = `
@page {
  size: A4 portrait;
  margin: 14mm 14mm 16mm 14mm;
}
html,
body {
  margin: 0;
  padding: 0;
  background: #ffffff;
  color: #0f1115;
  counter-reset: katexEqnNo mmlEqnNo;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}
.atlas-md-pdf-root {
  box-sizing: border-box;
  width: 100%;
  margin: 0;
  padding: 0;
  background: #ffffff;
  color: #0f1115;
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif;
  font-size: 13px;
  font-weight: 400;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.atlas-md-pdf-root * {
  box-sizing: border-box;
}
.atlas-md-pdf-root strong {
  font-weight: 600;
}
.atlas-md-pdf-root h1,
.atlas-md-pdf-root h2,
.atlas-md-pdf-root h3,
.atlas-md-pdf-root h4,
.atlas-md-pdf-root h5,
.atlas-md-pdf-root h6 {
  color: #0f1115;
  break-after: avoid;
  page-break-after: avoid;
}
.atlas-md-pdf-root h1,
.atlas-md-pdf-root h2,
.atlas-md-pdf-root h3 {
  margin: 22px 0 10px;
  font-weight: 700;
}
.atlas-md-pdf-root h1 {
  font-size: 20px;
  line-height: 1.4;
  padding-bottom: 6px;
  border-bottom: 1pt solid rgba(15, 17, 21, 0.14);
}
.atlas-md-pdf-root h2 {
  font-size: 16.5px;
  line-height: 1.42;
}
.atlas-md-pdf-root h3 {
  font-size: 14.5px;
  line-height: 1.45;
}
.atlas-md-pdf-root h4,
.atlas-md-pdf-root h5,
.atlas-md-pdf-root h6 {
  margin: 14px 0 8px;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
}
.atlas-md-pdf-root p {
  margin: 10px 0;
  orphans: 3;
  widows: 3;
}
.atlas-md-pdf-root p:has(> img:only-child) {
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root ul,
.atlas-md-pdf-root ol {
  margin: 10px 0;
  padding-left: 20px;
}
.atlas-md-pdf-root li {
  orphans: 3;
  widows: 3;
}
.atlas-md-pdf-root li:not(:first-child) {
  margin-top: 4px;
}
.atlas-md-pdf-root li::marker {
  color: #61666b;
}
.atlas-md-pdf-root ul.contains-task-list,
.atlas-md-pdf-root ul:has(> li.task-list-item) {
  list-style: none;
  padding-left: 2px;
}
.atlas-md-pdf-root li.task-list-item {
  list-style: none;
  display: flex;
  align-items: flex-start;
}
.atlas-md-pdf-root li.task-list-item input.task-list-item-checkbox {
  margin: 4px 8px 0 0;
  flex: none;
}
.atlas-md-pdf-root hr {
  display: block;
  height: 0.5pt;
  margin: 20px 0;
  border: none;
  background: rgba(15, 17, 21, 0.14);
}
.atlas-md-pdf-root blockquote {
  margin: 12px 0;
  padding: 2px 0 2px 12px;
  border-left: 2.5pt solid #9ba0a9;
  color: #374151;
  background: transparent;
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root a {
  color: #2563eb;
  font-weight: 500;
  text-decoration: none;
}
.atlas-md-pdf-root :not(pre) > code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.875em;
  background: #f5f6f8;
  color: #111827;
  padding: 1px 4px;
  border: 0.5pt solid #e2e5ec;
  border-radius: 4px;
}
.atlas-md-pdf-root .code-scroll {
  margin: 12px 0;
  background: #f8f9fb;
  border: 0.5pt solid #e5e7eb;
  border-radius: 8px;
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root .code-block-head {
  display: flex;
  align-items: center;
  padding: 5px 12px;
  background: #f1f3f6;
  border-bottom: 0.5pt solid #e5e7eb;
  border-top-left-radius: 8px;
  border-top-right-radius: 8px;
}
.atlas-md-pdf-root .code-block-head--no-lang,
.atlas-md-pdf-root .code-copy,
.atlas-md-pdf-root .mermaid-actions {
  display: none !important;
}
.atlas-md-pdf-root .code-lang {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px;
  color: #4b5563;
}
.atlas-md-pdf-root .code-scroll-body {
  overflow: visible;
}
.atlas-md-pdf-root pre {
  margin: 12px 0;
  padding: 12px;
  overflow: visible;
  background: #f8f9fb;
  border-radius: 8px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px;
  line-height: 1.55;
  color: #1f2937;
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root .code-scroll pre {
  margin: 0;
  background: transparent;
  border-radius: 0;
}
.atlas-md-pdf-root pre code {
  padding: 0;
  background: transparent;
  color: #1f2937;
}
/* Light-mode highlight.js token palette for crisp printing */
.atlas-md-pdf-root .hljs-comment,
.atlas-md-pdf-root .hljs-quote { color: #6b7280; font-style: italic; }
.atlas-md-pdf-root .hljs-keyword,
.atlas-md-pdf-root .hljs-selector-tag,
.atlas-md-pdf-root .hljs-subst { color: #7c3aed; font-weight: 500; }
.atlas-md-pdf-root .hljs-number,
.atlas-md-pdf-root .hljs-literal,
.atlas-md-pdf-root .hljs-variable,
.atlas-md-pdf-root .hljs-template-variable { color: #0f766e; }
.atlas-md-pdf-root .hljs-string,
.atlas-md-pdf-root .hljs-doctag { color: #b45309; }
.atlas-md-pdf-root .hljs-title,
.atlas-md-pdf-root .hljs-section,
.atlas-md-pdf-root .hljs-selector-id { color: #1d4ed8; font-weight: 600; }
.atlas-md-pdf-root .hljs-type,
.atlas-md-pdf-root .hljs-built_in,
.atlas-md-pdf-root .hljs-builtin-name { color: #0369a1; }
.atlas-md-pdf-root .hljs-attr,
.atlas-md-pdf-root .hljs-attribute,
.atlas-md-pdf-root .hljs-name { color: #be123c; }

.atlas-md-pdf-root .md-table-wrap {
  width: 100%;
  margin: 14px 0;
  overflow: visible;
}
.atlas-md-pdf-root table {
  border-collapse: collapse;
  width: 100%;
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
}
.atlas-md-pdf-root thead {
  display: table-header-group;
}
.atlas-md-pdf-root tr {
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root th,
.atlas-md-pdf-root td {
  border: none;
  border-bottom: 0.5pt solid rgba(15, 17, 21, 0.14);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.atlas-md-pdf-root th:first-child,
.atlas-md-pdf-root td:first-child {
  padding-left: 2px;
}
.atlas-md-pdf-root th:last-child,
.atlas-md-pdf-root td:last-child {
  padding-right: 2px;
}
.atlas-md-pdf-root th {
  font-weight: 600;
  background: #f6f7f9;
  border-bottom: 1pt solid rgba(15, 17, 21, 0.24);
}
.atlas-md-pdf-root table code {
  font-size: 10.5px;
}
.atlas-md-pdf-root figure,
.atlas-md-pdf-root .mermaid-frame,
.atlas-md-pdf-root pre.mermaid,
.atlas-md-pdf-root .katex-display {
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root pre.mermaid {
  margin: 12px 0;
  padding: 8px 0;
  background: transparent;
  text-align: center;
  overflow: visible;
}
.atlas-md-pdf-root img {
  display: block;
  width: auto;
  max-width: 100%;
  height: auto;
  max-height: 230mm;
  margin: 12px auto;
  object-fit: contain;
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root svg {
  max-width: 100% !important;
  max-height: 225mm;
  height: auto !important;
  break-inside: avoid;
  page-break-inside: avoid;
}
.atlas-md-pdf-root details {
  margin: 12px 0;
  padding: 6px 10px;
  border: 0.5pt solid rgba(15, 17, 21, 0.16);
  border-radius: 6px;
}
.atlas-md-pdf-root > *:first-child,
.atlas-md-pdf-root p:first-child {
  margin-top: 0 !important;
}
.atlas-md-pdf-root > *:last-child,
.atlas-md-pdf-root p:last-child {
  margin-bottom: 0 !important;
}
`;

let activePrintCleanup: (() => void) | null = null;

/** Strip markdown/pdf extensions so the browser's "Save as PDF" dialog suggests `<base>.pdf`. */
export function pdfTitleFrom(name: string): string {
  const cleaned = String(name || "")
    .trim()
    .replace(/\.(md|markdown|mdx|pdf)$/i, "")
    .trim();
  return cleaned || "document";
}

function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function resolveCssUrls(cssText: string, baseHref: string): string {
  return cssText.replace(/url\(\s*(['"]?)([^)'"]+)\1\s*\)/gi, (match, quote, rawUrl) => {
    const trimmed = String(rawUrl || "").trim();
    if (
      !trimmed ||
      trimmed.startsWith("data:") ||
      trimmed.startsWith("#") ||
      /^[a-z][a-z0-9+.-]*:/i.test(trimmed)
    ) {
      return match;
    }
    try {
      const resolved = new URL(trimmed, baseHref).href;
      return `url(${quote}${resolved}${quote})`;
    } catch {
      return match;
    }
  });
}

/**
 * Extract loaded KaTeX `@font-face` and `.katex*` rules from the parent document
 * so math expressions render identically inside the isolated print iframe without
 * pulling in the SPA's dark theme or layout chrome.
 */
export function collectKatexCss(): string {
  const chunks: string[] = [];
  const fallbackBase = document.baseURI || window.location.href;
  for (const sheet of Array.from(document.styleSheets)) {
    let rules: CSSRuleList;
    try {
      rules = sheet.cssRules;
    } catch {
      continue;
    }
    const baseHref = sheet.href || fallbackBase;
    for (const rule of Array.from(rules)) {
      const text = rule.cssText || "";
      if (!text) continue;
      if (text.startsWith("@font-face") && /katex/i.test(text)) {
        chunks.push(resolveCssUrls(text, baseHref));
      } else if (/\.katex\b/i.test(text)) {
        chunks.push(resolveCssUrls(text, baseHref));
      }
    }
  }
  return chunks.join("\n");
}

export function buildPrintDocumentHtml(options: {
  title: string;
  bodyHtml: string;
  katexCss?: string;
  baseHref?: string;
}): string {
  const baseTag = options.baseHref
    ? `<base href="${escapeHtmlAttr(options.baseHref)}">`
    : "";
  const katexStyle = options.katexCss ? `<style>${options.katexCss}</style>` : "";
  return [
    "<!doctype html>",
    '<html lang="zh-CN">',
    "<head>",
    '<meta charset="utf-8">',
    baseTag,
    `<title>${escapeHtmlAttr(options.title)}</title>`,
    katexStyle,
    `<style>${PRINT_CSS}</style>`,
    "</head>",
    "<body>",
    `<article class="atlas-md-pdf-root markdown-body">${options.bodyHtml}</article>`,
    "</body>",
    "</html>",
  ].join("\n");
}

function waitFrames(win: Window, count = 2): Promise<void> {
  return new Promise((resolve) => {
    const raf = win.requestAnimationFrame?.bind(win) ?? ((cb: FrameRequestCallback) => setTimeout(cb, 16));
    const step = (left: number) => {
      if (left <= 0) {
        resolve();
        return;
      }
      raf(() => step(left - 1));
    };
    step(count);
  });
}

async function waitForFonts(doc: Document): Promise<void> {
  const ready = (doc as Document & { fonts?: { ready?: Promise<unknown> } }).fonts?.ready;
  if (!ready) return;
  await Promise.race([
    ready.catch(() => undefined),
    new Promise<void>((resolve) => setTimeout(resolve, FONTS_READY_TIMEOUT_MS)),
  ]);
}

function mountExportMask(): HTMLElement {
  const mask = document.createElement("div");
  Object.assign(mask.style, {
    position: "fixed",
    inset: "0",
    zIndex: "2147483647",
    display: "grid",
    placeItems: "center",
    background: "color-mix(in srgb, #0f1115 35%, transparent)",
    color: "#fff",
    fontSize: "14px",
    fontFamily: "system-ui, sans-serif",
    pointerEvents: "none",
  });
  mask.textContent = t("preview.exportingPdf");
  document.body.append(mask);
  return mask;
}

function createPrintIframe(): HTMLIFrameElement {
  const iframe = document.createElement("iframe");
  iframe.setAttribute(PRINT_FRAME_ATTR, "true");
  iframe.setAttribute("aria-hidden", "true");
  // Keep off-screen with real A4 width rather than display:none so Safari/Chromium lay out content before print().
  Object.assign(iframe.style, {
    position: "fixed",
    left: "-10000px",
    top: "0",
    width: "794px",
    height: "1123px",
    border: "0",
    opacity: "0",
    pointerEvents: "none",
  });
  document.body.append(iframe);
  return iframe;
}

function registerPrintCleanup(
  iframeWin: Window,
  iframe: HTMLIFrameElement,
  previousTitle: string,
  urlsToRevoke: string[],
): () => void {
  let cleaned = false;
  let fallbackTimer: ReturnType<typeof setTimeout> | null = null;

  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    if (fallbackTimer !== null) {
      clearTimeout(fallbackTimer);
      fallbackTimer = null;
    }
    iframeWin.removeEventListener("afterprint", cleanup);
    window.removeEventListener("afterprint", cleanup);
    document.title = previousTitle;
    iframe.remove();
    revokeObjectUrls(urlsToRevoke);
    if (activePrintCleanup === cleanup) {
      activePrintCleanup = null;
    }
  };

  activePrintCleanup = cleanup;
  iframeWin.addEventListener("afterprint", cleanup, { once: true });
  window.addEventListener("afterprint", cleanup, { once: true });
  fallbackTimer = setTimeout(cleanup, CLEANUP_FALLBACK_MS);
  return cleanup;
}

/** Export markdown source as a vector-text PDF via an isolated browser print iframe. */
export async function downloadMarkdownAsPdf(options: {
  filename: string;
  content: string;
  projectId?: string | null;
  sessionId?: string | null;
  basePath?: string | null;
  authToken?: string | null;
}): Promise<void> {
  const content = options.content ?? "";
  if (!content.trim()) {
    throw new Error(t("preview.noMarkdown"));
  }

  activePrintCleanup?.();

  const title = pdfTitleFrom(options.filename);
  const mask = mountExportMask();
  let imageUrls: string[] = [];
  let iframe: HTMLIFrameElement | null = null;
  let printStarted = false;

  try {
    const stage = document.createElement("div");
    stage.innerHTML = renderMarkdown(content, { filePathChips: false });

    try {
      await renderMermaidIn(stage, "neutral");
    } catch {
      // Mermaid syntax issues should not block PDF export.
    }

    try {
      // Materialize workspace images as data URLs so the isolated print iframe needs no extra auth requests.
      imageUrls = await hydrateWorkspaceImages(
        stage,
        {
          authToken: options.authToken,
          projectId: options.projectId,
          sessionId: options.sessionId,
          basePath: options.basePath,
        },
        { asDataUrl: true },
      );
    } catch {
      // Missing workspace images should not block PDF export.
    }

    const html = buildPrintDocumentHtml({
      title,
      bodyHtml: stage.innerHTML,
      katexCss: collectKatexCss(),
      baseHref: document.baseURI || window.location.href,
    });

    iframe = createPrintIframe();
    const iframeWin = iframe.contentWindow;
    const iframeDoc = iframe.contentDocument;
    if (!iframeWin || !iframeDoc) {
      throw new Error("Print frame unavailable");
    }

    iframeDoc.open();
    iframeDoc.write(html);
    iframeDoc.close();

    await Promise.race([
      waitForImages(iframeDoc.body),
      new Promise<void>((resolve) => setTimeout(resolve, IMAGES_READY_TIMEOUT_MS)),
    ]);
    await waitForFonts(iframeDoc);
    await waitFrames(iframeWin, 2);

    // Clear the overlay before invoking the browser print preview dialog.
    mask.remove();

    const cleanup = registerPrintCleanup(iframeWin, iframe, document.title, imageUrls);
    document.title = title;
    printStarted = true;
    try {
      iframeWin.focus();
      iframeWin.print();
    } catch (err) {
      cleanup();
      throw err;
    }
  } finally {
    mask.remove();
    if (!printStarted) {
      iframe?.remove();
      revokeObjectUrls(imageUrls);
    }
  }
}
