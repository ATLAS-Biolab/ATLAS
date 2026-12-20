<template>
  <section
    ref="boardRef"
    tabindex="-1"
    class="image-canvas"
    :data-tool="tool"
    :data-rail="imageCanvas.doc.nodes.length > 1 ? 'true' : 'false'"
    @wheel.prevent="onWheel"
    @pointerdown="onPointerDown"
    @pointermove="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
  >
    <div class="image-canvas-body">
      <div ref="stageRef" class="image-canvas-stage">
        <p v-if="!imageCanvas.doc.nodes.length" class="image-canvas-empty">
          {{ t("preview.canvas.empty") }}
        </p>
        <article
          v-else-if="selected"
          :key="selected.id"
          class="image-canvas-node"
          :data-node-id="selected.id"
          :style="frameStyle"
        >
          <div class="image-canvas-frame">
            <img
              v-if="urls[selected.id]"
              :ref="(el) => { if (selected) noteImage(selected.id, el); }"
              :src="urls[selected.id]"
              alt=""
              draggable="false"
              @load="onImageLoad(selected.id, $event)"
              @error="onImageError(selected.id)"
            />
            <span v-else class="image-canvas-pending">{{ t("preview.loadingImage") }}</span>
            <svg class="image-canvas-marks" viewBox="0 0 1 1" preserveAspectRatio="none">
              <rect
                v-if="editingMark && editingMark.kind === 'rect'"
                :x="editingMark.x"
                :y="editingMark.y"
                :width="editingMark.w"
                :height="editingMark.h"
              />
              <polyline
                v-else-if="editingMark && editingMark.kind === 'brush'"
                fill="none"
                :points="polyPoints(editingMark.points)"
              />
              <rect
                v-if="draft && draft.nodeId === selected.id && draft.kind === 'rect'"
                :x="draft.rect.x"
                :y="draft.rect.y"
                :width="draft.rect.w"
                :height="draft.rect.h"
              />
              <polyline
                v-if="draft && draft.nodeId === selected.id && draft.kind === 'brush'"
                fill="none"
                :points="polyPoints(draft.points)"
              />
            </svg>
            <span class="image-canvas-name">{{ fileName(selected.path) }}</span>
          </div>
          <div
            v-for="mark in selected.marks"
            :key="`${mark.id}-badge`"
            class="image-canvas-callout"
            :data-mark-id="mark.id"
            :data-open="mark.id === imageCanvas.editingId ? 'true' : 'false'"
            :style="badgeStyle(mark)"
            @pointerdown.stop
            @wheel.stop
          >
            <button
              type="button"
              class="image-canvas-badge"
              :data-on="mark.id === imageCanvas.editingId ? 'true' : 'false'"
              :title="mark.text.trim() || undefined"
              @click.stop="focusMark(selected.id, mark.id)"
            >
              {{ mark.n }}
            </button>
            <button
              type="button"
              class="image-canvas-badge-close"
              :aria-label="t('preview.canvas.delete')"
              :title="t('preview.canvas.delete')"
              @pointerdown.stop
              @click.stop="removeCanvasMark(mark.id)"
            >
              <AtlasIcon name="i-x" size="xs" />
            </button>
          </div>
        </article>

        <div
          v-if="editingMark"
          class="image-canvas-popover"
          :data-mark-id="editingMark.id"
          :style="popoverStyle"
          @pointerdown.stop
          @wheel.stop
        >
          <div class="image-canvas-popover-row">
            <input
              ref="popoverInputRef"
              type="text"
              class="atlas-input image-canvas-popover-input"
              :maxlength="MAX_INSTRUCTION_CHARS"
              :data-mark-id="editingMark.id"
              :value="editingMark.text"
              :placeholder="t('preview.canvas.placeholder')"
              :aria-label="t('preview.canvas.placeholder')"
              @input="onMarkInput(editingMark.id, $event)"
              @keydown="onPopoverKeydown($event, editingMark)"
            />
            <button
              type="button"
              class="image-canvas-popover-confirm"
              data-popover-action="confirm"
              :disabled="!editingMark.text.trim()"
              :title="t('preview.canvas.confirm')"
              :aria-label="t('preview.canvas.confirm')"
              @click="confirmEditingMark"
            >
              <AtlasIcon name="i-check" size="sm" />
            </button>
            <button
              type="button"
              class="image-canvas-popover-send"
              data-popover-action="send"
              :disabled="busy || !editingMark.text.trim()"
              :title="t('preview.canvas.handoff')"
              :aria-label="t('preview.canvas.handoff')"
              @click="handoff(editingMark)"
            >
              <AtlasIcon name="i-arrow-up" size="sm" />
            </button>
          </div>
          <p v-if="handoffError" class="image-canvas-error">{{ handoffError }}</p>
        </div>
        <p v-else-if="handoffError" class="image-canvas-error image-canvas-error--floating">
          {{ handoffError }}
        </p>

        <div
          class="image-canvas-tools"
          role="toolbar"
          :aria-label="t('preview.canvas.title')"
          @pointerdown.stop
          @wheel.stop
        >
          <div class="image-canvas-tool-group" role="group">
            <button
              type="button"
              data-canvas-tool="pan"
              :data-on="tool === 'pan'"
              :aria-pressed="tool === 'pan'"
              :aria-label="t('preview.canvas.pan')"
              @click="tool = 'pan'"
            >
              <AtlasIcon name="i-cursor" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.pan") }}</span>
            </button>
            <button
              type="button"
              data-canvas-tool="rect"
              :data-on="tool === 'rect'"
              :aria-pressed="tool === 'rect'"
              :aria-label="t('preview.canvas.rect')"
              @click="tool = 'rect'"
            >
              <AtlasIcon name="i-marquee" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.rect") }}</span>
            </button>
            <button
              type="button"
              data-canvas-tool="brush"
              :data-on="tool === 'brush'"
              :aria-pressed="tool === 'brush'"
              :aria-label="t('preview.canvas.brush')"
              @click="tool = 'brush'"
            >
              <AtlasIcon name="i-brush" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.brush") }}</span>
            </button>
          </div>
          <span class="image-canvas-tools-gap" role="separator" aria-orientation="vertical" />
          <div class="image-canvas-tool-group" role="group">
            <button
              type="button"
              data-action="remove"
              :aria-label="t('preview.canvas.remove')"
              :disabled="!imageCanvas.selectedId"
              @click="removeCanvasImage(imageCanvas.selectedId)"
            >
              <AtlasIcon name="i-trash" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.remove") }}</span>
            </button>
            <button
              type="button"
              data-action="fit"
              :aria-label="t('preview.canvas.fit')"
              :disabled="!imageCanvas.selectedId"
              @click="fit"
            >
              <AtlasIcon name="i-expand" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.fit") }}</span>
            </button>
          </div>
          <span class="image-canvas-tools-gap" role="separator" aria-orientation="vertical" />
          <span class="image-canvas-zoom">{{ t("preview.canvas.zoom", { n: zoomPercent }) }}</span>
          <template v-if="readyToSend">
            <span class="image-canvas-tools-gap" role="separator" aria-orientation="vertical" />
            <button
              type="button"
              class="image-canvas-tools-send"
              data-action="handoff"
              :disabled="busy"
              :aria-label="t('preview.canvas.handoffAll')"
              @click="handoff()"
            >
              <AtlasIcon name="i-arrow-up" size="sm" />
              <span class="image-canvas-tool-tip">{{ t("preview.canvas.handoffAll") }}</span>
            </button>
          </template>
        </div>
      </div>
      <div
        v-if="imageCanvas.doc.nodes.length > 1"
        class="image-canvas-rail"
        @pointerdown.stop
        @wheel.stop
      >
        <button
          v-for="node in imageCanvas.doc.nodes"
          :key="node.id"
          type="button"
          class="image-canvas-thumb"
          :data-on="node.id === imageCanvas.selectedId"
          :data-canvas-thumb="node.id"
          :title="fileName(node.path)"
          :aria-label="fileName(node.path)"
          @click="showImage(node.id)"
        >
          <img v-if="urls[node.id]" :src="urls[node.id]" alt="" draggable="false" />
        </button>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { apiFetch } from "@/api/client";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { useToast } from "@/composables/useToast";
import { authHeaders } from "@/composables/useAuth";
import { insertIntoComposer } from "@/composables/useComposerInsert";
import {
  addCanvasMark,
  clearCanvasMarks,
  imageCanvas,
  releaseCanvasUrl,
  removeCanvasImage,
  removeCanvasMark,
  resizeCanvasNode,
  retainCanvasUrl,
  retainedCanvasUrl,
  selectCanvasNode,
  setCanvasView,
  updateCanvasMark,
} from "@/composables/useImageCanvas";
import { t } from "@/i18n";
import {
  MARK_STROKE_PX,
  MAX_INSTRUCTION_CHARS,
  MAX_REGION_COUNT,
  brushWidthForView,
  buildImageEditHandoff,
  buildRegionDocument,
  clamp01,
  containBox,
  displaySize,
  normalizeRect,
  placeMarkPopover,
  rectIsDrawable,
  saveImageRegions,
  type CanvasNode,
  type ImageMark,
} from "@/lib/imageCanvas";
import { mintRawUrlGet } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";

const props = defineProps<{
  projectId?: string | null;
  sessionId?: string | null;
}>();

const boardRef = ref<HTMLElement | null>(null);
const stageRef = ref<HTMLElement | null>(null);
const popoverInputRef = ref<HTMLInputElement | null>(null);
const frame = ref({ w: 320, h: 240 });
const stageSize = ref({ w: 0, h: 0 });
const tool = ref<"pan" | "rect" | "brush">("pan");
const urls = reactive<Record<string, string>>({});
const naturalSizes = new Map<string, { w: number; h: number }>();
const failedLoads = new Set<string>();
const busy = ref(false);
const handoffError = ref("");
const toast = useToast();
const auth = useAuthStore();

type PanDrag = { kind: "pan"; pointerId: number; x: number; y: number; vx: number; vy: number };
type RectDrag = { kind: "rect"; pointerId: number; nodeId: string; x0: number; y0: number };
type BrushDrag = { kind: "brush"; pointerId: number; nodeId: string; points: [number, number][] };
type Drag = PanDrag | RectDrag | BrushDrag;

const drag = ref<Drag | null>(null);
const draft = ref<
  | { kind: "rect"; nodeId: string; rect: { x: number; y: number; w: number; h: number } }
  | { kind: "brush"; nodeId: string; points: [number, number][] }
  | null
>(null);

const selected = computed(
  () => imageCanvas.doc.nodes.find((node) => node.id === imageCanvas.selectedId) || null,
);
const editingMark = computed(
  () => selected.value?.marks.find((mark) => mark.id === imageCanvas.editingId) || null,
);
const readyToSend = computed(() => {
  const marks = selected.value?.marks || [];
  return marks.length > 0 && marks.every((mark) => mark.text.trim());
});
const zoomPercent = computed(() => Math.round(imageCanvas.doc.view.k * 100));
const frameStyle = computed((): Record<string, string> => {
  const view = imageCanvas.doc.view;
  const zoom = Number.isFinite(view.k) && view.k > 0 ? view.k : 1;
  return {
    width: `${frame.value.w}px`,
    height: `${frame.value.h}px`,
    transform: `translate(${view.x}px, ${view.y}px) scale(${zoom})`,
    transformOrigin: "center center",
    "--canvas-zoom": String(zoom),
    "--mark-stroke": `${MARK_STROKE_PX}px`,
  };
});

function markAnchor(mark: ImageMark): { x: number; y: number } {
  return {
    x: mark.kind === "brush" ? (mark.points[0]?.[0] ?? 0) : mark.x,
    y: mark.kind === "brush" ? (mark.points[0]?.[1] ?? 0) : mark.y,
  };
}

const popoverStyle = computed((): Record<string, string> => {
  const mark = editingMark.value;
  if (!mark) return { left: "12px", top: "12px" };
  const stageEl = stageRef.value;
  const nodeId = selected.value?.id;
  const nodeEl = nodeId
    ? boardRef.value?.querySelector<HTMLElement>(`[data-node-id="${CSS.escape(nodeId)}"]`)
    : null;
  const stage = {
    w: stageEl?.clientWidth || stageSize.value.w,
    h: stageEl?.clientHeight || stageSize.value.h,
  };
  const liveFrame = {
    w: nodeEl?.offsetWidth || frame.value.w,
    h: nodeEl?.offsetHeight || frame.value.h,
  };
  const placedPopover = placeMarkPopover({
    mark,
    stage,
    frame: liveFrame,
    view: imageCanvas.doc.view,
    popH: handoffError.value ? 74 : 52,
  });
  return {
    left: `${placedPopover.left}px`,
    top: `${placedPopover.top}px`,
    width: `${placedPopover.width}px`,
  };
});

function fileName(path: string): string {
  return path.split("/").filter(Boolean).at(-1) || path;
}

function polyPoints(points: [number, number][]): string {
  return points.map((point) => `${point[0]},${point[1]}`).join(" ");
}

function badgeStyle(mark: ImageMark): Record<string, string> {
  const { x, y } = markAnchor(mark);
  return { left: `${x * 100}%`, top: `${y * 100}%` };
}

function onMarkInput(id: string, event: Event) {
  const target = event.target;
  if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) {
    updateCanvasMark(id, target.value);
    if (handoffError.value) handoffError.value = "";
  }
}

function confirmEditingMark() {
  if (!editingMark.value?.text.trim()) return;
  imageCanvas.editingId = "";
}

function dismissEditingMark() {
  const current = editingMark.value;
  if (!current) return;
  if (!current.text.trim()) {
    removeCanvasMark(current.id);
    return;
  }
  imageCanvas.editingId = "";
}

function onPopoverKeydown(event: KeyboardEvent, mark: ImageMark) {
  if (event.isComposing) return;
  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
    event.preventDefault();
    void handoff(mark);
    return;
  }
  if (event.key === "Enter") {
    event.preventDefault();
    if (mark.text.trim()) confirmEditingMark();
    return;
  }
  if (event.key === "Escape") {
    event.preventDefault();
    dismissEditingMark();
  }
}

function localPoint(nodeId: string, event: PointerEvent): { x: number; y: number } | null {
  const board = boardRef.value;
  if (!board) return null;
  const node = board.querySelector<HTMLElement>(`[data-node-id="${CSS.escape(nodeId)}"]`);
  if (!node) return null;
  const rect = node.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return null;
  return {
    x: clamp01((event.clientX - rect.left) / rect.width),
    y: clamp01((event.clientY - rect.top) / rect.height),
  };
}

function nodeIdFrom(event: PointerEvent): string {
  const target = event.target;
  if (!(target instanceof Element)) return "";
  return target.closest<HTMLElement>("[data-node-id]")?.dataset.nodeId || "";
}

function onWheel(event: WheelEvent) {
  const stage = stageRef.value;
  if (!stage) return;
  const rect = stage.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;
  const sx = event.clientX - rect.left;
  const sy = event.clientY - rect.top;
  const view = imageCanvas.doc.view;
  const zoom = Number.isFinite(view.k) && view.k > 0 ? view.k : 1;
  const next = Math.min(4, Math.max(0.2, zoom * (event.deltaY < 0 ? 1.08 : 1 / 1.08)));
  const cx = rect.width / 2;
  const cy = rect.height / 2;
  const localX = (sx - cx - view.x) / zoom;
  const localY = (sy - cy - view.y) / zoom;
  setCanvasView({
    k: next,
    x: sx - cx - localX * next,
    y: sy - cy - localY * next,
  });
}

function showImage(id: string) {
  if (!id || id === imageCanvas.selectedId) return;
  selectCanvasNode(id);
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 && event.button !== 1) return;
  dismissEditingMark();
  const board = boardRef.value;
  if (!board) return;
  board.focus?.({ preventScroll: true });
  try {
    board.setPointerCapture?.(event.pointerId);
  } catch {
    /* Synthetic or cancelled pointer. */
  }
  const nodeId = nodeIdFrom(event);
  if (event.button === 1 || event.altKey || !nodeId || tool.value === "pan") {
    drag.value = {
      kind: "pan",
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      vx: imageCanvas.doc.view.x,
      vy: imageCanvas.doc.view.y,
    };
    return;
  }
  const point = localPoint(nodeId, event);
  if (!point) return;
  selectCanvasNode(nodeId);
  if (tool.value === "rect") {
    drag.value = { kind: "rect", pointerId: event.pointerId, nodeId, x0: point.x, y0: point.y };
    draft.value = { kind: "rect", nodeId, rect: { x: point.x, y: point.y, w: 0, h: 0 } };
    return;
  }
  drag.value = { kind: "brush", pointerId: event.pointerId, nodeId, points: [[point.x, point.y]] };
  draft.value = { kind: "brush", nodeId, points: [[point.x, point.y]] };
}

function onPointerMove(event: PointerEvent) {
  const current = drag.value;
  if (!current || current.pointerId !== event.pointerId) return;
  if (current.kind === "pan") {
    const view = imageCanvas.doc.view;
    setCanvasView({
      k: view.k,
      x: current.vx + event.clientX - current.x,
      y: current.vy + event.clientY - current.y,
    });
    return;
  }
  const point = localPoint(current.nodeId, event);
  if (!point) return;
  if (current.kind === "rect") {
    draft.value = {
      kind: "rect",
      nodeId: current.nodeId,
      rect: normalizeRect(current.x0, current.y0, point.x, point.y),
    };
    return;
  }
  const last = current.points[current.points.length - 1];
  if (!last || Math.hypot(point.x - last[0], point.y - last[1]) >= 0.004) {
    current.points.push([point.x, point.y]);
  }
  draft.value = { kind: "brush", nodeId: current.nodeId, points: current.points.slice() };
}

function onPointerUp(event: PointerEvent) {
  const current = drag.value;
  if (!current || current.pointerId !== event.pointerId) return;
  if (current.kind === "rect") {
    const rect = draft.value?.kind === "rect" ? draft.value.rect : null;
    if (rect && rectIsDrawable(rect.w, rect.h)) addCanvasMark({ kind: "rect", ...rect });
    else addCanvasMark({ kind: "point", x: current.x0, y: current.y0 });
  } else if (current.kind === "brush" && current.points.length >= 2) {
    addCanvasMark({ kind: "brush", points: current.points });
  }
  drag.value = null;
  draft.value = null;
}

function onPointerCancel(event: PointerEvent) {
  if (!drag.value || drag.value.pointerId !== event.pointerId) return;
  drag.value = null;
  draft.value = null;
}

function focusMark(nodeId: string, markId: string) {
  if (imageCanvas.editingId && imageCanvas.editingId !== markId) dismissEditingMark();
  if (imageCanvas.selectedId !== nodeId) selectCanvasNode(nodeId);
  imageCanvas.editingId = markId;
  void nextTick(() => popoverInputRef.value?.focus());
}

function canvasImage(nodeId: string): HTMLImageElement | null {
  const image = boardRef.value?.querySelector(`[data-node-id="${CSS.escape(nodeId)}"] img`);
  return image instanceof HTMLImageElement ? image : null;
}

function noteImage(id: string, el: unknown) {
  if (!(el instanceof HTMLImageElement)) return;
  if (!el.complete || el.naturalWidth <= 0 || el.naturalHeight <= 0) return;
  const prev = naturalSizes.get(id);
  const changed = !prev || prev.w !== el.naturalWidth || prev.h !== el.naturalHeight;
  failedLoads.delete(id);
  if (handoffError.value === t("preview.loadFailed") && id === imageCanvas.selectedId) {
    handoffError.value = "";
  }
  if (!changed) return;
  naturalSizes.set(id, { w: el.naturalWidth, h: el.naturalHeight });
  const size = displaySize(el.naturalWidth, el.naturalHeight);
  resizeCanvasNode(id, size.w, size.h);
  if (id === imageCanvas.selectedId && (!placed || viewIsFitted())) {
    fit();
  }
}

function onImageLoad(id: string, event: Event) {
  noteImage(id, event.target);
}

function onImageError(id: string) {
  naturalSizes.delete(id);
  failedLoads.add(id);
  if (id === imageCanvas.selectedId) handoffError.value = t("preview.loadFailed");
}

function measuredSize(nodeId: string): { w: number; h: number } | null {
  noteImage(nodeId, canvasImage(nodeId));
  const size = naturalSizes.get(nodeId);
  if (size && size.w > 0 && size.h > 0) return size;
  return null;
}

function contentSize(): { w: number; h: number } | null {
  const id = imageCanvas.selectedId;
  if (!id) return null;
  const size = naturalSizes.get(id);
  if (size && size.w > 0 && size.h > 0) return size;
  const node = selected.value;
  if (node && node.w > 0 && node.h > 0) return { w: node.w, h: node.h };
  return null;
}

function viewIsFitted(): boolean {
  const view = imageCanvas.doc.view;
  return Math.abs(view.k - 1) <= 0.02 && Math.abs(view.x) <= 0.5 && Math.abs(view.y) <= 0.5;
}

let placed = false;

function fit() {
  const stage = stageRef.value;
  const view = imageCanvas.doc.view;
  if (view.k !== 1 || view.x !== 0 || view.y !== 0) setCanvasView({ k: 1, x: 0, y: 0 });
  if (!stage || stage.clientWidth < 40 || stage.clientHeight < 40) return;
  stageSize.value = { w: stage.clientWidth, h: stage.clientHeight };
  const content = contentSize();
  const next = containBox(
    stage.clientWidth,
    stage.clientHeight,
    content?.w ?? 0,
    content?.h ?? 0,
  );
  if (frame.value.w !== next.w || frame.value.h !== next.h) {
    frame.value = next;
  }
  placed = true;
}

async function fetchCanvasBytes(url: string): Promise<Blob> {
  let response = await apiFetch(url, { auth: false });
  // A revalidated preview can surface 304 with an empty body. Ask again for the bytes.
  if (response.status === 304) response = await apiFetch(url, { auth: false, cache: "no-store" });
  if (!response.ok) throw new Error(t("preview.loadFailed"));
  const blob = await response.blob();
  if (!blob.size) throw new Error(t("preview.loadFailed"));
  return blob;
}

async function loadNode(node: CanvasNode, seq: number) {
  const sessionId = imageCanvas.sessionId;
  const retained = retainedCanvasUrl(sessionId, node.id);
  if (retained) {
    urls[node.id] = retained;
    failedLoads.delete(node.id);
    return;
  }
  if (urls[node.id]) return;
  const authToken = auth.authSessionId;
  if (!authToken) return;
  const url = await mintRawUrlGet({
    path: node.path,
    authToken,
    projectId: props.projectId,
    sessionId: props.sessionId,
  });
  const blob = await fetchCanvasBytes(url);
  if (seq !== loadSeq) return;
  const objectUrl = URL.createObjectURL(blob);
  retainCanvasUrl(sessionId, node.id, objectUrl);
  urls[node.id] = objectUrl;
  failedLoads.delete(node.id);
}

let loadSeq = 0;

function dropStaleUrls() {
  const live = new Set(imageCanvas.doc.nodes.map((node) => node.id));
  const sessionId = imageCanvas.sessionId;
  for (const id of Object.keys(urls)) {
    if (live.has(id)) continue;
    const url = urls[id];
    delete urls[id];
    naturalSizes.delete(id);
    failedLoads.delete(id);
    if (url && retainedCanvasUrl(sessionId, id) === url) releaseCanvasUrl(sessionId, id);
  }
}

function publishLoadError() {
  const selectedId = imageCanvas.selectedId;
  if (selectedId && measuredSize(selectedId)) {
    if (handoffError.value === t("preview.loadFailed")) handoffError.value = "";
    return;
  }
  if (selectedId && failedLoads.has(selectedId)) {
    handoffError.value = t("preview.loadFailed");
    return;
  }
  if (handoffError.value === t("preview.loadFailed")) handoffError.value = "";
}

async function loadMissing() {
  const seq = ++loadSeq;
  dropStaleUrls();
  await Promise.all(
    imageCanvas.doc.nodes.map(async (node) => {
      try {
        await loadNode(node, seq);
      } catch {
        if (seq === loadSeq) failedLoads.add(node.id);
      }
    }),
  );
  if (seq === loadSeq) publishLoadError();
}

watch(
  () =>
    [
      auth.authSessionId || "",
      props.projectId || "",
      props.sessionId || "",
      imageCanvas.sessionId,
      imageCanvas.doc.nodes.map((node) => `${node.id}:${node.path}`).join("|"),
    ].join("\n"),
  () => {
    void loadMissing();
  },
  { immediate: true },
);

watch(
  () => imageCanvas.selectedId,
  (id, previous) => {
    publishLoadError();
    if (!id || id === previous) return;
    void nextTick(() => {
      fit();
      boardRef.value
        ?.querySelector(`[data-canvas-thumb="${CSS.escape(id)}"]`)
        ?.scrollIntoView({ block: "nearest" });
    });
  },
);

watch(
  () => imageCanvas.editingId,
  (id) => {
    if (!id) return;
    popoverInputRef.value?.focus();
  },
  { flush: "post" },
);

watch(
  () => {
    const node = imageCanvas.doc.nodes.find((item) => item.id === imageCanvas.selectedId);
    return node && node.w > 0 ? `${node.id}:${node.w}x${node.h}` : "";
  },
  (key, previous) => {
    if (!key || key === previous) return;
    if (placed && !viewIsFitted()) return;
    void nextTick(() => fit());
  },
);

async function handoff(targetMark?: ImageMark) {
  const node = selected.value;
  if (!node || busy.value) return;
  if (!targetMark && !node.marks.length) {
    handoffError.value = t("preview.canvas.needMark");
    return;
  }
  const validMarks = targetMark
    ? targetMark.text.trim()
      ? [targetMark]
      : []
    : node.marks.filter((mark) => mark.text.trim());
  if (!validMarks.length) {
    handoffError.value = t("preview.canvas.needText");
    return;
  }
  if (!targetMark && validMarks.length > MAX_REGION_COUNT) {
    handoffError.value = t("preview.canvas.tooManyMarks", { n: MAX_REGION_COUNT });
    return;
  }
  if (
    validMarks.some((mark) => mark.text.replace(/\s+/g, " ").trim().length > MAX_INSTRUCTION_CHARS)
  ) {
    handoffError.value = t("preview.canvas.noteTooLong", { n: MAX_INSTRUCTION_CHARS });
    return;
  }
  const size = measuredSize(node.id);
  if (!size) {
    handoffError.value = t("preview.loadFailed");
    return;
  }
  busy.value = true;
  handoffError.value = "";
  try {
    const document = buildRegionDocument(
      node.path,
      size.w,
      size.h,
      validMarks,
      brushWidthForView(Math.min(frame.value.w, frame.value.h), imageCanvas.doc.view.k),
    );
    const saved = await saveImageRegions({
      document,
      projectId: props.projectId,
      sessionId: props.sessionId,
      headers: authHeaders("POST"),
    });
    const text = buildImageEditHandoff(
      t("preview.canvas.intro"),
      node.path,
      saved.path,
      validMarks,
      node.source === "generated" ? "generated" : "file",
    );
    if (!insertIntoComposer(text)) {
      handoffError.value = t("preview.canvas.failed");
      return;
    }
    if (targetMark) removeCanvasMark(targetMark.id);
    else clearCanvasMarks(node.id);
    toast.success(t("preview.canvas.wrote"), t("preview.canvas.wroteDetail"));
  } catch (exc) {
    handoffError.value = exc instanceof Error && exc.message ? exc.message : t("preview.canvas.failed");
  } finally {
    busy.value = false;
  }
}

function onKey(event: KeyboardEvent) {
  const board = boardRef.value;
  if (!board || board.offsetParent === null) return;
  const target = event.target;
  if (target instanceof Element && target.closest("textarea, input, [contenteditable='true']")) return;
  const active = document.activeElement;
  const insideBoard =
    (target instanceof Node && board.contains(target)) ||
    (active instanceof Node && board.contains(active));
  if (!insideBoard) return;
  if (event.key === "Escape") {
    if (imageCanvas.editingId) {
      dismissEditingMark();
    } else {
      tool.value = "pan";
    }
    return;
  }
  if (event.key !== "Delete" && event.key !== "Backspace") return;
  if (imageCanvas.editingId) {
    event.preventDefault();
    removeCanvasMark(imageCanvas.editingId);
    return;
  }
  if (imageCanvas.selectedId) {
    event.preventDefault();
    removeCanvasImage(imageCanvas.selectedId);
  }
}

let stageObserver: ResizeObserver | null = null;
let fitFrame = 0;

onMounted(() => {
  window.addEventListener("keydown", onKey);
  setCanvasView({ x: 0, y: 0, k: 1 });
  fit();
  void nextTick(() => {
    fit();
    fitFrame = requestAnimationFrame(() => fit());
  });
  if (typeof ResizeObserver !== "undefined" && stageRef.value) {
    stageObserver = new ResizeObserver(() => {
      const stage = stageRef.value;
      if (stage) stageSize.value = { w: stage.clientWidth, h: stage.clientHeight };
      if (!placed || viewIsFitted()) fit();
    });
    stageObserver.observe(stageRef.value);
  }
});

onUnmounted(() => {
  loadSeq += 1;
  cancelAnimationFrame(fitFrame);
  window.removeEventListener("keydown", onKey);
  stageObserver?.disconnect();
  stageObserver = null;
});
</script>

<style scoped>
.image-canvas {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  outline: none;
  background: var(--bg, var(--atlas-bg, #f6f7f9));
  cursor: grab;
  user-select: none;
  touch-action: none;
}
.image-canvas-body {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: row;
}
.image-canvas[data-tool="rect"],
.image-canvas[data-tool="brush"] {
  cursor: crosshair;
}
.image-canvas-stage {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  background:
    radial-gradient(circle, var(--line, #e4e6eb) 1px, transparent 1px) 0 0 / 22px 22px,
    var(--bg, var(--atlas-bg, #f6f7f9));
}
.image-canvas-empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  margin: 0;
  padding: 24px;
  color: var(--muted, var(--atlas-fg-subtle));
  font-size: 13px;
  pointer-events: none;
}
.image-canvas-node {
  position: relative;
  flex: none;
  max-width: calc(100% - 56px);
  max-height: calc(100% - 56px);
  border-radius: 10px;
  overflow: visible;
  background: var(--surface, #fff);
  box-shadow: 0 8px 24px rgba(20, 24, 33, 0.12);
  transform-origin: center center;
}
.image-canvas-rail {
  position: relative;
  flex: none;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 104px;
  min-height: 0;
  box-sizing: border-box;
  overflow: auto;
  padding: 12px;
  border-left: 1px solid var(--line, var(--atlas-border));
  background: var(--surface, #fff);
}
.image-canvas-thumb {
  flex: none;
  height: 64px;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 4px 12px rgba(20, 24, 33, 0.12);
  overflow: hidden;
  cursor: pointer;
}
.image-canvas-thumb[data-on="true"] {
  border-color: var(--accent, #2f6fed);
}
.image-canvas-thumb img {
  width: 100%;
  height: 100%;
  display: block;
  object-fit: contain;
  pointer-events: none;
  background: var(--bg, #f6f7f9);
}
.image-canvas-frame {
  position: absolute;
  inset: 0;
  border-radius: inherit;
  overflow: hidden;
}
.image-canvas-node img,
.image-canvas-pending {
  width: 100%;
  height: 100%;
  display: block;
  object-fit: contain;
  pointer-events: none;
}
.image-canvas-pending {
  display: grid;
  place-items: center;
  color: var(--muted, var(--atlas-fg-subtle));
  font-size: 12px;
}
.image-canvas-marks {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.image-canvas-marks rect,
.image-canvas-marks polyline {
  stroke: #ff2d2d;
  stroke-linejoin: round;
  stroke-linecap: round;
  /* Screen pixels, so a large or zoomed picture does not grow a fat stroke. */
  stroke-width: calc(var(--mark-stroke, 1.5px) / var(--canvas-zoom, 1));
  vector-effect: non-scaling-stroke;
}
.image-canvas-marks rect {
  fill: rgba(255, 45, 45, 0.16);
}
.image-canvas-marks polyline {
  fill: none;
}
.image-canvas-callout {
  position: absolute;
  z-index: 2;
  transform: translate(-50%, calc(-100% - 6px)) scale(calc(1 / var(--canvas-zoom, 1)));
  transform-origin: 50% calc(100% + 6px);
}
.image-canvas-badge {
  position: relative;
  z-index: 1;
  box-sizing: border-box;
  min-width: 30px;
  height: 30px;
  padding: 0 8px;
  border: 2px solid #fff;
  border-radius: 50% 50% 50% 4px;
  background: #3b82f6;
  color: #fff;
  font-size: 13px;
  font-weight: 700;
  line-height: 26px;
  cursor: pointer;
  box-shadow: 0 4px 14px rgba(37, 99, 235, 0.36);
}
.image-canvas-badge-close {
  position: absolute;
  top: -6px;
  right: -7px;
  z-index: 2;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 1px solid rgba(15, 23, 42, 0.12);
  border-radius: 50%;
  background: #fff;
  color: #475569;
  cursor: pointer;
  box-shadow: 0 2px 6px rgba(15, 23, 42, 0.22);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.14s ease, transform 0.12s ease;
}
.image-canvas-badge-close svg {
  width: 10px;
  height: 10px;
  stroke-width: 2.2;
}
.image-canvas-callout:hover .image-canvas-badge-close,
.image-canvas-callout[data-open="true"] .image-canvas-badge-close,
.image-canvas-callout:focus-within .image-canvas-badge-close {
  opacity: 1;
  pointer-events: auto;
}
.image-canvas-badge-close:hover {
  color: #0f172a;
  transform: scale(1.06);
}
.image-canvas-popover {
  position: absolute;
  z-index: 6;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 6px;
  border-radius: 26px;
  background: color-mix(in srgb, var(--surface, var(--atlas-bg-elevated, #1e1e1e)) 94%, transparent);
  backdrop-filter: blur(14px) saturate(140%);
  border: 1px solid var(--line, var(--atlas-border));
  box-shadow: var(--atlas-shadow-lg, 0 12px 32px rgba(0, 0, 0, 0.24));
  color: var(--ink, var(--atlas-fg));
}
.image-canvas-popover-row {
  display: flex;
  align-items: center;
  gap: 6px;
}
.image-canvas-popover-input {
  flex: 1 1 auto;
  min-width: 0;
  width: auto;
  user-select: text;
}
.image-canvas-popover-confirm,
.image-canvas-popover-send {
  flex: none;
  width: 36px;
  height: 36px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 50%;
  cursor: pointer;
  transition: transform 0.12s ease, opacity 0.15s ease, background-color 0.15s ease;
}
.image-canvas-popover-confirm svg,
.image-canvas-popover-send svg {
  width: 16px;
  height: 16px;
}
.image-canvas-popover-confirm {
  background: color-mix(in srgb, var(--ink, var(--atlas-fg, #e8edf5)) 10%, transparent);
  color: var(--ink, var(--atlas-fg, #e8edf5));
}
.image-canvas-popover-confirm:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink, var(--atlas-fg, #e8edf5)) 16%, transparent);
}
.image-canvas-popover-send {
  background: #3b82f6;
  color: #fff;
}
.image-canvas-popover-send:hover:not(:disabled) {
  background: #2563eb;
}
.image-canvas-popover-confirm:active:not(:disabled),
.image-canvas-popover-send:active:not(:disabled) {
  transform: scale(0.94);
}
.image-canvas-popover-confirm:disabled,
.image-canvas-popover-send:disabled {
  opacity: 0.4;
  cursor: default;
}
.image-canvas-error {
  margin: 0 8px 4px 10px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--err, var(--atlas-danger, #dc2626));
}
.image-canvas-error--floating {
  position: absolute;
  left: 50%;
  bottom: 16px;
  z-index: 6;
  margin: 0;
  padding: 6px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--surface, var(--atlas-bg-elevated, #1e1e1e)) 94%, transparent);
  border: 1px solid color-mix(in srgb, var(--err, var(--atlas-danger, #dc2626)) 35%, transparent);
  transform: translateX(-50%);
}
.image-canvas-name {
  position: absolute;
  left: 8px;
  bottom: 8px;
  max-width: calc(100% - 16px);
  padding: 2px 6px;
  border-radius: 6px;
  background: rgba(17, 20, 26, 0.62);
  color: #fff;
  font-size: 11px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  pointer-events: none;
}
.image-canvas-tools {
  position: absolute;
  top: 12px;
  left: 50%;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 4px;
  margin: 0;
  padding: 4px;
  border-radius: 9999px;
  background: color-mix(in srgb, var(--surface, var(--atlas-bg-elevated, #1e1e1e)) 92%, transparent);
  backdrop-filter: blur(14px) saturate(140%);
  border: 1px solid color-mix(in srgb, var(--ink, #e8edf5) 10%, transparent);
  box-shadow:
    0 1px 2px rgba(0, 0, 0, 0.14),
    0 8px 24px rgba(0, 0, 0, 0.22),
    inset 0 1px 0 color-mix(in srgb, #fff 6%, transparent);
  color: var(--ink, #e8edf5);
  transform: translateX(-50%);
}
.image-canvas-tool-group {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.image-canvas-tools button {
  position: relative;
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 9999px;
  background: transparent;
  color: var(--muted, var(--atlas-fg-muted, #94a3b8));
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    color 0.15s ease,
    transform 0.12s ease,
    box-shadow 0.15s ease;
}
.image-canvas-tools button:focus-visible {
  outline: 2px solid color-mix(in srgb, var(--accent, #2f6fed) 65%, transparent);
  outline-offset: 2px;
}
.image-canvas-tool-tip {
  position: absolute;
  top: calc(100% + 8px);
  left: 50%;
  z-index: 2;
  padding: 5px 9px;
  border-radius: 8px;
  background: var(--ink, #1c1f26);
  color: var(--bg, #fff);
  font-size: 11.5px;
  font-weight: 550;
  line-height: 1.2;
  white-space: nowrap;
  box-shadow: 0 8px 20px rgba(20, 24, 33, 0.16);
  opacity: 0;
  pointer-events: none;
  transform: translateX(-50%) translateY(-4px);
  transition: opacity 0.15s ease, transform 0.15s ease;
}
.image-canvas-tools button:hover .image-canvas-tool-tip,
.image-canvas-tools button:focus-visible .image-canvas-tool-tip {
  opacity: 1;
  transform: translateX(-50%) translateY(0);
}
.image-canvas-tools button svg {
  width: 16px;
  height: 16px;
}
.image-canvas-tools button:hover:not(:disabled):not([data-on="true"]) {
  background: color-mix(in srgb, var(--ink, #e8edf5) 8%, transparent);
  color: var(--ink, #e8edf5);
}
.image-canvas-tools button[data-action="remove"]:hover:not(:disabled) {
  background: color-mix(in srgb, var(--err, #ef4444) 14%, transparent);
  color: var(--err, #ef4444);
}
.image-canvas-tools button:active:not(:disabled) {
  transform: scale(0.95);
}
.image-canvas-tools button[data-on="true"] {
  background: color-mix(in srgb, var(--blue-press, #8ab4f8) 18%, transparent);
  color: color-mix(in srgb, var(--blue-press, #8ab4f8) 80%, var(--ink, #e8edf5));
  box-shadow: none;
}
.image-canvas-tools button.image-canvas-tools-send {
  background: #3b82f6;
  color: #fff;
}
.image-canvas-tools button.image-canvas-tools-send:hover:not(:disabled) {
  background: #2563eb;
  color: #fff;
}
.image-canvas-tools button:disabled {
  opacity: 0.35;
  cursor: default;
}
.image-canvas-tools-gap {
  width: 1px;
  height: 18px;
  margin: 0 2px;
  background: color-mix(in srgb, var(--ink, #e8edf5) 12%, transparent);
}
.image-canvas-zoom {
  min-width: 44px;
  padding: 0 10px 0 6px;
  font-size: 12px;
  font-weight: 550;
  letter-spacing: -0.01em;
  font-variant-numeric: tabular-nums;
  color: var(--muted, var(--atlas-fg-muted, #94a3b8));
  text-align: center;
}
</style>
