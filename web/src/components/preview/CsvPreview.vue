<template>
  <div class="csv-preview">
    <p v-if="!content.trim()" class="muted">{{ t("preview.csv.empty") }}</p>
    <template v-else>
      <div
        ref="scrollEl"
        class="sheet-scroll"
        role="region"
        :aria-label="ariaLabel"
        @scroll.passive="onScroll"
      >
        <table class="sheet" :style="{ width: `${tableWidth}px` }">
          <colgroup>
            <col :style="{ width: `${ROW_NUM_WIDTH}px` }" />
            <col v-for="(width, i) in colWidths" :key="`W${i}`" :style="{ width: `${width}px` }" />
          </colgroup>
          <thead ref="headEl">
            <tr class="col-letters">
              <th class="corner" scope="col" />
              <th
                v-for="(letter, i) in colLetters"
                :key="`L${i}`"
                class="col-letter"
                scope="col"
              >
                {{ letter }}
              </th>
            </tr>
            <tr class="header-row">
              <th class="row-num" scope="col">1</th>
              <th
                v-for="(cell, i) in table.headers"
                :key="`H${i}`"
                class="cell head"
                scope="col"
                :title="cell"
              >
                {{ cell }}
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="rowWindow.padTop" class="spacer" aria-hidden="true">
              <td :colspan="colWidths.length + 1" :style="{ height: `${rowWindow.padTop}px` }" />
            </tr>
            <tr
              v-for="(row, k) in visibleRows"
              :key="`R${rowWindow.start + k}`"
              :style="{ height: `${ROW_HEIGHT}px` }"
            >
              <th class="row-num" scope="row">{{ rowWindow.start + k + 2 }}</th>
              <td v-for="(cell, c) in row" :key="`C${c}`" class="cell" :title="cell">
                {{ cell }}
              </td>
            </tr>
            <tr v-if="rowWindow.padBottom" class="spacer" aria-hidden="true">
              <td :colspan="colWidths.length + 1" :style="{ height: `${rowWindow.padBottom}px` }" />
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="footerNote" class="sheet-note">{{ footerNote }}</p>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";
import {
  columnLetter,
  delimiterFromPath,
  parseDelimitedText,
} from "@/lib/parseDelimited";
import { estimateColumnWidths, visibleRowWindow } from "@/lib/virtualRows";

const props = defineProps<{
  path: string | null;
  content: string;
}>();

/** Must match the cell box in CSS (5px padding ×2 + 17px line + 1px border). */
const ROW_HEIGHT = 28;
const ROW_NUM_WIDTH = 44;
const OVERSCAN_ROWS = 12;

const delimiter = computed(() => delimiterFromPath(props.path));
const table = computed(() => parseDelimitedText(props.content, delimiter.value));
const colWidths = computed(() => estimateColumnWidths(table.value.headers, table.value.rows));
const tableWidth = computed(() => colWidths.value.reduce((sum, w) => sum + w, ROW_NUM_WIDTH));

const scrollEl = ref<HTMLElement | null>(null);
const headEl = ref<HTMLElement | null>(null);
const scrollTop = ref(0);
const viewportHeight = ref(0);
const headHeight = ref(54);
let scrollFrame = 0;
let resizeObserver: ResizeObserver | null = null;

const rowWindow = computed(() =>
  visibleRowWindow({
    scrollTop: scrollTop.value,
    viewportHeight: viewportHeight.value,
    offsetTop: headHeight.value,
    rowHeight: ROW_HEIGHT,
    total: table.value.rows.length,
    overscan: OVERSCAN_ROWS,
  }),
);
const visibleRows = computed(() => table.value.rows.slice(rowWindow.value.start, rowWindow.value.end));

function measure() {
  const el = scrollEl.value;
  if (!el) return;
  viewportHeight.value = el.clientHeight;
  if (headEl.value) headHeight.value = headEl.value.offsetHeight;
}

function onScroll() {
  if (scrollFrame) return;
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0;
    scrollTop.value = scrollEl.value?.scrollTop ?? 0;
  });
}

function observe() {
  resizeObserver?.disconnect();
  if (!scrollEl.value || typeof ResizeObserver === "undefined") return;
  resizeObserver = new ResizeObserver(measure);
  resizeObserver.observe(scrollEl.value);
  measure();
}

onMounted(observe);
onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  if (scrollFrame) cancelAnimationFrame(scrollFrame);
});
watch(
  () => props.content,
  async () => {
    if (scrollEl.value) scrollEl.value.scrollTop = 0;
    scrollTop.value = 0;
    await nextTick();
    // The scroll region only exists once content is non-empty.
    observe();
  },
);
const colLetters = computed(() =>
  table.value.headers.map((_, i) => columnLetter(i)),
);
const ariaLabel = computed(() => {
  const name = (props.path || "").split("/").filter(Boolean).pop() || t("preview.csv.table");
  return t("preview.csv.aria", { name });
});
const footerNote = computed(() => {
  const parts: string[] = [];
  const { totalRows, totalCols, truncatedRows, truncatedCols, rows } = table.value;
  parts.push(t("preview.csv.size", { rows: formatCount(totalRows), cols: totalCols }));
  if (truncatedRows) parts.push(t("preview.csv.rowsTruncated", { n: rows.length }));
  if (truncatedCols) parts.push(t("preview.csv.colsTruncated", { n: table.value.headers.length }));
  return parts.join(" · ");
});
</script>

<style scoped>
.csv-preview {
  min-width: 0;
  min-height: 0;
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: #fff;
}
.muted {
  margin: 0;
  padding: 22px;
  color: var(--muted);
}
.sheet-scroll {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  background:
    linear-gradient(90deg, #f3f4f6 0, #f3f4f6 44px, transparent 44px),
    #fff;
}
.sheet {
  border-collapse: separate;
  border-spacing: 0;
  font-size: 12.5px;
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  color: #1f2937;
  /* Widths come from <colgroup>, so rows scrolling into view never re-layout columns. */
  table-layout: fixed;
  min-width: 100%;
}
.col-letters th,
.header-row th,
.row-num,
.cell {
  box-sizing: border-box;
  border-right: 1px solid #e5e7eb;
  border-bottom: 1px solid #e5e7eb;
  padding: 5px 10px;
  line-height: 17px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: middle;
}
.spacer td {
  padding: 0;
  border: 0;
  background: transparent;
}
.corner,
.col-letter,
.row-num {
  position: sticky;
  background: #f3f4f6;
  color: #6b7280;
  font-weight: 550;
  font-size: 11px;
  text-align: center;
  z-index: 2;
  user-select: none;
}
.corner {
  left: 0;
  z-index: 4;
  min-width: 44px;
  width: 44px;
  border-top: 1px solid #e5e7eb;
}
.col-letter {
  top: 0;
  z-index: 3;
  border-top: 1px solid #e5e7eb;
  font-weight: 600;
  letter-spacing: 0.02em;
}
.header-row th.head {
  position: sticky;
  top: 26px;
  z-index: 3;
  background: #eef2ff;
  color: #1e3a8a;
  font-weight: 650;
  text-align: left;
}
.header-row .row-num {
  top: 26px;
  left: 0;
  z-index: 5;
  background: #e8ecf8;
}
.row-num {
  left: 0;
  z-index: 2;
  min-width: 44px;
  width: 44px;
  background: #f3f4f6;
}
tbody tr:hover .cell {
  background: #f8fafc;
}
tbody tr:hover .row-num {
  background: #e5e7eb;
}
.cell {
  background: #fff;
  text-align: left;
}
.sheet-note {
  flex: none;
  margin: 0;
  padding: 6px 12px;
  border-top: 1px solid #e5e7eb;
  background: #f9fafb;
  color: #6b7280;
  font-size: 11.5px;
}
</style>
