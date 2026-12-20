/** 2D thumbnail SVG/PNG preview capture helpers for EPAM Ketcher v3 iframes. */
import type { ChemExportSnapshot } from "@/lib/chemEditor";
import type { KetcherWindow } from "@/lib/ketcherBridge";

function normalizeImageResult(raw: string, format: "svg" | "png"): string {
  const trimmed = String(raw || "").trim();
  if (!trimmed) return "";
  if (trimmed.startsWith("data:image/")) return trimmed;
  if (format === "svg" && (trimmed.startsWith("<svg") || trimmed.startsWith("<?xml"))) {
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(trimmed)}`;
  }
  const cleanB64 = trimmed.replace(/\s+/g, "");
  if (!cleanB64) return "";
  const mime = format === "svg" ? "image/svg+xml" : "image/png";
  return `data:${mime};base64,${cleanB64}`;
}

function capturePolymerCanvasSvg(win: KetcherWindow): string {
  try {
    const doc = win.document;
    const canvas = doc?.querySelector?.("#polymer-editor-canvas");
    if (!canvas) return "";
    const drawn = canvas.querySelector(".drawn-structures");
    if (!drawn) return "";
    const drawnRect = drawn.getBoundingClientRect?.();
    const canvasRect = canvas.getBoundingClientRect?.();
    if (!drawnRect || !canvasRect || drawnRect.width <= 0 || drawnRect.height <= 0) {
      return "";
    }
    const clone = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    clone.innerHTML = canvas.innerHTML;
    clone.querySelector("#rectangle-selection-area")?.remove();
    clone.querySelectorAll(".dynamic-element, script").forEach((node) => node.remove());
    const inner = clone.innerHTML.trim();
    if (!inner) return "";
    const margin = 12;
    const x = drawnRect.x - canvasRect.x - margin;
    const y = drawnRect.y - canvasRect.y - margin;
    const w = drawnRect.width + margin * 2;
    const h = drawnRect.height + margin * 2;
    const svg =
      `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.ceil(w)}" height="${Math.ceil(h)}" ` +
      `viewBox="${x} ${y} ${w} ${h}">${inner}</svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  } catch {
    return "";
  }
}

function captureMicroCanvasSvg(win: KetcherWindow): string {
  try {
    const doc = win.document;
    const svgEl = doc?.querySelector?.('[data-testid="ketcher-canvas"] svg') as SVGSVGElement | null;
    if (!svgEl) return "";
    const shapes = Array.from(
      svgEl.querySelectorAll("path, line, polyline, polygon, rect, circle, ellipse, text"),
    );
    let minX = Number.POSITIVE_INFINITY;
    let minY = Number.POSITIVE_INFINITY;
    let maxX = Number.NEGATIVE_INFINITY;
    let maxY = Number.NEGATIVE_INFINITY;
    const svgWidth = Number(svgEl.getAttribute("width")) || svgEl.clientWidth || 0;
    const svgHeight = Number(svgEl.getAttribute("height")) || svgEl.clientHeight || 0;

    for (const node of shapes) {
      const el = node as SVGGraphicsElement;
      const opacity = el.getAttribute("opacity");
      if (opacity === "0" || el.style?.display === "none" || el.style?.visibility === "hidden") {
        continue;
      }
      const fill = (el.getAttribute("fill") || "").toLowerCase();
      const stroke = (el.getAttribute("stroke") || "").toLowerCase();
      if ((fill === "none" || fill === "transparent") && (stroke === "none" || !stroke)) {
        continue;
      }
      let box: { x: number; y: number; width: number; height: number } | null = null;
      try {
        if (typeof el.getBBox === "function") {
          const b = el.getBBox();
          if (b && (b.width > 0 || b.height > 0)) box = b;
        }
      } catch {
        box = null;
      }
      if (!box) continue;
      // Skip full-canvas backdrop rectangles if present.
      if (
        el.tagName.toLowerCase() === "rect" &&
        svgWidth > 0 &&
        svgHeight > 0 &&
        box.width >= svgWidth * 0.9 &&
        box.height >= svgHeight * 0.9
      ) {
        continue;
      }
      minX = Math.min(minX, box.x);
      minY = Math.min(minY, box.y);
      maxX = Math.max(maxX, box.x + box.width);
      maxY = Math.max(maxY, box.y + box.height);
    }

    if (!Number.isFinite(minX) || !Number.isFinite(minY) || maxX <= minX || maxY <= minY) {
      return "";
    }

    const clone = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    clone.innerHTML = svgEl.innerHTML;
    clone.querySelectorAll('desc, script, [opacity="0"]').forEach((node) => node.remove());
    const inner = clone.innerHTML.trim();
    if (!inner) return "";

    const margin = 12;
    const x = minX - margin;
    const y = minY - margin;
    const w = maxX - minX + margin * 2;
    const h = maxY - minY + margin * 2;
    const svg =
      `<svg xmlns="http://www.w3.org/2000/svg" width="${Math.ceil(w)}" height="${Math.ceil(h)}" ` +
      `viewBox="${x} ${y} ${w} ${h}">${inner}</svg>`;
    return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  } catch {
    return "";
  }
}

async function blobToDataUrl(blob: Blob): Promise<string> {
  if (blob.type === "image/svg+xml" && typeof blob.text === "function") {
    const text = (await blob.text()).trim();
    if (text) return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(text)}`;
  }
  if (typeof FileReader === "undefined") return "";
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "");
    reader.onerror = () => resolve("");
    reader.readAsDataURL(blob);
  });
}

/**
 * Render a lightweight 2D preview data URL (SVG preferred, PNG fallback) for
 * the Composer attachment card. Best-effort: returns "" if rendering fails so
 * workspace save and chat handoff are never blocked.
 */
export async function exportChemPreviewDataUrl(
  win: KetcherWindow,
  snapshot: Pick<ChemExportSnapshot, "kind" | "ket" | "content">,
): Promise<string> {
  if (win.isPolymerEditorTurnedOn || snapshot.kind === "macromolecule") {
    const canvasSvg = capturePolymerCanvasSvg(win);
    if (canvasSvg) return canvasSvg;
  }

  const ketcher = win.ketcher;
  if (!ketcher) return "";

  const candidates = [snapshot.ket, snapshot.content].filter(
    (item, idx, arr) => Boolean(item && item.trim()) && arr.indexOf(item) === idx,
  );

  // Indigo's `render-background-color` expects comma-separated RGB ("255, 255, 255") or ""
  // (never CSS hex "#ffffff"). Prefer `ketcher.generateImage` so Ketcher's editor render
  // settings (bond thickness, font size, coloring) are applied automatically.
  const bgOptions = ["255, 255, 255", ""];

  if (ketcher.generateImage) {
    for (const format of ["svg", "png"] as const) {
      for (const struct of candidates) {
        for (const backgroundColor of bgOptions) {
          try {
            const blob = await ketcher.generateImage(struct, {
              outputFormat: format,
              backgroundColor,
            });
            const dataUrl = await blobToDataUrl(blob);
            if (dataUrl) return dataUrl;
          } catch {
            /* Try next background / candidate / format. */
          }
        }
      }
    }
  }

  if (ketcher.structService?.generateImageAsBase64) {
    for (const format of ["svg", "png"] as const) {
      for (const struct of candidates) {
        for (const backgroundColor of bgOptions) {
          try {
            const raw = await ketcher.structService.generateImageAsBase64(struct, {
              outputFormat: format,
              backgroundColor,
            });
            const dataUrl = normalizeImageResult(raw, format);
            if (dataUrl) return dataUrl;
          } catch {
            /* Try next background / candidate / format. */
          }
        }
      }
    }
  }

  if (!win.isPolymerEditorTurnedOn) {
    const microCanvasSvg = captureMicroCanvasSvg(win);
    if (microCanvasSvg) return microCanvasSvg;
  }

  return "";
}
