<template>
  <div class="admin-models">
    <section class="defaults-group" data-testid="model-defaults-card">
      <h2 class="group-title">{{ t("admin.models.defaultsTitle") }}</h2>
      <div v-if="adminConfig.loaded.value && adminConfig.stale.value" class="warn-banner" role="status">
        <span>{{ t("admin.common.stale") }}</span>
        <button type="button" class="btn sm" @click="reloadDefaults">
          {{ t("common.retry") }}
        </button>
      </div>
      <div v-if="!adminConfig.loaded.value && adminConfig.error.value" class="err-banner" role="alert">
        <span>{{ adminConfig.error.value }}</span>
        <button type="button" class="btn sm" @click="reloadDefaults">
          {{ t("common.retry") }}
        </button>
      </div>
      <template v-else-if="defaultsReady">
        <div class="group-card">
          <div class="setting-row">
            <label class="field-label" for="default-model-select">
              {{ t("admin.models.defaultSelectionLabel") }}
            </label>
            <div class="select-wrap">
              <AtlasSelect
                id="default-model-select"
                :model-value="draftDefaultSelection"
                :options="defaultSelectionOptions"
                size="sm"
                :disabled="defaultsSaving || !defaultsReady"
                :aria-label="t('admin.models.defaultSelectionLabel')"
                @update:model-value="draftDefaultSelection = $event"
              />
            </div>
          </div>
          <div class="setting-row">
            <span class="field-label">{{ t("admin.models.allowUserKeysLabel") }}</span>
            <AtlasSwitch
              v-model="draftAllowUserKeys"
              :disabled="defaultsSaving || !defaultsReady"
              :aria-label="t('admin.models.allowUserKeysLabel')"
            />
          </div>
        </div>
        <div class="defaults-foot">
          <button
            type="button"
            class="btn primary"
            :disabled="defaultsSaving || !defaultsDirty"
            data-testid="model-defaults-save"
            @click="saveDefaults"
          >
            {{ t("common.save") }}
          </button>
        </div>
      </template>
      <p v-else class="hint">{{ t("common.loading") }}</p>
    </section>

    <div class="toolbar">
      <AtlasPillSwitch :count="2" :index="activeTab === 'providers' ? 1 : 0">
        <button
          type="button"
          :class="{ active: activeTab === 'models' }"
          @click="activeTab = 'models'"
        >
          {{ t("admin.models.tabModels", { n: models.length }) }}
        </button>
        <button
          type="button"
          :class="{ active: activeTab === 'providers' }"
          @click="activeTab = 'providers'"
        >
          {{ t("admin.models.tabProviders", { n: providers.length }) }}
        </button>
      </AtlasPillSwitch>
    </div>

    <div v-if="error" class="err-banner" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="btn sm" @click="load">{{ t("common.retry") }}</button>
    </div>
    <p v-else-if="loading" class="hint">{{ t("common.loading") }}</p>

    <template v-else-if="activeTab === 'models'">
      <section v-for="group in groupedModels" :key="group.kind" class="kind-group">
        <h3>{{ kindLabel(group.kind) }}</h3>
        <AtlasTable>
          <template #head>
            <tr>
              <th>ID</th>
              <th>{{ t("admin.models.colProvider") }}</th>
              <th>{{ t("agents.colName") }}</th>
              <th>{{ t("admin.models.colEnabled") }}</th>
            </tr>
          </template>
          <tr
            v-for="model in group.models"
            :key="model.id"
            :class="{ 'is-dimmed': !model.enabled || !model.provider_enabled }"
          >
            <td class="mono">{{ model.id }}</td>
            <td>
              <span>{{ model.provider_id }}</span>
              <span v-if="!model.provider_enabled" class="badge-muted">
                {{ t("admin.models.vendorDisabled") }}
              </span>
            </td>
            <td>
              <input
                v-if="group.kind === 'llm'"
                v-model="model.display_name"
                type="text"
                autocomplete="off"
                class="atlas-input model-name-input"
                @change="saveModelName(model)"
              />
              <span v-else>{{ model.display_name }}</span>
            </td>
            <td>
              <button type="button" class="btn sm" @click="toggleModel(model)">
                {{ model.enabled ? t("common.disable") : t("common.enable") }}
              </button>
            </td>
          </tr>
        </AtlasTable>
      </section>
      <p v-if="!groupedModels.length" class="hint">{{ t("admin.models.empty") }}</p>
    </template>

    <section v-else class="kind-group">
      <AtlasTable :empty="!providers.length">
        <template #head>
          <tr>
            <th>ID</th>
            <th>{{ t("agents.colName") }}</th>
            <th>{{ t("admin.models.colProtocol") }}</th>
            <th>{{ t("admin.models.colModelCount") }}</th>
            <th>{{ t("admin.models.colEnabled") }}</th>
          </tr>
        </template>
        <tr
          v-for="provider in providers"
          :key="provider.id"
          :class="{ 'is-dimmed': !provider.enabled }"
        >
          <td class="mono">{{ provider.id }}</td>
          <td>{{ provider.display_name }}</td>
          <td class="mono">{{ provider.kind }}</td>
          <td class="mono">{{ modelCountByProvider.get(provider.id) ?? 0 }}</td>
          <td>
            <button type="button" class="btn sm" @click="toggleProvider(provider)">
              {{ provider.enabled ? t("common.disable") : t("common.enable") }}
            </button>
          </td>
        </tr>
      </AtlasTable>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { apiFetch } from "@/api/client";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { compareText } from "@/lib/formatNumber";

interface ProviderRow {
  id: string;
  display_name: string;
  kind: string;
  enabled: boolean;
}

interface ModelRow {
  id: string;
  kind: string;
  provider_id: string;
  display_name: string;
  saved_display_name: string;
  enabled: boolean;
  provider_enabled: boolean;
}

const KIND_ORDER = ["llm", "image_gen", "embedding", "asr", "tts"];

const activeTab = ref<"models" | "providers">("models");
const providers = ref<ProviderRow[]>([]);
const models = ref<ModelRow[]>([]);
const loading = ref(true);
const error = ref("");

const toast = useToast();
const adminConfig = useAdminConfig();
const defaultsReady = ref(false);
const defaultsSaving = ref(false);
const draftDefaultSelection = ref("");
const draftAllowUserKeys = ref(false);

const enabledLlmModels = computed(() =>
  models.value
    .filter((m) => m.kind === "llm" && m.enabled && m.provider_enabled)
    .slice()
    .sort((a, b) => compareText(a.id, b.id)),
);

const defaultSelectionOptions = computed(() => {
  const opts = [{ value: "auto", label: t("admin.models.defaultAuto") }];
  for (const m of enabledLlmModels.value) {
    opts.push({ value: m.id, label: `${m.display_name || m.id} (${m.id})` });
  }
  if (
    draftDefaultSelection.value !== "" &&
    draftDefaultSelection.value !== "auto" &&
    !opts.some((o) => o.value === draftDefaultSelection.value)
  ) {
    opts.push({ value: draftDefaultSelection.value, label: draftDefaultSelection.value });
  }
  return opts;
});

const savedDefaultSelection = computed(() => {
  const val = adminConfig.effective.value["llm.default_selection"];
  if (val !== undefined && val !== null) return String(val);
  const item = adminConfig.schema.value.find((s) => s.key === "llm.default_selection");
  return item?.default !== undefined && item?.default !== null ? String(item.default) : "";
});
const savedAllowUserKeys = computed(() => {
  const val = adminConfig.effective.value["llm.allow_user_keys"];
  if (typeof val === "boolean") return val;
  const item = adminConfig.schema.value.find((s) => s.key === "llm.allow_user_keys");
  return item?.default === true;
});
const defaultsDirty = computed(
  () =>
    defaultsReady.value &&
    (draftDefaultSelection.value !== savedDefaultSelection.value ||
      draftAllowUserKeys.value !== savedAllowUserKeys.value),
);

function syncDefaults() {
  draftDefaultSelection.value = savedDefaultSelection.value;
  draftAllowUserKeys.value = savedAllowUserKeys.value;
}

async function reloadDefaults() {
  const wasReady = defaultsReady.value;
  const ok = await adminConfig.load({ force: true, silent: wasReady });
  if (ok || (adminConfig.loaded.value && !wasReady)) {
    syncDefaults();
    defaultsReady.value = true;
  }
}

watch(
  () => adminConfig.loaded.value,
  (isLoaded) => {
    if (!isLoaded) defaultsReady.value = false;
  },
);

async function saveDefaults() {
  if (!defaultsReady.value) return;
  const values: Record<string, unknown> = {};
  if (draftDefaultSelection.value && draftDefaultSelection.value !== savedDefaultSelection.value) {
    values["llm.default_selection"] = draftDefaultSelection.value;
  }
  if (draftAllowUserKeys.value !== savedAllowUserKeys.value) {
    values["llm.allow_user_keys"] = draftAllowUserKeys.value;
  }
  if (!Object.keys(values).length) return;
  defaultsSaving.value = true;
  try {
    const result = await adminConfig.saveMany(values);
    if (result.aborted) return;
    syncDefaults();
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  } finally {
    defaultsSaving.value = false;
  }
}

const modelCountByProvider = computed(() => {
  const counts = new Map<string, number>();
  for (const model of models.value) {
    counts.set(model.provider_id, (counts.get(model.provider_id) ?? 0) + 1);
  }
  return counts;
});

const groupedModels = computed(() => {
  const buckets = new Map<string, ModelRow[]>();
  for (const model of models.value) {
    const list = buckets.get(model.kind) ?? [];
    list.push(model);
    buckets.set(model.kind, list);
  }
  const kinds = [
    ...KIND_ORDER.filter((kind) => buckets.has(kind)),
    ...[...buckets.keys()].filter((kind) => !KIND_ORDER.includes(kind)).sort(),
  ];
  return kinds.map((kind) => ({
    kind,
    models: (buckets.get(kind) ?? []).slice().sort((a, b) => {
      if (a.provider_id !== b.provider_id) return compareText(a.provider_id, b.provider_id);
      return compareText(a.id, b.id);
    }),
  }));
});

function kindLabel(kind: string): string {
  const keys: Record<string, string> = {
    llm: "admin.models.kindLlm",
    image_gen: "admin.models.kindImageGen",
    embedding: "admin.models.kindEmbedding",
    asr: "admin.models.kindAsr",
    tts: "admin.models.kindTts",
  };
  return keys[kind] ? t(keys[kind]) : kind;
}

async function responseErrorMessage(res: Response): Promise<string> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message: unknown }).message);
  }
  return t("common.error.withStatus", { message: t("common.error.update"), status: res.status });
}

async function load() {
  loading.value = true;
  error.value = "";
  try {
    const res = await apiFetch("/api/auth/admin/models");
    if (!res.ok) {
      error.value =
        res.status === 403
          ? t("common.error.adminRequired")
          : t("common.error.withStatus", { message: t("common.error.load"), status: res.status });
      return;
    }
    const data = await res.json();
    providers.value = data.providers || [];
    models.value = (data.models || []).map((item: Omit<ModelRow, "saved_display_name">) => ({
      ...item,
      provider_id: item.provider_id || "",
      provider_enabled: item.provider_enabled !== false,
      saved_display_name: item.display_name,
    }));
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("common.error.load");
  } finally {
    loading.value = false;
  }
}

async function patchModel(model: ModelRow, body: Record<string, unknown>): Promise<boolean> {
  error.value = "";
  try {
    const res = await apiFetch(`/api/auth/admin/models/${encodeURIComponent(model.id)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      toast.danger(await responseErrorMessage(res));
      return false;
    }
    const updated = await res.json();
    model.enabled = Boolean(updated.enabled);
    model.display_name = updated.display_name;
    model.saved_display_name = updated.display_name;
    model.provider_enabled = updated.provider_enabled !== false;
    return true;
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.update"));
    return false;
  }
}

async function saveModelName(model: ModelRow) {
  const trimmed = model.display_name.trim();
  if (!trimmed || trimmed === model.saved_display_name) {
    model.display_name = model.saved_display_name;
    return;
  }
  const ok = await patchModel(model, { display_name: trimmed });
  if (!ok) model.display_name = model.saved_display_name;
}

async function toggleModel(model: ModelRow) {
  await patchModel(model, { enabled: !model.enabled });
}

async function patchProvider(provider: ProviderRow, body: Record<string, unknown>): Promise<boolean> {
  error.value = "";
  try {
    const res = await apiFetch(`/api/auth/admin/providers/${encodeURIComponent(provider.id)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      toast.danger(await responseErrorMessage(res));
      return false;
    }
    const updated = await res.json();
    provider.enabled = Boolean(updated.enabled);
    provider.display_name = updated.display_name;
    for (const model of models.value) {
      if (model.provider_id === provider.id) {
        model.provider_enabled = provider.enabled;
      }
    }
    return true;
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.update"));
    return false;
  }
}

async function toggleProvider(provider: ProviderRow) {
  await patchProvider(provider, { enabled: !provider.enabled });
}

onMounted(async () => {
  await Promise.all([load(), reloadDefaults()]);
});
</script>

<style scoped>
.defaults-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 1.5rem;
}
.group-title {
  margin: 0;
  padding: 0 6px;
  font-size: 12px;
  font-weight: 550;
  color: var(--muted);
}
.group-card {
  border-radius: 16px;
  border: 1px solid var(--line);
  background: var(--overlay-bg, var(--bg));
  overflow: hidden;
}
.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
}
.setting-row:last-child {
  border-bottom: 0;
}
.field-label {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.select-wrap {
  width: 340px;
  max-width: 100%;
  flex: none;
}
.defaults-foot {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}
@media (max-width: 640px) {
  .setting-row {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  .select-wrap {
    width: 100%;
  }
}
.toolbar {
  display: flex;
  align-items: center;
  margin-bottom: 1rem;
}
.kind-group {
  margin-bottom: 1.4rem;
}
.kind-group h3 {
  margin: 0 0 0.5rem;
  font-size: 0.95rem;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.err-banner,
.warn-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 12px;
  font-size: 13px;
}
.err-banner {
  background: var(--err-soft);
  color: var(--err);
}
.warn-banner {
  background: var(--surface-2);
  color: var(--ink-2);
}
.model-name-input {
  height: 32px;
  padding: 0 12px;
  font-size: 13px;
}
.badge-muted {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  background: rgba(180, 35, 24, 0.1);
  color: #b42318;
}
.is-dimmed td {
  opacity: 0.65;
}
.err {
  color: #b42318;
}
.hint {
  color: var(--muted, #666);
}
</style>
