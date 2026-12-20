<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="svg-lightbox"
      role="dialog"
      aria-modal="true"
      :aria-label="resolvedAriaLabel"
      @mousedown.self="close"
    >
      <div class="svg-lightbox-card">
        <header class="svg-lightbox-head">
          <span class="svg-lightbox-title" :class="{ mono: titleMono }">{{ title }}</span>
          <div class="svg-lightbox-actions">
            <button
              type="button"
              class="svg-lightbox-btn"
              :title="t('common.download')"
              :aria-label="t('common.download')"
              @click="onDownload"
            >
              <AtlasIcon name="i-download" size="sm" />
            </button>
            <button
              type="button"
              class="svg-lightbox-btn"
              :title="t('common.close')"
              :aria-label="t('common.close')"
              @click="close"
            >
              <AtlasIcon name="i-x" size="sm" />
            </button>
          </div>
        </header>
        <div
          ref="bodyEl"
          class="svg-lightbox-body"
          :class="{ 'is-zoomed': scale > 1, 'is-dragging': dragging }"
          @pointerdown="onPointerDown"
          @pointermove="onPointerMove"
          @pointerup="endDrag"
          @pointercancel="endDrag"
          @dragstart.prevent
          @dblclick="resetView"
        >
          <div class="svg-lightbox-stage" :style="stageStyle">
            <img
              v-if="imageSrc"
              class="svg-lightbox-photo"
              :src="imageSrc"
              :alt="title"
              draggable="false"
            />
            <div v-else class="svg-lightbox-svg" v-html="safeSvgHtml"></div>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { sanitizeLightboxSvg } from "@/lib/chatUiSvg";
import { downloadSvg, downloadSvgAsPng } from "@/lib/downloadSvg";
import { applySvgFit, zoomAboutPoint } from "@/lib/svgLightboxFit";

const props = withDefaults(
  defineProps<{
    open: boolean;
    title: string;
    svgHtml: string;
    /** Raster (or data-URL) image. When set, the dialog shows this instead of svgHtml. */
    imageSrc?: string;
    downloadName?: string;
    downloadFormat?: "svg" | "png";
    ariaLabel?: string;
    /** Use monospace title (e.g. SMILES). */
    titleMono?: boolean;
    /** Allow sanitized HTML labels inside SVG `<foreignObject>` (trusted Mermaid diagrams only). */
    allowHtmlLabels?: boolean;
  }>(),
  {
    downloadName: "diagram.svg",
    downloadFormat: "svg",
    ariaLabel: "",
    titleMono: false,
    imageSrc: "",
    allowHtmlLabels: false,
  },
);

const safeSvgHtml = computed(() =>
  props.svgHtml
    ? sanitizeLightboxSvg(props.svgHtml, { allowHtmlLabels: props.allowHtmlLabels })
    : "",
);

const emit = defineEmits<{
  "update:open": [open: boolean];
}>();

// 默认 aria-label 走字典：props 默认值在模块求值期固化，切 locale 不会更新。
const resolvedAriaLabel = computed(() => props.ariaLabel || t("preview.zoomAria"));

const bodyEl = ref<HTMLElement | null>(null);
const scale = ref(1);
const panX = ref(0);
const panY = ref(0);
const dragging = ref(false);
let dragX = 0;
let dragY = 0;
let wheelTarget: HTMLElement | null = null;

const stageStyle = computed(() => ({
  transform: `translate(${panX.value}px, ${panY.value}px) scale(${scale.value})`,
}));

function close() {
  emit("update:open", false);
}

function resetView() {
  scale.value = 1;
  panX.value = 0;
  panY.value = 0;
}

function fitSvg() {
  if (scale.value !== 1) return;
  const body = bodyEl.value;
  const svg = body?.querySelector("svg");
  if (!body || !(svg instanceof SVGSVGElement)) return;
  const pad = 32;
  applySvgFit(svg, Math.max(1, body.clientWidth - pad), Math.max(1, body.clientHeight - pad));
}

function onDownload() {
  if (props.imageSrc) {
    const link = document.createElement("a");
    link.href = props.imageSrc;
    link.download = props.downloadName || "image.png";
    link.rel = "noopener";
    document.body.appendChild(link);
    link.click();
    link.remove();
    return;
  }
  if (props.downloadFormat === "png") {
    const live = bodyEl.value?.querySelector("svg");
    void downloadSvgAsPng(
      live instanceof SVGSVGElement ? live : safeSvgHtml.value,
      props.downloadName,
    );
    return;
  }
  downloadSvg(safeSvgHtml.value, props.downloadName);
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") close();
}

function onWheel(event: WheelEvent) {
  const body = bodyEl.value;
  if (!body) return;
  event.preventDefault();
  const rect = body.getBoundingClientRect();
  const next = zoomAboutPoint(
    scale.value,
    panX.value,
    panY.value,
    event.clientX - rect.left,
    event.clientY - rect.top,
    event.deltaY,
    event.deltaMode,
  );
  scale.value = next.scale;
  panX.value = next.tx;
  panY.value = next.ty;
}

function bindWheel() {
  unbindWheel();
  const body = bodyEl.value;
  if (!body) return;
  wheelTarget = body;
  body.addEventListener("wheel", onWheel, { passive: false });
}

function unbindWheel() {
  wheelTarget?.removeEventListener("wheel", onWheel);
  wheelTarget = null;
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0 || scale.value <= 1) return;
  // Stop the browser treating the bitmap as a file drag (the ghost thumbnail).
  event.preventDefault();
  dragging.value = true;
  dragX = event.clientX;
  dragY = event.clientY;
  bodyEl.value?.setPointerCapture(event.pointerId);
}

function onPointerMove(event: PointerEvent) {
  if (!dragging.value) return;
  panX.value += event.clientX - dragX;
  panY.value += event.clientY - dragY;
  dragX = event.clientX;
  dragY = event.clientY;
}

function endDrag() {
  dragging.value = false;
}

watch(
  () => [props.open, props.svgHtml, props.imageSrc] as const,
  ([open]) => {
    resetView();
    unbindWheel();
    window.removeEventListener("keydown", onKeydown);
    window.removeEventListener("resize", fitSvg);
    if (!open) return;
    window.addEventListener("keydown", onKeydown);
    window.addEventListener("resize", fitSvg);
    void nextTick(() => {
      requestAnimationFrame(() => {
        fitSvg();
        bindWheel();
      });
    });
  },
);

onBeforeUnmount(() => {
  unbindWheel();
  window.removeEventListener("keydown", onKeydown);
  window.removeEventListener("resize", fitSvg);
});
</script>

<style scoped>
.svg-lightbox {
  position: fixed;
  inset: 0;
  z-index: 1200;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0.75rem;
  background: rgba(15, 23, 42, 0.48);
}
.svg-lightbox-card {
  width: min(96vw, calc(100vw - 1.5rem));
  height: min(94vh, calc(100vh - 1.5rem));
  max-height: none;
  display: flex;
  flex-direction: column;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 18px 48px rgba(15, 23, 42, 0.28);
  overflow: hidden;
}
.svg-lightbox-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem 0.9rem;
  border-bottom: 1px solid #e5e7eb;
}
.svg-lightbox-title {
  min-width: 0;
  font-size: 0.88rem;
  color: #334155;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.svg-lightbox-title.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.82rem;
}
.svg-lightbox-actions {
  display: flex;
  gap: 0.35rem;
  flex: none;
}
.svg-lightbox-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.75rem;
  height: 1.75rem;
  padding: 0;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #334155;
  cursor: pointer;
  box-shadow: none;
}
.svg-lightbox-btn :deep(.ico) {
  width: 0.95rem;
  height: 0.95rem;
}
.svg-lightbox-btn:hover {
  background: #f1f5f9;
  color: #0f172a;
}
.svg-lightbox-body {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  background: #fafafa;
  touch-action: none;
  user-select: none;
  cursor: zoom-in;
}
.svg-lightbox-body.is-zoomed {
  cursor: grab;
}
.svg-lightbox-body.is-dragging {
  cursor: grabbing;
}
.svg-lightbox-stage {
  position: absolute;
  inset: 0;
  transform-origin: 0 0;
}
.svg-lightbox-photo,
.svg-lightbox-stage :deep(img),
.svg-lightbox-stage :deep(svg),
.svg-lightbox-stage :deep(canvas) {
  -webkit-user-drag: none;
  user-select: none;
  pointer-events: none;
}
.svg-lightbox-photo {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  background: #fff;
  border-radius: 8px;
}
.svg-lightbox-svg {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  min-height: 0;
}
.svg-lightbox-body :deep(svg) {
  display: block;
  width: auto;
  max-width: none;
  height: auto;
  margin: 0;
  background: #fff;
  border-radius: 8px;
}
</style>
