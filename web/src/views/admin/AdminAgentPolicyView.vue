<template>
  <div class="policy-page-wrap">
    <div class="policy-page">
      <header class="policy-head">
        <h1>{{ t("admin.routes.agentPolicy") }}</h1>
      </header>

      <p v-if="!loaded && (loading || (!error && !hasAttempted))" class="state-muted">{{ t("common.loading") }}</p>
      <div v-else-if="!loaded" class="err-banner" role="alert" data-testid="policy-load-error">
        <span>{{ error || t("common.error.load") }}</span>
        <button type="button" class="btn sm" data-testid="policy-retry-btn" @click="reloadConfig">
          {{ t("common.retry") }}
        </button>
      </div>

      <template v-else-if="ready">
        <div v-if="stale" class="warn-banner" role="status" data-testid="policy-stale-banner">
          <span>{{ t("admin.common.stale") }}</span>
          <button type="button" class="btn sm" @click="reloadConfig">
            {{ t("common.retry") }}
          </button>
        </div>
        <section v-for="group in groups" :key="group.id" class="policy-group">
          <h2 class="group-title">{{ t(group.titleKey) }}</h2>
          <div class="group-card">
            <div
              v-for="field in group.fields"
              :key="field.key"
              class="policy-row"
              :data-policy-key="field.key"
            >
              <div class="field-meta">
                <div class="field-title-line">
                  <span class="field-label">{{ t(field.labelKey) }}</span>
                  <span
                    v-if="field.zeroUnlimited && parsedNumber(field) === 0"
                    class="zero-badge"
                  >
                    {{ t("admin.agentPolicy.unlimited") }}
                  </span>
                </div>
              </div>
              <div class="field-control">
                <template v-if="field.kind === 'enum'">
                  <div class="select-wrap">
                    <AtlasSelect
                      :model-value="String(draft[field.key] ?? 'auto')"
                      :options="permissionOptions"
                      size="sm"
                      :disabled="saving"
                      :aria-label="t(field.labelKey)"
                      @update:model-value="setDraft(field.key, $event)"
                    />
                  </div>
                </template>
                <template v-else>
                  <input
                    :value="draft[field.key]"
                    type="number"
                    :min="field.min"
                    :max="field.max ?? undefined"
                    :step="field.step"
                    class="atlas-input num-input"
                    :aria-label="t(field.labelKey)"
                    :data-testid="`input-${field.key}`"
                    :disabled="saving"
                    @input="setDraft(field.key, ($event.target as HTMLInputElement).value)"
                  />
                  <span v-if="field.unitKey" class="unit-label">{{ t(field.unitKey) }}</span>
                </template>
              </div>
            </div>
          </div>
        </section>

        <AtlasFieldError v-if="clientError" :message="clientError" data-testid="policy-client-error" />

        <div class="policy-foot">
          <button
            type="button"
            class="btn primary"
            :disabled="saving || !isDirty || Boolean(clientError)"
            data-testid="policy-save-btn"
            @click="onSave"
          >
            {{ saving ? t("common.saving") : t("admin.common.saveChanges") }}
          </button>
        </div>
      </template>
      <p v-else class="state-muted">{{ t("common.loading") }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasFieldError from "@/components/feedback/AtlasFieldError.vue";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";

type PolicyKey =
  | "orchestration.max_iterations"
  | "orchestration.subagent_max_iterations"
  | "orchestration.subagent_max_concurrency"
  | "orchestration.subagent_timeout_seconds"
  | "orchestration.subagent_max_summary_chars"
  | "orchestration.compression.trigger_ratio"
  | "orchestration.compression.target_ratio"
  | "orchestration.compaction.retain_ratio"
  | "orchestration.default_permission_level";

interface PolicyField {
  key: PolicyKey;
  kind: "int" | "percent" | "enum";
  labelKey: string;
  unitKey?: string;
  min?: number;
  max?: number | null;
  step?: number;
  zeroUnlimited?: boolean;
}

const groups: Array<{ id: string; titleKey: string; fields: PolicyField[] }> = [
  {
    id: "execution",
    titleKey: "admin.agentPolicy.groups.execution",
    fields: [
      {
        key: "orchestration.max_iterations",
        kind: "int",
        labelKey: "admin.agentPolicy.fields.maxIterations.label",
        unitKey: "admin.config.units.rounds",
        min: 0,
        max: null,
        step: 1,
        zeroUnlimited: true,
      },
      {
        key: "orchestration.subagent_max_iterations",
        kind: "int",
        labelKey: "admin.agentPolicy.fields.subagentMaxIterations.label",
        unitKey: "admin.config.units.rounds",
        min: 0,
        max: null,
        step: 1,
        zeroUnlimited: true,
      },
      {
        key: "orchestration.subagent_max_concurrency",
        kind: "int",
        labelKey: "admin.agentPolicy.fields.subagentMaxConcurrency.label",
        unitKey: "admin.config.units.count",
        min: 1,
        max: 16,
        step: 1,
      },
      {
        key: "orchestration.subagent_timeout_seconds",
        kind: "int",
        labelKey: "admin.agentPolicy.fields.subagentTimeoutSeconds.label",
        unitKey: "admin.config.units.seconds",
        min: 0,
        max: 3600,
        step: 1,
        zeroUnlimited: true,
      },
      {
        key: "orchestration.subagent_max_summary_chars",
        kind: "int",
        labelKey: "admin.agentPolicy.fields.subagentMaxSummaryChars.label",
        unitKey: "admin.config.units.chars",
        min: 2000,
        max: 200000,
        step: 1000,
      },
    ],
  },
  {
    id: "context",
    titleKey: "admin.agentPolicy.groups.context",
    fields: [
      {
        key: "orchestration.compression.trigger_ratio",
        kind: "percent",
        labelKey: "admin.agentPolicy.fields.triggerRatio.label",
        unitKey: "admin.config.units.percent",
        min: 10,
        max: 100,
        step: 1,
      },
      {
        key: "orchestration.compression.target_ratio",
        kind: "percent",
        labelKey: "admin.agentPolicy.fields.targetRatio.label",
        unitKey: "admin.config.units.percent",
        min: 10,
        max: 100,
        step: 1,
      },
      {
        key: "orchestration.compaction.retain_ratio",
        kind: "percent",
        labelKey: "admin.agentPolicy.fields.retainRatio.label",
        unitKey: "admin.config.units.percent",
        min: 0,
        max: 50,
        step: 1,
      },
    ],
  },
  {
    id: "approval",
    titleKey: "admin.agentPolicy.groups.approval",
    fields: [
      {
        key: "orchestration.default_permission_level",
        kind: "enum",
        labelKey: "admin.agentPolicy.fields.defaultPermissionLevel.label",
      },
    ],
  },
];

const allFields = groups.flatMap((g) => g.fields);

const toast = useToast();
const { effective, schema, loading, loaded, error, stale, saving, load, saveMany } = useAdminConfig();
const ready = ref(false);
const hasAttempted = ref(false);
const draft = reactive<Record<string, string>>({});

const permissionOptions = computed(() => [
  { value: "auto", label: t("admin.agentPolicy.permission.auto") },
  { value: "confirm", label: t("admin.agentPolicy.permission.confirm") },
]);

function roundRatio(value: number): number {
  return Math.round(value * 10000) / 10000;
}

function ratioToPercentText(ratio: number): string {
  const pct = Math.round(ratio * 10000) / 100;
  return String(pct);
}

function rawDefaultOf(field: PolicyField): number | string | undefined {
  const item = schema.value.find((s) => s.key === field.key);
  return item?.default as number | string | undefined;
}

function rawEffectiveOf(field: PolicyField): number | string | undefined {
  const val = effective.value[field.key];
  return val !== undefined ? (val as number | string) : rawDefaultOf(field);
}

function rawToDraft(field: PolicyField, raw: number | string | undefined): string {
  if (raw === undefined || raw === null) return "";
  if (field.kind === "percent") return ratioToPercentText(Number(raw));
  return String(raw);
}

function syncDraft() {
  for (const field of allFields) {
    draft[field.key] = rawToDraft(field, rawEffectiveOf(field));
  }
}

function setDraft(key: PolicyKey, value: string) {
  draft[key] = value;
}

function parsedNumber(field: PolicyField): number | null {
  const raw = String(draft[field.key] ?? "").trim();
  if (!raw) return null;
  const num = Number(raw);
  if (!Number.isFinite(num)) return null;
  return num;
}

function parsedPayloadValue(field: PolicyField): number | string | null {
  if (field.kind === "enum") {
    const val = String(draft[field.key] ?? "");
    return val === "auto" || val === "confirm" ? val : null;
  }
  const num = parsedNumber(field);
  if (num === null) return null;
  if (field.kind === "int") {
    if (!Number.isInteger(num)) return null;
    if (field.min != null && num < field.min) return null;
    if (field.max != null && num > field.max) return null;
    return num;
  }
  if (field.min != null && num < field.min) return null;
  if (field.max != null && num > field.max) return null;
  return roundRatio(num / 100);
}

const clientError = computed(() => {
  if (!ready.value) return "";
  for (const field of allFields) {
    if (parsedPayloadValue(field) === null) {
      return t("admin.agentPolicy.errors.invalidField", { field: t(field.labelKey) });
    }
  }
  const trigger = parsedPayloadValue(allFields.find((f) => f.key === "orchestration.compression.trigger_ratio")!) as number;
  const target = parsedPayloadValue(allFields.find((f) => f.key === "orchestration.compression.target_ratio")!) as number;
  const retain = parsedPayloadValue(allFields.find((f) => f.key === "orchestration.compaction.retain_ratio")!) as number;
  if (!(target < trigger)) {
    return t("admin.agentPolicy.errors.targetMustBeLessThanTrigger");
  }
  if (!(retain < trigger)) {
    return t("admin.agentPolicy.errors.retainMustBeLessThanTrigger");
  }
  return "";
});

const isDirty = computed(() => {
  if (!ready.value) return false;
  return allFields.some((field) => draft[field.key] !== rawToDraft(field, rawEffectiveOf(field)));
});

async function reloadConfig() {
  const wasReady = ready.value;
  const ok = await load({ force: true, silent: wasReady });
  hasAttempted.value = true;
  if (ok || (loaded.value && !wasReady)) {
    syncDraft();
    ready.value = true;
  }
}

watch(loaded, (isLoaded) => {
  if (!isLoaded) {
    ready.value = false;
    for (const key of Object.keys(draft)) delete draft[key];
  }
});

async function onSave() {
  if (!ready.value || clientError.value || !isDirty.value) return;
  const values: Record<string, number | string> = {};
  for (const field of allFields) {
    const val = parsedPayloadValue(field);
    if (val === null) return;
    if (draft[field.key] !== rawToDraft(field, rawEffectiveOf(field))) {
      values[field.key] = val;
    }
  }
  if (!Object.keys(values).length) return;
  try {
    const result = await saveMany(values, "agent_policy");
    if (result.aborted) return;
    syncDraft();
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  }
}

onMounted(() => {
  void reloadConfig();
});
</script>

<style scoped>
.policy-page-wrap {
  width: 100%;
}
.policy-page {
  width: 100%;
  max-width: 780px;
  margin: 0 auto;
  padding: 6px 0 44px;
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.policy-head h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  color: var(--ink);
}
.policy-foot {
  display: flex;
  justify-content: flex-end;
}
.policy-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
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
.policy-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
}
.policy-row:last-child {
  border-bottom: 0;
}
.field-meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}
.field-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.field-label {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.zero-badge {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 550;
  background: var(--surface-2);
  color: var(--ink-2);
}
.field-control {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.num-input {
  width: 112px;
  height: 34px;
  padding: 0 12px;
  font-size: 13px;
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.unit-label {
  min-width: 28px;
  font-size: 12.5px;
  color: var(--muted);
}
.select-wrap {
  width: 196px;
}
.state-muted {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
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
@media (max-width: 640px) {
  .policy-row {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  .field-control {
    justify-content: flex-start;
  }
}
</style>
