<template>
  <div ref="rootRef" class="pptx-preview">
    <p v-if="error" class="error">{{ error }}</p>
    <VueOfficePptx
      v-else-if="src && officeOptions"
      :key="renderKey"
      class="pptx-embed"
      :src="src"
      :options="officeOptions"
      @error="onError"
      @rendered="onRendered"
    />
    <PreviewLoading v-if="showSkeleton" class="preview-pending" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import { t } from "@/i18n";
import VueOfficePptx from "@vue-office/pptx";

const props = withDefaults(
  defineProps<{
    /** Whole deck, downloaded once by the pane; re-renders reuse it. */
    src: ArrayBuffer | null;
    /** 父级还在下载整文件时为 true。幻灯片排版由组件自己盖住。 */
    busy?: boolean;
  }>(),
  { busy: false },
);

const rootRef = ref<HTMLElement | null>(null);
const error = ref("");
const ready = ref(false);
const showSkeleton = computed(
  () => !error.value && (props.busy || (Boolean(props.src) && !ready.value)),
);
/** Slide aspect width/height; default 16:9 until the deck reports real size. */
const aspectRatio = ref(16 / 9);
const slideWidth = ref(0);
const renderKey = ref(0);

let resizeObserver: ResizeObserver | null = null;
let measureTimer: number | null = null;

/**
 * @vue-office/pptx scales by viewport width only, so it must remount to re-layout.
 * Do not pass `height`: the lib would set overflow-y on an inner wrapper equal to
 * slide width, and the vertical scrollbar then forces a permanent horizontal scrollbar.
 */
const officeOptions = computed(() => (slideWidth.value ? { width: slideWidth.value } : null));

/** Contain-fit one slide in the box; clientWidth is stable thanks to scrollbar-gutter. */
function targetWidth(): number {
  const el = rootRef.value;
  if (!el) return 0;
  const cw = el.clientWidth;
  const ch = el.clientHeight;
  if (cw < 8 || ch < 8) return 0;
  const ar = aspectRatio.value > 0 ? aspectRatio.value : 16 / 9;
  return Math.max(1, Math.floor(Math.min(cw, ch * ar)));
}

function applyWidth() {
  const next = targetWidth();
  if (!next || Math.abs(next - slideWidth.value) < 2) return;
  slideWidth.value = next;
  renderKey.value += 1;
}

function scheduleMeasure() {
  if (measureTimer != null) window.clearTimeout(measureTimer);
  measureTimer = window.setTimeout(() => {
    measureTimer = null;
    applyWidth();
  }, 120);
}

function onError() {
  error.value = t("preview.pptxFailed");
  ready.value = false;
}

function onRendered(pptx: { width?: number; height?: number } | undefined) {
  ready.value = true;
  const w = Number(pptx?.width);
  const h = Number(pptx?.height);
  if (!(w > 0 && h > 0)) return;
  const next = w / h;
  if (Math.abs(next - aspectRatio.value) < 0.001) return;
  aspectRatio.value = next;
  applyWidth();
}

onMounted(() => {
  applyWidth();
  if (typeof ResizeObserver === "undefined" || !rootRef.value) return;
  resizeObserver = new ResizeObserver(() => scheduleMeasure());
  resizeObserver.observe(rootRef.value);
});

onBeforeUnmount(() => {
  if (measureTimer != null) window.clearTimeout(measureTimer);
  resizeObserver?.disconnect();
  resizeObserver = null;
});

watch(
  () => props.src,
  () => {
    error.value = "";
    ready.value = false;
    aspectRatio.value = 16 / 9;
    slideWidth.value = 0;
    applyWidth();
  },
);
</script>

<style scoped>
.pptx-preview {
  position: relative;
  flex: 1;
  min-height: 0;
  height: 100%;
  width: 100%;
  overflow-x: hidden;
  overflow-y: auto;
  /* Reserve the scrollbar lane so its appearance never changes clientWidth (re-layout loop). */
  scrollbar-gutter: stable;
  background: #000;
  display: flex;
  flex-direction: column;
  user-select: text;
}
.pptx-embed :deep(.pptx-preview-wrapper),
.pptx-embed :deep(.pptx-preview-wrapper *) {
  user-select: text !important;
}
.pptx-embed {
  flex: 0 0 auto;
  width: 100%;
}
.preview-pending {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.pptx-embed :deep(.vue-office-pptx),
.pptx-embed :deep(.vue-office-pptx-main) {
  width: 100% !important;
  height: auto !important;
}
.pptx-embed :deep(.pptx-preview-wrapper) {
  margin: 0 auto;
  overflow-x: hidden !important;
  overflow-y: visible !important;
  height: auto !important;
  max-width: 100%;
}
.pptx-embed :deep(.pptx-preview-slide-wrapper) {
  margin-left: auto !important;
  margin-right: auto !important;
  max-width: 100%;
}
.error {
  color: var(--atlas-danger);
  padding: 22px;
  background: var(--atlas-bg, #fff);
}
</style>
