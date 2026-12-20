import { normalizeWorkspacePath } from "@/composables/workspacePath";
import { shikiLangFromPath } from "@/lib/codeLanguage";

export const MIN_QUOTE_CHARS = 1;
export const MAX_QUOTE_CHARS = 8000;

export type QuoteSource =
  | { kind: "file"; path: string; fenceLang?: string }
  | { kind: "message" };

export type FileQuote = {
  path: string;
  excerpt: string;
  /** Wire fence language when it must not be inferred from the file extension. */
  fenceLang?: string;
};

/** Sentinel path for a quote taken from an agent reply (no workspace file). */
export const MESSAGE_QUOTE_PATH = "atlas-message";

/** ```lang:/workspace/... or ```quote:atlas-message — wire format for the agent, not the UI. */
const FILE_FENCE_RE =
  /(^|\n)(`{3,})([A-Za-z][\w+-]*):(\/(?:workspace|shared|public)[^\n]*|atlas-message)\n([\s\S]*?)\n\2(?=\n|$)/g;

export function isMessageQuote(quote: FileQuote): boolean {
  return quote.path === MESSAGE_QUOTE_PATH;
}

export function normalizeQuoteExcerpt(raw: string): string {
  const text = String(raw || "")
    .replace(/\u00a0/g, " ")
    .replace(/\r\n/g, "\n")
    .trim();
  if (text.length <= MAX_QUOTE_CHARS) return text;
  return `${text.slice(0, MAX_QUOTE_CHARS).trimEnd()}\n…`;
}

function fenceTicks(body: string): string {
  const runs = body.match(/`{3,}/g);
  const longest = runs ? Math.max(...runs.map((run) => run.length)) : 2;
  return "`".repeat(Math.max(3, longest + 1));
}

function wrapFence(info: string, body: string): string {
  const ticks = fenceTicks(body);
  return info ? `${ticks}${info}\n${body}\n${ticks}` : `${ticks}\n${body}\n${ticks}`;
}

export function fenceLangForPath(path: string): string {
  const lang = shikiLangFromPath(path);
  if (lang === "plaintext") return "text";
  if (lang === "mdx") return "markdown";
  return lang;
}

/** File quotes use ```lang:/workspace/... ; reply quotes use ```quote:atlas-message. */
export function formatSelectionQuote(raw: string, source: QuoteSource): string {
  const excerpt = normalizeQuoteExcerpt(raw);
  if (!excerpt) return "";
  if (source.kind === "message") return wrapFence(`quote:${MESSAGE_QUOTE_PATH}`, excerpt);
  const path = normalizeWorkspacePath(source.path);
  const lang = source.fenceLang || fenceLangForPath(path);
  return wrapFence(`${lang}:${path}`, excerpt);
}

export function appendQuoteToDraft(draft: string, quote: string): string {
  const chunk = quote.trim();
  if (!chunk) return draft;
  const trimmed = draft.trimEnd();
  return trimmed ? `${trimmed}\n\n${chunk}` : chunk;
}

export type QuotedContentPart =
  | { type: "text"; text: string }
  | { type: "quote"; quote: FileQuote };

export function splitFileQuoteFences(raw: string): QuotedContentPart[] {
  const text = String(raw || "").replace(/\r\n/g, "\n");
  if (!text) return [];
  const parts: QuotedContentPart[] = [];
  let last = 0;
  FILE_FENCE_RE.lastIndex = 0;
  let match: RegExpExecArray | null = FILE_FENCE_RE.exec(text);
  while (match) {
    const lead = match[1] || "";
    const before = text.slice(last, match.index + lead.length);
    if (before) parts.push({ type: "text", text: before });
    const excerpt = normalizeQuoteExcerpt(match[5] || "");
    const rawPath = (match[4] || "").trim();
    const path = rawPath === MESSAGE_QUOTE_PATH ? MESSAGE_QUOTE_PATH : normalizeWorkspacePath(rawPath);
    const fenceLang = match[3] || "";
    if (excerpt && path) {
      const quote: FileQuote = { path, excerpt };
      if (fenceLang === "image-edit") quote.fenceLang = fenceLang;
      parts.push({ type: "quote", quote });
    } else if (match[0]) parts.push({ type: "text", text: match[0] });
    last = match.index + match[0].length;
    match = FILE_FENCE_RE.exec(text);
  }
  const tail = text.slice(last);
  if (tail) parts.push({ type: "text", text: tail });
  return parts;
}

/** Drop the single newline that wraps each wire fence so chips stay inline. */
export function inlineQuoteParts(parts: QuotedContentPart[]): QuotedContentPart[] {
  const out: QuotedContentPart[] = [];
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    if (part.type === "quote") {
      out.push(part);
      continue;
    }
    let text = part.text;
    if (i > 0 && parts[i - 1]?.type === "quote" && text.startsWith("\n")) text = text.slice(1);
    if (i < parts.length - 1 && parts[i + 1]?.type === "quote" && text.endsWith("\n")) {
      text = text.slice(0, -1);
    }
    if (text) out.push({ type: "text", text });
  }
  return out;
}

export function parseFileQuoteFences(raw: string): { quotes: FileQuote[]; rest: string } {
  const parts = splitFileQuoteFences(raw);
  return {
    quotes: parts.filter((part): part is { type: "quote"; quote: FileQuote } => part.type === "quote").map(
      (part) => part.quote,
    ),
    rest: parts
      .filter((part): part is { type: "text"; text: string } => part.type === "text")
      .map((part) => part.text)
      .join("")
      .replace(/\n{3,}/g, "\n\n")
      .trim(),
  };
}

/** Fallback when the editor DOM is gone: fences then the typed draft. */
export function composeQuotedContent(draft: string, quotes: FileQuote[]): string {
  const fences = quotes
    .map((quote) =>
      formatSelectionQuote(
        quote.excerpt,
        isMessageQuote(quote)
          ? { kind: "message" }
          : { kind: "file", path: quote.path, fenceLang: quote.fenceLang },
      ),
    )
    .filter(Boolean);
  const body = draft.trimEnd();
  if (!fences.length) return body;
  if (!body) return fences.join("\n\n");
  return `${fences.join("\n\n")}\n\n${body}`;
}

function quoteFileName(path: string): string {
  const parts = path.replace(/\\/g, "/").replace(/\/+$/, "").split("/").filter(Boolean);
  return parts[parts.length - 1] || path;
}

/** Compact composer token: filename + the first few characters of the excerpt. */
export const QUOTE_CHIP_SNIPPET_CHARS = 16;

export function fileQuoteChipText(path: string, excerpt: string): string {
  const snippet = normalizeQuoteExcerpt(excerpt).replace(/\s+/g, " ");
  if (path === MESSAGE_QUOTE_PATH) {
    if (!snippet) return "";
    if (snippet.length <= QUOTE_CHIP_SNIPPET_CHARS) return snippet;
    return `${snippet.slice(0, QUOTE_CHIP_SNIPPET_CHARS)}…`;
  }
  const name = quoteFileName(path);
  if (!snippet) return name;
  if (snippet.length <= QUOTE_CHIP_SNIPPET_CHARS) return `${name} ${snippet}`;
  return `${name} ${snippet.slice(0, QUOTE_CHIP_SNIPPET_CHARS)}…`;
}

export function sameFileQuote(a: FileQuote, b: FileQuote): boolean {
  return a.path === b.path && a.excerpt === b.excerpt && (a.fenceLang || "") === (b.fenceLang || "");
}

export function quoteButtonPosition(
  rect: Pick<DOMRect, "top" | "left" | "right" | "bottom" | "width">,
  viewport: { width: number; height: number },
  size = { width: 72, height: 32 },
): { top: number; left: number } {
  const margin = 8;
  const gap = 8;
  let left = rect.left + rect.width / 2 - size.width / 2;
  left = Math.min(Math.max(margin, left), Math.max(margin, viewport.width - size.width - margin));
  let top = rect.top - size.height - gap;
  if (top < margin) top = Math.min(viewport.height - size.height - margin, rect.bottom + gap);
  return { top, left };
}
