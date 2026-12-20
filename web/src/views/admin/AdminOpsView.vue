<template>
  <div class="ops-page-wrap">
    <div class="ops-page">
      <header class="ops-head">
        <h1>{{ t("admin.routes.ops") }}</h1>
      </header>

      <p v-if="runtimeError" class="err-banner" role="alert">{{ runtimeError }}</p>

      <div class="pf-cards">
        <article class="metric-card">
          <h3>{{ t("admin.runtime.activeQueries") }}</h3>
          <p>{{ preflight?.active_queries ?? "—" }}</p>
        </article>
        <article class="metric-card">
          <h3>{{ t("admin.runtime.affectedUsers") }}</h3>
          <p>{{ preflight?.affected_users ?? "—" }}</p>
        </article>
        <article class="metric-card">
          <h3>{{ t("admin.runtime.longestRunning") }}</h3>
          <p>{{ preflight ? formatElapsed(preflight.longest_running_seconds) : "—" }}</p>
        </article>
        <article class="metric-card">
          <h3>{{ t("admin.runtime.recentStarts", { n: preflight?.window_minutes ?? 15 }) }}</h3>
          <p>{{ preflight?.recent_start_rate_15m ?? "—" }}</p>
        </article>
      </div>

      <section v-if="active.length" class="ops-group">
        <h2 class="group-title">{{ t("admin.runtime.activeQueries") }}</h2>
        <AtlasTable>
          <template #head>
            <tr>
              <th>{{ t("admin.runtime.colUser") }}</th>
              <th>{{ t("admin.runtime.colSession") }}</th>
              <th>{{ t("admin.runtime.colPhase") }}</th>
              <th>{{ t("admin.runtime.colElapsed") }}</th>
              <th>{{ t("admin.runtime.colInstance") }}</th>
            </tr>
          </template>
          <tr v-for="row in active" :key="row.run_id || row.session_id">
            <td>{{ adminUserName(row) }}</td>
            <td>
              <button
                type="button"
                class="session-link"
                :title="t('admin.monitoring.openInMonitoring')"
                @click="openInMonitoring(row.session_id)"
              >
                {{ row.session_title || row.session_id }}
              </button>
            </td>
            <td>{{ row.phase }}{{ row.iteration ? ` · ${row.iteration}` : "" }}</td>
            <td>{{ formatElapsed(row.elapsed_seconds) }}</td>
            <td class="mono">{{ row.instance_id }}</td>
          </tr>
        </AtlasTable>
      </section>

      <p v-if="loading && !groupedSections.length" class="state-muted">{{ t("common.loading") }}</p>
      <div v-if="loaded && stale" class="warn-banner err-row" role="status">
        <span>{{ t("admin.common.stale") }}</span>
        <button type="button" class="btn sm" @click="loadConfig({ force: true, silent: true })">
          {{ t("common.retry") }}
        </button>
      </div>
      <div v-if="error && !loaded" class="err-banner err-row" role="alert">
        <span>{{ error }}</span>
        <button type="button" class="btn sm" @click="loadConfig({ force: true })">
          {{ t("common.retry") }}
        </button>
      </div>

      <section v-for="section in groupedSections" :key="section.id" class="ops-group">
        <h2 v-if="section.title" class="group-title">{{ section.title }}</h2>
        <div class="group-card">
          <div v-for="row in section.rows" :key="row.key" class="row" :data-ops-key="row.key">
            <div class="meta">
              <span class="field-label">{{ row.label }}</span>
              <span class="info-popover">
                <AtlasPopover
                  trigger="hover"
                  side="bottom"
                  align="start"
                  :gap="6"
                  :open-delay="120"
                  :max-width="300"
                  shrink
                >
                  <template #trigger>
                    <button
                      type="button"
                      class="info-trigger"
                      :aria-label="t('admin.config.fieldInfo')"
                      @click.prevent
                    >
                      ?
                    </button>
                  </template>
                  <div class="pop-content">
                    <code class="pop-key">{{ row.key }}</code>
                  </div>
                </AtlasPopover>
              </span>
            </div>
            <div class="control">
              <span
                v-if="row.kind === 'bool'"
                class="status-pill"
                :data-on="row.boolValue ? 'true' : 'false'"
              >
                <span class="status-dot" aria-hidden="true" />
                {{ row.display }}
              </span>
              <span v-else class="ro-value" :title="row.display">{{ row.display }}</span>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onMounted } from "vue";
import { routerKey } from "vue-router";
import AtlasPopover from "@/components/common/AtlasPopover.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { useAdminRuntime } from "@/composables/useAdminRuntime";
import { hasMessage, t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import { formatElapsed } from "@/lib/formatTime";

const OPS_GROUPS = [
  "ops_boundaries",
  "ops_app",
  "ops_compute",
  "ops_ai",
  "ops_monitoring",
] as const;

const OPS_KEY_GROUP: Record<string, (typeof OPS_GROUPS)[number]> = {
  "mcp.enabled": "ops_boundaries",
  "mcp.allow_stdio": "ops_boundaries",
  "mcp.allow_private_urls": "ops_boundaries",
  "mcp.oauth_public_base_url": "ops_boundaries",
  "remote_compute.enabled": "ops_boundaries",
  "remote_compute.allow_private_hosts": "ops_boundaries",
  "remote_compute.allowed_cidrs": "ops_boundaries",
  "app.name": "ops_app",
  "app.debug": "ops_app",
  "database.url": "ops_app",
  "storage.root": "ops_app",
  "redis.enabled": "ops_app",
  "redis.url": "ops_app",
  "auth.csrf_secret": "ops_app",
  "container.runtime": "ops_compute",
  "container.default_image": "ops_compute",
  "hpc.enabled": "ops_compute",
  "hpc.client_type": "ops_compute",
  "llm.catalog_path": "ops_ai",
  "orchestration.tool_calling_mode": "ops_ai",
  "search.provider": "ops_ai",
  "search.provider_overridden_by_extension": "ops_ai",
  "search.tavily_api_key_configured": "ops_ai",
  "search.anysearch_api_key_configured": "ops_ai",
  "search.doubao_api_key_configured": "ops_ai",
  "mcp.stdio_allowlist": "ops_ai",
  "mcp.idle_ttl_seconds": "ops_ai",
  "monitoring.log_level": "ops_monitoring",
  "monitoring.metrics_enabled": "ops_monitoring",
  "monitoring.tracing_enabled": "ops_monitoring",
  "monitoring.otel_service_name": "ops_monitoring",
};

const OPS_ORDER = new Map(Object.keys(OPS_KEY_GROUP).map((key, idx) => [key, idx]));

interface OpsRow {
  key: string;
  label: string;
  kind: "bool" | "value";
  boolValue?: boolean;
  display: string;
}

const router = inject(routerKey, null);
const { opsReadonly, loaded, stale, loading, error, load: loadConfig } = useAdminConfig();
const {
  preflight,
  active,
  error: runtimeError,
  loadPreflight,
  startPolling,
} = useAdminRuntime();

onMounted(() => {
  startPolling(loadPreflight);
  void loadConfig({ force: true, silent: loaded.value });
});

function openInMonitoring(sessionId: string) {
  if (!sessionId || !router) return;
  void router.push({ path: "/admin/monitoring", query: { session: sessionId } });
}

function opsFieldLabel(key: string): string {
  const msgKey = `admin.ops.fields.${key.replace(/\./g, "_")}`;
  return hasMessage(msgKey) ? t(msgKey) : key;
}

function toOpsRow(key: string, value: unknown): OpsRow {
  const label = opsFieldLabel(key);
  if (typeof value === "boolean") {
    const isConfiguredKey = key.endsWith("_configured");
    const display = isConfiguredKey
      ? value
        ? t("admin.ops.configured")
        : t("admin.ops.notConfigured")
      : value
        ? t("common.on")
        : t("common.off");
    return { key, label, kind: "bool", boolValue: value, display };
  }
  if (Array.isArray(value)) {
    const display = value.length ? value.map((item) => String(item)).join(", ") : "—";
    return { key, label, kind: "value", display };
  }
  if (value === null || value === undefined || value === "") {
    return { key, label, kind: "value", display: "—" };
  }
  if (key === "mcp.idle_ttl_seconds" && typeof value === "number") {
    return { key, label, kind: "value", display: `${value} ${t("admin.config.units.seconds")}` };
  }
  const display = typeof value === "object" ? JSON.stringify(value) : String(value);
  return { key, label, kind: "value", display };
}

const groupedSections = computed(() => {
  const buckets = new Map<string, OpsRow[]>();
  const fallback: OpsRow[] = [];

  for (const [key, value] of Object.entries(opsReadonly.value)) {
    const row = toOpsRow(key, value);
    const groupId = OPS_KEY_GROUP[key];
    if (groupId) {
      const list = buckets.get(groupId) ?? [];
      list.push(row);
      buckets.set(groupId, list);
    } else {
      fallback.push(row);
    }
  }

  const sortRows = (list: OpsRow[]) =>
    list.slice().sort((a, b) => (OPS_ORDER.get(a.key) ?? 9999) - (OPS_ORDER.get(b.key) ?? 9999));

  const sections: Array<{ id: string; title: string; rows: OpsRow[] }> = [];
  for (const id of OPS_GROUPS) {
    const list = buckets.get(id);
    if (list?.length) {
      sections.push({ id, title: t(`admin.ops.groups.${id}`), rows: sortRows(list) });
    }
  }
  if (fallback.length) {
    sections.push({
      id: "ops_other",
      title: sections.length ? t("admin.ops.groups.other") : "",
      rows: fallback,
    });
  }
  return sections;
});
</script>

<style scoped>
.ops-page-wrap {
  width: 100%;
}

.ops-page {
  width: 100%;
  max-width: 680px;
  margin: 0 auto;
  padding: 6px 0 44px;
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.ops-head h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  line-height: 1.3;
  color: var(--ink);
}

.pf-cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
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

.ops-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-title {
  margin: 0;
  padding: 0 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
  letter-spacing: 0.01em;
}

.group-card {
  display: flex;
  flex-direction: column;
  border: 0;
  border-radius: 16px;
  background: var(--overlay-bg, var(--bg));
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  min-height: 50px;
  padding: 11px 18px;
  border-bottom: 1px solid var(--line);
}

.row:last-child {
  border-bottom: 0;
}

.meta {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex: none;
}

.field-label {
  display: inline-flex;
  align-items: center;
  font-size: 13.5px;
  font-weight: 500;
  line-height: 20px;
  color: var(--ink);
}

.info-popover {
  display: inline-flex;
  align-items: center;
  line-height: 1;
  flex: none;
}

.info-popover :deep(.atlas-popover) {
  display: inline-flex;
  align-items: center;
  height: auto;
  line-height: 1;
}

.info-trigger {
  display: grid;
  place-items: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 1px solid var(--line-2);
  border-radius: 999px;
  background: transparent;
  color: var(--muted-2);
  font: inherit;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1;
  cursor: help;
  transition: color 140ms ease, border-color 140ms ease, background 140ms ease;
}

.info-trigger:hover,
.info-trigger:focus-visible {
  color: var(--ink);
  border-color: var(--line-strong);
  background: var(--surface-2);
  outline: none;
}

.pop-content {
  display: flex;
  flex-direction: column;
}

.pop-key {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 11.5px;
  color: var(--ink-2);
  word-break: break-all;
}

.control {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  min-width: 0;
  flex: 1;
}

.ro-value {
  display: inline-block;
  max-width: 100%;
  padding: 5px 12px;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12.5px;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  user-select: text;
}

.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 11px;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 12.5px;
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

.session-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.session-link:hover {
  color: var(--blue);
  text-decoration: underline;
}

.err-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
}

.err-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.warn-banner {
  margin: 0;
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

@media (max-width: 640px) {
  .pf-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .row {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }
  .control {
    justify-content: flex-start;
  }
}
</style>
