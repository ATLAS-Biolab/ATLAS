import DOMPurify from "dompurify";
import type { Config as DomPurifyConfig } from "dompurify";

const SAFE_DATA_IMAGE = /^\s*data:image\/(?:png|jpeg|jpg|webp|gif|bmp);base64,[a-z0-9+/=\s]+$/i;
const URL_ATTRS = new Set(["href", "xlink:href", "src", "action", "formaction"]);
const PAINT_URL_ATTRS = new Set([
  "style",
  "filter",
  "fill",
  "stroke",
  "clip-path",
  "mask",
  "marker-start",
  "marker-mid",
  "marker-end",
]);
const EXTERNAL_CSS_URL_RE = /url\(\s*['"]?\s*(?:https?:|ftp:|\/\/|javascript:|data:(?!image\/(?:png|jpeg|jpg|webp|gif|bmp);base64,))/i;
const SCRIPT_BLOCK_RE = /<script\b[^>]*>[\s\S]*?<\/script>/gi;
const STYLE_BLOCK_RE = /<style\b[^>]*>[\s\S]*?<\/style>/gi;
const SVG_PROLOG_RE =
  /^(?:\s*(?:<\?xml[\s\S]*?\?>|<!DOCTYPE\b[\s\S]*?(?:\]\s*>|>)|<!--[\s\S]*?-->))+/i;

const BASE_FORBID_TAGS = [
  "script",
  "iframe",
  "object",
  "embed",
  "applet",
  "meta",
  "base",
  "link",
  "form",
  "animate",
  "animatecolor",
  "animatemotion",
  "animatetransform",
  "set",
];

function scrubSurvivingSvgDom(root: ParentNode, allowHtmlLabels: boolean): void {
  const forbidden = allowHtmlLabels ? null : new Set(["foreignobject", "style"]);
  for (const node of Array.from(root.querySelectorAll("*"))) {
    const tag = node.tagName.toLowerCase();
    if (forbidden?.has(tag)) {
      node.remove();
      continue;
    }
    if (tag === "use") {
      const ref = (node.getAttribute("href") ?? node.getAttribute("xlink:href") ?? "").trim();
      if (!ref.startsWith("#")) {
        node.remove();
        continue;
      }
    }
    for (const attr of Array.from(node.attributes)) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on")) {
        node.removeAttribute(attr.name);
        continue;
      }
      if (URL_ATTRS.has(name)) {
        const val = attr.value.trim();
        if (!val || val.startsWith("#")) continue;
        if (tag !== "use" && SAFE_DATA_IMAGE.test(val)) continue;
        node.removeAttribute(attr.name);
        continue;
      }
      if (PAINT_URL_ATTRS.has(name) && EXTERNAL_CSS_URL_RE.test(attr.value)) {
        node.removeAttribute(attr.name);
      }
    }
  }
}

function sanitizeSvgWithDomPurify(
  markup: string,
  options: { allowHtmlLabels: boolean },
): string {
  const { allowHtmlLabels } = options;
  // Strip script (and disallowed style) blocks first as defense-in-depth before DOMPurify parsing.
  let preCleaned = markup.replace(SCRIPT_BLOCK_RE, "");
  if (!allowHtmlLabels) {
    preCleaned = preCleaned.replace(STYLE_BLOCK_RE, "");
  }
  const config = (
    allowHtmlLabels
      ? {
          USE_PROFILES: { svg: true, svgFilters: true, html: true },
          ADD_TAGS: ["foreignObject", "use"],
          ADD_ATTR: ["dominant-baseline"],
          HTML_INTEGRATION_POINTS: { foreignobject: true },
          FORBID_TAGS: [...BASE_FORBID_TAGS],
          ADD_FORBID_CONTENTS: ["object", "embed", "applet"],
          RETURN_DOM: true,
        }
      : {
          USE_PROFILES: { svg: true, svgFilters: true },
          ADD_TAGS: ["use"],
          ADD_ATTR: ["dominant-baseline"],
          FORBID_TAGS: [...BASE_FORBID_TAGS, "foreignobject", "style"],
          ADD_FORBID_CONTENTS: ["object", "embed", "applet"],
          RETURN_DOM: true,
        }
  ) as DomPurifyConfig;
  const body = DOMPurify.sanitize(preCleaned, config) as unknown as HTMLElement | null;
  if (!body) return "";
  scrubSurvivingSvgDom(body, allowHtmlLabels);
  return body.innerHTML;
}

/** Strip executable / networked markup from an untrusted SVG fragment (DOMPurify). */
export function sanitizeChatSvg(markup: string): string {
  const trimmed = String(markup || "").trim();
  if (!trimmed) return "";
  // Strip XML declarations (e.g. RDKit / Matplotlib <?xml ...?>), DOCTYPE, and comments
  // before testing for a root <svg> so full documents are never double-wrapped.
  const unwrapped = trimmed.replace(SVG_PROLOG_RE, "").trimStart();
  if (!unwrapped) return "";
  const rooted = /^<svg\b/i.test(unwrapped)
    ? unwrapped
    : `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 400" width="100%" role="img">${unwrapped}</svg>`;
  return sanitizeSvgWithDomPurify(rooted, { allowHtmlLabels: false });
}

/**
 * Defense-in-depth sanitizer for SvgLightbox.
 * Untrusted SVGs forbid `<foreignObject>` and `<style>` by default; trusted Mermaid
 * diagrams rendered with `securityLevel: "strict"` opt in via `allowHtmlLabels`.
 */
export function sanitizeLightboxSvg(
  markup: string,
  options?: { allowHtmlLabels?: boolean },
): string {
  const trimmed = String(markup || "").trim();
  if (!trimmed) return "";
  const unwrapped = trimmed.replace(SVG_PROLOG_RE, "").trimStart();
  if (!unwrapped) return "";
  return sanitizeSvgWithDomPurify(unwrapped, {
    allowHtmlLabels: Boolean(options?.allowHtmlLabels),
  });
}
