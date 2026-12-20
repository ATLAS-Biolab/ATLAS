/** Size an SVG so it fills a lightbox instead of staying preview-width. */

export function svgNativeSize(svg: SVGSVGElement): { width: number; height: number } {
  const vb = svg.viewBox?.baseVal;
  if (vb && vb.width > 1 && vb.height > 1) {
    return { width: vb.width, height: vb.height };
  }
  const attrW = Number.parseFloat(svg.getAttribute("width") || "");
  const attrH = Number.parseFloat(svg.getAttribute("height") || "");
  if (Number.isFinite(attrW) && Number.isFinite(attrH) && attrW > 1 && attrH > 1) {
    return { width: attrW, height: attrH };
  }
  try {
    const box = svg.getBBox();
    if (box.width > 1 && box.height > 1) return { width: box.width, height: box.height };
  } catch {
    /* SVG not in the document yet */
  }
  return { width: 960, height: 640 };
}

export function svgFitSize(
  nativeW: number,
  nativeH: number,
  availW: number,
  availH: number,
): { width: number; height: number } {
  if (nativeW <= 0 || nativeH <= 0 || availW <= 0 || availH <= 0) {
    return { width: Math.max(1, availW), height: Math.max(1, availH) };
  }
  const scale = Math.min(availW / nativeW, availH / nativeH);
  return {
    width: Math.max(1, Math.round(nativeW * scale)),
    height: Math.max(1, Math.round(nativeH * scale)),
  };
}

/** Wheel-zoom a stage about a cursor point. Scale stays in [1, 8]; 1 resets pan. */
export function zoomAboutPoint(
  scale: number,
  tx: number,
  ty: number,
  px: number,
  py: number,
  deltaY: number,
  deltaMode = 0,
): { scale: number; tx: number; ty: number } {
  let dy = deltaY;
  if (deltaMode === 1) dy *= 16;
  else if (deltaMode === 2) dy *= 800;
  const next = Math.min(8, Math.max(1, scale * Math.exp(-dy * 0.0016)));
  if (Math.abs(next - scale) < 0.0001) return { scale, tx, ty };
  if (next <= 1.001) return { scale: 1, tx: 0, ty: 0 };
  const ratio = next / scale;
  return {
    scale: next,
    tx: px - (px - tx) * ratio,
    ty: py - (py - ty) * ratio,
  };
}

export function applySvgFit(svg: SVGSVGElement, availW: number, availH: number): void {
  svg.removeAttribute("width");
  svg.removeAttribute("height");
  svg.style.width = "";
  svg.style.height = "";
  svg.style.maxWidth = "none";
  const native = svgNativeSize(svg);
  const fitted = svgFitSize(native.width, native.height, availW, availH);
  svg.style.width = `${fitted.width}px`;
  svg.style.height = `${fitted.height}px`;
}
