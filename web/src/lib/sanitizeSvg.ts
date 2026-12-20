export interface SanitizeSvgOptions {
  /** Wrap bare SVG fragments (no root `<svg>` tag) in a 680x400 root `<svg>`. */
  wrapFragment?: boolean;
}

const SVG_NS = "http://www.w3.org/2000/svg";

/**
 * Strict allowlist of passive SVG tags.
 * Excludes `<script>`, `<foreignObject>`, `<style>`, `<image>`, `<a>`, `<use>`,
 * SMIL `<animate>`/`<set>`, and HTML embed elements.
 */
const ALLOWED_SVG_TAGS = new Set([
  "svg",
  "g",
  "defs",
  "symbol",
  "title",
  "desc",
  "clippath",
  "mask",
  "pattern",
  "lineargradient",
  "radialgradient",
  "stop",
  "filter",
  "fegaussianblur",
  "feoffset",
  "feblend",
  "fecolormatrix",
  "fedropshadow",
  "femerge",
  "femergenode",
  "path",
  "rect",
  "circle",
  "ellipse",
  "line",
  "polyline",
  "polygon",
  "text",
  "tspan",
  "textpath",
  "marker",
]);

/** Strict allowlist of safe passive SVG attribute local names (lowercase). */
const ALLOWED_SVG_ATTRS = new Set([
  "id",
  "class",
  "role",
  "aria-label",
  "aria-hidden",
  "version",
  "baseprofile",
  "viewbox",
  "preserveaspectratio",
  "width",
  "height",
  "x",
  "y",
  "x1",
  "y1",
  "x2",
  "y2",
  "cx",
  "cy",
  "r",
  "rx",
  "ry",
  "dx",
  "dy",
  "d",
  "points",
  "transform",
  "style",
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-opacity",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-miterlimit",
  "stroke-dasharray",
  "stroke-dashoffset",
  "opacity",
  "color",
  "font-family",
  "font-size",
  "font-style",
  "font-weight",
  "letter-spacing",
  "text-anchor",
  "dominant-baseline",
  "alignment-baseline",
  "text-decoration",
  "visibility",
  "display",
  "clip-path",
  "clip-rule",
  "mask",
  "filter",
  "marker-start",
  "marker-mid",
  "marker-end",
  "markerwidth",
  "markerheight",
  "markerunits",
  "refx",
  "refy",
  "orient",
  "offset",
  "stop-color",
  "stop-opacity",
  "gradientunits",
  "gradienttransform",
  "spreadmethod",
  "patternunits",
  "patterntransform",
  "stddeviation",
  "in",
  "in2",
  "result",
  "mode",
  "type",
  "values",
  "flood-color",
  "flood-opacity",
  "space",
  "xmlns",
]);

/** Attributes that accept `url(...)` references — restricted strictly to `#localId`. */
const PAINT_REF_ATTRS = new Set([
  "fill",
  "stroke",
  "filter",
  "clip-path",
  "mask",
  "marker-start",
  "marker-mid",
  "marker-end",
]);

/** Safe passive SVG presentation CSS properties permitted inside inline `style`. */
const ALLOWED_STYLE_PROPS = new Set([
  "opacity",
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-opacity",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-miterlimit",
  "stroke-dasharray",
  "stroke-dashoffset",
  "color",
  "font-family",
  "font-size",
  "font-style",
  "font-weight",
  "letter-spacing",
  "text-anchor",
  "dominant-baseline",
  "visibility",
  "display",
  "stop-color",
  "stop-opacity",
  "mix-blend-mode",
]);

const LEADING_PROLOG_RE = /^(?:\s*(?:<\?xml\b[\s\S]*?\?>|<!--[\s\S]*?-->|<!DOCTYPE\b[^>]*>))+\s*/i;
const CONTROL_AND_SPACE_RE = /[\u0000-\u0020]+/g;
const SAFE_LOCAL_URL_RE = /^url\(#[-A-Za-z0-9_.:]+\)$/i;
const DANGEROUS_VALUE_RE = /url\s*\(|image-set\s*\(|expression\s*\(|@import|behavior\s*:|javascript\s*:|vbscript\s*:|data\s*:|https?\s*:|\/\//i;

function isSafePaintRefValue(raw: string): boolean {
  const compact = raw.replace(CONTROL_AND_SPACE_RE, "");
  if (compact.includes("\\") || compact.includes("/*")) return false;
  if (/url\(/i.test(compact)) {
    return SAFE_LOCAL_URL_RE.test(compact);
  }
  return !DANGEROUS_VALUE_RE.test(compact);
}

function sanitizeInlineStyle(raw: string): string {
  // Reject CSS escapes and comments outright to eliminate obfuscated url()/expression().
  if (raw.includes("\\") || raw.includes("/*") || raw.includes("*/")) {
    return "";
  }
  const cleanDecls: string[] = [];
  for (const part of raw.split(";")) {
    const colon = part.indexOf(":");
    if (colon <= 0) continue;
    const prop = part.slice(0, colon).trim().toLowerCase();
    const val = part.slice(colon + 1).trim();
    if (!prop || !val || !ALLOWED_STYLE_PROPS.has(prop)) continue;
    const compact = val.replace(CONTROL_AND_SPACE_RE, "");
    if (DANGEROUS_VALUE_RE.test(compact)) continue;
    cleanDecls.push(`${prop}:${val}`);
  }
  return cleanDecls.join(";");
}

function parseSvgRoot(markup: string): Element | null {
  if (typeof DOMParser === "undefined") return null;
  const parser = new DOMParser();

  // Try strict SVG/XML first (preserves camelCase attributes like viewBox & RDKit output).
  const xmlDoc = parser.parseFromString(markup, "image/svg+xml");
  const xmlRoot = xmlDoc.documentElement;
  if (
    xmlRoot &&
    xmlRoot.localName.toLowerCase() === "svg" &&
    !xmlRoot.querySelector("parsererror")
  ) {
    return xmlRoot;
  }

  // Fallback to HTML parser for slightly loose historical SVG snippets.
  const htmlDoc = parser.parseFromString(markup, "text/html");
  return htmlDoc.querySelector("svg");
}

function isAllowedNamespaceDecl(attr: Attr): boolean {
  const full = attr.name.toLowerCase();
  if (full === "xmlns") return attr.value.trim() === SVG_NS;
  if (full === "xmlns:rdkit") return true;
  return false;
}

function sanitizeElement(el: Element, insideDesc = false): void {
  const elTag = el.localName.toLowerCase();
  const inDesc = insideDesc || elTag === "desc";

  // Sanitize attributes strictly against allowlist using localName (blocks x:href etc.).
  for (const attr of Array.from(el.attributes)) {
    const fullName = attr.name.toLowerCase();
    const localName = (attr.localName || attr.name).toLowerCase();
    const val = attr.value;

    if (fullName === "xmlns" || fullName.startsWith("xmlns:")) {
      if (!isAllowedNamespaceDecl(attr)) {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    // Disallow arbitrary prefixed attributes (e.g. x:href, xlink:href) except xml:space.
    if (fullName.includes(":") && fullName !== "xml:space") {
      el.removeAttribute(attr.name);
      continue;
    }

    if (!ALLOWED_SVG_ATTRS.has(localName)) {
      el.removeAttribute(attr.name);
      continue;
    }

    if (localName === "style") {
      const cleanStyle = sanitizeInlineStyle(val);
      if (cleanStyle) el.setAttribute("style", cleanStyle);
      else el.removeAttribute(attr.name);
      continue;
    }

    if (PAINT_REF_ATTRS.has(localName)) {
      if (!isSafePaintRefValue(val)) {
        el.removeAttribute(attr.name);
      }
      continue;
    }

    const compact = val.replace(CONTROL_AND_SPACE_RE, "");
    if (DANGEROUS_VALUE_RE.test(compact)) {
      el.removeAttribute(attr.name);
    }
  }

  // Walk children (snapshot list because removals mutate childNodes).
  for (const child of Array.from(el.childNodes)) {
    if (child.nodeType === 1) {
      const childEl = child as Element;
      const childTag = childEl.localName.toLowerCase();
      // Drop foreign-namespace children and prevent <title> inside <desc> HTML integration point.
      if (
        (childEl.namespaceURI && childEl.namespaceURI !== SVG_NS) ||
        !ALLOWED_SVG_TAGS.has(childTag) ||
        (inDesc && childTag === "title")
      ) {
        childEl.remove();
        continue;
      }
      sanitizeElement(childEl, inDesc);
    } else if (child.nodeType !== 3) {
      // Drop comments (8) and processing instructions (7).
      child.parentNode?.removeChild(child);
    }
  }
}

/**
 * Parse and sanitize untrusted SVG markup against a strict DOM tag/attribute/style
 * allowlist before rendering via `v-html` or downloading.
 */
export function sanitizeSvgMarkup(markup: string, opts?: SanitizeSvgOptions): string {
  const stripped = String(markup || "").replace(LEADING_PROLOG_RE, "").trim();
  if (!stripped) return "";
  const input =
    opts?.wrapFragment && !/^<svg\b/i.test(stripped)
      ? `<svg xmlns="${SVG_NS}" viewBox="0 0 680 400" width="100%" role="img">${stripped}</svg>`
      : stripped;

  const root = parseSvgRoot(input);
  if (!root || root.localName.toLowerCase() !== "svg") return "";
  sanitizeElement(root);

  const serialized =
    typeof XMLSerializer !== "undefined"
      ? new XMLSerializer().serializeToString(root)
      : root.outerHTML || "";
  // Avoid self-closing <title/> or <desc/> which HTML5 v-html parsers can misparse as unclosed RCDATA.
  return serialized.replace(/<(title|desc)\b([^>]*)\/>/gi, "<$1$2></$1>");
}
