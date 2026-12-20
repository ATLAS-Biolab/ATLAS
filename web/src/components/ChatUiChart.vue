<template>
  <div class="chart">
    <div v-if="config" class="chart-wrap">
      <canvas ref="canvasEl" />
    </div>
  </div>
</template>

<script lang="ts">
type ChartCtor = (typeof import("chart.js"))["Chart"];

let chartCtorPromise: Promise<ChartCtor> | null = null;

function loadChartCtor(): Promise<ChartCtor> {
  if (!chartCtorPromise) {
    chartCtorPromise = import("chart.js")
      .then(({ Chart, registerables }) => {
        Chart.register(...registerables);
        return Chart;
      })
      .catch((err) => {
        chartCtorPromise = null;
        throw err;
      });
  }
  return chartCtorPromise;
}
</script>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { toChartJsConfig } from "@/lib/chatUiChart";
import { downloadCanvasPng, safeDownloadName } from "@/lib/downloadSvg";

const props = defineProps<{
  payload: Record<string, unknown>;
  filename?: string;
}>();

const canvasEl = ref<HTMLCanvasElement | null>(null);
const title = computed(() => {
  const value = props.payload.title;
  return typeof value === "string" ? value : "";
});
const config = computed(() => toChartJsConfig(props.payload));

let chart: { destroy: () => void } | null = null;
let drawGeneration = 0;
let unmounted = false;

async function redraw() {
  const gen = ++drawGeneration;
  chart?.destroy();
  chart = null;
  const spec = config.value;
  const canvas = canvasEl.value;
  if (!spec || !canvas) return;
  try {
    const ChartCtor = await loadChartCtor();
    if (unmounted || gen !== drawGeneration) return;
    const activeCanvas = canvasEl.value;
    const activeSpec = config.value;
    if (!activeCanvas || !activeSpec) return;
    chart = new ChartCtor(activeCanvas, activeSpec as never);
  } catch {
    /* Chunk load failed; next config change retries because the promise resets on error. */
  }
}

function download() {
  const canvas = canvasEl.value;
  if (!canvas) return;
  downloadCanvasPng(canvas, safeDownloadName(props.filename || title.value, "chart", "png"));
}

watch(config, () => void redraw(), { deep: true });
watch(canvasEl, (el) => {
  if (el) void redraw();
});

onBeforeUnmount(() => {
  unmounted = true;
  drawGeneration += 1;
  chart?.destroy();
  chart = null;
});

defineExpose({ download });
</script>

<style scoped>
.chart-wrap {
  position: relative;
  height: 280px;
}
</style>
