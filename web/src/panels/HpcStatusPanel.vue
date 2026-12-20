<template>
  <section class="workspace-card hpc-status-panel">
    <header class="panel-head">
      <span class="panel-title">{{ t("panels.compute.title") }}</span>
      <small v-if="runningHint" class="panel-hint">{{ runningHint }}</small>
    </header>
    <div class="compute-bar">
      <AtlasPillSwitch
        class="atlas-pill-switch--fill"
        :count="2"
        :index="tab === 'hpc' ? 0 : 1"
        :label="t('panels.compute.title')"
      >
        <button
          type="button"
          :class="{ active: tab === 'hpc', busy: hpcActive > 0 }"
          :aria-busy="hpcActive > 0"
          :aria-label="tabLabel('hpc', hpcActive)"
          @click="tab = 'hpc'"
        >
          <i v-if="hpcActive > 0" class="tab-spin" aria-hidden="true" />
          <span>{{ t("panels.compute.tabHpc") }}</span>
          <span v-if="hpcActive > 0" class="tab-count tabular">{{ hpcActive }}</span>
        </button>
        <button
          type="button"
          :class="{ active: tab === 'sandbox', busy: sandboxActive > 0 }"
          :aria-busy="sandboxActive > 0"
          :aria-label="tabLabel('sandbox', sandboxActive)"
          @click="tab = 'sandbox'"
        >
          <i v-if="sandboxActive > 0" class="tab-spin" aria-hidden="true" />
          <span>{{ t("panels.compute.tabBackground") }}</span>
          <span v-if="sandboxActive > 0" class="tab-count tabular">{{ sandboxActive }}</span>
        </button>
      </AtlasPillSwitch>
    </div>

    <div v-if="loading && !visibleItems.length" class="list-skeleton">
      <SkeletonLoader :lines="3" />
    </div>
    <p v-else-if="error" class="error">{{ error }}</p>
    <PanelEmptyState
      v-else-if="!visibleItems.length"
      icon="i-cpu"
      :title="emptyTitle"
    />
    <ul v-else class="job-list">
      <li
        v-for="job in visibleItems"
        :key="jobKey(job)"
        class="job-item"
        :data-state="job.state"
        :class="{ 'is-selected': detailOpen && selectedJobKey === jobKey(job) }"
      >
        <button
          type="button"
          class="job-row"
          :aria-label="rowAriaLabel(job)"
          @click="openDetail(job)"
        >
          <span class="row-title">{{ jobDisplayName(job) }}</span>

          <span class="row-status tabular" :data-state="job.state">
            <i v-if="job.state === 'running'" class="status-spin" aria-hidden="true" />
            <span>{{ rowStatusText(job) }}</span>
          </span>
        </button>
      </li>
    </ul>

    <HpcJobDetailDialog
      :open="detailOpen"
      :job="selectedJob"
      :session-id="sessionId"
      :project-id="projectId"
      @close="closeDetail"
      @open-file="onOpenFile"
      @updated="onJobUpdated"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import HpcJobDetailDialog from "@/components/HpcJobDetailDialog.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import PanelEmptyState from "@/components/PanelEmptyState.vue";
import {
  isActiveHpcJob,
  isSandboxJob,
  type HpcJobItem,
  type HpcJobState,
} from "@/composables/useHpcJobs";
import { t, tEnum } from "@/i18n";
import { jobDisplayName } from "@/lib/jobHover";

const props = defineProps<{
  items: HpcJobItem[];
  loading: boolean;
  error: string;
  sessionId?: string | null;
  projectId?: string | null;
}>();

const emit = defineEmits<{
  "open-file": [path: string];
  refresh: [];
}>();

const tab = ref<"sandbox" | "hpc">("hpc");
const detailOpen = ref(false);
const selectedJobKey = ref<string | null>(null);
const selectedSnapshot = ref<HpcJobItem | null>(null);

const sandboxItems = computed(() => props.items.filter((job) => isSandboxJob(job)));
const hpcItems = computed(() => props.items.filter((job) => !isSandboxJob(job)));

const sandboxActive = computed(() => sandboxItems.value.filter(isActiveHpcJob).length);
const hpcActive = computed(() => hpcItems.value.filter(isActiveHpcJob).length);

const visibleItems = computed(() =>
  tab.value === "sandbox" ? sandboxItems.value : hpcItems.value,
);

const runningHint = computed(() => {
  const n = tab.value === "sandbox" ? sandboxActive.value : hpcActive.value;
  return n ? t("panels.hpc.running", { n }) : "";
});

const emptyTitle = computed(() =>
  tab.value === "sandbox" ? t("panels.compute.emptyBackground") : t("panels.compute.emptyHpc"),
);

const selectedJob = computed<HpcJobItem | null>(() => {
  if (!selectedJobKey.value) return null;
  const live = props.items.find((job) => jobKey(job) === selectedJobKey.value);
  return live ?? selectedSnapshot.value;
});

function jobKey(job: HpcJobItem): string {
  return `${job.scope_id || ""}:${job.job_id}`;
}

function tabLabel(kind: "sandbox" | "hpc", active: number): string {
  const name =
    kind === "sandbox" ? t("panels.compute.tabBackground") : t("panels.compute.tabHpc");
  return active ? `${name} · ${t("panels.hpc.running", { n: active })}` : name;
}

function stateLabel(state: HpcJobState): string {
  return tEnum("enums.hpcJobState", state);
}

function rowStatusText(job: HpcJobItem): string {
  if (job.state === "pending") {
    return t("panels.compute.detail.queueWaiting");
  }
  return stateLabel(job.state);
}

function rowAriaLabel(job: HpcJobItem): string {
  return `${jobDisplayName(job)} · ${rowStatusText(job)}`;
}

function openDetail(job: HpcJobItem) {
  selectedJobKey.value = jobKey(job);
  selectedSnapshot.value = job;
  detailOpen.value = true;
}

function closeDetail() {
  detailOpen.value = false;
}

function onOpenFile(path: string) {
  detailOpen.value = false;
  emit("open-file", path);
}

function onJobUpdated(updated: HpcJobItem) {
  selectedSnapshot.value = updated;
  emit("refresh");
}
</script>

<style scoped>
.workspace-card {
  border-bottom: 1px solid var(--atlas-border);
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: transparent;
  padding: 0.85rem;
}

header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 0.5rem;
  font-weight: 600;
  flex: none;
}

.panel-title {
  font-size: 0.9rem;
  color: var(--atlas-fg);
}

.panel-hint {
  color: var(--atlas-fg-subtle);
  font-size: 0.78rem;
  font-weight: 500;
}

.compute-bar {
  flex: none;
  width: 100%;
  padding: 0 0 8px;
}

.atlas-pill-switch > button.busy {
  color: var(--blue);
}

.tab-spin {
  display: block;
  flex: none;
  width: 11px;
  height: 11px;
  border: 1.5px solid color-mix(in srgb, currentColor 26%, transparent);
  border-top-color: currentColor;
  border-radius: 50%;
  animation: job-spin 0.8s linear infinite;
}

.tab-count {
  font-size: 11px;
  font-weight: 600;
  color: currentColor;
  opacity: 0.85;
}

.list-skeleton {
  padding: 6px 2px;
}

.error {
  color: var(--atlas-danger);
  font-size: 0.84rem;
}

/* Clean single-line borderless list: name on left, status on right */
.job-list {
  list-style: none;
  padding: 0;
  margin: 0;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.job-item {
  flex: none;
}

.job-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-width: 0;
  min-height: 36px;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--r-sm, 8px);
  background: transparent;
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  transition:
    background var(--dur-1, 110ms) var(--ease, ease),
    transform var(--dur-1, 110ms) var(--ease, ease);
}

.job-row:hover,
.job-item.is-selected .job-row {
  background: var(--surface-2);
}

.job-row:active {
  transform: scale(0.99);
}

.row-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13.5px;
  font-weight: 530;
  line-height: 1.3;
  color: var(--ink);
}

.row-status {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  font-weight: 540;
  line-height: 1.2;
  color: var(--muted);
  white-space: nowrap;
}

.row-status[data-state="pending"],
.row-status[data-state="cancelled"] {
  color: var(--muted);
  font-weight: 540;
}

:global([data-theme="dark"]) .row-status[data-state="pending"],
:global([data-theme="dark"]) .row-status[data-state="cancelled"] {
  color: color-mix(in srgb, var(--ink-2) 78%, var(--muted));
}

.row-status[data-state="running"] {
  color: var(--blue);
  font-weight: 560;
}

.row-status[data-state="completed"] {
  color: var(--ok);
}

.row-status[data-state="failed"],
.row-status[data-state="timeout"] {
  color: var(--err);
}

.status-spin {
  display: block;
  flex: none;
  width: 11px;
  height: 11px;
  border: 1.5px solid color-mix(in srgb, currentColor 26%, transparent);
  border-top-color: currentColor;
  border-radius: 50%;
  animation: job-spin 0.8s linear infinite;
}

.tabular {
  font-variant-numeric: tabular-nums;
}

@keyframes job-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .tab-spin,
  .status-spin {
    animation: none;
  }
  .job-row {
    transition: none;
  }
}
</style>
