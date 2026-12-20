<template>
  <div
    class="ui-block"
    :class="{
      interactive: isInteractive,
      dock: variant === 'dock',
    }"
  >
    <div
      v-if="showTitle || isVisualKind"
      class="ui-title-row"
    >
      <strong v-if="showTitle" class="ui-title">{{ displayTitle }}</strong>
      <button
        v-if="isVisualKind"
        type="button"
        class="viz-dl"
        :title="t('common.download')"
        :aria-label="t('common.download')"
        @click="downloadVisual"
      >
        <AtlasIcon name="i-download" size="sm" />
      </button>
    </div>

    <div
      v-if="(block.kind === 'table' || block.kind === 'sar_matrix') && tableColumns.length"
      class="ui-table-scroll"
    >
      <table>
        <thead>
          <tr>
            <th v-for="col in tableColumns" :key="col">{{ col }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, idx) in tableRows" :key="idx">
            <td v-for="col in tableColumns" :key="col">{{ row[col] }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <ul v-else-if="block.kind === 'links'">
      <li v-for="(link, idx) in links" :key="idx">
        <a v-if="link.navigable" :href="link.url" target="_blank" rel="noreferrer">{{
          link.label || link.url
        }}</a>
        <span v-else>{{ link.label || link.url }}</span>
      </li>
    </ul>
    <ChatUiBasicFeedback
      v-else-if="isBasicFeedbackKind"
      ref="basicFeedbackRef"
      :block="block"
      @feedback="(v: string) => emit('feedback', v)"
    />
    <ChatUiWorkflowEditor
      v-else-if="block.kind === 'workflow.node_editor'"
      ref="workflowRef"
      :block="block"
      @feedback="(v: string) => emit('feedback', v)"
    />
    <ul v-else-if="block.kind === 'artifacts'" class="artifacts">
      <li v-for="(item, idx) in artifactItems" :key="idx">
        <button type="button" class="artifact-link" @click="emit('open-artifact', item.path)">
          <span class="a-title">{{ item.title || displayWorkspacePath(item.path) }}</span>
          <span class="a-path">{{ displayWorkspacePath(item.path) }}</span>
          <span v-if="item.summary" class="a-summary">{{ item.summary }}</span>
        </button>
      </li>
    </ul>
    <div v-else-if="block.kind === 'thumbs'" class="thumbs">
      <figure v-for="(item, idx) in renderedThumbItems" :key="idx">
        <button
          type="button"
          class="thumb-zoom"
          :disabled="!item.resolvedSrc || item.failed"
          @click="openThumb(item)"
        >
          <img
            v-if="item.resolvedSrc && !item.failed"
            :src="item.resolvedSrc"
            :alt="item.title || ''"
            loading="lazy"
            @error="onThumbImgError(item)"
          />
          <span
            v-else
            class="thumb-fallback"
            :class="{ 'is-error': item.failed }"
          >{{ item.title || displayWorkspacePath(item.src) }}</span>
        </button>
        <figcaption v-if="item.title || item.caption">
          <span v-if="item.title" class="t-title">{{ item.title }}</span>
          <span v-if="item.caption" class="t-caption">{{ item.caption }}</span>
        </figcaption>
      </figure>
      <SvgLightbox
        v-model:open="thumbOpen"
        :title="thumbTitle"
        svg-html=""
        :image-src="thumbSrc"
        :download-name="thumbDownloadName"
        :aria-label="t('preview.zoomAria')"
      />
    </div>
    <ul v-else-if="block.kind === 'files'" class="files">
      <li v-for="(item, idx) in fileItems" :key="idx">
        <button type="button" class="file-link" @click="emit('open-file', item.path)">
          <span class="f-title">{{ item.title || displayWorkspacePath(item.path) }}</span>
          <span class="f-path">{{ displayWorkspacePath(item.path) }}</span>
          <span v-if="item.summary" class="f-summary">{{ item.summary }}</span>
        </button>
      </li>
    </ul>
    <div v-else-if="block.kind === 'info'" class="info-callout" :class="`level-${infoLevel}`">
      <strong v-if="infoTitle">{{ infoTitle }}</strong>
      <p>{{ infoBody }}</p>
    </div>
    <ChatUiChart
      v-else-if="block.kind === 'chart'"
      ref="chartRef"
      :payload="block.payload"
      :filename="displayTitle"
    />
    <ChatUiSvg
      v-else-if="block.kind === 'svg'"
      ref="svgRef"
      :payload="block.payload"
      :filename="displayTitle"
    />
    <MarkdownMessage
      v-else-if="block.kind === 'feedback.plan_confirm' && legacyPlanMarkdown"
      :content="legacyPlanMarkdown"
      :interactive="false"
    />
    <pre v-else>{{ JSON.stringify(block.payload, null, 2) }}</pre>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from "vue";
import { getActivePinia } from "pinia";
import { t } from "@/i18n";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { resolveMarkdownImageSrc } from "@/composables/hydrateWorkspaceImages";
import { mintRawUrlGet } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import SvgLightbox from "@/components/SvgLightbox.vue";
import { isInteractiveUiKind, shouldShowUiBlockTitle, uiBlockDisplayTitle } from "@/lib/chatUiKind";
import ChatUiSvg from "@/components/ChatUiSvg.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import ChatUiBasicFeedback from "@/components/chatUi/ChatUiBasicFeedback.vue";
import ChatUiWorkflowEditor from "@/components/chatUi/ChatUiWorkflowEditor.vue";
import type { UiBlock } from "@/types/message";

const ChatUiChart = defineAsyncComponent(() => import("@/components/ChatUiChart.vue"));

const BASIC_FEEDBACK_KINDS = new Set([
  "feedback.quick_pick",
  "feedback.multi_select",
  "feedback.confirm",
  "feedback.text_input",
  "feedback.date_input",
  "feedback.date_range",
]);

const props = defineProps<{
  block: UiBlock;
  variant?: "inline" | "dock";
  /** True on read-only snapshots without a live workspace / structure editor. */
  readonly?: boolean;
  /** Scope for minting authenticated /api/filesystem/raw URLs in thumbs galleries. */
  projectId?: string | null;
  sessionId?: string | null;
}>();

const emit = defineEmits<{
  feedback: [value: string];
  "open-file": [path: string];
  "open-artifact": [path: string];
}>();

const variant = computed(() => props.variant ?? "inline");

const isBasicFeedbackKind = computed(() => BASIC_FEEDBACK_KINDS.has(props.block.kind));
const isInteractive = computed(() => isInteractiveUiKind(props.block.kind));
const showTitle = computed(() => shouldShowUiBlockTitle(props.block));
const displayTitle = computed(() => uiBlockDisplayTitle(props.block));
const isVisualKind = computed(() => props.block.kind === "chart" || props.block.kind === "svg");

const chartRef = ref<{ download: () => void } | null>(null);
const svgRef = ref<{ download: () => void } | null>(null);
const basicFeedbackRef = ref<InstanceType<typeof ChatUiBasicFeedback> | null>(null);
const workflowRef = ref<InstanceType<typeof ChatUiWorkflowEditor> | null>(null);

function downloadVisual() {
  if (props.block.kind === "chart") chartRef.value?.download();
  if (props.block.kind === "svg") svgRef.value?.download();
}

const artifactItems = computed(() => {
  const items = props.block.payload.items;
  return Array.isArray(items)
    ? (items as { title?: string; path: string; kind?: string; summary?: string }[])
    : [];
});

const tableColumns = computed(() => {
  const cols = props.block.payload.columns;
  return Array.isArray(cols) ? (cols as string[]) : [];
});

const tableRows = computed(() => {
  const rows = props.block.payload.rows;
  return Array.isArray(rows) ? (rows as Record<string, string>[]) : [];
});

const NAVIGABLE_HREF_RE = /^(?:https?:|mailto:)/i;

const links = computed(() => {
  const items = props.block.payload.links;
  if (!Array.isArray(items)) return [];
  // A non-navigable url would render as a link that goes nowhere — show it as text.
  return (items as { url: string; label?: string }[]).map((link) => ({
    ...link,
    navigable: NAVIGABLE_HREF_RE.test(link.url || ""),
  }));
});

interface ThumbItem {
  src: string;
  title?: string;
  caption?: string;
}

interface RenderedThumbItem extends ThumbItem {
  workspacePath: string | null;
  resolvedSrc: string;
  failed: boolean;
}

const thumbItems = computed(() => {
  const items = props.block.payload.items;
  return Array.isArray(items) ? (items as ThumbItem[]) : [];
});

/** Lazy — unit tests mount ChatUiBlock without Pinia. */
function readAuthToken(): string | null {
  const pinia = getActivePinia();
  if (!pinia) return null;
  return useAuthStore(pinia).authSessionId;
}

function resolveThumbWorkspacePath(src: string): string | null {
  return resolveMarkdownImageSrc(src, "/workspace/_");
}

const resolvedThumbUrls = ref<Record<string, string>>({});
const failedThumbKeys = ref<Record<string, boolean>>({});
let thumbAbort: AbortController | null = null;
let lastThumbScopeKey = "";

watch(
  [
    () => props.block.kind,
    thumbItems,
    () => props.projectId,
    () => props.sessionId,
    () => (props.block.kind === "thumbs" ? readAuthToken() : null),
  ],
  async ([kind, items, projectId, sessionId, authToken]) => {
    thumbAbort?.abort();
    thumbAbort = null;
    const scopeKey = `${projectId || ""}\0${sessionId || ""}\0${authToken || ""}`;
    if (scopeKey !== lastThumbScopeKey) {
      lastThumbScopeKey = scopeKey;
      resolvedThumbUrls.value = {};
      failedThumbKeys.value = {};
    }
    if (kind !== "thumbs" || !authToken || (!projectId && !sessionId)) return;

    const uniquePaths = [
      ...new Set(
        items
          .map((item) => resolveThumbWorkspacePath(item.src))
          .filter((path): path is string => Boolean(path)),
      ),
    ];
    if (!uniquePaths.length) return;

    const controller = new AbortController();
    thumbAbort = controller;
    const nextFailed = { ...failedThumbKeys.value };
    for (const path of uniquePaths) delete nextFailed[path];
    failedThumbKeys.value = nextFailed;

    await Promise.all(
      uniquePaths.map(async (path) => {
        try {
          const url = await mintRawUrlGet({
            path,
            authToken,
            projectId,
            sessionId,
            signal: controller.signal,
          });
          if (controller.signal.aborted) return;
          resolvedThumbUrls.value = { ...resolvedThumbUrls.value, [path]: url };
        } catch {
          if (controller.signal.aborted) return;
          failedThumbKeys.value = { ...failedThumbKeys.value, [path]: true };
        }
      }),
    );
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  thumbAbort?.abort();
  thumbAbort = null;
});

const renderedThumbItems = computed<RenderedThumbItem[]>(() => {
  const canHydrate = Boolean(readAuthToken() && (props.projectId || props.sessionId));
  return thumbItems.value.map((item) => {
    const raw = String(item.src || "").trim();
    const workspacePath = resolveThumbWorkspacePath(raw);
    const key = workspacePath || raw;
    const resolvedSrc =
      workspacePath && canHydrate ? resolvedThumbUrls.value[workspacePath] || "" : raw;
    return {
      ...item,
      workspacePath,
      resolvedSrc,
      failed: Boolean(key && failedThumbKeys.value[key]),
    };
  });
});

function onThumbImgError(item: RenderedThumbItem) {
  const key = item.workspacePath || String(item.src || "").trim();
  if (!key) return;
  failedThumbKeys.value = { ...failedThumbKeys.value, [key]: true };
}

const thumbOpen = ref(false);
const thumbSrc = ref("");
const thumbTitle = ref("");
const thumbDownloadName = ref("image.png");

function openThumb(item: RenderedThumbItem) {
  if (!item.resolvedSrc || item.failed) return;
  const title = item.title?.trim() || item.caption?.trim() || t("preview.imageTitle");
  thumbSrc.value = item.resolvedSrc;
  thumbTitle.value = title;
  const base = title.replace(/[\\/:*?"<>|]+/g, "").replace(/\s+/g, " ").slice(0, 48) || "image";
  if (/\.(png|jpe?g|gif|webp|svg)$/i.test(base)) {
    thumbDownloadName.value = base;
  } else {
    const pathExt = /\.(png|jpe?g|gif|webp|svg)(?:[?#].*)?$/i.exec(item.workspacePath || item.src)?.[1]?.toLowerCase();
    thumbDownloadName.value = `${base}.${pathExt || "png"}`;
  }
  thumbOpen.value = true;
}

const fileItems = computed(() => {
  const items = props.block.payload.items;
  return Array.isArray(items)
    ? (items as { title?: string; path: string; summary?: string }[])
    : [];
});

const infoLevel = computed(() => {
  const lvl = props.block.payload.level;
  return typeof lvl === "string" ? lvl : "info";
});
const infoTitle = computed(() => {
  const title = props.block.payload.title;
  return typeof title === "string" ? title : "";
});
const infoBody = computed(() => String(props.block.payload.body || ""));
const legacyPlanMarkdown = computed(() => String(props.block.payload.plan_markdown || "").trim());

// Preserved test seams forwarding to extracted interactive subcomponents.
const multiSelectChosen = computed<string[]>({
  get: () => basicFeedbackRef.value?.multiSelectChosen ?? [],
  set: (v) => {
    if (basicFeedbackRef.value) basicFeedbackRef.value.multiSelectChosen = v;
  },
});
const multiSelectCanSubmit = computed(() => basicFeedbackRef.value?.multiSelectCanSubmit ?? false);
const textValue = computed<string>({
  get: () => basicFeedbackRef.value?.textValue ?? "",
  set: (v) => {
    if (basicFeedbackRef.value) basicFeedbackRef.value.textValue = v;
  },
});
const dateValue = computed<string>({
  get: () => basicFeedbackRef.value?.dateValue ?? "",
  set: (v) => {
    if (basicFeedbackRef.value) basicFeedbackRef.value.dateValue = v;
  },
});
const dateStart = computed<string>({
  get: () => basicFeedbackRef.value?.dateStart ?? "",
  set: (v) => {
    if (basicFeedbackRef.value) basicFeedbackRef.value.dateStart = v;
  },
});
const dateEnd = computed<string>({
  get: () => basicFeedbackRef.value?.dateEnd ?? "",
  set: (v) => {
    if (basicFeedbackRef.value) basicFeedbackRef.value.dateEnd = v;
  },
});
const wfNodes = computed(() => workflowRef.value?.wfNodes ?? []);
const wfEdges = computed(() => workflowRef.value?.wfEdges ?? []);
const wfChosen = computed<string[]>({
  get: () => workflowRef.value?.wfChosen ?? [],
  set: (v) => {
    if (workflowRef.value) workflowRef.value.wfChosen = v;
  },
});

defineExpose({
  multiSelectChosen,
  submitMultiSelect: () => basicFeedbackRef.value?.submitMultiSelect(),
  multiSelectAtMax: (opt: string) => basicFeedbackRef.value?.multiSelectAtMax(opt) ?? false,
  multiSelectCanSubmit,
  textValue,
  submitTextInput: () => basicFeedbackRef.value?.submitTextInput(),
  dateValue,
  submitDateInput: () => basicFeedbackRef.value?.submitDateInput(),
  dateStart,
  dateEnd,
  submitDateRange: () => basicFeedbackRef.value?.submitDateRange(),
  wfNodes,
  wfEdges,
  wfChosen,
  submitWorkflow: () => workflowRef.value?.submitWorkflow(),
});
</script>

<style scoped>
.ui-block {
  margin-top: 0.5rem;
  padding: 0.75rem;
  border: 1px solid var(--line-2);
  border-radius: 8px;
  background: var(--bg);
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ui-block.interactive {
  margin-top: 0.25rem;
  padding: 14px 16px 16px;
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 14px;
  background: var(--bg, #fff);
  box-shadow: var(--shadow-sm, 0 1px 2px rgba(24, 24, 27, 0.06));
}
.ui-block.interactive.dock {
  margin-top: 0;
  border-radius: 14px;
}
.ui-block > pre {
  margin: 0;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 0.78rem;
}
.ui-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.5rem;
}
.ui-title {
  display: block;
  margin: 0;
  font-size: 0.86rem;
  min-width: 0;
}
.viz-dl {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.5rem;
  height: 1.5rem;
  margin-left: auto;
  padding: 0;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #6b7079;
  cursor: pointer;
}
.viz-dl :deep(.ico) {
  width: 16px;
  height: 16px;
}
.viz-dl:hover {
  color: #0b0c0e;
}

/* Shared interactive feedback primitives inherited by chatUi/ children */
.ui-block :deep(.feedback-prompt) {
  margin: 0 0 12px;
  font-size: 14px;
  font-weight: 650;
  line-height: 1.55;
  color: var(--ink, #1a1c1f);
}
.ui-block :deep(.fb-btn) {
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 999px;
  padding: 7px 14px;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  background: var(--bg, #fff);
  color: var(--ink, #0b0c0e);
  transition: background 0.15s ease, border-color 0.15s ease, transform 0.12s ease;
}
.ui-block :deep(.fb-btn:hover:not(:disabled)) {
  background: var(--surface-2);
  border-color: var(--ink-2, #3a3d44);
}
.ui-block :deep(.fb-btn:active:not(:disabled)) {
  transform: scale(0.98);
}
.ui-block :deep(.fb-btn:disabled) {
  opacity: 0.45;
  cursor: not-allowed;
}
.ui-block :deep(.fb-btn-primary) {
  background: var(--ink, #0b0c0e);
  border-color: var(--ink, #0b0c0e);
  color: var(--bg);
}
.ui-block :deep(.fb-btn-primary:hover:not(:disabled)) {
  background: var(--ink-2, #3a3d44);
  border-color: var(--ink-2, #3a3d44);
}
.ui-block :deep(.fb-btn-option) {
  border-color: var(--line-strong, #c9ccd3);
  background: var(--bg, #fff);
  color: var(--ink, #0b0c0e);
}
.ui-block :deep(.fb-btn-option:hover:not(:disabled)) {
  background: var(--surface-2);
  border-color: var(--ink-2, #3a3d44);
}
.ui-block :deep(.fb-footer) {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}
.ui-block :deep(.fb-footer .fb-btn-primary) {
  min-width: 120px;
  padding: 8px 28px;
}
.ui-block :deep(.fb-control) {
  width: 100%;
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
  padding: 10px 12px;
  font: inherit;
  font-size: 13.5px;
  color: var(--ink, #0b0c0e);
  background: var(--bg, #fff);
  box-sizing: border-box;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.ui-block :deep(.fb-control:hover) {
  border-color: var(--line-2, #dfe1e6);
}
.ui-block :deep(.fb-control:focus),
.ui-block :deep(.fb-control:focus-visible) {
  outline: none;
  box-shadow: none;
  border-color: var(--line, #ebecf0);
  background: var(--bg, #fff);
}

/* 交互块内禁用全局蓝色 focus ring / 激活描边 */
.ui-block.interactive :deep(:focus),
.ui-block.interactive :deep(:focus-visible) {
  outline: none;
  box-shadow: none;
}
.ui-block.interactive :deep(.fb-btn:focus-visible),
.ui-block.interactive :deep(.fb-btn:active) {
  box-shadow: none;
}
.ui-block.interactive :deep(.ms-option:focus-within),
.ui-block.interactive :deep(.wf-option:focus-within) {
  box-shadow: none;
  outline: none;
}
.ui-block.interactive :deep(.ms-option input:focus),
.ui-block.interactive :deep(.ms-option input:focus-visible),
.ui-block.interactive :deep(.wf-option input:focus),
.ui-block.interactive :deep(.wf-option input:focus-visible) {
  outline: none;
  box-shadow: none;
}

.ui-table-scroll {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  overflow-x: auto;
  overflow-y: hidden;
  -webkit-overflow-scrolling: touch;
}
table {
  width: max-content;
  min-width: 100%;
  max-width: none;
  border-collapse: collapse;
}
th,
td {
  border: 1px solid var(--line-2);
  padding: 0.35rem 0.5rem;
  text-align: left;
  white-space: nowrap;
}
/* Same header fill as a markdown table, so both renderings read as one component. */
th {
  background: var(--surface-2);
}
.artifacts {
  list-style: none;
  margin: 0.35rem 0 0;
  padding: 0;
  display: grid;
  gap: 0.35rem;
}
.artifact-link {
  width: 100%;
  display: grid;
  gap: 0.1rem;
  border: 1px solid var(--line-2);
  border-radius: 6px;
  background: var(--surface-2);
  padding: 0.4rem 0.55rem;
  text-align: left;
  cursor: pointer;
}
.artifact-link:hover {
  background: var(--blue-soft);
}
.artifact-link .a-title {
  font-weight: 600;
  font-size: 0.86rem;
}
.artifact-link .a-path {
  font-family: ui-monospace, monospace;
  font-size: 0.72rem;
  color: var(--muted);
}
.artifact-link .a-summary {
  font-size: 0.78rem;
  color: var(--ink-2);
}
.thumbs {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(8rem, 1fr));
  gap: 0.6rem;
  margin: 0.35rem 0 0;
  padding: 0;
  list-style: none;
}
.thumbs figure {
  margin: 0;
  border: 1px solid var(--line-2);
  border-radius: 6px;
  overflow: hidden;
  background: var(--surface-2);
}
.thumb-zoom {
  display: block;
  width: 100%;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: zoom-in;
}
.thumb-zoom:disabled {
  cursor: default;
}
.thumbs img {
  width: 100%;
  height: 7rem;
  object-fit: cover;
  display: block;
}
.thumb-fallback {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 7rem;
  padding: 0.5rem;
  box-sizing: border-box;
  font-size: 0.72rem;
  color: var(--muted);
  text-align: center;
  word-break: break-word;
  background: var(--surface-2);
}
.thumb-fallback.is-error {
  opacity: 0.75;
}
.thumbs figcaption {
  padding: 0.3rem 0.4rem;
  display: grid;
  gap: 0.1rem;
  font-size: 0.72rem;
}
.thumbs .t-title {
  font-weight: 600;
}
.thumbs .t-caption {
  color: var(--muted);
}
.files {
  list-style: none;
  margin: 0.35rem 0 0;
  padding: 0;
  display: grid;
  gap: 0.35rem;
}
.file-link {
  width: 100%;
  display: grid;
  gap: 0.1rem;
  border: 1px solid var(--line-2);
  border-radius: 6px;
  background: var(--surface-2);
  padding: 0.4rem 0.55rem;
  text-align: left;
  cursor: pointer;
}
.file-link:hover {
  background: var(--blue-soft);
}
.file-link .f-title {
  font-weight: 600;
  font-size: 0.86rem;
}
.file-link .f-path {
  font-family: ui-monospace, monospace;
  font-size: 0.72rem;
  color: var(--muted);
}
.file-link .f-summary {
  font-size: 0.78rem;
  color: var(--ink-2);
}
.info-callout {
  border-left: 3px solid var(--blue);
  background: var(--blue-soft);
  padding: 0.5rem 0.7rem;
  border-radius: 4px;
  font-size: 0.85rem;
}
.info-callout.level-success {
  border-left-color: var(--ok);
  background: var(--ok-soft);
}
.info-callout.level-warning {
  border-left-color: var(--warn);
  background: var(--warn-soft);
}
.info-callout.level-error {
  border-left-color: var(--err);
  background: var(--err-soft);
}
.info-callout p {
  margin: 0.2rem 0 0;
}
</style>
