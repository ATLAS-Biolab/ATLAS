/** Session image canvas: placement, marks, and the edit handoff fence. */
import { apiFetch } from "@/api/client";

export const IMAGE_CANVAS_TAB_ID = "image-canvas";
export const IMAGE_REGIONS_DIR = "/workspace/.atlas/image-regions";

export const NODE_EDGE = 480;
export const NODE_GAP = 48;
export const MAX_CANVAS_NODES = 24;
const MIN_RECT = 0.01;

export type RectMark = {
  id: string;
  n: number;
  kind: "rect";
  x: number;
  y: number;
  w: number;
  h: number;
  text: string;
};

export type BrushMark = {
  id: string;
  n: number;
  kind: "brush";
  points: [number, number][];
  text: string;
};

export type PointMark = {
  id: string;
  n: number;
  kind: "point";
  x: number;
  y: number;
  text: string;
};

export type ImageMark = RectMark | BrushMark | PointMark;

export type CanvasImageSource = "generated" | "file";

export type CanvasNode = {
  id: string;
  path: string;
  x: number;
  y: number;
  w: number;
  h: number;
  marks: ImageMark[];
  /** `generated` when generate_image placed the node. Anything else is `file`. */
  source?: CanvasImageSource;
};

export type CanvasView = { x: number; y: number; k: number };

export type CanvasDoc = {
  nodes: CanvasNode[];
  view: CanvasView;
};

export function emptyCanvasDoc(): CanvasDoc {
  // x/y pan the centered picture. They are not a position on an infinite canvas.
  return { nodes: [], view: { x: 0, y: 0, k: 1 } };
}

/** Largest box of `content` that fits in the stage, leaving `pad` on every side. */
export function containBox(
  stageWidth: number,
  stageHeight: number,
  contentWidth: number,
  contentHeight: number,
  pad = 28,
): { w: number; h: number } {
  const availW = Math.max(1, stageWidth - pad * 2);
  const availH = Math.max(1, stageHeight - pad * 2);
  if (!(contentWidth > 0) || !(contentHeight > 0)) return { w: availW, h: availH };
  const scale = Math.min(availW / contentWidth, availH / contentHeight);
  return {
    w: Math.max(1, Math.floor(Math.min(availW, contentWidth * scale))),
    h: Math.max(1, Math.floor(Math.min(availH, contentHeight * scale))),
  };
}

export function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(0, value));
}

export function displaySize(
  naturalWidth: number,
  naturalHeight: number,
  edge = NODE_EDGE,
): { w: number; h: number } {
  const width = Math.max(1, naturalWidth);
  const height = Math.max(1, naturalHeight);
  const scale = edge / Math.max(width, height);
  return {
    w: Math.max(80, Math.round(width * scale)),
    h: Math.max(80, Math.round(height * scale)),
  };
}

export function nextNodeOrigin(nodes: CanvasNode[]): { x: number; y: number } {
  if (!nodes.length) return { x: 64, y: 64 };
  const right = nodes.reduce((max, node) => Math.max(max, node.x + node.w), 0);
  return { x: right + NODE_GAP, y: nodes[0]?.y ?? 64 };
}

/** Add the path once. A repeat selects the node already on the canvas. */
export function appendCanvasImage(
  doc: CanvasDoc,
  path: string,
  id: string,
  source: CanvasImageSource = "file",
): { doc: CanvasDoc; id: string } {
  const found = doc.nodes.find((node) => node.path === path);
  if (found) {
    if (source === "generated") found.source = "generated";
    return { doc, id: found.id };
  }
  const origin = nextNodeOrigin(doc.nodes);
  const node: CanvasNode = { id, path, x: origin.x, y: origin.y, w: 0, h: 0, marks: [], source };
  const nodes = [...doc.nodes, node];
  const trimmed = nodes.length > MAX_CANVAS_NODES ? nodes.slice(nodes.length - MAX_CANVAS_NODES) : nodes;
  return { doc: { ...doc, nodes: trimmed }, id: node.id };
}

export function normalizeRect(
  x0: number,
  y0: number,
  x1: number,
  y1: number,
): { x: number; y: number; w: number; h: number } {
  const left = clamp01(Math.min(x0, x1));
  const top = clamp01(Math.min(y0, y1));
  const right = clamp01(Math.max(x0, x1));
  const bottom = clamp01(Math.max(y0, y1));
  return { x: left, y: top, w: right - left, h: bottom - top };
}

export function rectIsDrawable(width: number, height: number): boolean {
  return width >= MIN_RECT && height >= MIN_RECT;
}

export function nextMarkNumber(marks: ImageMark[]): number {
  return marks.reduce((max, mark) => Math.max(max, mark.n), 0) + 1;
}

/** On-canvas outline for both rectangle and freehand marks, in screen pixels. */
export const MARK_STROKE_PX = 1.5;

/** Freehand width as a fraction of the image's short side at the current view. */
export function brushWidthForView(nodeShort: number, zoom: number): number {
  const scale = Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
  const short = Math.max(1, nodeShort) * scale;
  const width = Math.round((MARK_STROKE_PX / short) * 10000) / 10000;
  if (width <= 0) return 0.0001;
  return Math.min(1, width);
}

export const BRUSH_WIDTH = brushWidthForView(NODE_EDGE, 1);
export const MAX_REGION_COUNT = 32;
export const MAX_INSTRUCTION_CHARS = 500;
const MAX_BRUSH_POINTS = 512;

export type RegionDocument = {
  version: 1;
  source: string;
  source_size: { width: number; height: number };
  regions: RegionRecord[];
};

type RegionRecord =
  | {
      id: number;
      shape: "rect";
      x: number;
      y: number;
      w: number;
      h: number;
      instruction: string;
    }
  | {
      id: number;
      shape: "brush";
      points: [number, number][];
      width: number;
      instruction: string;
    }
  | {
      id: number;
      shape: "point";
      x: number;
      y: number;
      instruction: string;
    };

function sourceStem(source: string): string {
  const normalized = source.replace(/\\/g, "/");
  const slash = normalized.lastIndexOf("/");
  const name = slash >= 0 ? normalized.slice(slash + 1) : normalized;
  const dot = name.lastIndexOf(".");
  const raw = dot > 0 ? name.slice(0, dot) : name;
  return raw.replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/^[.-]+|[.-]+$/g, "").slice(0, 64) || "image";
}

export function regionsUploadTarget(source: string, hash8: string): {
  directory: string;
  filename: string;
  path: string;
} {
  const stem = sourceStem(source);
  const filename = `${stem}.regions.${hash8}.json`;
  return { directory: IMAGE_REGIONS_DIR, filename, path: `${IMAGE_REGIONS_DIR}/${filename}` };
}

export async function saveImageRegions(options: {
  document: RegionDocument;
  projectId?: string | null;
  sessionId?: string | null;
  headers: Record<string, string>;
}): Promise<{ path: string; size: number }> {
  const response = await apiFetch("/api/image-canvas/regions", {
    method: "POST",
    auth: false,
    headers: { "Content-Type": "application/json", ...options.headers },
    body: JSON.stringify({
      document: options.document,
      project_id: options.projectId || null,
      session_id: options.sessionId || null,
    }),
  });
  const payload = (await response.json().catch(() => null)) as
    | { path?: unknown; size?: unknown; detail?: unknown }
    | null;
  if (!response.ok || typeof payload?.path !== "string" || !payload.path) {
    const detail = typeof payload?.detail === "string" ? payload.detail : "";
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return { path: payload.path, size: Number(payload.size) || 0 };
}

function unit(value: number): number {
  return Math.round(clamp01(value) * 10000) / 10000;
}

export function simplifyPoints(points: [number, number][], limit = MAX_BRUSH_POINTS): [number, number][] {
  if (points.length <= limit) return points.map(([x, y]) => [unit(x), unit(y)]);
  const last = points.length - 1;
  const sampled: [number, number][] = [];
  for (let index = 0; index < limit; index += 1) {
    const point = points[Math.round((index * last) / (limit - 1))] || points[0];
    const next: [number, number] = [unit(point[0]), unit(point[1])];
    const previous = sampled[sampled.length - 1];
    if (!previous || previous[0] !== next[0] || previous[1] !== next[1]) sampled.push(next);
  }
  return sampled.length >= 2 ? sampled : points.slice(0, 2).map(([x, y]) => [unit(x), unit(y)]);
}

export function buildRegionDocument(
  source: string,
  width: number,
  height: number,
  marks: ImageMark[],
  brushWidth = BRUSH_WIDTH,
): RegionDocument {
  const regions = [...marks]
    .sort((a, b) => a.n - b.n)
    .map((mark): RegionRecord => {
      const instruction = mark.text.replace(/\s+/g, " ").trim().slice(0, MAX_INSTRUCTION_CHARS);
      if (mark.kind === "rect") {
        // Compute right/bottom first so rounded x + w never exceeds 1.0000.
        const rawX = unit(mark.x);
        const rawY = unit(mark.y);
        const right = unit(mark.x + mark.w);
        const bottom = unit(mark.y + mark.h);
        const w = Math.max(0.0001, Math.round((right - rawX) * 10000) / 10000);
        const h = Math.max(0.0001, Math.round((bottom - rawY) * 10000) / 10000);
        const x = rawX + w > 1 ? Math.round((1 - w) * 10000) / 10000 : rawX;
        const y = rawY + h > 1 ? Math.round((1 - h) * 10000) / 10000 : rawY;
        return {
          id: mark.n,
          shape: "rect",
          x,
          y,
          w,
          h,
          instruction,
        };
      }
      if (mark.kind === "point") {
        return {
          id: mark.n,
          shape: "point",
          x: unit(mark.x),
          y: unit(mark.y),
          instruction,
        };
      }
      return {
        id: mark.n,
        shape: "brush",
        points: simplifyPoints(mark.points),
        width: brushWidth,
        instruction,
      };
    });
  return { version: 1, source, source_size: { width, height }, regions };
}

export async function regionContentHash(document: RegionDocument): Promise<string> {
  const encoded = new TextEncoder().encode(JSON.stringify(document));
  const digest = await crypto.subtle.digest("SHA-256", encoded);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("").slice(0, 8);
}

function fenceTicks(body: string): string {
  let count = 3;
  for (const run of body.match(/`{3,}/g) || []) count = Math.max(count, run.length + 1);
  return "`".repeat(count);
}

export function markLine(mark: ImageMark): string {
  const text = mark.text.replace(/\s+/g, " ").trim();
  return `- #${mark.n} ${mark.kind}: ${text}`;
}

/** Composer text: intro for the person, fence for the agent. */
export function buildImageEditHandoff(
  intro: string,
  source: string,
  regionsPath: string,
  marks: ImageMark[],
  imageSource: CanvasImageSource = "file",
): string {
  const lines = [`source: ${source}`, `origin: ${imageSource}`, `regions: ${regionsPath}`];
  const ordered = [...marks].sort((a, b) => a.n - b.n);
  for (const mark of ordered) lines.push(markLine(mark));
  const body = lines.join("\n");
  const ticks = fenceTicks(body);
  return `${intro.trim()}\n\n${ticks}image-edit:${source}\n${body}\n${ticks}`;
}

type Box2D = { left: number; top: number; right: number; bottom: number };

function clampRange(value: number, min: number, max: number): number {
  return Math.min(Math.max(min, value), Math.max(min, max));
}

function overlapArea(a: Box2D, b: Box2D): number {
  const dx = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
  const dy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
  return dx * dy;
}

function markNormalizedBounds(mark: ImageMark): { geo: Box2D; anchor: { x: number; y: number } } {
  if (mark.kind === "rect") {
    return {
      geo: { left: mark.x, top: mark.y, right: mark.x + mark.w, bottom: mark.y + mark.h },
      anchor: { x: mark.x, y: mark.y },
    };
  }
  if (mark.kind === "point") {
    return {
      geo: { left: mark.x, top: mark.y, right: mark.x, bottom: mark.y },
      anchor: { x: mark.x, y: mark.y },
    };
  }
  const first = mark.points[0] ?? [0, 0];
  let left = first[0];
  let right = first[0];
  let top = first[1];
  let bottom = first[1];
  for (const [px, py] of mark.points) {
    if (px < left) left = px;
    if (px > right) right = px;
    if (py < top) top = py;
    if (py > bottom) bottom = py;
  }
  return {
    geo: { left, top, right, bottom },
    anchor: { x: first[0], y: first[1] },
  };
}

/** Place the inline annotation popover around the mark geometry and pin without overlapping them. */
export function placeMarkPopover(options: {
  mark: ImageMark;
  stage: { w: number; h: number };
  frame: { w: number; h: number };
  view: CanvasView;
  popH?: number;
  toolbarClearance?: number;
}): { left: number; top: number; width: number } {
  const { mark, stage, frame, view } = options;
  const popW = Math.min(340, Math.max(220, stage.w - 24));
  const popH = options.popH ?? 52;
  const pad = 12;
  const gap = 14;
  const topSafe = options.toolbarClearance ?? 64;
  if (stage.w <= 0 || stage.h <= 0) {
    return { left: pad, top: pad, width: Math.round(popW) };
  }

  const zoom = Number.isFinite(view.k) && view.k > 0 ? view.k : 1;
  const toStageX = (nx: number) => stage.w / 2 + view.x + (nx - 0.5) * frame.w * zoom;
  const toStageY = (ny: number) => stage.h / 2 + view.y + (ny - 0.5) * frame.h * zoom;

  const { geo, anchor } = markNormalizedBounds(mark);
  const geoBox: Box2D = {
    left: toStageX(geo.left),
    top: toStageY(geo.top),
    right: toStageX(geo.right),
    bottom: toStageY(geo.bottom),
  };
  const anchorX = toStageX(anchor.x);
  const anchorY = toStageY(anchor.y);
  const badgeBox: Box2D = {
    left: anchorX - 18,
    top: anchorY - 42,
    right: anchorX + 24,
    bottom: anchorY - 4,
  };
  const exclusion: Box2D = {
    left: Math.min(geoBox.left, badgeBox.left),
    top: Math.min(geoBox.top, badgeBox.top),
    right: Math.max(geoBox.right, badgeBox.right),
    bottom: Math.max(geoBox.bottom, badgeBox.bottom),
  };
  const centerX = (geoBox.left + geoBox.right) / 2;
  const centerY = (geoBox.top + geoBox.bottom) / 2;
  const maxLeft = Math.max(pad, stage.w - popW - pad);
  const maxTop = Math.max(pad, stage.h - popH - pad);

  const boxOf = (left: number, top: number, width: number): Box2D => ({
    left,
    top,
    right: left + width,
    bottom: top + popH,
  });

  const centeredLeft = clampRange(centerX - popW / 2, pad, maxLeft);
  const sideTop = clampRange(centerY - popH / 2, topSafe, maxTop);
  const sideTopUnclampedToolbar = clampRange(centerY - popH / 2, pad, maxTop);

  const belowTop = exclusion.bottom + gap;
  const aboveTop = exclusion.top - gap - popH;
  const rightLeft = exclusion.right + gap;
  const rightW = Math.min(popW, stage.w - pad - rightLeft);
  const leftAvail = exclusion.left - gap - pad;
  const leftW = Math.min(popW, leftAvail);
  const leftSideLeft = exclusion.left - gap - leftW;

  const candidates: Array<{ left: number; top: number; width: number; valid: boolean }> = [
    {
      left: centeredLeft,
      top: belowTop,
      width: popW,
      valid: belowTop >= pad && belowTop + popH <= stage.h - pad,
    },
    {
      left: centeredLeft,
      top: aboveTop,
      width: popW,
      valid: aboveTop >= topSafe && aboveTop + popH <= stage.h - pad,
    },
    {
      left: rightLeft,
      top: sideTop,
      width: rightW,
      valid: rightW >= 200 && rightLeft >= pad && sideTop >= pad && sideTop + popH <= stage.h - pad,
    },
    {
      left: leftSideLeft,
      top: sideTop,
      width: leftW,
      valid:
        leftW >= 200 && leftSideLeft >= pad && sideTop >= pad && sideTop + popH <= stage.h - pad,
    },
    {
      left: centeredLeft,
      top: aboveTop,
      width: popW,
      valid: aboveTop >= pad && aboveTop + popH <= stage.h - pad,
    },
    {
      left: rightLeft,
      top: sideTopUnclampedToolbar,
      width: rightW,
      valid:
        rightW >= 200 &&
        rightLeft >= pad &&
        sideTopUnclampedToolbar >= pad &&
        sideTopUnclampedToolbar + popH <= stage.h - pad,
    },
    {
      left: leftSideLeft,
      top: sideTopUnclampedToolbar,
      width: leftW,
      valid:
        leftW >= 200 &&
        leftSideLeft >= pad &&
        sideTopUnclampedToolbar >= pad &&
        sideTopUnclampedToolbar + popH <= stage.h - pad,
    },
  ];

  for (const candidate of candidates) {
    if (
      candidate.valid &&
      overlapArea(boxOf(candidate.left, candidate.top, candidate.width), exclusion) === 0
    ) {
      return {
        left: Math.round(candidate.left),
        top: Math.round(candidate.top),
        width: Math.round(candidate.width),
      };
    }
  }

  // Only reached when a mark fills almost the entire stage; pick minimum overlap inside stage bounds.
  const fallbacks: Array<{ left: number; top: number; width: number }> = [
    { left: centeredLeft, top: clampRange(belowTop, pad, maxTop), width: popW },
    { left: centeredLeft, top: clampRange(aboveTop, pad, maxTop), width: popW },
    { left: clampRange(rightLeft, pad, maxLeft), top: sideTop, width: popW },
    { left: clampRange(leftSideLeft, pad, maxLeft), top: sideTop, width: popW },
    { left: centeredLeft, top: pad, width: popW },
    { left: centeredLeft, top: maxTop, width: popW },
  ];
  let best = fallbacks[0];
  let bestOverlap = overlapArea(boxOf(best.left, best.top, best.width), exclusion);
  for (const candidate of fallbacks.slice(1)) {
    const area = overlapArea(boxOf(candidate.left, candidate.top, candidate.width), exclusion);
    if (area < bestOverlap) {
      best = candidate;
      bestOverlap = area;
    }
  }
  return {
    left: Math.round(best.left),
    top: Math.round(best.top),
    width: Math.round(best.width),
  };
}
