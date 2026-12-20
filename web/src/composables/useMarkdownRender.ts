import MarkdownIt from "markdown-it";
import type Token from "markdown-it/lib/token.mjs";
import markdownItTaskLists from "markdown-it-task-lists";
import DOMPurify from "dompurify";
import type { Config as DomPurifyConfig } from "dompurify";
import katex from "katex";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import go from "highlight.js/lib/languages/go";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdownLang from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import {
  parseFilePathRef,
  renderFilePathChip,
  shouldRenderFilePathChip,
} from "@/composables/filePathChip";
import { repairMermaidSource } from "@/composables/repairMermaidSource";
import { t } from "@/i18n";

export type MermaidTheme = "neutral" | "dark";

type MermaidApi = (typeof import("mermaid"))["default"];

let mermaidTheme: MermaidTheme | null = null;
let elkRegistered = false;
let mermaidModulePromise: Promise<MermaidApi> | null = null;

async function loadMermaid(): Promise<MermaidApi> {
  if (!mermaidModulePromise) {
    mermaidModulePromise = Promise.all([
      import("mermaid"),
      import("@mermaid-js/layout-elk"),
    ])
      .then(([mermaidMod, elkMod]) => {
        const api = mermaidMod.default;
        if (!elkRegistered) {
          api.registerLayoutLoaders(elkMod.default);
          elkRegistered = true;
        }
        return api;
      })
      .catch((err) => {
        mermaidModulePromise = null;
        throw err;
      });
  }
  return mermaidModulePromise;
}

const LANG_ALIASES: Record<string, string> = {
  js: "javascript",
  ts: "typescript",
  py: "python",
  sh: "bash",
  shell: "bash",
  yml: "yaml",
  html: "xml",
  vue: "xml",
};

hljs.registerLanguage("bash", bash);
hljs.registerLanguage("css", css);
hljs.registerLanguage("go", go);
hljs.registerLanguage("java", java);
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("json", json);
hljs.registerLanguage("markdown", markdownLang);
hljs.registerLanguage("python", python);
hljs.registerLanguage("rust", rust);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("xml", xml);
hljs.registerLanguage("yaml", yaml);

const md = new MarkdownIt({
  html: true,
  linkify: true,
  breaks: true,
});

// GFM task lists (`- [ ]` / `- [x]`); checkboxes stay read-only in chat.
md.use(markdownItTaskLists, { enabled: false, label: true });

// Only autolink URLs the author actually wrote with a scheme. Fuzzy matching turns any
// bare "ClinicalTrials.gov" / "foo@bar.com" mention into a link to a site root, which
// reads as a citation but sources nothing.
md.linkify.set({ fuzzyLink: false, fuzzyEmail: false });

function renderMath(source: string, displayMode: boolean): string {
  try {
    return katex.renderToString(source, {
      displayMode,
      throwOnError: false,
      strict: "ignore",
    });
  } catch {
    return md.utils.escapeHtml(displayMode ? `$$${source}$$` : `$${source}$`);
  }
}

md.inline.ruler.before("escape", "math_inline", (state, silent) => {
  const start = state.pos;
  if (state.src[start] !== "$" || state.src[start + 1] === "$") return false;
  const end = state.src.indexOf("$", start + 1);
  if (end < 0) return false;
  const content = state.src.slice(start + 1, end).trim();
  if (!content) return false;
  if (!silent) {
    const token = state.push("math_inline", "math", 0);
    token.content = content;
  }
  state.pos = end + 1;
  return true;
});

md.block.ruler.before("fence", "math_block", (state, startLine, _endLine, silent) => {
  const startPos = state.bMarks[startLine] + state.tShift[startLine];
  const maxPos = state.eMarks[startLine];
  const firstLine = state.src.slice(startPos, maxPos).trim();
  if (!firstLine.startsWith("$$")) return false;
  let nextLine = startLine;
  const lines: string[] = [];
  const firstContent = firstLine.slice(2);
  if (firstContent.endsWith("$$") && firstContent.length > 2) {
    lines.push(firstContent.slice(0, -2));
  } else {
    if (firstContent) lines.push(firstContent);
    for (nextLine = startLine + 1; nextLine < state.lineMax; nextLine += 1) {
      const pos = state.bMarks[nextLine] + state.tShift[nextLine];
      const max = state.eMarks[nextLine];
      const line = state.src.slice(pos, max);
      if (line.trim().endsWith("$$")) {
        lines.push(line.replace(/\$\$\s*$/, ""));
        break;
      }
      lines.push(line);
    }
    if (nextLine >= state.lineMax) return false;
  }
  if (!silent) {
    const token = state.push("math_block", "math", 0);
    token.block = true;
    token.content = lines.join("\n").trim();
    token.map = [startLine, nextLine + 1];
  }
  state.line = nextLine + 1;
  return true;
});

md.renderer.rules.math_inline = (tokens, idx) => renderMath(tokens[idx].content, false);
md.renderer.rules.math_block = (tokens, idx) => `${renderMath(tokens[idx].content, true)}\n`;

function resolveLanguage(raw: string): string {
  const lang = raw.toLowerCase();
  return LANG_ALIASES[lang] ?? lang;
}

function highlightCode(code: string, lang: string): string {
  const resolved = resolveLanguage(lang);
  if (resolved && hljs.getLanguage(resolved)) {
    return hljs.highlight(code, { language: resolved }).value;
  }
  return hljs.highlightAuto(code).value;
}

function escapedAttr(value: string): string {
  return md.utils.escapeHtml(value).replace(/`/g, "&#96;");
}

md.renderer.rules.table_open = () => '<div class="md-table-wrap"><table>\n';
md.renderer.rules.table_close = () => "</table></div>\n";

md.renderer.rules.fence = (tokens, idx, _options, env) => {
  const token = tokens[idx];
  const info = token.info.trim();
  const lang = info.split(/\s+/)[0]?.toLowerCase() ?? "";
  const code = token.content.replace(/\n$/, "");

  if (lang === "mermaid") {
    const repaired = repairMermaidSource(code);
    return `<pre class="mermaid">${md.utils.escapeHtml(repaired)}</pre>\n`;
  }

  const resolved = resolveLanguage(lang);
  const highlighted = lang ? highlightCode(code, lang) : hljs.highlightAuto(code).value;
  const langClass = resolved || "plaintext";
  const copyLabel = md.utils.escapeHtml(t("common.copy"));
  // Show a language chip only when the fence declared one — never a fake "text" badge.
  const showLangLabel = Boolean(lang) && env?.codeLanguageLabel !== false;
  const headClass = showLangLabel ? "code-block-head" : "code-block-head code-block-head--no-lang";
  const langSpan = showLangLabel
    ? `<span class="code-lang">${md.utils.escapeHtml(lang)}</span>`
    : "";

  return (
    `<div class="code-scroll">` +
    `<div class="${headClass}">${langSpan}` +
    `<button type="button" class="code-copy" data-copy-code="${escapedAttr(code)}" ` +
    `title="${copyLabel}" aria-label="${copyLabel}">` +
    `<svg class="code-copy-ic ic-copy ico sm fill" viewBox="0 0 24 24" aria-hidden="true">` +
    `<use href="#i-copy"/>` +
    `</svg>` +
    `<svg class="code-copy-ic ic-check ico sm" viewBox="0 0 24 24" aria-hidden="true">` +
    `<use href="#i-check"/>` +
    `</svg>` +
    `</button></div>` +
    `<div class="code-scroll-body">` +
    `<pre class="hljs"><code class="language-${md.utils.escapeHtml(langClass)}">${highlighted}</code></pre>` +
    `</div></div>\n`
  );
};

/**
 * GitHub-compatible heading slug — models write their tables of contents against this
 * convention (`## 3. Top 15 优先级排序` → `#3-top-15-优先级排序`).
 */
function slugify(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\p{M}\p{Pc}\- ]/gu, "")
    .replace(/\s+/g, "-");
}

function headingText(inline: Token | undefined): string {
  if (!inline?.children?.length) return inline?.content ?? "";
  return inline.children
    .filter((child) => child.type === "text" || child.type === "code_inline")
    .map((child) => child.content)
    .join("");
}

// Heading ids make in-document anchors work; the slug set lets link_open tell a
// resolvable anchor from one that points at nothing.
md.core.ruler.push("heading_anchors", (state) => {
  const slugs = new Set<string>();
  const used = new Map<string, number>();
  for (let i = 0; i < state.tokens.length; i += 1) {
    const token = state.tokens[i];
    if (token.type !== "heading_open") continue;
    const base = slugify(headingText(state.tokens[i + 1]));
    if (!base) continue;
    const seen = used.get(base) ?? 0;
    used.set(base, seen + 1);
    const slug = seen === 0 ? base : `${base}-${seen}`;
    token.attrSet("id", slug);
    slugs.add(slug);
  }
  state.env.headingSlugs = slugs;
});

// CJK punctuation is a legal URL character, so linkify swallows the rest of a Chinese
// sentence after a URL ("…/a。下一句"). Cut the link at the first such character.
const CJK_PUNCT_RE = /[\u2018\u2019\u201c\u201d\u2026\u2014\u3000-\u303f\uff00-\uff65]/;

md.core.ruler.after("linkify", "trim_cjk_link_tail", (state) => {
  const Token = state.Token;
  for (const block of state.tokens) {
    if (block.type !== "inline" || !block.children?.length) continue;
    const children = block.children;
    for (let i = 0; i < children.length; i += 1) {
      const open = children[i];
      if (open.type !== "link_open" || open.markup !== "linkify") continue;
      const label = children[i + 1];
      if (!label || label.type !== "text" || children[i + 2]?.type !== "link_close") continue;
      const cut = label.content.search(CJK_PUNCT_RE);
      if (cut <= 0) continue;
      const tail = label.content.slice(cut);
      label.content = label.content.slice(0, cut);
      open.attrSet("href", state.md.normalizeLink(label.content));
      const after = new Token("text", "", 0);
      after.content = tail;
      children.splice(i + 3, 0, after);
    }
  }
});

const BARE_PATH_FIND_RE =
  /(\/(?:workspace|data|shared|public)(?:\/[^\s`"'<>\]:#]+)+\/?)(?::(\d+)|#L(\d+))?/g;

md.core.ruler.after("inline", "workspace_path_chips", (state) => {
  // File-preview / static render: keep paths as plain text, not clickable chips.
  if (state.env?.filePathChips === false) return;
  const Token = state.Token;
  for (const block of state.tokens) {
    if (block.type !== "inline" || !block.children?.length) continue;
    const next: InstanceType<typeof Token>[] = [];
    for (const child of block.children) {
      if (child.type !== "text") {
        next.push(child);
        continue;
      }
      const text = child.content;
      if (
        !text.includes("/workspace") &&
        !text.includes("/data") &&
        !text.includes("/shared") &&
        !text.includes("/public")
      ) {
        next.push(child);
        continue;
      }
      let last = 0;
      let replaced = false;
      for (const match of text.matchAll(BARE_PATH_FIND_RE)) {
        const raw = match[0];
        const index = match.index ?? 0;
        if (index > 0) {
          const prev = text[index - 1];
          if (prev && /[\w./-]/.test(prev)) continue;
        }
        const ref = parseFilePathRef(raw);
        // Directories stay plain text — chips only open file previews.
        if (!ref || !shouldRenderFilePathChip(ref)) continue;
        if (index > last) {
          const before = new Token("text", "", 0);
          before.content = text.slice(last, index);
          next.push(before);
        }
        const chip = new Token("workspace_path", "", 0);
        chip.content = raw;
        chip.meta = ref;
        next.push(chip);
        last = index + raw.length;
        replaced = true;
      }
      if (!replaced) {
        next.push(child);
        continue;
      }
      if (last < text.length) {
        const after = new Token("text", "", 0);
        after.content = text.slice(last);
        next.push(after);
      }
    }
    block.children = next;
  }
});

md.renderer.rules.workspace_path = (tokens, idx, _options, env) => {
  if (env?.filePathChips === false) {
    return md.utils.escapeHtml(tokens[idx].content);
  }
  const ref = tokens[idx].meta ?? parseFilePathRef(tokens[idx].content);
  return ref && shouldRenderFilePathChip(ref)
    ? renderFilePathChip(ref)
    : md.utils.escapeHtml(tokens[idx].content);
};

const defaultCodeInline =
  md.renderer.rules.code_inline ??
  ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options));

md.renderer.rules.code_inline = (tokens, idx, options, env, self) => {
  if (env?.filePathChips !== false) {
    const ref = parseFilePathRef(tokens[idx].content);
    if (ref && shouldRenderFilePathChip(ref)) return renderFilePathChip(ref);
  }
  return defaultCodeInline(tokens, idx, options, env, self);
};

const defaultLinkOpen =
  md.renderer.rules.link_open ??
  ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options));

// Only these actually navigate somewhere. Relative paths and empty hrefs would render
// as links that go nowhere, so they degrade to plain text instead of advertising a
// click. In-document anchors are navigable only when the heading they name exists.
const NAVIGABLE_HREF_RE = /^(?:https?:|mailto:)/i;
// In-app pages the assistant links to. They open in place through the router.
const APP_LINK_RE = /^\/(?:agent|assistant)(?:[?#]|$)/;
// 管理员公告等显式开启 allowAppLinks 的可信文案，允许任意单斜杠站内路由（仍拒绝 // 与控制字符）。
const SAFE_APP_LINK_RE = /^\/(?!\/)[^\u0000-\u001f\u007f\\]*$/;

function resolvesInDocument(href: string, env: unknown): boolean {
  if (!href.startsWith("#")) return false;
  const slugs = (env as { headingSlugs?: Set<string> })?.headingSlugs;
  if (!slugs) return false;
  let slug = href.slice(1);
  try {
    slug = decodeURIComponent(slug);
  } catch {
    // Malformed escape — compare the raw form.
  }
  return slugs.has(slug);
}

function findLinkClose(tokens: Token[], idx: number): Token | undefined {
  for (let i = idx + 1; i < tokens.length; i += 1) {
    if (tokens[i].type === "link_close") return tokens[i];
  }
  return undefined;
}

md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const token = tokens[idx];
  const href = token.attrGet("href") || "";
  if (APP_LINK_RE.test(href) || (env?.allowAppLinks === true && SAFE_APP_LINK_RE.test(href))) {
    token.attrSet("class", "md-app-link");
    return defaultLinkOpen(tokens, idx, options, env, self);
  }
  if (env?.filePathChips !== false) {
    const ref = parseFilePathRef(href);
    if (ref && shouldRenderFilePathChip(ref)) {
      let i = idx + 1;
      while (i < tokens.length && tokens[i].type !== "link_close") {
        tokens[i].hidden = true;
        i += 1;
      }
      if (i < tokens.length) tokens[i].hidden = true;
      return renderFilePathChip(ref);
    }
  }
  if (resolvesInDocument(href, env)) {
    // Same-document jump: no target, or the browser opens a new tab at the app root.
    token.attrSet("class", "md-anchor-link");
    return defaultLinkOpen(tokens, idx, options, env, self);
  }
  if (!NAVIGABLE_HREF_RE.test(href)) {
    token.tag = "span";
    token.attrSet("class", "md-plain-link");
    const hrefIndex = token.attrIndex("href");
    if (hrefIndex >= 0 && token.attrs) {
      token.attrs.splice(hrefIndex, 1);
    }
    const close = findLinkClose(tokens, idx);
    if (close) close.tag = "span";
    return self.renderToken(tokens, idx, options);
  }
  token.attrSet("target", "_blank");
  token.attrSet("rel", "noopener noreferrer");
  return defaultLinkOpen(tokens, idx, options, env, self);
};

const defaultLinkClose =
  md.renderer.rules.link_close ??
  ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options));

md.renderer.rules.link_close = (tokens, idx, options, env, self) => {
  if (tokens[idx].hidden) return "";
  return defaultLinkClose(tokens, idx, options, env, self);
};

const PURIFY_CONFIG = {
  ADD_TAGS: [
    "pre",
    "code",
    "span",
    "div",
    "img",
    "table",
    "thead",
    "tbody",
    "tr",
    "th",
    "td",
    "details",
    "summary",
    "svg",
    "g",
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "text",
    "defs",
    "marker",
    "use",
    "button",
    "label",
    "input",
    "math",
    "semantics",
    "annotation",
  ],
  FORBID_TAGS: [
    "style",
    "foreignobject",
    "script",
    "iframe",
    "object",
    "embed",
    "video",
    "audio",
    "source",
    "picture",
  ],
  FORBID_ATTR: ["srcset", "imagesrcset", "poster"],
  ADD_FORBID_CONTENTS: ["object", "embed"],
  ADD_ATTR: [
    "id",
    "target",
    "rel",
    "src",
    "alt",
    "title",
    "class",
    "loading",
    "width",
    "height",
    "viewBox",
    "xmlns",
    "fill",
    "stroke",
    "d",
    "x",
    "y",
    "cx",
    "cy",
    "r",
    "rx",
    "ry",
    "points",
    "transform",
    "text-anchor",
    "dominant-baseline",
    "font-size",
    "font-family",
    "type",
    "checked",
    "disabled",
    "data-copy-code",
    "data-path",
    "data-line",
    "data-dir",
    "aria-hidden",
    "mathvariant",
    "encoding",
  ],
  ALLOW_DATA_ATTR: false,
};

function isSameOriginApiUrl(raw: string): boolean {
  const cleaned = String(raw || "")
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .trim()
    .replace(/\\/g, "/");
  if (!cleaned || cleaned.startsWith("data:") || cleaned.startsWith("blob:")) return false;
  const baseHref = typeof window !== "undefined" && window.location?.href ? window.location.href : "http://localhost/";
  try {
    const base = new URL(baseHref);
    const parsed = new URL(cleaned, base);
    if (parsed.origin !== base.origin) return false;
    return parsed.pathname === "/api" || parsed.pathname.startsWith("/api/");
  } catch {
    return /^\/+api(?:\/|$|\?|#)/i.test(cleaned);
  }
}

function sanitizeHtml(html: string): string {
  const body = DOMPurify.sanitize(html, {
    ...PURIFY_CONFIG,
    RETURN_DOM: true,
  } as DomPurifyConfig) as unknown as HTMLElement | null;
  if (!body) return "";
  // Block raw Markdown/HTML media from hitting cookie-authenticated same-origin /api/ routes
  // (e.g. /api/filesystem/raw inside /shared/ docs, snapshots, or PDF exports).
  for (const mediaEl of Array.from(body.querySelectorAll("img, image"))) {
    for (const attr of ["src", "href", "xlink:href"]) {
      const value = mediaEl.getAttribute(attr);
      if (value && isSameOriginApiUrl(value)) {
        mediaEl.removeAttribute(attr);
        mediaEl.classList.add("md-img-missing");
      }
    }
  }
  // Permit <use> only for same-document fragment references (e.g. #i-copy / #i-check).
  for (const useEl of Array.from(body.querySelectorAll("use"))) {
    const href = (useEl.getAttribute("href") ?? useEl.getAttribute("xlink:href") ?? "").trim();
    if (!href.startsWith("#")) {
      useEl.remove();
    } else if (useEl.hasAttribute("xlink:href")) {
      useEl.removeAttribute("xlink:href");
      useEl.setAttribute("href", href);
    }
  }
  return body.innerHTML;
}

export type MarkdownRenderOptions = {
  /**
   * Chat (default true): workspace paths → clickable file chips.
   * Preview / PDF export (false): paths stay plain text.
   * Navigable http(s)/mailto links stay clickable either way.
   */
  filePathChips?: boolean;
  /**
   * Fenced-code language badge in the block header (default true for chat).
   * Skill detail / doc surfaces set false — only the copy control remains.
   */
  codeLanguageLabel?: boolean;
  /** 允许任意单斜杠站内路由作为 `a.md-app-link`（默认 false，仅用于管理员公告等可信文案）。 */
  allowAppLinks?: boolean;
};

export function renderMarkdown(source: string, options?: MarkdownRenderOptions): string {
  if (!source.trim()) return "";
  const env = {
    filePathChips: options?.filePathChips !== false,
    codeLanguageLabel: options?.codeLanguageLabel !== false,
    allowAppLinks: options?.allowAppLinks === true,
  };
  const raw = md.render(source, env);
  return sanitizeHtml(raw);
}

function preferredMermaidTheme(): MermaidTheme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "neutral";
}

const MERMAID_FONT =
  'ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Noto Sans SC", "Microsoft YaHei", sans-serif';

/** Atlas-aligned palette — avoid default grey boxes / stock Mermaid look. */
function mermaidThemeVariables(theme: MermaidTheme): Record<string, string> {
  if (theme === "dark") {
    return {
      darkMode: "true",
      background: "#1e1e1e",
      fontFamily: MERMAID_FONT,
      fontSize: "15px",
      primaryColor: "#2a3350",
      primaryTextColor: "#e8edf5",
      primaryBorderColor: "#5b7bf5",
      secondaryColor: "#262626",
      secondaryTextColor: "#e8edf5",
      secondaryBorderColor: "#404040",
      tertiaryColor: "#1e1e1e",
      tertiaryTextColor: "#c2cad8",
      tertiaryBorderColor: "#333333",
      lineColor: "#8b93a7",
      textColor: "#e8edf5",
      mainBkg: "#2a3350",
      nodeBorder: "#5b7bf5",
      clusterBkg: "#262626",
      clusterBorder: "#404040",
      titleColor: "#e8edf5",
      edgeLabelBackground: "#1e1e1e",
      actorBkg: "#2a3350",
      actorBorder: "#5b7bf5",
      actorTextColor: "#e8edf5",
      signalColor: "#8b93a7",
      signalTextColor: "#e8edf5",
    };
  }
  return {
    darkMode: "false",
    background: "#ffffff",
    fontFamily: MERMAID_FONT,
    fontSize: "15px",
    primaryColor: "#eef2fe",
    primaryTextColor: "#0b0c0e",
    primaryBorderColor: "#2f5bea",
    secondaryColor: "#f2f3f6",
    secondaryTextColor: "#0b0c0e",
    secondaryBorderColor: "#dfe1e6",
    tertiaryColor: "#fbfbfc",
    tertiaryTextColor: "#3a3d44",
    tertiaryBorderColor: "#ebecf0",
    lineColor: "#6b7280",
    textColor: "#0b0c0e",
    mainBkg: "#eef2fe",
    nodeBorder: "#2f5bea",
    clusterBkg: "#f7f8fb",
    clusterBorder: "#dfe1e6",
    titleColor: "#0b0c0e",
    edgeLabelBackground: "#ffffff",
    actorBkg: "#eef2fe",
    actorBorder: "#2f5bea",
    actorTextColor: "#0b0c0e",
    signalColor: "#6b7280",
    signalTextColor: "#0b0c0e",
  };
}

export async function ensureMermaid(theme?: MermaidTheme): Promise<MermaidApi> {
  const mermaid = await loadMermaid();
  const next = theme ?? preferredMermaidTheme();
  if (mermaidTheme === next) return mermaid;
  const marker = next === "dark" ? "#8b93a7" : "#6b7280";
  const shadow =
    next === "dark" ? "rgba(0, 0, 0, 0.28)" : "rgba(15, 23, 42, 0.05)";
  mermaid.initialize({
    startOnLoad: false,
    // Parse failures otherwise draw a ~2412px error SVG onto document.body and
    // throw before removing it, which sticks to every route and stretches the page.
    suppressErrorRendering: true,
    // `base` + themeVariables gives a consistent Atlas look in light/dark/PDF.
    theme: "base",
    securityLevel: "strict",
    fontFamily: MERMAID_FONT,
    // mermaid.live 「Adaptive」= ELK，按节点关系重排。
    layout: "elk",
    themeVariables: mermaidThemeVariables(next),
    flowchart: {
      curve: "basis",
      padding: 18,
      nodeSpacing: 42,
      rankSpacing: 52,
      htmlLabels: true,
      useMaxWidth: true,
      defaultRenderer: "elk",
    },
    sequence: {
      actorMargin: 28,
      messageMargin: 36,
      mirrorActors: false,
      useMaxWidth: true,
    },
    themeCSS: [
      ".nodeLabel { font-weight: 500; letter-spacing: 0.01em; }",
      ".edgePath .path { stroke-width: 1.65px; }",
      ".flowchart-link { stroke-width: 1.65px; }",
      `.marker { fill: ${marker}; stroke: ${marker}; }`,
      `.node rect, .node polygon { filter: drop-shadow(0 1px 1.5px ${shadow}); }`,
    ].join("\n"),
  });
  mermaidTheme = next;
  return mermaid;
}

/**
 * mermaid.run() builds ids with a per-call counter starting at 0. Several
 * MarkdownMessage roots then all mint `svg#mermaid-0`, and later diagrams
 * paint into the first one (overlap + empty frames). Render with a process-
 * wide id and a queue so concurrent paints cannot collide.
 */
let mermaidSerial = 0;
let mermaidChain: Promise<void> = Promise.resolve();

/**
 * `mermaid.render` inserts `#d{id}` (and a sandbox iframe `#i{id}`) on
 * document.body. A syntax error throws before that host is removed, leaving
 * the error diagram in normal flow under every screen.
 */
function discardMermaidHost(id: string): void {
  document.getElementById(`d${id}`)?.remove();
  document.getElementById(`i${id}`)?.remove();
}

async function paintMermaidNodes(root: HTMLElement, theme?: MermaidTheme): Promise<void> {
  const nodes = [...root.querySelectorAll<HTMLElement>("pre.mermaid")];
  if (!nodes.length) return;
  const mermaid = await ensureMermaid(theme);
  for (const node of nodes) {
    if (!node.isConnected) continue;
    if (node.getAttribute("data-processed") === "true") continue;
    const source = (node.textContent || "").trim();
    if (!source) continue;
    mermaidSerial += 1;
    const id = `atlas-mmd-${mermaidSerial}`;
    try {
      const { svg, bindFunctions } = await mermaid.render(id, source);
      if (!node.isConnected || !svg.includes("<svg")) continue;
      node.innerHTML = svg;
      node.setAttribute("data-processed", "true");
      bindFunctions?.(node);
    } catch {
      // Incomplete / invalid diagram while streaming — retry on next pass.
    } finally {
      discardMermaidHost(id);
    }
  }
}

/** `theme` pins the palette regardless of the UI theme — PDF export always prints on white. */
export async function renderMermaidIn(root: HTMLElement, theme?: MermaidTheme): Promise<void> {
  const queued = mermaidChain.then(
    () => paintMermaidNodes(root, theme),
    () => paintMermaidNodes(root, theme),
  );
  mermaidChain = queued.catch(() => undefined);
  return queued;
}

export function shouldRenderMarkdown(messageType: string, isError?: boolean): boolean {
  if (isError) return false;
  return messageType === "assistant_response" || messageType === "tool_result";
}
