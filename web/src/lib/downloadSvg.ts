/** Trigger a browser download for an SVG string. */
export function downloadSvg(svg: string, filename = "diagram.svg"): void {
  const content = svg.trim();
  if (!content) return;
  const name = filename.endsWith(".svg") ? filename : `${filename}.svg`;
  triggerDownload(new Blob([content], { type: "image/svg+xml;charset=utf-8" }), name);
}

/**
 * Rasterize SVG to PNG and download (2× by default).
 * Prefer a live `SVGSVGElement` — Mermaid `outerHTML` is often not valid XML for <img>.
 */
export async function downloadSvgAsPng(
  source: SVGSVGElement | string,
  filename = "diagram.png",
  scale = 2,
): Promise<void> {
  const content =
    typeof source === "string" ? prepareSvgString(source) : serializeSvgForPng(source);
  if (!content) return;
  const stem = filename.replace(/\.(svg|png)$/i, "");
  const name = `${stem || "diagram"}.png`;

  const { width, height } = readSvgSize(content);
  const img = await loadSvgImage(content);
  const w = Math.max(1, Math.round((img.naturalWidth || width) * scale));
  const h = Math.max(1, Math.round((img.naturalHeight || height) * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, w, h);
  ctx.drawImage(img, 0, 0, w, h);
  const png = await canvasToBlob(canvas, "image/png");
  if (!png) return;
  triggerDownload(png, name);
}

/** Clone a live SVG into XML that <img> / canvas can load. */
export function serializeSvgForPng(svg: SVGSVGElement): string {
  const clone = svg.cloneNode(true) as SVGSVGElement;
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  if (!clone.getAttribute("xmlns:xlink")) {
    clone.setAttribute("xmlns:xlink", "http://www.w3.org/1999/xlink");
  }
  clone.querySelectorAll("script").forEach((node) => node.remove());

  const size = measureSvg(svg);
  clone.setAttribute("width", String(size.width));
  clone.setAttribute("height", String(size.height));
  if (!clone.getAttribute("viewBox")) {
    clone.setAttribute("viewBox", `0 0 ${size.width} ${size.height}`);
  }

  // Inline computed text color isn't required; force opaque background via style on root.
  const prevStyle = clone.getAttribute("style") || "";
  if (!/background/i.test(prevStyle)) {
    clone.setAttribute("style", `${prevStyle};background:#fff`.replace(/^;/, ""));
  }

  return new XMLSerializer().serializeToString(clone);
}

function prepareSvgString(svg: string): string {
  let content = svg.trim();
  if (!content) return "";
  if (!/\sxmlns=/.test(content)) {
    content = content.replace(/<svg\b/, '<svg xmlns="http://www.w3.org/2000/svg"');
  }
  if (!/\sxmlns:xlink=/.test(content)) {
    content = content.replace(/<svg\b/, '<svg xmlns:xlink="http://www.w3.org/1999/xlink"');
  }
  const size = readSvgSize(content);
  if (!/\bwidth=["']?[\d.]+/.test(content)) {
    content = content.replace(/<svg\b/, `<svg width="${size.width}"`);
  }
  if (!/\bheight=["']?[\d.]+/.test(content)) {
    content = content.replace(/<svg\b/, `<svg height="${size.height}"`);
  }
  return content;
}

function measureSvg(svg: SVGSVGElement): { width: number; height: number } {
  const rect = svg.getBoundingClientRect();
  if (rect.width > 0 && rect.height > 0) {
    return { width: Math.ceil(rect.width), height: Math.ceil(rect.height) };
  }
  const attrW = Number.parseFloat(svg.getAttribute("width") || "");
  const attrH = Number.parseFloat(svg.getAttribute("height") || "");
  if (attrW > 0 && attrH > 0) return { width: attrW, height: attrH };
  try {
    const bbox = svg.getBBox();
    if (bbox.width > 0 && bbox.height > 0) {
      return { width: Math.ceil(bbox.width), height: Math.ceil(bbox.height) };
    }
  } catch {
    // Not rendered / not in document.
  }
  return readSvgSize(svg.outerHTML);
}

function readSvgSize(svg: string): { width: number; height: number } {
  const viewBox = svg.match(/\bviewBox=["']?\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)/i);
  if (viewBox) {
    const w = Number(viewBox[3]);
    const h = Number(viewBox[4]);
    if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
      return { width: w, height: h };
    }
  }
  const width = Number(svg.match(/\bwidth=["']?([\d.]+)/i)?.[1]);
  const height = Number(svg.match(/\bheight=["']?([\d.]+)/i)?.[1]);
  return {
    width: Number.isFinite(width) && width > 0 ? width : 800,
    height: Number.isFinite(height) && height > 0 ? height : 600,
  };
}

/** Try URI-encoded data URL, then base64 — Mermaid markup is picky across browsers. */
async function loadSvgImage(svgXml: string): Promise<HTMLImageElement> {
  const candidates = [
    `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgXml)}`,
    `data:image/svg+xml;base64,${utf8ToBase64(svgXml)}`,
  ];
  let lastError: unknown;
  for (const src of candidates) {
    try {
      return await loadImage(src);
    } catch (error) {
      lastError = error;
    }
  }
  throw lastError instanceof Error
    ? lastError
    : new Error("failed to load svg for png export");
}

function utf8ToBase64(value: string): string {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("failed to load svg for png export"));
    img.src = src;
  });
}

function canvasToBlob(canvas: HTMLCanvasElement, type: string): Promise<Blob | null> {
  return new Promise((resolve) => {
    canvas.toBlob((blob) => resolve(blob), type);
  });
}

/** Safe download filename from a title. */
export function safeDownloadName(title: string, fallback: string, ext: string): string {
  const stem = String(title || "")
    .replace(/[^\w\u4e00-\u9fff.-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 60);
  const cleanExt = ext.replace(/^\./, "");
  return `${stem || fallback}.${cleanExt}`;
}

export function downloadCanvasPng(canvas: HTMLCanvasElement, filename: string): void {
  canvas.toBlob((blob) => {
    if (blob) triggerDownload(blob, filename.endsWith(".png") ? filename : `${filename}.png`);
  }, "image/png");
}

export function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
