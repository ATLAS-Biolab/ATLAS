<template>
  <div class="mcp-tools">
    <p v-if="loading && !catalog" class="mcp-muted">{{ t("resources.mcp.loading") }}</p>
    <p v-else-if="error" class="mcp-error">{{ error }}</p>
    <template v-else-if="catalog">
      <div class="mcp-head">
        <span class="mcp-source" :class="`mcp-source--${catalog.source}`">
          {{ t(`resources.mcp.source.${catalog.source}`) }}
        </span>
        <span class="mcp-meta">
          {{ t("resources.mcp.toolCount", { count: catalog.tools.length, enabled: enabledCount }) }}
        </span>
        <span v-if="catalog.server_name" class="mcp-meta">
          {{ t("resources.mcp.server", { name: catalog.server_name }) }}
        </span>
        <span v-if="catalog.discovered_at" class="mcp-meta">
          {{ t("resources.mcp.discoveredAt", { time: formatDateTime(catalog.discovered_at) || catalog.discovered_at }) }}
        </span>
        <span class="mcp-spacer" />
        <button
          type="button"
          class="atlas-btn atlas-btn-sm atlas-btn-ghost"
          :disabled="loading || !catalog.client_available"
          @click="load(true)"
        >
          {{ loading ? t("resources.mcp.refreshing") : t("resources.mcp.refresh") }}
        </button>
      </div>
      <p v-if="!catalog.client_available" class="mcp-warn">{{ t("resources.mcp.clientUnavailable") }}</p>
      <p v-if="catalog.error" class="mcp-warn">{{ catalog.error }}</p>
      <p v-if="!catalog.tools.length" class="mcp-muted">{{ t("resources.mcp.empty") }}</p>
      <ul v-else class="mcp-list">
        <li
          v-for="tool in catalog.tools"
          :key="tool.remote_name"
          class="mcp-tool"
          :class="{ 'mcp-tool--hidden': !tool.enabled }"
        >
          <div class="mcp-tool-row">
            <code class="mcp-tool-name" :title="tool.registry_name || tool.remote_name">
              {{ tool.title || tool.remote_name }}
            </code>
            <span v-if="tool.read_only" class="mcp-tag mcp-tag--ro">{{ t("resources.mcp.readOnly") }}</span>
            <span v-else class="mcp-tag mcp-tag--rw">{{ t("resources.mcp.write") }}</span>
            <span v-if="tool.destructive" class="mcp-tag mcp-tag--danger">
              {{ t("resources.mcp.destructive") }}
            </span>
            <span v-if="!tool.enabled" class="mcp-tag">{{ t("resources.mcp.hidden") }}</span>
          </div>
          <p v-if="tool.description" class="mcp-tool-desc">{{ tool.description }}</p>
        </li>
      </ul>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { fetchMcpTools, type McpToolCatalog } from "@/composables/useResourceCatalog";
import { t } from "@/i18n";
import { formatDateTime } from "@/lib/formatTime";

const props = defineProps<{ resourceId: string }>();

const catalog = ref<McpToolCatalog | null>(null);
const loading = ref(false);
const error = ref<string | null>(null);

const enabledCount = computed(() => catalog.value?.tools.filter((tool) => tool.enabled).length ?? 0);

async function load(refresh = false): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    catalog.value = await fetchMcpTools(props.resourceId, { refresh });
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("resources.mcp.loadFailed");
  } finally {
    loading.value = false;
  }
}

onMounted(() => void load());
watch(
  () => props.resourceId,
  () => {
    catalog.value = null;
    void load();
  },
);
</script>

<style scoped>
.mcp-tools {
  width: 100%;
  box-sizing: border-box;
  margin-top: 0.25rem;
  padding: 12px 14px;
  border: 0;
  border-radius: 14px;
  background: var(--surface-2, #f5f6f8);
  font-size: 12.5px;
}
.mcp-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line, #e5e7eb);
}
.mcp-spacer {
  flex: 1;
  min-width: 8px;
}
.mcp-meta,
.mcp-muted {
  color: var(--muted, #666);
  font-size: 12px;
}
.mcp-error,
.mcp-warn {
  margin: 0.5rem 0 0;
  color: var(--warn, #b45309);
}
.mcp-error {
  color: var(--err, #b91c1c);
}
.mcp-source {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  background: var(--bg, #fff);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-2);
}
.mcp-source--live {
  background: var(--ok-soft);
  color: var(--ok);
}
.mcp-source--stale,
.mcp-source--static {
  background: var(--warn-soft);
  color: var(--warn);
}
.mcp-source--unavailable {
  background: var(--err-soft);
  color: var(--err);
}
.mcp-list {
  list-style: none;
  margin: 4px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}
.mcp-tool {
  padding: 10px 0;
  border-bottom: 1px solid var(--line, #e5e7eb);
}
.mcp-tool:last-child {
  padding-bottom: 2px;
  border-bottom: 0;
}
.mcp-tool--hidden {
  opacity: 0.55;
}
.mcp-tool-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.mcp-tool-name {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
}
.mcp-tool-desc {
  margin: 4px 0 0;
  color: var(--muted, #666);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-line;
}
.mcp-tag {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  border: 0;
  background: var(--bg, #fff);
  font-size: 11px;
  font-weight: 500;
  color: var(--muted, #666);
}
.mcp-tag--ro {
  background: var(--ok-soft);
  color: var(--ok);
}
.mcp-tag--rw {
  background: var(--warn-soft);
  color: var(--warn);
}
.mcp-tag--danger {
  background: var(--err-soft);
  color: var(--err);
}
</style>
