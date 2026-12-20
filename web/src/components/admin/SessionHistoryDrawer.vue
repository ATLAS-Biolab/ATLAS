<template>
  <div v-if="modelValue" class="drawer-overlay" @click.self="handleClose">
    <div class="drawer-panel" role="dialog" aria-modal="true">
      <header class="drawer-header">
        <div class="header-top">
          <div v-if="hasNavRow" class="header-nav">
            <button
              v-if="effectiveParentId"
              type="button"
              class="back-btn"
              @click="emit('nav-back')"
            >
              <AtlasIcon name="i-arrow-left" size="xs" />
              {{ t("admin.drawer.backToParent") }}
            </button>
            <template v-if="sessionInfo?.parent_session_id">
              <span v-if="effectiveParentId" class="sep" aria-hidden="true">·</span>
              <span class="nav-note">{{ t("admin.drawer.subSession") }}</span>
            </template>
            <template v-if="sessionInfo?.activity">
              <span v-if="effectiveParentId || sessionInfo?.parent_session_id" class="sep" aria-hidden="true">·</span>
              <span class="status-inline" :data-tone="activityTone(sessionInfo.activity)">
                <span class="state-dot" :data-tone="activityTone(sessionInfo.activity)" />
                {{ statusText }}
              </span>
            </template>
            <button
              v-for="(rev, idx) in reviews"
              :key="rev.id"
              type="button"
              class="review-btn"
              :title="`${rev.title || rev.id} · ${activityLabel(rev.activity)}`"
              @click="emit('open-session', rev.id)"
            >
              <span class="state-dot" :data-tone="activityTone(rev.activity)" />
              {{ t("admin.drawer.reviewSession") }} #{{ idx + 1 }}
            </button>
          </div>
          <div v-else class="title-inline">
            <h2 class="session-title" :title="displayTitle">{{ displayTitle }}</h2>
            <span
              v-if="sessionInfo?.activity"
              class="status-inline"
              :data-tone="activityTone(sessionInfo.activity)"
            >
              <span class="state-dot" :data-tone="activityTone(sessionInfo.activity)" />
              {{ statusText }}
            </span>
          </div>

          <div class="header-right">
            <button
              type="button"
              class="icon-btn"
              :title="t('admin.monitoring.refresh')"
              :aria-label="t('admin.monitoring.refresh')"
              :disabled="loading || refreshing"
              @click="emit('refresh')"
            >
              <AtlasIcon name="i-refresh" size="sm" />
            </button>
            <button
              type="button"
              class="icon-btn"
              :aria-label="t('common.close')"
              @click="handleClose"
            >
              <AtlasIcon name="i-x" size="sm" />
            </button>
          </div>
        </div>

        <h2 v-if="hasNavRow" class="session-title session-title--sub" :title="displayTitle">
          {{ displayTitle }}
        </h2>

        <div class="session-meta">
          <template v-for="(item, idx) in metaItems" :key="item.key">
            <span v-if="idx > 0" class="sep" aria-hidden="true">·</span>
            <span :title="item.title">{{ item.text }}</span>
          </template>
          <template v-if="resolvedSessionId">
            <span v-if="metaItems.length" class="sep" aria-hidden="true">·</span>
            <button
              type="button"
              class="copy-id-btn"
              :title="copied ? t('common.copied') : t('common.copy')"
              @click="copySessionId"
            >
              <span class="mono">{{ resolvedSessionId }}</span>
              <AtlasIcon :name="copied ? 'i-check' : 'i-copy'" size="xs" />
            </button>
          </template>
        </div>
      </header>

      <div class="drawer-body">
        <div v-if="loading && !messages.length" class="state-block muted">
          {{ t("common.loading") }}
        </div>
        <div v-else-if="error && !messages.length" class="state-block err">{{ error }}</div>
        <div v-else-if="messages.length === 0" class="state-block muted">
          {{ t("admin.drawer.noMessages") }}
        </div>

        <template v-else>
          <div v-if="error" class="refresh-banner">
            <span>{{ error }}</span>
            <button type="button" class="retry-btn" @click="emit('refresh')">
              {{ t("common.retry") }}
            </button>
          </div>
          <SessionThreadView
            :messages="messages"
            :runs="runs"
            :subagent-runs="subagentRuns"
            :details-by-id="detailsById"
            :has-more="hasMore"
            :loading-more="loadingMore"
            :load-more-error="loadMoreError"
            :session-id="resolvedSessionId"
            :parent-session-id="effectiveParentId"
            @open-session="(id) => emit('open-session', id)"
            @nav-back="emit('nav-back')"
            @load-earlier="emit('load-earlier')"
            @load-detail="(msg, force) => emit('load-detail', msg, force)"
          />
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type {
  AdminMessageDetailState,
  AdminMessageRow,
  AdminReviewRow,
  AdminRunRow,
  AdminSessionUsage,
  SessionInfo,
} from "@/composables/useAdminMonitoring";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import { formatTokens } from "@/lib/formatNumber";
import { formatDateTime } from "@/lib/formatTime";
import { activityLabel, activityTone, formatUsageBreakdown } from "./sessionHistory";
import SessionThreadView from "./SessionThreadView.vue";

const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    messages: AdminMessageRow[];
    runs?: AdminRunRow[];
    subagentRuns?: AdminRunRow[];
    runCount?: number;
    subagentCount?: number;
    reviews?: AdminReviewRow[];
    usage?: AdminSessionUsage | null;
    sessionInfo: SessionInfo | null;
    loading: boolean;
    refreshing?: boolean;
    error: string;
    loadMoreError?: string;
    detailsById?: Record<string, AdminMessageDetailState>;
    sessionId?: string;
    parentSessionId?: string | null;
    hasMore?: boolean;
    loadingMore?: boolean;
  }>(),
  {
    runs: () => [],
    subagentRuns: () => [],
    runCount: 0,
    subagentCount: 0,
    reviews: () => [],
    usage: null,
    refreshing: false,
    loadMoreError: "",
    detailsById: () => ({}),
    sessionId: "",
    parentSessionId: null,
    hasMore: false,
    loadingMore: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [val: boolean];
  close: [];
  "open-session": [sessionId: string];
  "nav-back": [];
  "load-earlier": [];
  "load-detail": [msg: AdminMessageRow, force?: boolean];
  refresh: [];
}>();

const copied = ref(false);
let copyTimer: ReturnType<typeof setTimeout> | null = null;

const resolvedSessionId = computed(() => props.sessionInfo?.id || props.sessionId || "");

const effectiveParentId = computed(
  () => props.parentSessionId || props.sessionInfo?.parent_session_id || null,
);

const hasNavRow = computed(
  () =>
    Boolean(effectiveParentId.value) ||
    Boolean(props.sessionInfo?.parent_session_id) ||
    props.reviews.length > 0,
);

const displayTitle = computed(() => props.sessionInfo?.title || t("admin.monitoring.untitled"));

const statusText = computed(() => {
  const info = props.sessionInfo;
  if (!info?.activity) return "";
  const base = activityLabel(info.activity);
  const phase = info.runtime_state?.querying ? info.runtime_state.phase : "";
  return phase ? `${base} · ${phase}` : base;
});

const metaItems = computed(() => {
  const items: Array<{ key: string; text: string; title?: string }> = [];
  const info = props.sessionInfo;
  if (info?.nickname || info?.username || info?.user_id) {
    items.push({ key: "user", text: adminUserName(info) });
  }
  const model = info?.model_id
    ? info.model_id
    : info?.locked_model_id === "auto"
      ? t("admin.monitoring.modelAuto")
      : info?.locked_model_id || "";
  if (model) items.push({ key: "model", text: model });
  if (props.usage && props.usage.calls > 0) {
    items.push({
      key: "tokens",
      text: t("admin.drawer.metaTokens", { n: formatTokens(props.usage.total_tokens) }),
      title: formatUsageBreakdown(props.usage) || undefined,
    });
  }
  const totalRuns = Math.max(props.runCount, props.runs.length);
  if (totalRuns > 0) {
    const label = totalRuns > props.runs.length ? `${props.runs.length}/${totalRuns}` : totalRuns;
    items.push({ key: "runs", text: t("admin.drawer.metaRuns", { n: label }) });
  }
  if (info?.created_at) {
    items.push({ key: "created", text: formatDateTime(info.created_at) || info.created_at });
  }
  return items;
});

watch(
  () => props.sessionId,
  () => {
    copied.value = false;
  },
);

async function copySessionId() {
  if (!resolvedSessionId.value || !navigator.clipboard?.writeText) return;
  try {
    await navigator.clipboard.writeText(resolvedSessionId.value);
    copied.value = true;
    if (copyTimer) clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      copied.value = false;
    }, 1500);
  } catch {
    // Clipboard unavailable.
  }
}

function handleClose() {
  emit("update:modelValue", false);
  emit("close");
}

onUnmounted(() => {
  if (copyTimer) clearTimeout(copyTimer);
});
</script>

<style scoped>
@import "./monitoringBadges.css";

.drawer-overlay {
  position: fixed;
  inset: 0;
  z-index: 2000;
  display: flex;
  justify-content: flex-end;
  background: var(--atlas-overlay, rgba(15, 18, 28, 0.36));
  backdrop-filter: blur(2px);
}

.drawer-panel {
  width: min(94vw, 72rem);
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg);
  box-shadow: var(--shadow-lg);
  animation: slide-in 0.2s var(--ease-out, ease);
}

@keyframes slide-in {
  from {
    transform: translateX(100%);
  }
  to {
    transform: translateX(0);
  }
}

.drawer-header {
  flex: none;
  padding: 10px 18px;
  border-bottom: 1px solid var(--line);
}

.header-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 26px;
}

.header-nav,
.title-inline {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.title-inline {
  flex-wrap: nowrap;
  gap: 12px;
}

.back-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  margin-left: -8px;
  padding: 0 10px 0 8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
}

.back-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.nav-note {
  font-size: 12.5px;
  color: var(--muted);
}

.review-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg);
  color: var(--ink-2);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.review-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.session-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.015em;
  color: var(--ink);
  line-height: 1.4;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-title--sub {
  margin-top: 4px;
}

.session-meta {
  margin-top: 2px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}

.sep {
  color: var(--muted-2);
  user-select: none;
}

.copy-id-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  padding: 1px 4px;
  margin: -1px -4px;
  border-radius: var(--r-xs, 5px);
  color: var(--muted-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.copy-id-btn:hover {
  background: var(--surface-2);
  color: var(--ink-2);
}

.mono {
  font-family: var(--mono), ui-monospace, monospace;
}

.header-right {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin-right: -6px;
}

.icon-btn {
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
}

.icon-btn:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.icon-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

.drawer-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.refresh-banner {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 24px;
  font-size: 12.5px;
  color: var(--err);
  background: var(--err-soft);
  border-bottom: 1px solid var(--line);
}

.retry-btn {
  border: 1px solid currentColor;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 12px;
  padding: 2px 10px;
  border-radius: 999px;
  cursor: pointer;
}

.state-block {
  padding: 48px 24px;
  text-align: center;
  font-size: 13.5px;
}

.muted {
  color: var(--muted);
}

.err {
  color: var(--err);
}

@media (max-width: 860px) {
  .drawer-panel {
    width: 100%;
  }
  .drawer-header {
    padding: 10px 14px;
  }
}
</style>
