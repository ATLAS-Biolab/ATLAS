<template>
  <div class="overview-page-wrap">
    <div class="overview-page">
      <header class="overview-head">
        <h1>{{ t("admin.routes.overview") }}</h1>
        <RouterLink to="/admin/monitoring" class="btn sm">
          {{ t("admin.overview.openMonitoring") }}
        </RouterLink>
      </header>

      <p v-if="runtimeError" class="err-banner" role="alert">{{ runtimeError }}</p>

      <section class="ov-group">
        <h2 class="group-title">{{ t("admin.runtime.title") }}</h2>
        <div class="live-cards">
          <article class="metric-card">
            <h3>{{ t("admin.runtime.activeQueries") }}</h3>
            <p>{{ overview?.totals.active_queries ?? "—" }}</p>
          </article>
          <article class="metric-card">
            <h3>{{ t("admin.runtime.activeUsers") }}</h3>
            <p>{{ overview?.totals.active_users ?? "—" }}</p>
          </article>
          <article class="metric-card">
            <h3>{{ t("admin.runtime.wsConnections") }}</h3>
            <p>{{ overview?.totals.ws_connections ?? "—" }}</p>
          </article>
        </div>

        <AtlasTable v-if="overview?.instances.length" class="instances-table">
          <template #head>
            <tr>
              <th>{{ t("admin.runtime.colInstance") }}</th>
              <th class="num">{{ t("admin.runtime.activeQueries") }}</th>
              <th class="num">{{ t("admin.runtime.activeUsers") }}</th>
              <th class="num">{{ t("admin.runtime.wsConnections") }}</th>
              <th class="cell-right">{{ t("admin.runtime.colHeartbeat") }}</th>
            </tr>
          </template>
          <tr v-for="row in overview.instances" :key="row.instance_id">
            <td class="mono">{{ row.instance_id }}</td>
            <td class="num">{{ row.active_queries }}</td>
            <td class="num">{{ row.active_users }}</td>
            <td class="num">{{ row.ws_connections }}</td>
            <td class="cell-right cell-muted">{{ row.last_heartbeat ? timeAgo(row.last_heartbeat) : "—" }}</td>
          </tr>
        </AtlasTable>
      </section>

      <section class="ov-group">
        <h2 class="group-title">{{ t("admin.overview.policiesTitle") }}</h2>
        <div v-if="hasEffective && stale" class="warn-banner" role="status">
          <span>{{ t("admin.common.stale") }}</span>
          <button type="button" class="btn sm" @click="loadConfig({ force: true })">
            {{ t("common.retry") }}
          </button>
        </div>
        <p v-if="!hasEffective && (loading || !loadError)" class="state-muted">{{ t("common.loading") }}</p>
        <div v-else-if="!hasEffective" class="err-banner err-row" role="alert">
          <span>{{ loadError || t("common.error.load") }}</span>
          <button type="button" class="btn sm" @click="loadConfig({ force: true })">
            {{ t("common.retry") }}
          </button>
        </div>
        <div v-else class="group-card">
          <RouterLink
            v-for="item in policyRows"
            :key="item.key"
            :to="item.to"
            class="policy-row"
          >
            <span class="policy-label">{{ item.label }}</span>
            <span class="policy-side">
              <span
                v-if="item.kind === 'bool'"
                class="status-pill"
                :data-on="item.on ? 'true' : 'false'"
              >
                <span class="status-dot" aria-hidden="true" />
                {{ item.value }}
              </span>
              <span v-else class="policy-value" :class="{ mono: item.mono }">{{ item.value }}</span>
              <AtlasIcon name="i-chevron-r" size="sm" class="policy-chev" aria-hidden="true" />
            </span>
          </RouterLink>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { useAdminRuntime } from "@/composables/useAdminRuntime";
import { t } from "@/i18n";
import { timeAgo } from "@/lib/formatTime";
import { formatStorageAmount } from "@/lib/storageQuota";

const { loaded, effective, opsReadonly, loading, loadError, stale, load: loadConfig } = useAdminConfig();
const {
  overview,
  error: runtimeError,
  loadOverview,
  startPolling,
} = useAdminRuntime();

onMounted(() => {
  startPolling(loadOverview);
  void loadConfig({ force: true, silent: hasEffective.value });
});

const hasEffective = computed(() => loaded.value && Object.keys(effective.value).length > 0);

interface PolicyRow {
  key: string;
  label: string;
  value: string;
  to: string;
  kind: "bool" | "value";
  on?: boolean;
  mono?: boolean;
}

const policyRows = computed<PolicyRow[]>(() => {
  const rawReg = effective.value["auth.registration_mode"];
  const regMode = typeof rawReg === "string" ? rawReg : "";
  const rawDefaultSel = effective.value["llm.default_selection"];
  const defaultSel = typeof rawDefaultSel === "string" ? rawDefaultSel : "";
  const rawSearch = effective.value["search.provider"] ?? opsReadonly.value["search.provider"];
  const searchProvider = typeof rawSearch === "string" ? rawSearch : "";
  const searchOverridden = Boolean(opsReadonly.value["search.provider_overridden_by_extension"]);
  const hasQuota = "storage.default_quota_bytes" in effective.value;
  const defaultQuota = effective.value["storage.default_quota_bytes"];
  const quotaLabel = !hasQuota
    ? "—"
    : typeof defaultQuota === "number" && Number.isFinite(defaultQuota)
      ? defaultQuota === 0
        ? t("admin.quota.zeroForbidden")
        : formatStorageAmount(defaultQuota)
      : t("admin.quota.unlimited");
  const rawConcurrency = effective.value["orchestration.subagent_max_concurrency"];

  const regLabels: Record<string, string> = {
    open: t("admin.users.mode.open"),
    invite_only: t("admin.users.mode.invite_only"),
    closed: t("admin.users.mode.closed"),
  };

  return [
    {
      key: "reg",
      label: t("admin.overview.registration"),
      value: regMode ? (regLabels[regMode] ?? regMode) : "—",
      to: "/admin/users",
      kind: "bool",
      on: Boolean(regMode) && regMode !== "closed",
    },
    {
      key: "quota",
      label: t("admin.overview.defaultQuota"),
      value: quotaLabel,
      to: "/admin/users",
      kind: "value",
    },
    {
      key: "model",
      label: t("admin.overview.defaultModel"),
      value: !defaultSel ? "—" : defaultSel === "auto" ? t("admin.models.defaultAuto") : defaultSel,
      to: "/admin/models",
      kind: "value",
      mono: Boolean(defaultSel) && defaultSel !== "auto",
    },
    {
      key: "search",
      label: t("admin.overview.search"),
      value: !searchProvider
        ? "—"
        : searchOverridden
          ? `${searchProvider} (${t("admin.integrations.search.extensionOverrideShort")})`
          : searchProvider,
      to: "/admin/integrations",
      kind: "value",
    },
    {
      key: "agentPolicy",
      label: t("admin.routes.agentPolicy"),
      value:
        rawConcurrency !== undefined && rawConcurrency !== null
          ? t("admin.overview.agentPolicySummary", { n: String(rawConcurrency) })
          : "—",
      to: "/admin/agent-policy",
      kind: "value",
    },
  ];
});
</script>

<style scoped>
.overview-page-wrap {
  width: 100%;
}

.overview-page {
  width: 100%;
  max-width: 680px;
  margin: 0 auto;
  padding: 6px 0 44px;
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.overview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.overview-head h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  line-height: 1.3;
  color: var(--ink);
}

.ov-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.group-title {
  margin: 0;
  padding: 0 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
  letter-spacing: 0.01em;
}

.live-cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  width: 100%;
}

.metric-card {
  padding: 14px 16px;
  border: 0;
  border-radius: 16px;
  background: var(--overlay-bg, var(--bg));
  min-width: 0;
}

.metric-card h3 {
  margin: 0;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.metric-card p {
  margin: 8px 0 0;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.2;
  letter-spacing: -0.02em;
  color: var(--ink);
  font-variant-numeric: tabular-nums;
}

.instances-table {
  margin-top: 2px;
}

.cell-muted {
  color: var(--muted);
  font-size: 12.5px;
}

.group-card {
  display: flex;
  flex-direction: column;
  border: 0;
  border-radius: 16px;
  background: var(--overlay-bg, var(--bg));
  overflow: hidden;
}

.policy-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 50px;
  padding: 11px 18px;
  border-bottom: 1px solid var(--line);
  color: inherit;
  text-decoration: none;
  transition: background 140ms ease;
}

.policy-row:last-child {
  border-bottom: 0;
}

.policy-row:hover {
  background: var(--overlay-hover, var(--surface-2));
}

.policy-label {
  font-size: 13.5px;
  font-weight: 500;
  line-height: 20px;
  color: var(--ink);
}

.policy-side {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.policy-value {
  font-size: 13px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.policy-value.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12.5px;
}

.policy-chev {
  flex: none;
  width: 14px;
  height: 14px;
  color: var(--muted-2, var(--muted));
  transition: transform 140ms ease, color 140ms ease;
}

.policy-row:hover .policy-chev {
  color: var(--ink-2);
  transform: translateX(2px);
}

.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.status-pill[data-on="true"] {
  background: var(--ok-soft);
  color: var(--ok);
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.mono {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}

.err-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
}

.err-row,
.warn-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.warn-banner {
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12.5px;
}

.state-muted {
  margin: 0;
  padding: 12px 4px;
  font-size: 13px;
  color: var(--muted);
}

@media (max-width: 560px) {
  .live-cards {
    grid-template-columns: 1fr;
  }
}
</style>
