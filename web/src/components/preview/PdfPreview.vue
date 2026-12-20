<template>
  <div ref="rootRef" class="pdf-preview">
    <p v-if="error" class="error">{{ error }}</p>
    <template v-else>
      <VuePdfEmbed
        v-if="source && pageWidth"
        class="pdf-embed"
        annotation-layer
        text-layer
        :source="documentSource"
        :width="pageWidth"
        @loaded="onReady"
        @loading-failed="onFail"
        @rendering-failed="onFail"
      />
      <SkeletonLoader
        v-if="showSkeleton"
        class="pdf-preview-pending"
        layout="fill"
        :count="6"
        :label="t('common.loading')"
      />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import { t } from "@/i18n";
import VuePdfEmbed from "vue-pdf-embed";
import "vue-pdf-embed/dist/styles/annotationLayer.css";
import "vue-pdf-embed/dist/styles/textLayer.css";

const props = withDefaults(
  defineProps<{
    /** blob: URL or ArrayBuffer / Uint8Array */
    source: string | ArrayBuffer | Uint8Array | null;
    /** 父级还在取地址时为 true。文件本体的解析由组件自己盖住。 */
    busy?: boolean;
  }>(),
  { busy: false },
);

/**
 * Every page is rendered, so the whole file is needed anyway. With ranges enabled pdf.js
 * streams the full file *and* re-fetches chunks as 206s (about 2× the bytes); one plain
 * stream is also browser-cacheable (ETag → 304 on reopen).
 */
const documentSource = computed(() =>
  typeof props.source === "string" ? { url: props.source, disableRange: true } : props.source,
);

const error = ref("");
const documentReady = ref(false);
const rootRef = ref<HTMLElement | null>(null);
const pageWidth = ref(0);
let observer: ResizeObserver | null = null;
let measureTimer: number | null = null;

/** 盖到文档解析完为止。全部页面画完才结束会把大文件的骨架留太久。 */
const showSkeleton = computed(
  () => props.busy || (Boolean(props.source) && !documentReady.value),
);

function onReady() {
  documentReady.value = true;
}

function onFail() {
  error.value = t("preview.pdfFailed");
  documentReady.value = false;
}

function applyWidth(next: number) {
  if (next <= 0) return;
  if (Math.abs(next - pageWidth.value) < 2) return;
  pageWidth.value = next;
}

function measure() {
  applyWidth(rootRef.value?.clientWidth ?? 0);
}

function scheduleMeasure() {
  if (measureTimer != null) window.clearTimeout(measureTimer);
  measureTimer = window.setTimeout(() => {
    measureTimer = null;
    measure();
  }, 80);
}

watch(
  () => props.source,
  () => {
    error.value = "";
    documentReady.value = false;
  },
);

onMounted(() => {
  measure();
  if (typeof ResizeObserver === "undefined" || !rootRef.value) return;
  observer = new ResizeObserver(() => scheduleMeasure());
  observer.observe(rootRef.value);
});

onBeforeUnmount(() => {
  if (measureTimer != null) window.clearTimeout(measureTimer);
  observer?.disconnect();
});
</script>

<style scoped>
.pdf-preview {
  position: relative;
  flex: 1;
  min-height: 0;
  height: 100%;
  overflow: auto;
  user-select: text;
}
.pdf-preview-pending {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.pdf-embed {
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.pdf-embed :deep(.vue-pdf-embed__page) {
  width: fit-content;
  margin: 0 auto 12px;
  box-shadow: 0 1px 3px rgb(0 0 0 / 12%);
}
.pdf-embed :deep(.vue-pdf-embed__page canvas) {
  display: block;
}
.pdf-embed :deep(.textLayer) {
  cursor: text;
}
.pdf-embed :deep(.textLayer ::selection),
.pdf-embed :deep(.textLayer span::selection) {
  color: transparent;
  -webkit-text-fill-color: transparent;
  background: rgb(47 91 234 / 0.22);
}
.pdf-embed :deep(.textLayer ::-moz-selection),
.pdf-embed :deep(.textLayer span::-moz-selection) {
  color: transparent;
  background: rgb(47 91 234 / 0.22);
}
.error {
  color: var(--atlas-danger);
  padding: 22px;
}
</style>
