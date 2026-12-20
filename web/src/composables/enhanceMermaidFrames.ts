import { t } from "@/i18n";

const ACTION_ICON = (href: string) =>
  `<svg class="mermaid-btn-ic" viewBox="0 0 24 24" aria-hidden="true"><use href="${href}"/></svg>`;

/**
 * Wrap each rendered Mermaid diagram with zoom/download chrome.
 * Safe to call repeatedly — already-enhanced frames are skipped.
 */
export function enhanceMermaidFrames(root: HTMLElement): number {
  const zoomLabel = t("preview.zoom");
  const downloadLabel = t("common.download");
  const blocks = root.querySelectorAll<HTMLElement>("pre.mermaid");
  let index = 0;
  for (const block of blocks) {
    const svg = block.querySelector("svg");
    if (!svg) continue;
    index += 1;
    if (block.closest(".mermaid-frame")) continue;

    const frame = document.createElement("div");
    frame.className = "mermaid-frame";
    frame.dataset.mermaidIndex = String(index);

    block.parentNode?.insertBefore(frame, block);
    frame.appendChild(block);
    block.classList.add("mermaid-zoomable");
    block.setAttribute("role", "button");
    block.setAttribute("tabindex", "0");
    block.setAttribute("aria-label", t("preview.chartZoomAria"));

    const actions = document.createElement("div");
    actions.className = "mermaid-actions";
    actions.innerHTML =
      `<button type="button" class="mermaid-btn" data-mermaid-action="zoom" ` +
      `title="${zoomLabel}" aria-label="${zoomLabel}">${ACTION_ICON("#i-expand")}</button>` +
      `<button type="button" class="mermaid-btn" data-mermaid-action="download" ` +
      `title="${downloadLabel}" aria-label="${downloadLabel}">${ACTION_ICON("#i-download")}</button>`;
    frame.appendChild(actions);
  }
  return index;
}

export function mermaidSvgFromTarget(target: HTMLElement): {
  svg: SVGSVGElement;
  svgHtml: string;
  index: string;
} | null {
  const frame = target.closest<HTMLElement>(".mermaid-frame");
  if (!frame) return null;
  const svg = frame.querySelector("svg");
  if (!(svg instanceof SVGSVGElement)) return null;
  return {
    svg,
    svgHtml: svg.outerHTML,
    index: frame.dataset.mermaidIndex || "1",
  };
}
