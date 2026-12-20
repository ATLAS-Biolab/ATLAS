<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from "vue";
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";
import { parseFirstFastaRecord } from "@/lib/parseFasta";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    content?: string;
    active?: boolean;
  }>(),
  {
    content: "",
    active: true,
  },
);

const containerRef = ref<HTMLDivElement | null>(null);
const loading = ref(false);
const error = ref("");
const meta = ref<{ name: string; length: number } | null>(null);

type SeqvizViewer = { render: () => void };
let viewerInstance: SeqvizViewer | null = null;
let requestSeq = 0;

function clearViewer() {
  viewerInstance = null;
  if (containerRef.value) containerRef.value.innerHTML = "";
}

async function renderViewer() {
  const seq = ++requestSeq;
  if (!props.active) return;

  loading.value = true;
  error.value = "";
  meta.value = null;
  clearViewer();

  try {
    const record = parseFirstFastaRecord(props.content || "");
    if (!record.seq) throw new Error(t("preview.sequence.noContent"));
    meta.value = { name: record.name, length: record.seq.length };

    await nextTick();
    if (seq !== requestSeq || !containerRef.value) return;

    const seqviz = await import("seqviz");
    if (seq !== requestSeq || !containerRef.value) return;

    viewerInstance = seqviz.Viewer(containerRef.value, {
      name: record.name,
      seq: record.seq,
      style: { height: "100%", width: "100%" },
      viewer: "linear",
      showComplement: false,
      showIndex: true,
      translations: [],
      enzymes: [],
      primers: [],
    }) as SeqvizViewer;
    viewerInstance.render();
  } catch (exc) {
    if (seq !== requestSeq) return;
    error.value = exc instanceof Error ? exc.message : t("preview.sequence.failed");
    clearViewer();
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}

watch(
  () => [props.content, props.active] as const,
  () => {
    if (!props.active) return;
    void renderViewer();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  requestSeq += 1;
  clearViewer();
});
</script>

<template>
  <div class="sequence-preview">
    <div v-if="meta" class="sequence-meta">
      <span class="seq-name" :title="meta.name">{{ meta.name }}</span>
      <span class="seq-len">{{ formatCount(meta.length) }} bp</span>
    </div>
    <div ref="containerRef" class="sequence-canvas" />
    <SkeletonLoader
      v-if="loading"
      class="sequence-skeleton"
      layout="fill"
      :count="6"
      :label="t('common.loading')"
    />
    <p v-else-if="error" class="sequence-error">{{ error }}</p>
  </div>
</template>

<style scoped>
.sequence-preview {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
}
.sequence-meta {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
  padding: 0 14px;
  border-bottom: 1px solid var(--atlas-border, #ebecf0);
  background: var(--atlas-bg, #fff);
  font-size: 12px;
}
.seq-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 650;
  color: var(--atlas-fg, #1a1a1a);
}
.seq-len {
  flex: none;
  color: var(--atlas-fg-muted, #6b7280);
  font-variant-numeric: tabular-nums;
}
.sequence-canvas {
  flex: 1;
  min-height: 0;
  width: 100%;
  overflow: hidden;
  background: #fff;
}
.sequence-skeleton {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.sequence-error {
  position: absolute;
  inset: 36px 0 0;
  display: grid;
  place-content: center;
  margin: 0;
  padding: 22px;
  background: #fff;
  color: var(--atlas-danger, #c53030);
  font-size: 12.5px;
  text-align: center;
}
.sequence-preview :deep(.la-vz-viewer-container) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important;
}
.sequence-preview :deep(.la-vz-linear-scroller) {
  padding: 8px 12px !important;
}
</style>
