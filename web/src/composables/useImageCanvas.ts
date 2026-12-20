import { reactive } from "vue";
import {
  appendCanvasImage,
  emptyCanvasDoc,
  nextMarkNumber,
  type BrushMark,
  type CanvasDoc,
  type CanvasImageSource,
  type CanvasView,
  type ImageMark,
  type PointMark,
  type RectMark,
} from "@/lib/imageCanvas";

const STORAGE_PREFIX = "atlas.image-canvas.v1:";
const retainedUrls = new Map<string, string>();

function retainKey(sessionId: string, nodeId: string): string {
  return `${sessionId}:${nodeId}`;
}

/** Bitmap already shown for this node. A later overwrite of the file must not replace it. */
export function retainedCanvasUrl(sessionId: string, nodeId: string): string {
  return retainedUrls.get(retainKey(sessionId, nodeId)) || "";
}

export function retainCanvasUrl(sessionId: string, nodeId: string, url: string): void {
  const key = retainKey(sessionId, nodeId);
  const previous = retainedUrls.get(key);
  if (previous && previous !== url) URL.revokeObjectURL(previous);
  retainedUrls.set(key, url);
}

export function releaseCanvasUrl(sessionId: string, nodeId: string): void {
  const key = retainKey(sessionId, nodeId);
  const url = retainedUrls.get(key);
  if (url) URL.revokeObjectURL(url);
  retainedUrls.delete(key);
}

function releaseSession(sessionId: string): void {
  if (!sessionId) return;
  const prefix = `${sessionId}:`;
  for (const key of [...retainedUrls.keys()]) {
    if (!key.startsWith(prefix)) continue;
    const url = retainedUrls.get(key);
    if (url) URL.revokeObjectURL(url);
    retainedUrls.delete(key);
  }
}

export const imageCanvas = reactive({
  sessionId: "",
  tabOpen: false,
  active: false,
  focus: 0,
  doc: emptyCanvasDoc() as CanvasDoc,
  selectedId: "",
  editingId: "",
});

function storageKey(sessionId: string): string {
  return `${STORAGE_PREFIX}${sessionId}`;
}

function asDoc(raw: unknown): CanvasDoc {
  if (!raw || typeof raw !== "object") return emptyCanvasDoc();
  const nodes = (raw as { nodes?: unknown }).nodes;
  if (!Array.isArray(nodes)) return emptyCanvasDoc();
  const kept: CanvasDoc["nodes"] = [];
  for (const node of nodes) {
    if (!node || typeof node !== "object") continue;
    const item = node as CanvasDoc["nodes"][number];
    if (typeof item.path !== "string" || typeof item.id !== "string") continue;
    const keptNode: CanvasDoc["nodes"][number] = {
      id: item.id,
      path: item.path,
      x: Number(item.x) || 0,
      y: Number(item.y) || 0,
      w: Number(item.w) || 0,
      h: Number(item.h) || 0,
      // Do not restore mark history across page reloads; sent edits stay in chat history.
      marks: [],
    };
    if (item.source === "generated" || item.source === "file") keptNode.source = item.source;
    kept.push(keptNode);
  }
  // Older documents stored the infinite-canvas camera in `view`. Those numbers
  // push a single picture off the stage, so a loaded canvas always opens fitted.
  return { nodes: kept, view: { x: 0, y: 0, k: 1 } };
}

function persist(): void {
  const sessionId = imageCanvas.sessionId;
  if (!sessionId || typeof sessionStorage === "undefined") return;
  try {
    const doc = {
      view: imageCanvas.doc.view,
      nodes: imageCanvas.doc.nodes.map((node) => ({ ...node, marks: [] })),
    };
    sessionStorage.setItem(
      storageKey(sessionId),
      JSON.stringify({ ...doc, activeId: imageCanvas.selectedId }),
    );
  } catch {
    /* A full quota keeps the in-memory canvas. */
  }
}

function load(sessionId: string): { doc: CanvasDoc; activeId: string } {
  const empty = { doc: emptyCanvasDoc(), activeId: "" };
  if (!sessionId || typeof sessionStorage === "undefined") return empty;
  try {
    const raw = sessionStorage.getItem(storageKey(sessionId));
    if (!raw) return empty;
    const parsed = JSON.parse(raw) as { activeId?: unknown };
    const activeId = typeof parsed.activeId === "string" ? parsed.activeId : "";
    return { doc: asDoc(parsed), activeId };
  } catch {
    return empty;
  }
}

export function bindImageCanvas(sessionId: string): void {
  const next = sessionId || "";
  if (imageCanvas.sessionId === next) return;
  persist();
  imageCanvas.sessionId = next;
  const loaded = load(next);
  imageCanvas.doc = loaded.doc;
  const ids = loaded.doc.nodes.map((node) => node.id);
  imageCanvas.selectedId = ids.includes(loaded.activeId) ? loaded.activeId : ids.at(-1) || "";
  imageCanvas.editingId = "";
  imageCanvas.tabOpen = false;
  imageCanvas.active = false;
}

export function activateImageCanvas(): void {
  imageCanvas.tabOpen = true;
  imageCanvas.active = true;
}

export function deactivateImageCanvas(): void {
  imageCanvas.active = false;
}

export function closeImageCanvasTab(): void {
  imageCanvas.tabOpen = false;
  imageCanvas.active = false;
}

function newId(prefix: string): string {
  return `${prefix}${Math.random().toString(36).slice(2, 10)}`;
}

export function addCanvasImage(path: string, source: CanvasImageSource = "file"): void {
  const incoming = path.trim();
  if (!incoming) return;
  const placed = appendCanvasImage(imageCanvas.doc, incoming, newId("n"), source);
  imageCanvas.doc = placed.doc;
  imageCanvas.selectedId = placed.id;
  imageCanvas.editingId = "";
  activateImageCanvas();
  imageCanvas.focus += 1;
  persist();
}

export function selectCanvasNode(id: string): void {
  imageCanvas.selectedId = id;
  imageCanvas.editingId = "";
  persist();
}

export function moveCanvasNode(id: string, x: number, y: number): void {
  const node = imageCanvas.doc.nodes.find((item) => item.id === id);
  if (!node) return;
  node.x = x;
  node.y = y;
  persist();
}

export function resizeCanvasNode(id: string, width: number, height: number): void {
  const node = imageCanvas.doc.nodes.find((item) => item.id === id);
  if (!node || node.w > 0) return;
  node.w = width;
  node.h = height;
  persist();
}

export function setCanvasView(view: CanvasView): void {
  imageCanvas.doc.view = view;
  persist();
}

function selectedNode() {
  return imageCanvas.doc.nodes.find((node) => node.id === imageCanvas.selectedId) || null;
}

export function addCanvasMark(
  mark:
    | Omit<RectMark, "id" | "n" | "text">
    | Omit<BrushMark, "id" | "n" | "text">
    | Omit<PointMark, "id" | "n" | "text">,
): void {
  const node = selectedNode();
  if (!node) return;
  const next = {
    ...mark,
    id: newId("m"),
    n: nextMarkNumber(node.marks),
    text: "",
  } as ImageMark;
  if (next.kind === "brush") {
    next.points = next.points.map((point) => [point[0], point[1]]);
  }
  node.marks.push(next);
  imageCanvas.editingId = next.id;
  persist();
}

export function updateCanvasMark(id: string, text: string): void {
  const node = selectedNode();
  const mark = node?.marks.find((item) => item.id === id);
  if (!mark) return;
  mark.text = text;
  persist();
}

export function removeCanvasMark(id: string): void {
  const node = selectedNode();
  if (!node) return;
  node.marks = node.marks.filter((item) => item.id !== id);
  if (imageCanvas.editingId === id) imageCanvas.editingId = "";
  persist();
}

export function removeCanvasImage(id: string): void {
  const index = imageCanvas.doc.nodes.findIndex((node) => node.id === id);
  if (index < 0) return;
  const nodes = imageCanvas.doc.nodes.filter((node) => node.id !== id);
  releaseCanvasUrl(imageCanvas.sessionId, id);
  imageCanvas.doc = { ...imageCanvas.doc, nodes };
  if (imageCanvas.selectedId === id) {
    const neighbor = nodes[index] || nodes[index - 1];
    imageCanvas.selectedId = neighbor?.id || "";
    imageCanvas.editingId = "";
  }
  persist();
}

export function clearCanvasMarks(id = imageCanvas.selectedId): void {
  const node = imageCanvas.doc.nodes.find((item) => item.id === id);
  if (!node) return;
  node.marks = [];
  imageCanvas.editingId = "";
  persist();
}

export function clearCanvasImages(): void {
  for (const node of imageCanvas.doc.nodes) releaseCanvasUrl(imageCanvas.sessionId, node.id);
  imageCanvas.doc = { ...imageCanvas.doc, nodes: [] };
  imageCanvas.selectedId = "";
  imageCanvas.editingId = "";
  persist();
}

/** Test isolation. */
export function resetImageCanvas(): void {
  if (imageCanvas.sessionId && typeof sessionStorage !== "undefined") {
    sessionStorage.removeItem(storageKey(imageCanvas.sessionId));
  }
  releaseSession(imageCanvas.sessionId);
  imageCanvas.sessionId = "";
  imageCanvas.tabOpen = false;
  imageCanvas.active = false;
  imageCanvas.focus = 0;
  imageCanvas.doc = emptyCanvasDoc();
  imageCanvas.selectedId = "";
  imageCanvas.editingId = "";
}
