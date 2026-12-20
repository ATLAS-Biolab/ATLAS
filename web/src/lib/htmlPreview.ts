const ABSOLUTE_HREF = /^(?:[a-z][a-z0-9+.-]*:|\/\/)/i;
const ALLOWED_VIRTUAL_ROOTS = new Set(["workspace", "data", "public", "shared"]);

function normalizeVirtualParts(parts: string[]): string[] {
  const stack: string[] = [];
  for (const part of parts) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (stack.length > 0) stack.pop();
      continue;
    }
    stack.push(part);
  }
  return stack;
}

export function isUnderShared(path: string): boolean {
  const cleaned = String(path || "")
    .trim()
    .replace(/\\/g, "/");
  if (!cleaned.startsWith("/")) return false;
  const stack = normalizeVirtualParts(cleaned.split("/"));
  return stack[0] === "shared";
}

function escapeHtmlAttr(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

/** Resolve a relative href against a workspace HTML file path. */
export function resolveWorkspaceHref(htmlPath: string, href: string): string | null {
  const raw = String(href || "")
    .trim()
    .replace(/\\/g, "/");
  if (!raw || raw.startsWith("#") || raw.startsWith("?")) return null;
  if (ABSOLUTE_HREF.test(raw)) return null;

  const normalizedHtmlPath = String(htmlPath || "")
    .trim()
    .replace(/\\/g, "/");
  const sharedContext = isUnderShared(normalizedHtmlPath);
  let resolved: string;
  if (raw.startsWith("/")) {
    const stack = normalizeVirtualParts(raw.split("/"));
    if (stack.length < 2 || !ALLOWED_VIRTUAL_ROOTS.has(stack[0])) return null;
    resolved = `/${stack.join("/")}`;
  } else {
    const baseDir = normalizedHtmlPath.includes("/")
      ? normalizedHtmlPath.slice(0, normalizedHtmlPath.lastIndexOf("/")) || "/workspace"
      : "/workspace";
    const baseParts = normalizeVirtualParts(baseDir.split("/"));
    const rootSegment = baseParts[0] || "workspace";
    const stack = [...baseParts];
    for (const part of raw.split("/")) {
      if (!part || part === ".") continue;
      if (part === "..") {
        if (stack.length > 1) stack.pop();
        continue;
      }
      stack.push(part);
    }
    resolved = `/${stack.join("/")}` || `/${rootSegment}`;
  }

  // `/shared/` 文件由协作者发布，禁止跨根内联查看者自己的 `/workspace`、`/data` 或 `/public`。
  if (sharedContext && !resolved.startsWith("/shared/")) return null;
  return resolved;
}

function isStylesheetLink(tag: string): boolean {
  return /\brel\s*=\s*(['"]?)stylesheet\1/i.test(tag);
}

function attrFromTag(tag: string, name: string): string | null {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const quoted = tag.match(new RegExp(`\\b${escaped}\\s*=\\s*(["'])([^"']*)\\1`, "i"));
  if (quoted?.[2]) return quoted[2].trim();
  const bare = tag.match(new RegExp(`\\b${escaped}\\s*=\\s*([^\\s>]+)`, "i"));
  return bare?.[1]?.trim() || null;
}

function hrefFromLinkTag(tag: string): string | null {
  return attrFromTag(tag, "href");
}

function replaceAttrValue(tag: string, name: string, value: string): string {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const quoted = new RegExp(`(\\b${escaped}\\s*=\\s*)(["'])[^"']*\\2`, "i");
  if (quoted.test(tag)) {
    return tag.replace(quoted, (_all, prefix: string, quote: string) => `${prefix}${quote}${value}${quote}`);
  }
  const bare = new RegExp(`\\b${escaped}\\s*=\\s*[^\\s>]+`, "i");
  if (bare.test(tag)) {
    return tag.replace(bare, `${name}="${value}"`);
  }
  return tag;
}

function stripAttr(tag: string, name: string): string {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return tag.replace(new RegExp(`\\s${escaped}\\s*=\\s*(?:"[^"]*"|'[^']*'|[^\\s>]+)`, "gi"), "");
}

const IMAGE_MIME: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  svg: "image/svg+xml",
  bmp: "image/bmp",
  ico: "image/x-icon",
};

/** MIME for an inlined workspace image; prefers the response Content-Type. */
export function mimeForWorkspaceImage(path: string, contentType?: string): string {
  const ct = (contentType || "").split(";")[0].trim().toLowerCase();
  if (ct.startsWith("image/")) return ct;
  const ext = path.split(".").pop()?.toLowerCase() || "";
  return IMAGE_MIME[ext] || "application/octet-stream";
}

function isInlineableImagePath(path: string): boolean {
  const ext = path.split(".").pop()?.toLowerCase() || "";
  return Boolean(IMAGE_MIME[ext]);
}

function mediaHrefFromTag(tag: string): { attr: string; value: string } | null {
  const names = /^<img\b/i.test(tag)
    ? ["src"]
    : ["href", "xlink:href", "src"];
  for (const name of names) {
    const value = attrFromTag(tag, name);
    if (value) return { attr: name, value };
  }
  return null;
}

function findStyleRanges(html: string): Array<[number, number]> {
  const ranges: Array<[number, number]> = [];
  const styleRe = /<style\b[^>]*>[\s\S]*?(?:<\/style\s*>|$)/gi;
  for (const match of html.matchAll(styleRe)) {
    const start = match.index ?? 0;
    ranges.push([start, start + match[0].length]);
  }
  return ranges;
}

function isInsideRanges(index: number, ranges: Array<[number, number]>): boolean {
  return ranges.some(([start, end]) => index >= start && index < end);
}

/**
 * Replace relative `<link rel="stylesheet">` with inlined `<style>` in a single pass
 * over the original HTML so previously inlined CSS is never scanned again.
 */
export async function inlineWorkspaceStylesheets(
  html: string,
  htmlPath: string,
  fetchCss: (workspacePath: string) => Promise<string>,
): Promise<string> {
  const matches = Array.from(html.matchAll(/<link\b[^>]*>/gi));
  if (!matches.length) return html;
  const parts: string[] = [];
  let cursor = 0;
  for (const match of matches) {
    const tag = match[0];
    const start = match.index ?? 0;
    const end = start + tag.length;
    if (!isStylesheetLink(tag)) continue;
    const href = hrefFromLinkTag(tag);
    if (!href) continue;
    const workspacePath = resolveWorkspaceHref(htmlPath, href);
    if (!workspacePath || !/\.css$/i.test(workspacePath)) continue;
    try {
      const css = await fetchCss(workspacePath);
      const safeCss = css.replace(/<\/style/gi, "<\\/style");
      const safeHref = escapeHtmlAttr(workspacePath);
      parts.push(html.slice(cursor, start));
      parts.push(`<style data-atlas-href="${safeHref}">\n${safeCss}\n</style>`);
      cursor = end;
    } catch {
      // leave original link; it will not load under auth srcdoc
    }
  }
  if (cursor === 0) return html;
  parts.push(html.slice(cursor));
  return parts.join("");
}

/**
 * Replace workspace `<img>` / SVG `<image>` outside `<style>` blocks with data URLs
 * so they paint inside a srcdoc iframe (CSP `img-src` is only `data:` / `blob:`).
 */
export async function inlineWorkspaceImages(
  html: string,
  htmlPath: string,
  fetchDataUrl: (workspacePath: string) => Promise<string>,
): Promise<string> {
  const styleRanges = findStyleRanges(html);
  const matches = Array.from(html.matchAll(/<(?:img|image)\b[^>]*>/gi)).filter(
    (match) => !isInsideRanges(match.index ?? 0, styleRanges),
  );
  if (!matches.length) return html;

  const cache = new Map<string, Promise<string>>();
  const load = (path: string) => {
    let pending = cache.get(path);
    if (!pending) {
      pending = fetchDataUrl(path);
      cache.set(path, pending);
    }
    return pending;
  };

  const uniqueTags = [...new Set(matches.map((match) => match[0]))];
  const replacements = new Map<string, string>();
  await Promise.all(
    uniqueTags.map(async (tag) => {
      const media = mediaHrefFromTag(tag);
      if (!media) return;
      const workspacePath = resolveWorkspaceHref(htmlPath, media.value);
      if (!workspacePath || !isInlineableImagePath(workspacePath)) return;
      try {
        const dataUrl = await load(workspacePath);
        if (!dataUrl.startsWith("data:")) return;
        let next = replaceAttrValue(tag, media.attr, dataUrl);
        next = stripAttr(next, "srcset");
        next = stripAttr(next, "sizes");
        replacements.set(tag, next);
      } catch {
        // leave original tag
      }
    }),
  );
  if (!replacements.size) return html;

  const parts: string[] = [];
  let cursor = 0;
  for (const match of matches) {
    const tag = match[0];
    const next = replacements.get(tag);
    if (!next) continue;
    const start = match.index ?? 0;
    parts.push(html.slice(cursor, start), next);
    cursor = start + tag.length;
  }
  if (cursor === 0) return html;
  parts.push(html.slice(cursor));
  return parts.join("");
}

/** Skill-recommended Chart.js UMD (cdnjs first, Aliyun fallback). */
export const PREVIEW_CHARTJS_SRC =
  "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.js";

export const PREVIEW_CHARTJS_FALLBACK_SRC =
  "https://registry.npmmirror.com/chart.js/4.4.1/files/dist/chart.umd.js";

/**
 * CSP path prefixes (trailing slash = any version/file under that dir).
 * Keep only vetted upstream/mirror Chart.js origins.
 */
export const PREVIEW_CHARTJS_ORIGINS = [
  "https://cdnjs.cloudflare.com/ajax/libs/Chart.js/",
  "https://registry.npmmirror.com/chart.js/",
] as const;

const PREVIEW_CHARTJS_CSP_SRC = PREVIEW_CHARTJS_ORIGINS.join(" ");

/** Isolated HTML preview: inline script/style plus Chart.js CDN prefixes; no other network. */
export const PREVIEW_HTML_CSP = [
  "default-src 'none'",
  `script-src 'unsafe-inline' ${PREVIEW_CHARTJS_CSP_SRC}`,
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "font-src data:",
  `connect-src ${PREVIEW_CHARTJS_CSP_SRC}`,
  "frame-src 'none'",
  "worker-src 'none'",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

/** postMessage type from the srcdoc iframe (unique origin, no allow-same-origin). */
export const PREVIEW_QUOTE_MESSAGE_TYPE = "atlas-preview-quote";

/** Click-to-zoom payload from an image, canvas, inline SVG, or Plotly figure. */
export const PREVIEW_IMAGE_MESSAGE_TYPE = "atlas-preview-image";

const PREVIEW_QUOTE_BRIDGE_SOURCE = `(function(){
  var TYPE=${JSON.stringify(PREVIEW_QUOTE_MESSAGE_TYPE)};
  function post(payload){ try{ parent.postMessage(payload,"*"); }catch(e){} }
  function clear(){ post({type:TYPE,text:""}); }
  function send(){
    var sel=window.getSelection();
    if(!sel||sel.isCollapsed||sel.rangeCount<1){ clear(); return; }
    var text=String(sel.toString()||"");
    if(!text.trim()){ clear(); return; }
    var r=sel.getRangeAt(0).getBoundingClientRect();
    if(!(r.width>0||r.height>0)){ clear(); return; }
    post({type:TYPE,text:text,rect:{top:r.top,left:r.left,right:r.right,bottom:r.bottom,width:r.width,height:r.height}});
  }
  document.addEventListener("mouseup",function(){ requestAnimationFrame(send); });
  document.addEventListener("keyup",function(e){
    if(e.key==="Escape") clear();
    else if(e.shiftKey||String(e.key||"").indexOf("Arrow")===0) send();
  });
  document.addEventListener("scroll",clear,true);
})();`;

export type PreviewQuoteRect = {
  top: number;
  left: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
};

/** Parse a quote postMessage from the HTML preview iframe. */
export function parsePreviewQuoteMessage(
  data: unknown,
): { text: string; rect: PreviewQuoteRect } | "clear" | null {
  if (!data || typeof data !== "object") return null;
  const row = data as { type?: unknown; text?: unknown; rect?: unknown };
  if (row.type !== PREVIEW_QUOTE_MESSAGE_TYPE) return null;
  const text = String(row.text ?? "");
  if (!text.trim()) return "clear";
  const rect = row.rect;
  if (!rect || typeof rect !== "object") return "clear";
  const raw = rect as Record<string, unknown>;
  const num = (key: string) => {
    const value = Number(raw[key]);
    return Number.isFinite(value) ? value : 0;
  };
  return {
    text,
    rect: {
      top: num("top"),
      left: num("left"),
      right: num("right"),
      bottom: num("bottom"),
      width: num("width"),
      height: num("height"),
    },
  };
}

/** Inject the selection-quote bridge before `</body>` (or at the end of a fragment). */
export function injectPreviewQuoteBridge(html: string): string {
  const script = `<script>${PREVIEW_QUOTE_BRIDGE_SOURCE}</script>`;
  if (/<\/body>/i.test(html)) return html.replace(/<\/body>/i, `${script}</body>`);
  return `${html}${script}`;
}

const PREVIEW_IMAGE_BRIDGE_SOURCE = `(function(){
  var TYPE=${JSON.stringify(PREVIEW_IMAGE_MESSAGE_TYPE)};
  var MAX=12000000;
  function post(payload){ try{ parent.postMessage(payload,"*"); }catch(e){} }
  function big(el){
    var r=el.getBoundingClientRect();
    return r.width>=48 && r.height>=48;
  }
  function plotlyNode(node){
    if(!node||!node.closest) return null;
    return node.closest(".js-plotly-plot")||node.closest(".plotly-graph-div");
  }
  function sendImage(src, alt){
    if(typeof src!=="string"||src.indexOf("data:image/")!==0||src.length>MAX) return;
    post({type:TYPE,kind:"image",src:src,alt:alt||""});
  }
  function canvasUrl(canvas){
    try{
      var w=canvas.width||0,h=canvas.height||0,maxEdge=2000;
      if(w>maxEdge||h>maxEdge){
        var scale=maxEdge/Math.max(w,h);
        var copy=document.createElement("canvas");
        copy.width=Math.max(1,Math.round(w*scale));
        copy.height=Math.max(1,Math.round(h*scale));
        var ctx=copy.getContext("2d");
        if(!ctx) return "";
        ctx.drawImage(canvas,0,0,copy.width,copy.height);
        return copy.toDataURL("image/png");
      }
      return canvas.toDataURL("image/png");
    }catch(e){ return ""; }
  }
  document.addEventListener("click",function(e){
    var target=e.target;
    if(!target||!target.closest) return;
    var plot=plotlyNode(target);
    var Plotly=window.Plotly;
    if(plot&&Plotly&&typeof Plotly.toImage==="function"){
      e.preventDefault();
      Plotly.toImage(plot,{format:"png",width:1600,height:1100}).then(function(url){
        sendImage(url,"");
      }).catch(function(){});
      return;
    }
    var el=target.closest("img,canvas,svg");
    if(!el||!big(el)) return;
    if(el.tagName==="IMG"){
      var src=el.currentSrc||el.src||"";
      if(src.indexOf("data:image/")!==0) return;
      e.preventDefault();
      sendImage(src,el.getAttribute("alt")||"");
      return;
    }
    if(el.tagName==="CANVAS"){
      var url=canvasUrl(el);
      if(!url) return;
      e.preventDefault();
      sendImage(url,"");
      return;
    }
    var html=el.outerHTML||"";
    if(html.length<20||html.length>2000000||!/^<svg[\\s>]/i.test(html)) return;
    e.preventDefault();
    post({type:TYPE,kind:"svg",svg:html,alt:el.getAttribute("aria-label")||""});
  },true);
  document.addEventListener("mouseover",function(e){
    var target=e.target;
    if(!target||!target.closest) return;
    var el=plotlyNode(target)||target.closest("img,canvas,svg");
    if(el&&(el.tagName==="IMG"||plotlyNode(target)||big(el))) el.style.cursor="zoom-in";
  },true);
})();`;

function injectBeforeBodyEnd(html: string, scriptBody: string): string {
  const script = `<script>${scriptBody}</script>`;
  if (/<\/body>/i.test(html)) return html.replace(/<\/body>/i, `${script}</body>`);
  return `${html}${script}`;
}

/** Click images / canvases / inline SVGs / Plotly figures inside the HTML preview. */
export function injectPreviewImageBridge(html: string): string {
  return injectBeforeBodyEnd(html, PREVIEW_IMAGE_BRIDGE_SOURCE);
}

const DATA_IMAGE_SRC = /^data:image\/(?:png|jpe?g|gif|webp|bmp|svg\+xml)[;,]/i;

export type PreviewImageMessage =
  | { kind: "image"; src: string; alt: string }
  | { kind: "svg"; svg: string; alt: string };

/** Accept only inlined image data or a script-free SVG from the preview iframe. */
export function parsePreviewImageMessage(data: unknown): PreviewImageMessage | null {
  if (!data || typeof data !== "object") return null;
  const row = data as { type?: unknown; kind?: unknown; src?: unknown; svg?: unknown; alt?: unknown };
  if (row.type !== PREVIEW_IMAGE_MESSAGE_TYPE) return null;
  const alt = String(row.alt ?? "").trim().slice(0, 200);
  if (row.kind === "image") {
    const src = String(row.src ?? "");
    if (!DATA_IMAGE_SRC.test(src) || src.length > 12_000_000) return null;
    return { kind: "image", src, alt };
  }
  if (row.kind === "svg") {
    const svg = String(row.svg ?? "").trim();
    if (svg.length < 20 || svg.length > 2_000_000) return null;
    if (!/^<svg[\s/>]/i.test(svg)) return null;
    if (
      /<(?:script|foreignObject|iframe|object|embed|animate|animateColor|animateMotion|animateTransform|set)\b/i.test(
        svg,
      ) ||
      /<[^>]*[\s/'"`]on\w+\s*=/i.test(svg) ||
      /javascript\s*:/i.test(svg)
    ) {
      return null;
    }
    return { kind: "svg", svg, alt };
  }
  return null;
}

export function previewImageDownloadName(alt: string, src: string): string {
  const cleaned = alt
    .trim()
    .replace(/[\\/:*?"<>|]+/g, "")
    .replace(/\s+/g, " ")
    .slice(0, 48);
  const base = cleaned || "image";
  const mime = /^data:image\/([a-z0-9.+-]+)/i.exec(src)?.[1]?.toLowerCase() || "";
  const ext =
    mime === "jpeg" || mime === "jpg"
      ? "jpg"
      : mime === "svg+xml"
        ? "svg"
        : mime === "png" || mime === "gif" || mime === "webp" || mime === "bmp"
          ? mime
          : "png";
  return base.toLowerCase().endsWith(`.${ext}`) ? base : `${base}.${ext}`;
}

/**
 * Strip navigation / embedding / inline handlers. HTML preview may keep
 * `<script>` blocks; they run only under `sandbox="allow-scripts"` + this CSP
 * (no `allow-same-origin`, network closed except Chart.js). SVG preview still
 * drops scripts.
 */
export function sanitizePreviewHtml(html: string, opts?: { keepScripts?: boolean }): string {
  let result = html;
  const preservedScripts: string[] = [];
  if (opts?.keepScripts) {
    // Protect <script> bodies from HTML attribute scrubbing so valid JS identifiers
    // like `const one = 1; const onset = 0.5;` are never corrupted.
    result = result.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, (block) => {
      const token = `__ATLAS_PREVIEW_SCRIPT_${preservedScripts.length}__`;
      preservedScripts.push(block);
      return token;
    });
  } else {
    result = result
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
      .replace(/<script\b[^>]*\/?>/gi, "");
  }
  result = result
    .replace(/<iframe\b[^>]*>[\s\S]*?<\/iframe>/gi, "")
    .replace(/<iframe\b[^>]*\/?>/gi, "")
    .replace(/<object\b[^>]*>[\s\S]*?<\/object>/gi, "")
    .replace(/<embed\b[^>]*>/gi, "")
    .replace(/<base\b[^>]*>/gi, "")
    .replace(/<meta\b[^>]*http-equiv\s*=\s*['"]?refresh['"]?[^>]*>/gi, "")
    .replace(/<[^!/][^>]*>/g, (tag) =>
      tag
        .replace(/([\s/])on\w+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s/>]+)/gi, " ")
        .replace(/\b(href|src|xlink:href)\s*=\s*(['"])\s*javascript:[^'"]*\2/gi, '$1="#"'),
    );
  if (preservedScripts.length) {
    result = result.replace(
      /__ATLAS_PREVIEW_SCRIPT_(\d+)__/g,
      (_m, idx) => preservedScripts[Number(idx)] ?? "",
    );
  }
  return result;
}

export function injectPreviewCsp(html: string): string {
  const meta = `<meta http-equiv="Content-Security-Policy" content="${PREVIEW_HTML_CSP}">`;
  // 紧跟可选 DOCTYPE 置于文档最前，避免 `<!--<head>-->` 等伪造标签绕过 CSP。
  const doctype = html.match(/^\s*<!doctype\b[^>]*>/i);
  if (doctype) {
    return `${doctype[0]}${meta}${html.slice(doctype[0].length)}`;
  }
  return `${meta}${html}`;
}

/** HTML file preview: keep scripts, isolate origin, allow Chart.js only. */
export function prepareIsolatedHtmlPreview(html: string): string {
  return injectPreviewImageBridge(
    injectPreviewQuoteBridge(injectPreviewCsp(sanitizePreviewHtml(html, { keepScripts: true }))),
  );
}

/**
 * Preview SVG as an HTML document so the HTML parser assigns the SVG namespace
 * even when the file omits `xmlns` (which `<img src>` would leave blank).
 */
export function wrapSvgForHtmlPreview(svg: string): string {
  const clean = sanitizePreviewHtml(svg);
  return (
    "<style>html,body{margin:0;padding:16px;background:transparent}" +
    "svg{max-width:100%;height:auto;display:block}</style>" +
    clean
  );
}
