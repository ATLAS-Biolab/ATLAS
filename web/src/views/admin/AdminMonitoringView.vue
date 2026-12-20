<template>
  <div class="monitor-view">
    <div class="toolbar">
      <AtlasPillSwitch
        :count="2"
        :index="sessionKind === 'assistant' ? 1 : 0"
        :label="t('admin.monitoring.kindTabsAria')"
      >
        <button
          type="button"
          role="tab"
          :class="{ active: sessionKind === 'chat' }"
          :aria-selected="sessionKind === 'chat'"
          data-testid="kind-chat"
          @click="setKind('chat')"
        >
          {{ t("admin.monitoring.kindChat") }}
        </button>
        <button
          type="button"
          role="tab"
          :class="{ active: sessionKind === 'assistant' }"
          :aria-selected="sessionKind === 'assistant'"
          data-testid="kind-assistant"
          @click="setKind('assistant')"
        >
          {{ t("admin.monitoring.kindAssistant") }}
        </button>
      </AtlasPillSwitch>
      <AtlasSearch
        v-model="searchInput"
        class="monitor-search"
        :placeholder="t('admin.monitoring.searchPlaceholder')"
        @update:model-value="onSearchInput"
      />
      <div class="state-select">
        <AtlasSelect
          size="sm"
          :model-value="stateFilter"
          :options="stateOptions"
          :aria-label="t('admin.monitoring.stateFilterAria')"
          @update:model-value="onStateChange"
        />
      </div>
      <button
        type="button"
        class="refresh-btn"
        :disabled="loading"
        :aria-label="t('admin.monitoring.refresh')"
        @click="refresh"
      >
        <AtlasIcon name="i-refresh" size="xs" />
        {{ t("admin.monitoring.refresh") }}
      </button>
    </div>

    <p v-if="error" class="err">{{ error }}</p>

    <AtlasTable
      fill
      :loading="loading"
      :empty="!sessions.length"
      :empty-text="t('admin.monitoring.empty')"
    >
      <template #head>
        <tr>
          <th class="col-title">{{ t("chat.shell.sessions") }}</th>
          <th class="col-user">{{ t("admin.users.colUsername") }}</th>
          <th class="col-model">{{ t("admin.monitoring.colModel") }}</th>
          <th class="col-status">{{ t("admin.users.colStatus") }}</th>
          <th class="col-duration">{{ t("admin.monitoring.colDuration") }}</th>
          <th class="col-tokens">{{ t("admin.monitoring.colTokens") }}</th>
          <th class="col-count">{{ t("admin.monitoring.colRuns") }}</th>
          <th class="col-date">{{ t("admin.monitoring.colUpdated") }}</th>
        </tr>
      </template>
      <tr
        v-for="row in sessions"
        :key="row.id"
        class="data-row"
        @click="openHistory(row.id)"
      >
        <td class="cell-title">
          <div class="row-title">{{ row.title || t("admin.monitoring.untitled") }}</div>
          <button type="button" class="row-id" @click.stop="openHistory(row.id)">
            <code>{{ row.id }}</code>
          </button>
        </td>
        <td class="cell-user">{{ adminUserName(row) }}</td>
        <td class="cell-model">
          <span v-if="row.model_id" class="model-text">{{ row.model_id }}</span>
          <span v-else-if="row.locked_model_id === 'auto'" class="model-text muted">
            {{ t("admin.monitoring.modelAuto") }}
          </span>
          <span v-else class="muted">—</span>
        </td>
        <td>
          <span
            class="status-inline"
            :data-tone="activityTone(row.activity)"
            :title="row.latest_run?.outcome_reason || undefined"
          >
            <span class="state-dot" :data-tone="activityTone(row.activity)" />
            {{ activityLabel(row.activity) }}
          </span>
        </td>
        <td class="cell-num">{{ durationOf(row) }}</td>
        <td class="cell-num">{{ tokensOf(row) }}</td>
        <td class="cell-num">
          <span>{{ row.run_count ?? 0 }}</span>
          <span v-if="(row.subagent_count ?? 0) > 0" class="sub-badge muted">
            · {{ t("admin.monitoring.subagentCountBadge", { n: row.subagent_count }) }}
          </span>
        </td>
        <td class="cell-date">{{ formatDate(row.updated_at) }}</td>
      </tr>
    </AtlasTable>

    <AtlasPagination
      v-if="!loading"
      v-model:page="page"
      v-model:page-size="size"
      :total="total"
    />

    <SessionHistoryDrawer
      :model-value="drawerVisible"
      :messages="messages"
      :runs="runs"
      :subagent-runs="subagentRuns"
      :run-count="runCount"
      :subagent-count="subagentCount"
      :reviews="reviews"
      :usage="sessionUsage"
      :session-info="sessionInfo"
      :loading="messagesLoading"
      :refreshing="refreshing"
      :error="messagesError"
      :load-more-error="loadMoreError"
      :details-by-id="detailsById"
      :session-id="drawerSessionId"
      :parent-session-id="navStackTop"
      :has-more="hasMore"
      :loading-more="loadingMore"
      @update:model-value="onDrawerVisibleChange"
      @open-session="onOpenSession"
      @nav-back="onNavBack"
      @load-earlier="loadEarlierMessages"
      @load-detail="loadMessageDetail"
      @refresh="onRefreshDrawer"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, ref, watch } from "vue";
import { routeLocationKey, routerKey } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import SessionHistoryDrawer from "@/components/admin/SessionHistoryDrawer.vue";
import {
  activityLabel,
  activityTone,
  formatRunDurationText,
} from "@/components/admin/sessionHistory";
import {
  useAdminMonitoring,
  type AdminSessionRow,
  type MonitoringStateFilter,
} from "@/composables/useAdminMonitoring";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import { formatTokens } from "@/lib/formatNumber";
import { formatDateTime } from "@/lib/formatTime";

const route = inject(routeLocationKey, null);
const router = inject(routerKey, null);

const {
  sessions,
  total,
  loading,
  error,
  searchQuery,
  sessionKind,
  stateFilter,
  currentPage,
  pageSize,
  drawerVisible,
  drawerSessionId,
  messages,
  runs,
  subagentRuns,
  runCount,
  subagentCount,
  reviews,
  sessionUsage,
  sessionInfo,
  messagesLoading,
  refreshing,
  messagesError,
  loadMoreError,
  hasMore,
  loadingMore,
  detailsById,
  fetchSessions,
  openSessionHistory,
  refreshSessionHistory,
  loadEarlierMessages,
  loadMessageDetail,
  closeDrawer,
} = useAdminMonitoring();

const searchInput = ref("");
let debounceTimer: ReturnType<typeof setTimeout> | null = null;

const stateOptions = computed<Array<{ value: MonitoringStateFilter; label: string }>>(() => [
  { value: "", label: t("admin.monitoring.stateAll") },
  { value: "running", label: t("runtime.outcome.running") },
  { value: "done", label: t("runtime.outcome.done") },
  { value: "failed", label: t("runtime.outcome.failed") },
  { value: "interrupted", label: t("runtime.outcome.interrupted") },
  { value: "cancelled", label: t("runtime.outcome.cancelled") },
  { value: "idle", label: t("admin.monitoring.activityIdle") },
]);

/** AtlasPagination 使用 1-based page */
const page = computed({
  get: () => currentPage.value + 1,
  set: (value: number) => {
    const next = Math.max(0, value - 1);
    if (next === currentPage.value) return;
    void fetchSessions(next, searchQuery.value, pageSize.value);
  },
});

const size = computed({
  get: () => pageSize.value,
  set: (value: number) => {
    if (value === pageSize.value) return;
    void fetchSessions(0, searchQuery.value, value);
  },
});

function setKind(kind: "chat" | "assistant") {
  if (sessionKind.value === kind) return;
  sessionKind.value = kind;
  void fetchSessions(0, searchQuery.value, pageSize.value);
}

function onStateChange(value: string) {
  stateFilter.value = value as MonitoringStateFilter;
  void fetchSessions(0, searchQuery.value, pageSize.value);
}

function refresh() {
  void fetchSessions(currentPage.value, searchQuery.value, pageSize.value);
}

function onSearchInput(value?: string) {
  const next = value ?? searchInput.value;
  if (debounceTimer) clearTimeout(debounceTimer);
  if (!next) {
    void fetchSessions(0, "", pageSize.value);
    return;
  }
  debounceTimer = setTimeout(() => {
    void fetchSessions(0, searchInput.value, pageSize.value);
  }, 300);
}

const sessionNavStack = ref<string[]>([]);
const navStackTop = computed(() => {
  const stack = sessionNavStack.value;
  return stack.length > 0 ? stack[stack.length - 1]! : null;
});

function openHistory(sessionId: string) {
  sessionNavStack.value = [];
  void openSessionHistory(sessionId);
}

function onOpenSession(sessionId: string) {
  if (drawerSessionId.value && drawerSessionId.value !== sessionId) {
    sessionNavStack.value.push(drawerSessionId.value);
  }
  void openSessionHistory(sessionId);
}

function onNavBack() {
  const prevId = sessionNavStack.value.pop() || sessionInfo.value?.parent_session_id || "";
  if (prevId) void openSessionHistory(prevId);
}

function onRefreshDrawer() {
  void refreshSessionHistory();
}

function onDrawerVisibleChange(visible: boolean) {
  if (visible) return;
  closeDrawer();
  sessionNavStack.value = [];
  if (route?.query && "session" in route.query && router) {
    const rest = { ...route.query };
    delete rest.session;
    void router.replace({ query: rest });
  }
}

function syncRouteSession(raw: unknown) {
  const target = typeof raw === "string" ? raw.trim() : "";
  if (!target) return;
  if (!drawerVisible.value || drawerSessionId.value !== target) {
    openHistory(target);
  }
}

watch(
  () => route?.query?.session,
  (next) => syncRouteSession(next),
);

function durationOf(row: AdminSessionRow): string {
  return formatRunDurationText(row.latest_run) || "—";
}

function tokensOf(row: AdminSessionRow): string {
  const u = row.usage;
  if (!u || !u.calls) return "—";
  return formatTokens(u.total_tokens);
}

function formatDate(iso: string): string {
  if (!iso) return "—";
  return formatDateTime(iso) || iso;
}

onMounted(() => {
  void fetchSessions();
  syncRouteSession(route?.query?.session);
});

onUnmounted(() => {
  if (debounceTimer) {
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }
});
</script>

<style scoped>
@import "@/components/admin/monitoringBadges.css";

.monitor-view {
  flex: 1;
  min-height: 0;
  max-height: 100%;
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
  overflow: hidden;
}

.toolbar {
  flex: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.toolbar > :deep(.atlas-pill-switch) {
  align-self: center;
}

.toolbar :deep(.monitor-search) {
  flex: 1 1 220px;
  max-width: 20rem;
  height: 32px;
}

.state-select {
  flex: 0 0 auto;
  min-width: 8.5rem;
}

.refresh-btn {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg);
  color: var(--ink-2);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease;
}

.refresh-btn:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.refresh-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.err {
  flex: none;
  margin: 0;
  color: var(--err);
  font-size: 0.875rem;
}

.data-row {
  cursor: pointer;
}

.col-title {
  min-width: 14rem;
}
.col-user {
  min-width: 6rem;
}
.col-model {
  min-width: 8rem;
}
.col-status {
  width: 8.5rem;
}
.col-duration {
  width: 5rem;
}
.col-tokens {
  width: 5.5rem;
}
.col-count {
  width: 6.5rem;
}
.col-date {
  width: 10rem;
}

.row-title {
  font-size: 0.9rem;
  font-weight: 600;
  color: var(--ink);
  max-width: 22rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-id {
  margin-top: 0.15rem;
  border: none;
  background: transparent;
  padding: 0;
  cursor: pointer;
  color: var(--muted);
  font: inherit;
}

.row-id code {
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 0.72rem;
  color: inherit;
}

.row-id:hover {
  color: var(--ink-2);
}

.cell-user {
  font-size: 0.84rem;
  font-weight: 500;
  color: var(--ink-2);
}

.cell-model {
  max-width: 14rem;
}

.model-text {
  font-size: 0.8rem;
  color: var(--ink-2);
  word-break: break-all;
}

.sub-badge {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.cell-num {
  font-size: 0.82rem;
  color: var(--ink-2);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.cell-date {
  font-size: 0.8rem;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.muted {
  color: var(--muted);
}

.monitor-view :deep(.atlas-pagination) {
  flex: none;
  margin-top: auto;
}
</style>
