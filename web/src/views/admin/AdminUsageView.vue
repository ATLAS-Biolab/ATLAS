<template>
  <div class="admin-usage">
    <header class="usage-head">
      <h1>{{ t("admin.routes.usage") }}</h1>
    </header>

    <!-- Toolbar -->
    <div class="toolbar">
      <AtlasPillSwitch
        :count="presets.length"
        :index="presets.findIndex((p) => p.id === activePreset)"
      >
        <button
          v-for="p in presets"
          :key="p.id"
          type="button"
          :class="{ active: activePreset === p.id }"
          @click="activePreset = p.id"
        >
          {{ t(p.labelKey) }}
        </button>
      </AtlasPillSwitch>
      <div v-if="activePreset === 'custom'" class="custom-range">
        <input v-model="customStart" type="datetime-local" class="atlas-input date-input" />
        <span class="range-sep">→</span>
        <input v-model="customEnd" type="datetime-local" class="atlas-input date-input" />
      </div>
      <div class="user-filter-area">
        <span v-if="selectedUsers.length" class="filter-badge">
          {{ t("admin.usage.selectedUsers", { n: selectedUsers.length }) }}
          <button type="button" class="filter-badge-clear" @click="selectedUsers.splice(0)">✕</button>
        </span>
      </div>
    </div>

    <!-- Loading / Error -->
    <p v-if="admin.loading.value" class="muted">{{ t("common.loading") }}</p>
    <div v-else-if="admin.error.value" class="err-box" role="alert">
      <span class="err">{{ admin.error.value }}</span>
      <button type="button" class="btn sm" @click="admin.fetchGlobalUsage()">
        {{ t("common.retry") }}
      </button>
    </div>

    <!-- ==================== GLOBAL ==================== -->
    <template v-else-if="gData">
      <p v-if="selectedUsers.length" class="scope-note" data-testid="usage-scope-note">
        {{ t("admin.usage.scopeFiltered") }}
      </p>

      <!-- Overview cards -->
      <div class="cards">
        <div class="card">
          <span class="card-label">{{ t("admin.usage.colTotalTokens") }}</span>
          <span class="card-value emphasis">{{ formatTokens(gFilteredTotals.total_tokens) }}</span>
        </div>
        <div class="card">
          <span class="card-label">{{ t("admin.usage.colPromptTokens") }}</span>
          <span class="card-value">{{ formatTokens(gFilteredTotals.prompt_tokens) }}</span>
        </div>
        <div class="card">
          <span class="card-label">{{ t("admin.usage.colCompletionTokens") }}</span>
          <span class="card-value">{{ formatTokens(gFilteredTotals.completion_tokens) }}</span>
        </div>
        <div class="card">
          <span class="card-label">{{ t("admin.usage.colCachedTokens") }}</span>
          <span class="card-value">{{ formatTokens(gFilteredTotals.cached_tokens) }}</span>
        </div>
        <div class="card">
          <span class="card-label">{{ t("admin.usage.totalCalls") }}</span>
          <span class="card-value">{{ gFilteredTotals.calls }}</span>
        </div>
        <div class="card">
          <span class="card-label">{{ t("admin.usage.activeUsers") }}</span>
          <span class="card-value">{{ activeUsersCount }}</span>
        </div>
      </div>
      <p v-if="provenanceNote" class="scope-note" data-testid="usage-provenance-note">
        {{ provenanceNote }}
      </p>

      <!-- Charts -->
      <div class="chart-row">
        <section class="panel chart-panel chart-merged">
          <div class="chart-header">
            <h3 class="panel-title">
                {{ globalChartTab === "trend" ? t("admin.usage.trend") : t("admin.usage.colCalls") }}
              </h3>
            <AtlasPillSwitch :count="2" :index="globalChartTab === 'calls' ? 1 : 0">
              <button type="button" :class="{ active: globalChartTab === 'trend' }" @click="globalChartTab = 'trend'">
                {{ t("admin.usage.trend") }}
              </button>
              <button type="button" :class="{ active: globalChartTab === 'calls' }" @click="globalChartTab = 'calls'">
                {{ t("admin.usage.colCalls") }}
              </button>
            </AtlasPillSwitch>
          </div>
          <div class="chart-box">
            <div v-if="admin.trendError.value" class="trend-error" role="alert">
              <span class="err">{{ admin.trendError.value }}</span>
              <button type="button" class="btn sm" @click="admin.fetchTrend()">
                {{ t("common.retry") }}
              </button>
            </div>
            <p v-else-if="admin.trendLoading.value" class="empty">{{ t("common.loading") }}</p>
            <Bar v-else-if="globalChartTab === 'trend' && gHasSeries" :data="gTrendChartData" :options="gTrendOptions" />
            <Bar v-else-if="globalChartTab === 'calls' && gHasCalls" :data="gCallsChartData" :options="gCallsOptions" />
            <p v-else class="empty">{{ t("common.empty") }}</p>
          </div>
        </section>
        <section class="panel chart-panel donut-panel">
          <h3 class="panel-title">{{ t("admin.usage.modelShare") }}</h3>
          <div class="chart-box">
            <Doughnut v-if="gDonutData.labels?.length" :data="gDonutData" :options="gDonutOptions" />
            <p v-else class="empty">{{ t("common.empty") }}</p>
          </div>
        </section>
      </div>

      <!-- User table -->
      <section v-if="gData.users?.length" class="section">
        <h3 class="section-title">{{ t("admin.usage.byUser") }}</h3>
        <AtlasTable>
          <template #head>
            <tr>
              <th class="check-col">
                <input
                  type="checkbox"
                  class="atlas-check"
                  :title="t('admin.usage.toggleAll')"
                  :checked="allUsersSelected"
                  @click.stop="toggleAllUsers"
                />
              </th>
              <th class="expand-col cell-center" />
              <th>{{ t("common.user") }}</th>
              <th class="num">{{ t("admin.usage.colPromptTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCompletionTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCachedTokens") }}</th>
              <th class="num">{{ t("admin.usage.colTotalTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCalls") }}</th>
            </tr>
          </template>
          <template v-for="u in sortedUsers" :key="u.username">
            <tr class="user-row" @click="toggleExpand(u.username)">
              <td class="check-col">
                <input
                  type="checkbox"
                  class="atlas-check"
                  :checked="selectedUsers.includes(u.username)"
                  @click.stop="toggleUser(u.username)"
                />
              </td>
              <td class="expand-col cell-center">
                <span class="expand-chevron" :class="{ open: isExpanded(u.username) }" aria-hidden="true">
                  <AtlasIcon name="i-chevron-r" size="sm" />
                </span>
              </td>
              <td>{{ adminUserName(u) }}</td>
              <td class="num">{{ formatTokens(u.prompt_tokens ?? 0) }}</td>
              <td class="num">{{ formatTokens(u.completion_tokens ?? 0) }}</td>
              <td class="num">{{ formatTokens(u.cached_tokens ?? 0) }}</td>
              <td class="num">{{ formatTokens(u.total_tokens) }}</td>
              <td class="num">{{ u.calls }}</td>
            </tr>
            <tr v-if="isExpanded(u.username)" class="detail-row">
              <td colspan="8" class="detail-cell">
                <table class="sub-table">
                  <thead>
                    <tr>
                      <th>{{ t("admin.monitoring.colModel") }}</th>
                      <th class="num">{{ t("admin.usage.colPromptTokens") }}</th>
                      <th class="num">{{ t("admin.usage.colCompletionTokens") }}</th>
                      <th class="num">{{ t("admin.usage.colCachedTokens") }}</th>
                      <th class="num">{{ t("admin.usage.colTotalTokens") }}</th>
                      <th class="num">{{ t("admin.usage.colCalls") }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="m in u.models ?? []" :key="m.model">
                      <td class="model-cell">{{ m.model }}</td>
                      <td class="num">{{ formatTokens(m.prompt_tokens) }}</td>
                      <td class="num">{{ formatTokens(m.completion_tokens) }}</td>
                      <td class="num">{{ formatTokens(m.cached_tokens ?? 0) }}</td>
                      <td class="num">{{ formatTokens(m.total_tokens) }}</td>
                      <td class="num">{{ m.calls }}</td>
                    </tr>
                  </tbody>
                </table>
              </td>
            </tr>
          </template>
        </AtlasTable>
      </section>

      <!-- Model ranking -->
      <section v-if="sortedModels.length" class="section">
        <h3 class="section-title">{{ t("admin.usage.modelRanking") }}</h3>
        <AtlasTable>
          <template #head>
            <tr>
              <th>{{ t("admin.monitoring.colModel") }}</th>
              <th class="num">{{ t("admin.usage.colPromptTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCompletionTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCachedTokens") }}</th>
              <th class="num">{{ t("admin.usage.colTotalTokens") }}</th>
              <th class="num">{{ t("admin.usage.colCalls") }}</th>
            </tr>
          </template>
          <tr v-for="m in sortedModels" :key="m.model">
            <td class="model-cell">{{ m.model }}</td>
            <td class="num">{{ formatTokens(m.prompt_tokens) }}</td>
            <td class="num">{{ formatTokens(m.completion_tokens) }}</td>
            <td class="num">{{ formatTokens(m.cached_tokens ?? 0) }}</td>
            <td class="num">{{ formatTokens(m.total_tokens) }}</td>
            <td class="num">{{ m.calls }}</td>
          </tr>
        </AtlasTable>
      </section>

      <div class="export-row">
        <button type="button" class="atlas-btn export-csv-btn" @click="exportGlobalCSV">{{ t("admin.usage.exportCsv") }}</button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { Bar, Doughnut } from "vue-chartjs";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import { localDateKey } from "@/lib/tokenUsage";
import {
  ArcElement,
  BarElement,
  CategoryScale,
  Chart as ChartJS,
  Legend,
  LinearScale,
  Tooltip,
  type ChartData,
  type ChartOptions,
} from "chart.js";
import {
  useAdminUsageStats,
  formatTokens,
  type Preset,
  type TimeBucket,
} from "@/composables/useUsageStats";

ChartJS.register(CategoryScale, LinearScale, BarElement, ArcElement, Tooltip, Legend);

/* ---- Shared state ---- */
const globalChartTab = ref<"trend" | "calls">("trend");
const activePreset = ref<Preset>("7d");
const customStart = ref("");
const customEnd = ref("");

const presets: Array<{ id: Preset; labelKey: string }> = [
  { id: "today", labelKey: "admin.usage.presetToday" },
  { id: "7d", labelKey: "admin.usage.preset7d" },
  { id: "30d", labelKey: "admin.usage.preset30d" },
  { id: "custom", labelKey: "admin.usage.presetCustom" },
];

/* ---- Composable ---- */
const admin = useAdminUsageStats();
const selectedUsers = admin.selectedUsers;

// Sync shared controls → composable
watch(activePreset, (v) => { admin.preset.value = v; });
watch(customStart, (v) => { admin.customStart.value = v; });
watch(customEnd, (v) => { admin.customEnd.value = v; });

const gData = computed(() => admin.globalData.value);

/* ---- Chart colors ---- */
const BLUE = "rgb(91, 123, 245)";
const TEAL = "rgb(45, 212, 191)";
const AMBER = "rgb(251, 191, 36)";
const GRID = "rgba(148, 163, 184, 0.18)";
const TICK = "rgba(148, 163, 184, 0.95)";
const DONUT_COLORS = [
  "rgb(91, 123, 245)", "rgb(45, 212, 191)", "rgb(251, 191, 36)",
  "rgb(248, 113, 113)", "rgb(167, 139, 250)", "rgb(52, 211, 153)",
];

/* ---- Helpers ---- */
function shortLabel(bucket: string): string {
  if (/^\d{4}-\d{2}-\d{2}$/.test(bucket)) {
    const p = bucket.split("-");
    return `${parseInt(p[1])}/${parseInt(p[2])}`;
  }
  return bucket;
}

interface BucketStat { label: string; prompt: number; completion: number; total: number; cached: number; calls: number }

function buildSeries(
  buckets: TimeBucket[],
  dateKeys: readonly string[],
  groupBy: string,
): BucketStat[] {
  const byKey = new Map(buckets.map((b) => [b.bucket, b]));
  const bucketKeys = buckets.map((b) => b.bucket);
  // 非按天分桶或跨年（dateKeys 为空）直接使用后端桶键；按天时与 dateKeys 取并集，避免跨夏令时丢桶。
  const keys =
    groupBy !== "day" || dateKeys.length === 0
      ? [...new Set(bucketKeys)].sort()
      : [...new Set([...dateKeys, ...bucketKeys])].sort();
  return keys.map((key) => {
    const b = byKey.get(key);
    if (!b) return { label: shortLabel(key), prompt: 0, completion: 0, total: 0, cached: 0, calls: 0 };
    return {
      label: shortLabel(key),
      prompt: b.prompt_tokens,
      completion: b.completion_tokens,
      total: b.total_tokens,
      cached: b.cached_tokens ?? 0,
      calls: b.calls,
    };
  });
}

/* ---- Global derived ---- */
const sortedUsers = computed(() => [...(gData.value?.users ?? [])].sort((a, b) => b.total_tokens - a.total_tokens));
const sortedModels = computed(() => {
  const models = gData.value?.models ?? [];
  if (!selectedUsers.value.length) return [...models].sort((a, b) => b.total_tokens - a.total_tokens);
  // When users are selected, recompute models from selected users only
  const selected = new Set(selectedUsers.value);
  const modelMap = new Map<string, typeof models[number]>();
  for (const u of gData.value?.users ?? []) {
    if (!selected.has(u.username)) continue;
    for (const m of u.models ?? []) {
      const existing = modelMap.get(m.model);
      if (existing) {
        existing.prompt_tokens += m.prompt_tokens;
        existing.completion_tokens += m.completion_tokens;
        existing.total_tokens += m.total_tokens;
        existing.cached_tokens = (existing.cached_tokens ?? 0) + (m.cached_tokens ?? 0);
        existing.estimated_tokens = (existing.estimated_tokens ?? 0) + (m.estimated_tokens ?? 0);
        existing.estimated_calls = (existing.estimated_calls ?? 0) + (m.estimated_calls ?? 0);
        existing.missing_calls = (existing.missing_calls ?? 0) + (m.missing_calls ?? 0);
        existing.calls += m.calls;
      } else {
        modelMap.set(m.model, {
          ...m,
          cached_tokens: m.cached_tokens ?? 0,
          estimated_tokens: m.estimated_tokens ?? 0,
          estimated_calls: m.estimated_calls ?? 0,
          missing_calls: m.missing_calls ?? 0,
        });
      }
    }
  }
  return [...modelMap.values()].sort((a, b) => b.total_tokens - a.total_tokens);
});

const activeUsersCount = computed(() => {
  const users = gData.value?.users ?? [];
  if (!selectedUsers.value.length) return users.length;
  const selected = new Set(selectedUsers.value);
  return users.filter((u) => selected.has(u.username)).length;
});

// Filtered totals for summary cards (reflects selected users)
const gFilteredTotals = computed(() => {
  if (!gData.value) {
    return {
      prompt_tokens: 0,
      completion_tokens: 0,
      total_tokens: 0,
      cached_tokens: 0,
      estimated_tokens: 0,
      estimated_calls: 0,
      missing_calls: 0,
      calls: 0,
    };
  }
  if (!selectedUsers.value.length) {
    return {
      prompt_tokens: gData.value.prompt_tokens ?? 0,
      completion_tokens: gData.value.completion_tokens ?? 0,
      total_tokens: gData.value.total_tokens,
      cached_tokens: gData.value.cached_tokens ?? 0,
      estimated_tokens: gData.value.estimated_tokens ?? 0,
      estimated_calls: gData.value.estimated_calls ?? 0,
      missing_calls: gData.value.missing_calls ?? 0,
      calls: gData.value.calls,
    };
  }
  const selected = new Set(selectedUsers.value);
  let promptTokens = 0,
    completionTokens = 0,
    totalTokens = 0,
    cachedTokens = 0,
    estimatedTokens = 0,
    estimatedCalls = 0,
    missingCalls = 0,
    calls = 0;
  for (const u of gData.value.users ?? []) {
    if (!selected.has(u.username)) continue;
    promptTokens += u.prompt_tokens ?? 0;
    completionTokens += u.completion_tokens ?? 0;
    totalTokens += u.total_tokens;
    cachedTokens += u.cached_tokens ?? 0;
    estimatedTokens += u.estimated_tokens ?? 0;
    estimatedCalls += u.estimated_calls ?? 0;
    missingCalls += u.missing_calls ?? 0;
    calls += u.calls;
  }
  return {
    prompt_tokens: promptTokens,
    completion_tokens: completionTokens,
    total_tokens: totalTokens,
    cached_tokens: cachedTokens,
    estimated_tokens: estimatedTokens,
    estimated_calls: estimatedCalls,
    missing_calls: missingCalls,
    calls,
  };
});

const provenanceNote = computed(() => {
  const parts: string[] = [];
  if (gFilteredTotals.value.estimated_calls > 0) {
    parts.push(
      t("admin.usage.estimatedPart", {
        calls: gFilteredTotals.value.estimated_calls,
        tokens: formatTokens(gFilteredTotals.value.estimated_tokens),
      }),
    );
  }
  if (gFilteredTotals.value.missing_calls > 0) {
    parts.push(t("admin.usage.missingPart", { calls: gFilteredTotals.value.missing_calls }));
  }
  return parts.length ? t("admin.usage.provenanceNote", { detail: parts.join(" · ") }) : "";
});

const gSeries = computed<BucketStat[]>(() => {
  if (!admin.trendData.value) return [];
  const buckets = admin.trendData.value.buckets ?? [];
  return buildSeries(buckets, admin.dateRange.value.dateKeys, admin.groupBy.value);
});
const gHasSeries = computed(() => gSeries.value.some((x) => x.total > 0));
const gHasCalls = computed(() => gSeries.value.some((x) => x.calls > 0));

const gTrendChartData = computed<ChartData<"bar">>(() => {
  const other = gSeries.value.map((x) => Math.max(0, x.total - x.prompt - x.completion));
  const datasets: ChartData<"bar">["datasets"] = [
    { label: t("admin.usage.colPromptTokens"), data: gSeries.value.map((x) => x.prompt), backgroundColor: BLUE, borderRadius: 3, stack: "tokens" },
    { label: t("admin.usage.colCompletionTokens"), data: gSeries.value.map((x) => x.completion), backgroundColor: TEAL, borderRadius: 3, stack: "tokens" },
  ];
  if (other.some((v) => v > 0)) {
    datasets.push({
      label: t("admin.usage.colOtherTokens"),
      data: other,
      backgroundColor: "#64748b",
      borderRadius: 3,
      stack: "tokens",
    });
  }
  return { labels: gSeries.value.map((x) => x.label), datasets };
});

const gCallsChartData = computed<ChartData<"bar">>(() => ({
  labels: gSeries.value.map((x) => x.label),
  datasets: [{ label: t("admin.usage.colCalls"), data: gSeries.value.map((x) => x.calls), backgroundColor: AMBER, borderRadius: 3 }],
}));

const gDonutData = computed<ChartData<"doughnut">>(() => {
  const models = sortedModels.value.slice(0, 6);
  return { labels: models.map((m) => m.model), datasets: [{ data: models.map((m) => m.total_tokens), backgroundColor: DONUT_COLORS, borderWidth: 0 }] };
});

/* ---- Shared chart options ---- */
const gTrendOptions = computed<ChartOptions<"bar">>(() => ({
  responsive: true, maintainAspectRatio: false,
  interaction: { mode: "index", intersect: false },
  plugins: {
    legend: { position: "top", align: "end", labels: { color: TICK, usePointStyle: true, boxWidth: 6, boxHeight: 6, padding: 14, font: { size: 11 } } },
    tooltip: { callbacks: { label: (ctx) => ` ${ctx.dataset.label}: ${formatTokens(Number(ctx.parsed.y))}` } },
  },
  scales: {
    x: { stacked: true, grid: { display: false }, ticks: { color: TICK, maxTicksLimit: 10, font: { size: 10 } } },
    y: { stacked: true, beginAtZero: true, grid: { color: GRID }, ticks: { color: TICK, font: { size: 10 }, callback: (v) => formatTokens(Number(v)) } },
  },
}));

const gCallsOptions = computed<ChartOptions<"bar">>(() => ({
  responsive: true, maintainAspectRatio: false,
  plugins: { legend: { display: false }, tooltip: { callbacks: { label: (ctx) => ` ${t("admin.usage.callsTooltip", { n: Number(ctx.parsed.y) })}` } } },
  scales: {
    x: { grid: { display: false }, ticks: { color: TICK, maxTicksLimit: 8, font: { size: 10 } } },
    y: { beginAtZero: true, grid: { color: GRID }, ticks: { color: TICK, font: { size: 10 }, precision: 0 } },
  },
}));

const gDonutOptions = computed<ChartOptions<"doughnut">>(() => ({
  responsive: true, maintainAspectRatio: false, cutout: "62%",
  plugins: {
    legend: { position: "bottom", labels: { color: TICK, usePointStyle: true, boxWidth: 6, boxHeight: 6, padding: 10, font: { size: 10 } } },
    tooltip: { callbacks: { label: (ctx) => ` ${ctx.label}: ${formatTokens(Number(ctx.parsed))}` } },
  },
}));

/* ---- Checkbox filter (multi-select users) ---- */
const allUsersSelected = computed(() => {
  const users = sortedUsers.value;
  if (!users.length) return false;
  return users.every((u) => selectedUsers.value.includes(u.username));
});
function toggleUser(username: string) {
  const idx = selectedUsers.value.indexOf(username);
  if (idx >= 0) selectedUsers.value.splice(idx, 1);
  else selectedUsers.value.push(username);
}
function toggleAllUsers() {
  if (allUsersSelected.value) {
    selectedUsers.value.splice(0);
  } else {
    selectedUsers.value.splice(0, selectedUsers.value.length, ...sortedUsers.value.map((u) => u.username));
  }
}

/* ---- Expand state (user table) ---- */
const expandedUsers = ref<Set<string>>(new Set());
function isExpanded(username: string): boolean { return expandedUsers.value.has(username); }
function toggleExpand(username: string) {
  const next = new Set(expandedUsers.value);
  if (next.has(username)) next.delete(username); else next.add(username);
  expandedUsers.value = next;
}

/* ---- CSV export ---- */
function csvCell(value: string): string {
  const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  return /[",\r\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

function downloadCSV(rows: string[][], filename: string) {
  const csv = rows.map((r) => r.map(csvCell).join(",")).join("\n");
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  URL.revokeObjectURL(url);
}

function exportGlobalCSV() {
  if (!gData.value) return;
  const selected = selectedUsers.value.length ? new Set(selectedUsers.value) : null;
  const exportUsers = selected
    ? sortedUsers.value.filter((u) => selected.has(u.username))
    : sortedUsers.value;
  const rows: string[][] = [];
  rows.push([
    t("common.user"),
    t("admin.usage.colPromptTokens"),
    t("admin.usage.colCompletionTokens"),
    t("admin.usage.colCachedTokens"),
    t("admin.usage.colTotalTokens"),
    t("admin.usage.colCalls"),
    t("admin.usage.colEstimatedTokens"),
    t("admin.usage.colEstimatedCalls"),
    t("admin.usage.colMissingCalls"),
  ]);
  for (const u of exportUsers) {
    rows.push([
      adminUserName(u),
      String(u.prompt_tokens ?? 0),
      String(u.completion_tokens ?? 0),
      String(u.cached_tokens ?? 0),
      String(u.total_tokens),
      String(u.calls),
      String(u.estimated_tokens ?? 0),
      String(u.estimated_calls ?? 0),
      String(u.missing_calls ?? 0),
    ]);
    for (const m of u.models ?? []) {
      rows.push([
        `  └ ${m.model}`,
        String(m.prompt_tokens),
        String(m.completion_tokens),
        String(m.cached_tokens ?? 0),
        String(m.total_tokens),
        String(m.calls),
        String(m.estimated_tokens ?? 0),
        String(m.estimated_calls ?? 0),
        String(m.missing_calls ?? 0),
      ]);
    }
  }
  rows.push([]);
  rows.push([
    t("admin.monitoring.colModel"),
    t("admin.usage.colPromptTokens"),
    t("admin.usage.colCompletionTokens"),
    t("admin.usage.colCachedTokens"),
    t("admin.usage.colTotalTokens"),
    t("admin.usage.colCalls"),
    t("admin.usage.colEstimatedTokens"),
    t("admin.usage.colEstimatedCalls"),
    t("admin.usage.colMissingCalls"),
  ]);
  for (const m of sortedModels.value) {
    rows.push([
      m.model,
      String(m.prompt_tokens),
      String(m.completion_tokens),
      String(m.cached_tokens ?? 0),
      String(m.total_tokens),
      String(m.calls),
      String(m.estimated_tokens ?? 0),
      String(m.estimated_calls ?? 0),
      String(m.missing_calls ?? 0),
    ]);
  }
  downloadCSV(rows, `usage-global-${localDateKey(new Date())}.csv`);
}

/* ---- Init ---- */
onMounted(() => {
  void admin.fetchGlobalUsage();
});
</script>

<style scoped>
.admin-usage { width: 100%; display: flex; flex-direction: column; gap: 1rem; padding-top: 6px; }
.usage-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
.usage-head h1 { margin: 0; font-size: 1.45rem; font-weight: 680; letter-spacing: -0.03em; color: var(--ink); }

/* Toolbar */
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; margin-bottom: 1.5rem; }
.custom-range { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem; }
.date-input { width: auto; height: 34px; padding: 0 14px; font-size: 13px; }
.range-sep { color: var(--muted, #6b7079); }
.user-filter-area { margin-left: auto; display: flex; align-items: center; gap: 0.4rem; }
.filter-badge { display: inline-flex; align-items: center; gap: 0.35rem; background: var(--atlas-primary, #2563eb); color: #fff; padding: 0.2rem 0.55rem; border-radius: 999px; font-size: 0.78rem; font-weight: 500; }
.filter-badge-clear { border: none; background: none; color: rgba(255,255,255,0.8); cursor: pointer; font-size: 0.75rem; padding: 0 0.2rem; line-height: 1; }
.filter-badge-clear:hover { color: #fff; }

/* Cards */
.cards {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 0.75rem;
  margin-bottom: 1.5rem;
}
@media (max-width: 1100px) {
  .cards { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 720px) {
  .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 420px) {
  .cards { grid-template-columns: 1fr; }
}
.card { display: flex; flex-direction: column; gap: 0.25rem; padding: 0.85rem 1rem; border: 1px solid var(--atlas-border, #e5e7eb); border-radius: var(--atlas-radius-md, 8px); background: var(--atlas-surface, #fff); }
.card-label { font-size: 0.75rem; color: var(--atlas-fg-muted, #6b7280); }
.card-value { font-size: 1.35rem; font-weight: 600; color: var(--atlas-fg, #1f2937); }
.card-value.emphasis { color: var(--atlas-primary, #2563eb); }

/* Charts */
.chart-row { display: grid; grid-template-columns: 1fr 0.6fr; gap: 0.75rem; margin-bottom: 1.5rem; }
.chart-merged .chart-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.5rem; }
.chart-merged .chart-header .panel-title { margin-bottom: 0; }
.panel { border: 1px solid var(--atlas-border, #e5e7eb); border-radius: var(--atlas-radius-md, 8px); background: var(--atlas-surface, #fff); padding: 1rem; }
.panel-title { margin: 0 0 0.75rem; font-size: 0.85rem; font-weight: 600; color: var(--atlas-fg, #1f2937); }
.chart-box { height: 12rem; position: relative; }
.donut-panel .chart-box { height: 14rem; }
.empty { color: var(--atlas-fg-muted, #6b7280); font-size: 0.82rem; text-align: center; padding-top: 3rem; }

/* Section */
.section { margin-bottom: 1.5rem; }
.section-title { font-size: 0.95rem; font-weight: 600; margin: 0 0 0.75rem; }

/* Tables */
.model-cell { font-weight: 500; }
.actions { text-align: right; }
.link-btn { border: none; background: none; color: var(--atlas-primary, #2563eb); cursor: pointer; font-size: 0.8rem; padding: 0.15rem 0.35rem; border-radius: var(--atlas-radius-sm, 6px); }
.link-btn:hover { background: var(--atlas-surface-hover, #f3f4f6); }

/* Expandable user rows */
.expand-col { width: 2.25rem; }
.check-col { width: 2.25rem; }
.user-row { cursor: pointer; }
.expand-chevron {
  display: inline-grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border-radius: 999px;
  color: var(--muted, #71717a);
  transition: background 140ms ease, color 140ms ease;
}
.expand-chevron :deep(.ico) {
  width: 14px;
  height: 14px;
  transition: transform 180ms cubic-bezier(0.2, 0, 0, 1);
}
.user-row:hover .expand-chevron {
  background: var(--surface-3, #e8eaef);
  color: var(--ink, #18181b);
}
.expand-chevron.open {
  color: var(--ink, #18181b);
}
.expand-chevron.open :deep(.ico) {
  transform: rotate(90deg);
}
.detail-cell { padding: 0.5rem 0.7rem 0.75rem 2.3rem !important; }
.sub-table { width: 100%; border-collapse: collapse; }
.sub-table th, .sub-table td { border-bottom: 1px solid var(--atlas-border, #e5e7eb); padding: 0.4rem 0.6rem; text-align: left; font-size: 0.78rem; }
.sub-table th { font-weight: 600; color: var(--atlas-fg-muted, #6b7280); }
.sub-table th.num, .sub-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
.sub-table tr:last-child td { border-bottom: none; }

/* Export */
.export-row { margin-bottom: 1rem; }
.export-csv-btn { height: 36px; padding: 0 16px; font-size: 13px; }

/* States */
.err { color: #b42318; }
.err-box, .trend-error { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 14px; border-radius: 10px; background: var(--err-soft, rgba(180, 35, 24, 0.08)); font-size: 0.85rem; }
.trend-error { margin-top: 2rem; }
.scope-note { margin: 0 0 0.75rem; font-size: 0.8rem; color: var(--atlas-fg-muted, #6b7280); }
.muted { color: var(--atlas-fg-muted, #6b7280); }

@media (max-width: 900px) { .chart-row { grid-template-columns: 1fr; } }
</style>
