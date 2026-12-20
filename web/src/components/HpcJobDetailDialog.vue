<template>
  <BaseDialog
    class="hpc-job-dialog"
    :class="[activeJob ? `is-state-${activeJob.state}` : '']"
    :open="open"
    :title="displayTitle"
    :status="stateText"
    :status-tone="dialogStatusTone"
    size="lg"
    fill
    :z-index="1120"
    @close="$emit('close')"
  >
    <template #header-extra>
      <div v-if="activeJob" class="hdr-actions">
        <button
          type="button"
          class="hdr-icon-btn"
          :disabled="refreshing || !effectiveSessionId"
          :title="t('panels.compute.detail.refresh')"
          :aria-label="t('panels.compute.detail.refresh')"
          @click="refreshAll()"
        >
          <AtlasIcon name="i-refresh" size="sm" :class="{ 'is-spinning': refreshing }" />
        </button>
        <button
          v-if="isActive"
          type="button"
          class="hdr-stop-btn"
          :disabled="cancelling || !effectiveSessionId"
          @click="handleCancel"
        >
          {{ cancelling ? t("panels.compute.detail.stopping") : t("panels.compute.detail.stop") }}
        </button>
      </div>
    </template>

    <div v-if="activeJob" class="job-sheet">
      <!-- Segmented navigation: full-width capsule switch separating Overview, Log, and Files -->
      <div class="sheet-nav">
        <AtlasPillSwitch
          class="atlas-pill-switch--fill"
          :count="3"
          :index="activeTabIndex"
          :label="displayTitle"
        >
          <button
            type="button"
            :class="{ active: activeTab === 'overview' }"
            @click="activeTab = 'overview'"
          >
            {{ t("panels.compute.detail.tabOverview") }}
          </button>
          <button
            type="button"
            :class="{ active: activeTab === 'log' }"
            @click="activeTab = 'log'"
          >
            <i v-if="isActive && logSource === 'live'" class="live-dot" aria-hidden="true" />
            <span>{{ t("panels.compute.detail.tabLog") }}</span>
          </button>
          <button
            type="button"
            :class="{ active: activeTab === 'files' }"
            @click="activeTab = 'files'"
          >
            <span>{{ t("panels.compute.detail.tabFiles") }}</span>
            <span v-if="filesList.length" class="nav-count tabular">{{ filesList.length }}</span>
          </button>
        </AtlasPillSwitch>
      </div>

      <!-- TAB 1: OVERVIEW (status/queue + metadata + command/parameters only) -->
      <div v-if="activeTab === 'overview'" class="sheet-pane">
        <section v-if="activeJob.state === 'pending'" class="queue-card">
          <span class="queue-label">
            {{ t("panels.compute.detail.queueLabel") }}
          </span>
          <span v-if="queuePos !== null" class="queue-value tabular">
            <span v-if="queueRankParts[0]" class="queue-affix">{{ queueRankParts[0] }}</span>
            <strong class="queue-num">{{ queuePos }}</strong>
            <span v-if="queueRankParts[1]" class="queue-affix">{{ queueRankParts[1] }}</span>
          </span>
          <span v-else class="queue-waiting">
            {{ t("panels.compute.detail.queueWaiting") }}
          </span>
        </section>

        <section v-else-if="showErrorWell" class="soft-well">
          <div class="err-line">
            <span class="err-label">{{ stateText }}</span>
            <span v-if="activeJob.message" class="err-msg mono">{{ activeJob.message }}</span>
          </div>
        </section>

        <section v-else-if="showNoticeWell" class="soft-well">
          <p class="notice-msg">{{ activeJob.message }}</p>
        </section>

        <!-- Clean open hairline metadata rows -->
        <dl class="kv-list">
          <div class="kv-row">
            <dt>{{ t("panels.compute.detail.jobId") }}</dt>
            <dd>
              <span class="mono truncate" :title="activeJob.job_id">{{ activeJob.job_id }}</span>
            </dd>
          </div>
          <div class="kv-row">
            <dt>{{ t("panels.compute.detail.timing") }}</dt>
            <dd class="mono tabular kv-timing">
              <strong class="kv-duration">{{ durationDisplay }}</strong>
              <span v-if="submittedClock" class="kv-dim">{{ submittedClock }}</span>
            </dd>
          </div>
          <div class="kv-row">
            <dt>{{ t("panels.compute.detail.outputDir") }}</dt>
            <dd>
              <button
                v-if="outputDirClickable"
                type="button"
                class="path-btn mono"
                :title="activeJob.output_dir"
                @click="openAndClose(activeJob.output_dir!)"
              >
                <span class="truncate">{{ activeJob.output_dir }}</span>
              </button>
              <span
                v-else-if="activeJob.output_dir"
                class="mono truncate"
                :title="activeJob.output_dir"
              >
                {{ activeJob.output_dir }}
              </span>
              <span v-else class="kv-dim">{{ t("panels.compute.hover.empty") }}</span>
            </dd>
          </div>
        </dl>

        <!-- Command block (CLI mode) -->
        <section v-if="isCommand" class="sheet-block">
          <header class="block-head">
            <span class="block-label">{{ t("panels.compute.detail.command") }}</span>
            <button
              v-if="commandText"
              type="button"
              class="text-action"
              @click="copyText('cmd', commandText)"
            >
              <AtlasIcon :name="copiedKey === 'cmd' ? 'i-check' : 'i-copy'" size="sm" />
              <span>{{
                copiedKey === "cmd"
                  ? t("panels.compute.detail.copied")
                  : t("panels.compute.detail.copy")
              }}</span>
            </button>
          </header>
          <pre class="code-well mono"><code>{{ commandText }}</code></pre>

          <dl v-if="inputFiles.length" class="kv-list kv-list--compact">
            <div v-for="entry in inputFiles" :key="entry.alias + entry.path" class="kv-row">
              <dt class="mono" :title="entry.alias">{{ entry.alias }}</dt>
              <dd>
                <button
                  v-if="entry.clickable"
                  type="button"
                  class="path-btn mono"
                  :title="entry.path"
                  @click="openAndClose(entry.path)"
                >
                  <span class="truncate">{{ entry.path }}</span>
                </button>
                <span v-else class="mono kv-dim truncate" :title="entry.path">{{ entry.path }}</span>
              </dd>
            </div>
          </dl>
        </section>

        <!-- Parameters (Form mode or extra inputs) -->
        <section v-if="!isCommand || extraParams.length" class="sheet-block">
          <header class="block-head">
            <span class="block-label">{{ t("panels.compute.detail.parameters") }}</span>
          </header>
          <dl v-if="extraParams.length" class="kv-list kv-list--compact">
            <div
              v-for="param in extraParams"
              :key="param.key"
              class="kv-row"
              :class="{
                'kv-row--block': param.kind === 'block',
                'kv-row--paths': param.kind === 'paths',
              }"
            >
              <dt class="mono" :title="param.key">{{ param.key }}</dt>
              <dd v-if="param.kind === 'path'">
                <button
                  type="button"
                  class="path-btn mono"
                  :title="param.value"
                  @click="openAndClose(param.value)"
                >
                  <span class="truncate">{{ param.value }}</span>
                </button>
              </dd>
              <dd v-else-if="param.kind === 'paths'" class="kv-path-stack">
                <button
                  v-for="itemPath in param.paths"
                  :key="itemPath"
                  type="button"
                  class="path-btn mono"
                  :title="itemPath"
                  @click="openAndClose(itemPath)"
                >
                  <span class="truncate">{{ itemPath }}</span>
                </button>
              </dd>
              <dd v-else-if="param.kind === 'block'" class="kv-block-dd">
                <pre class="code-well code-well--param mono">{{ param.value }}</pre>
              </dd>
              <dd v-else>
                <span class="mono kv-scalar" :title="param.value">{{ param.value }}</span>
              </dd>
            </div>
          </dl>
          <p v-else class="quiet-empty">{{ t("panels.compute.detail.noParameters") }}</p>
        </section>
      </div>

      <!-- TAB 2: LIVE LOG -->
      <div v-else-if="activeTab === 'log'" class="sheet-pane sheet-pane--log">
        <div v-if="logLoading && !logContent" class="well-skeleton">
          <SkeletonLoader :lines="6" />
        </div>
        <pre
          v-else-if="logContent"
          ref="logViewportRef"
          class="code-well code-well--full mono"
          @scroll="onLogScroll"
        >{{ logContent }}</pre>
        <p v-else class="quiet-empty quiet-empty--tall">
          {{
            activeJob.state === "pending"
              ? t("panels.compute.detail.logPending")
              : t("panels.compute.detail.logEmpty")
          }}
        </p>

        <div v-if="previewableLogPath || logContent" class="log-foot">
          <button
            v-if="previewableLogPath"
            type="button"
            class="path-btn mono"
            :title="previewableLogPath"
            @click="openAndClose(previewableLogPath)"
          >
            <span class="truncate">{{ previewableLogPath }}</span>
          </button>
          <span v-else />
          <button
            v-if="logContent"
            type="button"
            class="micro-btn"
            :title="copiedKey === 'log' ? t('panels.compute.detail.copied') : t('panels.compute.detail.copy')"
            :aria-label="copiedKey === 'log' ? t('panels.compute.detail.copied') : t('panels.compute.detail.copy')"
            @click="copyText('log', logContent)"
          >
            <AtlasIcon :name="copiedKey === 'log' ? 'i-check' : 'i-copy'" size="sm" />
          </button>
        </div>
      </div>

      <!-- TAB 3: OUTPUT FILES -->
      <div v-else class="sheet-pane">
        <div v-if="filesLoading && !filesList.length" class="well-skeleton">
          <SkeletonLoader :lines="5" />
        </div>
        <p v-else-if="!filesList.length && filesRemote" class="quiet-empty quiet-empty--tall">
          {{
            t("panels.compute.detail.filesRemoteHint", {
              host: filesRemoteHost || activeJob.service || "ssh",
            })
          }}
          <span v-if="activeJob.output_dir" class="mono"> ({{ activeJob.output_dir }})</span>
        </p>
        <p v-else-if="!filesList.length" class="quiet-empty quiet-empty--tall">
          {{
            isActive
              ? t("panels.compute.detail.filesPending")
              : t("panels.compute.detail.filesEmpty")
          }}
        </p>
        <div v-else class="files-wrap">
          <ul class="file-list">
            <li v-for="file in splitFiles.primary" :key="file.path">
              <button
                type="button"
                class="file-row"
                :title="file.path"
                @click="openAndClose(file.path)"
              >
                <FileTypeGlyph :filename="file.name" compact />
                <span class="file-name truncate">{{ file.name }}</span>
                <span v-if="fileParentDir(file.rel_path)" class="file-dir mono truncate">
                  {{ fileParentDir(file.rel_path) }}
                </span>
                <span class="file-right">
                  <span v-if="file.ext === '.url'" class="file-note">
                    {{ t("panels.compute.detail.tosLink") }}
                  </span>
                  <span class="file-size mono tabular">{{ formatByteSize(file.size) }}</span>
                </span>
              </button>
            </li>
          </ul>

          <div v-if="splitFiles.secondary.length" class="secondary-block">
            <button
              type="button"
              class="secondary-toggle"
              :aria-expanded="showSecondary"
              @click="showSecondary = !showSecondary"
            >
              <AtlasIcon
                name="i-chevron-r"
                size="sm"
                class="toggle-chev"
                :class="{ 'is-open': showSecondary }"
              />
              <span>{{
                t("panels.compute.detail.secondaryFiles", { n: splitFiles.secondary.length })
              }}</span>
            </button>
            <ul v-if="showSecondary" class="file-list file-list--secondary">
              <li v-for="file in splitFiles.secondary" :key="file.path">
                <button
                  type="button"
                  class="file-row"
                  :title="file.path"
                  @click="openAndClose(file.path)"
                >
                  <FileTypeGlyph :filename="file.name" compact />
                  <span class="file-name truncate">{{ file.name }}</span>
                  <span v-if="fileParentDir(file.rel_path)" class="file-dir mono truncate">
                    {{ fileParentDir(file.rel_path) }}
                  </span>
                  <span class="file-right">
                    <span class="file-size mono tabular">{{ formatByteSize(file.size) }}</span>
                  </span>
                </button>
              </li>
            </ul>
          </div>

          <p v-if="filesTruncated" class="files-note">
            {{ t("panels.compute.detail.filesTruncated", { n: filesList.length }) }}
          </p>
        </div>
      </div>

      <p v-if="actionError" class="action-error">{{ actionError }}</p>
    </div>
  </BaseDialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import {
  HPC_JOB_POLL_MS,
  cancelHpcJob,
  fetchHpcJobDetail,
  fetchHpcJobFiles,
  fetchHpcJobLog,
  isActiveHpcJob,
  type HpcJobFileEntry,
  type HpcJobItem,
} from "@/composables/useHpcJobs";
import { t, tEnum } from "@/i18n";
import { formatElapsed, formatRunDuration, formatShortDateTime } from "@/lib/formatTime";
import {
  extractInputFileMappings,
  extractJobCommand,
  fileParentDir,
  formatByteSize,
  isCommandModeJob,
  isWorkspaceVirtualPath,
  jobDurationMs,
  jobFormParameters,
  jobQueuePosition,
  splitOutputFiles,
} from "@/lib/hpcJobMeta";
import { jobDisplayName } from "@/lib/jobHover";

const props = defineProps<{
  open: boolean;
  job: HpcJobItem | null;
  sessionId?: string | null;
  projectId?: string | null;
}>();

const emit = defineEmits<{
  close: [];
  "open-file": [path: string];
  updated: [job: HpcJobItem];
}>();

type DetailTab = "overview" | "log" | "files";
const TABS: DetailTab[] = ["overview", "log", "files"];

const activeTab = ref<DetailTab>("overview");
const liveJob = ref<HpcJobItem | null>(null);
const refreshing = ref(false);
const cancelling = ref(false);
const actionError = ref("");

const logContent = ref("");
const logPath = ref("");
const logSource = ref<"live" | "disk" | "empty">("empty");
const logLoading = ref(false);
const logViewportRef = ref<HTMLElement | null>(null);
const stickToBottom = ref(true);

const filesList = ref<HpcJobFileEntry[]>([]);
const filesTruncated = ref(false);
const filesRemote = ref(false);
const filesRemoteHost = ref("");
const filesLoading = ref(false);
const showSecondary = ref(false);

const copiedKey = ref<string | null>(null);
const nowTick = ref(Date.now());

let copyTimer: ReturnType<typeof setTimeout> | null = null;
let pollTimer: ReturnType<typeof setInterval> | null = null;
let clockTimer: ReturnType<typeof setInterval> | null = null;
let fetchSeq = 0;

const activeTabIndex = computed(() => Math.max(0, TABS.indexOf(activeTab.value)));

const activeJob = computed<HpcJobItem | null>(() => {
  if (!props.job) return null;
  if (liveJob.value && liveJob.value.job_id === props.job.job_id) {
    return liveJob.value;
  }
  return props.job;
});

const effectiveSessionId = computed(
  () => (props.sessionId || activeJob.value?.session_id || "").trim(),
);

const displayTitle = computed(() =>
  activeJob.value ? jobDisplayName(activeJob.value) : t("panels.compute.title"),
);

const isActive = computed(() => Boolean(activeJob.value && isActiveHpcJob(activeJob.value)));
const isCommand = computed(() => isCommandModeJob(activeJob.value));
const commandText = computed(() => extractJobCommand(activeJob.value));
const inputFiles = computed(() => extractInputFileMappings(activeJob.value));
const extraParams = computed(() => jobFormParameters(activeJob.value));

const stateText = computed(() =>
  activeJob.value ? tEnum("enums.hpcJobState", activeJob.value.state) : "",
);

const dialogStatusTone = computed<"default" | "accent" | "danger">(() => {
  const st = activeJob.value?.state;
  if (st === "running") return "accent";
  if (st === "failed" || st === "timeout") return "danger";
  return "default";
});

const RANK_TOKEN = "__POS__";
const queuePos = computed(() => jobQueuePosition(activeJob.value?.queue));
const queueRankParts = computed<[string, string]>(() => {
  const [before = "", after = ""] = t("panels.compute.detail.queueRankValue", {
    pos: RANK_TOKEN,
  }).split(RANK_TOKEN);
  return [before.trimEnd(), after.trimStart()];
});

const showErrorWell = computed(() => {
  const job = activeJob.value;
  if (!job) return false;
  return job.state === "failed" || job.state === "timeout";
});

const BOILERPLATE_CANCEL_MESSAGES = new Set([
  "cancelled",
  "canceled",
  "cancelled by user",
  "cancelled by client",
]);

const showNoticeWell = computed(() => {
  const job = activeJob.value;
  if (!job || showErrorWell.value || job.state === "pending") return false;
  const msg = (job.message || "").trim();
  if (!msg) return false;
  if (job.state === "cancelled" && BOILERPLATE_CANCEL_MESSAGES.has(msg.toLowerCase())) {
    return false;
  }
  return true;
});

const durationDisplay = computed(() => {
  const job = activeJob.value;
  if (!job) return t("panels.compute.hover.empty");
  const ms = jobDurationMs(job, nowTick.value);
  if (ms === null) return t("panels.compute.hover.empty");
  if (isActiveHpcJob(job)) return formatElapsed(Math.floor(ms / 1000));
  return formatRunDuration(ms) || "<1s";
});

const submittedClock = computed(() =>
  activeJob.value?.submitted_at ? formatShortDateTime(activeJob.value.submitted_at) : "",
);

const outputDirClickable = computed(() =>
  Boolean(activeJob.value?.output_dir && isWorkspaceVirtualPath(activeJob.value.output_dir)),
);

const previewableLogPath = computed(() => {
  if (logPath.value) return logPath.value;
  const candidate = (activeJob.value?.log_path || "").trim();
  if (
    candidate &&
    candidate.endsWith("/job.log") &&
    isWorkspaceVirtualPath(candidate) &&
    filesList.value.some((f) => f.path === candidate)
  ) {
    return candidate;
  }
  return "";
});

const splitFiles = computed(() => splitOutputFiles(filesList.value));

function onLogScroll() {
  const el = logViewportRef.value;
  if (!el) return;
  stickToBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 28;
}

function scrollLogBottom() {
  if (!stickToBottom.value) return;
  void nextTick(() => {
    const el = logViewportRef.value;
    if (el) el.scrollTop = el.scrollHeight;
  });
}

async function copyText(key: string, text: string) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    copiedKey.value = key;
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      copiedKey.value = null;
    }, 1500);
  } catch {
    // clipboard unavailable
  }
}

function openAndClose(path: string) {
  if (!path) return;
  emit("open-file", path);
  emit("close");
}

async function loadLog(seq = fetchSeq) {
  const job = activeJob.value;
  const sid = effectiveSessionId.value;
  if (!job || !sid) return;
  logLoading.value = true;
  try {
    const res = await fetchHpcJobLog(sid, job.job_id, {
      projectId: props.projectId,
    });
    if (seq !== fetchSeq) return;
    logContent.value = res.log;
    logPath.value = res.log_path;
    logSource.value = res.source;
    scrollLogBottom();
  } catch {
    // keep previous log visible on transient error
  } finally {
    if (seq === fetchSeq) logLoading.value = false;
  }
}

async function loadFiles(seq = fetchSeq) {
  const job = activeJob.value;
  const sid = effectiveSessionId.value;
  if (!job || !sid) return;
  filesLoading.value = true;
  try {
    const res = await fetchHpcJobFiles(sid, job.job_id, {
      projectId: props.projectId,
    });
    if (seq !== fetchSeq) return;
    filesList.value = res.files;
    filesTruncated.value = res.truncated;
    filesRemote.value = Boolean(res.remote);
    filesRemoteHost.value = res.remote_host || "";
  } catch {
    // keep file list stable
  } finally {
    if (seq === fetchSeq) filesLoading.value = false;
  }
}

async function refreshAll(opts?: { silent?: boolean }) {
  const job = activeJob.value;
  const sid = effectiveSessionId.value;
  if (!job || !sid) return;
  const seq = ++fetchSeq;
  if (!opts?.silent) {
    refreshing.value = true;
    actionError.value = "";
  }
  try {
    const [detail] = await Promise.all([
      fetchHpcJobDetail(sid, job.job_id).catch(() => null),
      loadLog(seq),
      loadFiles(seq),
    ]);
    if (seq !== fetchSeq) return;
    if (detail) {
      const prev = liveJob.value ?? job;
      const changed =
        !opts?.silent ||
        detail.state !== prev.state ||
        detail.message !== prev.message ||
        detail.queue?.position !== prev.queue?.position;
      liveJob.value = detail;
      if (changed) {
        emit("updated", detail);
      }
    }
  } finally {
    if (seq === fetchSeq) refreshing.value = false;
  }
}

async function handleCancel() {
  const job = activeJob.value;
  const sid = effectiveSessionId.value;
  if (!job || !sid || cancelling.value) return;
  cancelling.value = true;
  actionError.value = "";
  try {
    const res = await cancelHpcJob(sid, job.job_id);
    if (res.item) {
      liveJob.value = res.item;
      emit("updated", res.item);
    }
    void loadLog();
  } catch (exc) {
    actionError.value = exc instanceof Error ? exc.message : t("common.error.loadHpcJobs");
  } finally {
    cancelling.value = false;
  }
}

function stopTimers() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  if (clockTimer) {
    clearInterval(clockTimer);
    clockTimer = null;
  }
}

function syncTimers() {
  stopTimers();
  if (!props.open || !activeJob.value || !isActiveHpcJob(activeJob.value)) return;
  nowTick.value = Date.now();
  clockTimer = setInterval(() => {
    nowTick.value = Date.now();
  }, 1000);
  if (effectiveSessionId.value) {
    pollTimer = setInterval(() => {
      void refreshAll({ silent: true });
    }, HPC_JOB_POLL_MS);
  }
}

function resetState() {
  fetchSeq += 1;
  activeTab.value = "overview";
  liveJob.value = props.job ? { ...props.job } : null;
  logContent.value = "";
  logPath.value = "";
  logSource.value = "empty";
  filesList.value = [];
  filesTruncated.value = false;
  showSecondary.value = false;
  stickToBottom.value = true;
  actionError.value = "";
  copiedKey.value = null;
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && props.open) {
    emit("close");
  }
}

watch(
  () => [props.open, props.job?.job_id] as const,
  ([isOpen, jobId], prev) => {
    if (!isOpen || !jobId) {
      stopTimers();
      window.removeEventListener("keydown", onKeydown);
      return;
    }
    window.addEventListener("keydown", onKeydown);
    const changed = !prev || !prev[0] || prev[1] !== jobId;
    if (changed) {
      resetState();
      if (effectiveSessionId.value) {
        void refreshAll();
      }
    }
    syncTimers();
  },
  { immediate: true },
);

watch(
  () => props.job,
  (next) => {
    if (!props.open || !next) return;
    if (!liveJob.value || liveJob.value.job_id !== next.job_id) {
      liveJob.value = { ...next };
    } else if (next.updated_at >= liveJob.value.updated_at) {
      liveJob.value = { ...liveJob.value, ...next };
    }
    syncTimers();
  },
);

watch(activeTab, (tab) => {
  if (tab === "log") scrollLogBottom();
});

watch(isActive, () => {
  syncTimers();
});

onUnmounted(() => {
  stopTimers();
  if (copyTimer) clearTimeout(copyTimer);
  window.removeEventListener("keydown", onKeydown);
});
</script>

<style scoped>
/* Fixed HeroUI / ATLAS modal shell size so tab switches never jump */
.hpc-job-dialog :deep(.dialog) {
  width: min(100%, 42rem);
  height: min(82vh, 36.5rem);
  padding: 22px 24px;
  border-radius: 20px;
}

.hpc-job-dialog :deep(.dialog-body) {
  overflow: hidden;
}

.hpc-job-dialog :deep(.dialog-header) {
  align-items: center;
  min-height: 28px;
  margin-bottom: 14px;
}

.hpc-job-dialog :deep(.title-row) {
  min-height: 28px;
}

.hpc-job-dialog :deep(.title-block h3) {
  font-size: 16px;
  font-weight: 620;
  line-height: 1.25;
  letter-spacing: var(--track-tight);
}

.hpc-job-dialog :deep(.dialog-status) {
  line-height: 1;
}

/* Semantic accent colors on status label (blue running, readable grey queued, green ok, red err) */
.hpc-job-dialog.is-state-completed :deep(.dialog-status) {
  color: var(--ok);
}

.hpc-job-dialog.is-state-running :deep(.dialog-status) {
  color: var(--blue);
}

.hpc-job-dialog.is-state-pending :deep(.dialog-status),
.hpc-job-dialog.is-state-cancelled :deep(.dialog-status) {
  color: var(--muted);
}

:global([data-theme="dark"]) .hpc-job-dialog.is-state-pending :deep(.dialog-status),
:global([data-theme="dark"]) .hpc-job-dialog.is-state-cancelled :deep(.dialog-status) {
  color: color-mix(in srgb, var(--ink-2) 78%, var(--muted));
}

.hpc-job-dialog.is-state-failed :deep(.dialog-status),
.hpc-job-dialog.is-state-timeout :deep(.dialog-status) {
  color: var(--err);
}

.hdr-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-right: 4px;
}

.hdr-icon-btn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background var(--dur-1) var(--ease), color var(--dur-1) var(--ease), transform var(--dur-1) var(--ease);
}

.hdr-icon-btn:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.hdr-icon-btn:active:not(:disabled) {
  transform: scale(0.95);
}

.hdr-icon-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

.hdr-stop-btn {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12.5px;
  font-weight: 530;
  cursor: pointer;
  transition: background var(--dur-1) var(--ease), color var(--dur-1) var(--ease), transform var(--dur-1) var(--ease);
}

.hdr-stop-btn:hover:not(:disabled) {
  background: var(--surface-3);
  color: var(--err);
}

.hdr-stop-btn:active:not(:disabled) {
  transform: scale(0.97);
}

.hdr-stop-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.job-sheet {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
  overflow: hidden;
}

.sheet-nav {
  flex: none;
  width: 100%;
  display: flex;
  align-items: center;
}

.nav-count {
  font-size: 11px;
  font-weight: 550;
  color: var(--muted);
}

.live-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--blue);
  animation: live-breathe 1.8s ease-in-out infinite;
}

.live-label {
  color: var(--blue);
  font-weight: 530;
}

.sheet-pane {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
  animation: pane-in var(--dur-2) var(--ease-out);
}

@keyframes pane-in {
  from {
    opacity: 0;
    transform: translateY(3px);
  }
}

/* Queue status surface: clean single row, prominent bold rank number, no divider or prose */
.queue-card {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 13px 16px;
  border-radius: 14px;
  background: var(--surface-2);
}

.queue-label {
  font-size: 13.5px;
  color: var(--muted);
}

.queue-value {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
}

.queue-affix {
  font-size: 13.5px;
  font-weight: 520;
  color: var(--ink-2);
}

.queue-num {
  font-size: 24px;
  font-weight: 700;
  line-height: 1;
  letter-spacing: var(--track-tight);
  color: var(--blue);
}

.queue-waiting {
  font-size: 14px;
  font-weight: 560;
  color: var(--muted);
}

:global([data-theme="dark"]) .queue-waiting {
  color: color-mix(in srgb, var(--ink-2) 78%, var(--muted));
}

/* Soft neutral surface (HeroUI v3 — zero loud borders or colored fill boxes) */
.soft-well {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 16px;
  border-radius: 14px;
  background: var(--surface-2);
}

.err-line {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
  font-size: 12.5px;
  line-height: 1.5;
}

.err-label {
  flex: none;
  color: var(--err);
  font-weight: 600;
}

.err-msg {
  min-width: 0;
  color: var(--ink-2);
  overflow-wrap: anywhere;
}

.notice-msg {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--ink-2);
}

/* Open hairline rows (identical rhythm to SettingsDialog) */
.kv-list {
  margin: 0;
  display: flex;
  flex-direction: column;
}

.kv-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 38px;
  padding: 6px 0;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
}

.kv-row:last-child {
  border-bottom: 0;
}

.kv-list--compact .kv-row {
  min-height: 34px;
  padding: 5px 0;
  font-size: 12.5px;
}

.kv-row dt {
  flex: none;
  max-width: 42%;
  margin: 0;
  color: var(--muted);
  font-weight: 450;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kv-row--paths {
  align-items: flex-start;
  padding: 8px 0;
}

.kv-row--block {
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  padding: 8px 0;
}

.kv-row--block dt {
  max-width: 100%;
}

.kv-path-stack {
  flex-direction: column;
  align-items: flex-end !important;
  gap: 4px;
}

.kv-block-dd {
  justify-content: stretch !important;
  text-align: left !important;
}

.kv-scalar {
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.code-well--param {
  width: 100%;
  max-height: 112px;
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-all;
}

.kv-row dd {
  flex: 1;
  margin: 0;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  color: var(--ink);
  text-align: right;
  overflow-wrap: anywhere;
}

.kv-timing {
  gap: 10px;
}

.kv-duration {
  font-weight: 650;
  color: var(--ink);
}

.kv-dim {
  color: var(--muted);
}

.micro-btn {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background var(--dur-1) var(--ease), color var(--dur-1) var(--ease);
}

.micro-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.path-btn {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--blue);
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--dur-1) var(--ease);
}

.path-btn:hover {
  background: transparent;
  color: var(--blue-press);
  text-decoration: underline;
  text-underline-offset: 2px;
}

/* Open sections — no nested card chrome */
.sheet-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.block-label {
  font-size: 12px;
  font-weight: 560;
  color: var(--muted);
}

.text-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 9px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background var(--dur-1) var(--ease), color var(--dur-1) var(--ease), transform var(--dur-1) var(--ease);
}

.text-action:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.text-action:active:not(:disabled) {
  transform: scale(0.97);
}

.text-action:disabled {
  opacity: 0.4;
  cursor: default;
}

/* Soft borderless code / log surfaces matching MarkdownMessage */
.code-well {
  margin: 0;
  padding: 12px 14px;
  border-radius: 14px;
  background: var(--md-code-block-bg, var(--surface-2));
  color: var(--ink-2);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  overflow: auto;
  max-height: 180px;
}

.sheet-pane--log {
  gap: 10px;
}

.code-well--full {
  flex: 1 1 auto;
  min-height: 0;
  max-height: none;
  font-size: 12px;
}

/* Bottom bar below log content: clickable blue log path left, icon-only copy button bottom-right */
.log-foot {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 24px;
}

/* Borderless file rows reusing FileTypeGlyph (matches FilePanel & ArtifactListPanel) */
.files-wrap {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
}

.file-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.file-row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-width: 0;
  padding: 7px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  transition: background var(--dur-1) var(--ease), transform var(--dur-1) var(--ease);
}

.file-row:hover {
  background: var(--surface-2);
}

.file-row:active {
  transform: scale(0.99);
}

.file-name {
  flex: 0 1 auto;
  min-width: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
}

.file-dir {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 11.5px;
  color: var(--muted-2);
}

.file-right {
  flex: none;
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.file-note {
  font-size: 11.5px;
  color: var(--muted);
}

.file-size {
  font-size: 11.5px;
  color: var(--muted);
}

.secondary-block {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--line);
}

.secondary-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.secondary-toggle:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.toggle-chev {
  transition: transform var(--dur-2) var(--ease-out);
}

.toggle-chev.is-open {
  transform: rotate(90deg);
}

.file-list--secondary {
  margin-top: 4px;
}

.files-note {
  margin: 6px 0 0;
  padding: 0 10px;
  font-size: 11.5px;
  color: var(--muted);
}

.well-skeleton {
  padding: 12px 4px;
}

.quiet-empty {
  margin: 0;
  padding: 16px 0;
  font-size: 12.5px;
  color: var(--muted);
  text-align: center;
}

.quiet-empty--tall {
  flex: 1 1 auto;
  display: grid;
  place-items: center;
  padding: 24px 0;
}

.action-error {
  margin: 0;
  font-size: 12.5px;
  color: var(--err);
}

.mono {
  font-family: var(--mono);
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.truncate {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.is-spinning {
  animation: hpc-spin 0.8s linear infinite;
}

@keyframes hpc-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes live-breathe {
  0%,
  100% {
    opacity: 0.9;
  }
  50% {
    opacity: 0.25;
  }
}

@media (prefers-reduced-motion: reduce) {
  .sheet-pane,
  .is-spinning,
  .live-dot {
    animation: none;
  }
  .toggle-chev,
  .file-row,
  .hdr-icon-btn,
  .hdr-stop-btn,
  .text-action,
  .path-btn {
    transition: none;
  }
}
</style>
