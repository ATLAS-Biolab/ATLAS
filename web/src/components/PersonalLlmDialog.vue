<template>
  <Teleport to="body">
    <BaseDialog
      class="personal-llm-dialog atlas-controls"
      :open="open"
      :title="t('portal.models.dialogTitle')"
      :dismissible="!saving"
      @close="emit('close')"
    >
      <div v-if="loading && !providers.length" class="byok-state" role="status">
        {{ t("common.loading") }}
      </div>
      <div v-else-if="byokLoadFailed" class="byok-state">
        <button type="button" class="atlas-btn" @click="loadByok(initialProviderId)">
          {{ t("common.retry") }}
        </button>
      </div>
      <form
        v-else-if="providerOptions.length"
        id="personal-llm-form"
        class="byok-form"
        novalidate
        @submit.prevent="saveByok"
      >
        <div class="byok-field">
          <span class="byok-label">{{ t("portal.settings.llm.provider") }}</span>
          <AtlasSelect
            v-model="providerId"
            :aria-label="t('portal.settings.llm.provider')"
            :options="providerOptions"
            :disabled="saving"
          />
        </div>
        <label v-if="isGoogleCloud && currentProvider?.configurable" class="byok-field">
          <span class="byok-label">{{ t("portal.settings.llm.projectId") }}</span>
          <input
            v-model.trim="googleProject"
            class="atlas-input"
            type="text"
            autocomplete="off"
            autocapitalize="none"
            spellcheck="false"
            :placeholder="t('portal.settings.llm.projectIdPlaceholder')"
            :disabled="saving"
          />
        </label>
        <template v-if="isCustom && currentProvider?.configurable">
          <label class="byok-field">
            <span class="byok-label">{{ t("portal.settings.llm.endpointName") }}</span>
            <input
              v-model.trim="customName"
              class="atlas-input"
              type="text"
              autocomplete="off"
              maxlength="60"
              :placeholder="t('portal.settings.llm.endpointNamePlaceholder')"
              :disabled="saving"
            />
          </label>
          <label class="byok-field">
            <span class="byok-label">{{ t("portal.settings.llm.baseUrl") }}</span>
            <input
              v-model.trim="customUrl"
              class="atlas-input"
              type="url"
              autocomplete="off"
              autocapitalize="none"
              spellcheck="false"
              maxlength="2048"
              required
              :disabled="saving"
            />
          </label>
        </template>
        <div v-if="currentProvider?.models.length" class="byok-field">
          <span class="byok-label">{{ t("portal.settings.llm.models") }}</span>
          <div
            class="byok-models"
            :class="{
              'byok-models--grouped': isCustom && groupedModels.length > 0,
              'byok-models--disabled': saving || !currentProvider.configurable,
            }"
            role="group"
            :aria-label="t('portal.settings.llm.models')"
          >
            <div v-if="isCustom && groupedModels.length > 0" class="byok-models-scroll">
              <div v-for="group in groupedModels" :key="group.provider" class="byok-model-group">
                <p class="byok-model-group-title">{{ group.provider }}</p>
                <div class="byok-model-group-grid">
                  <label v-for="item in group.models" :key="item.model_id">
                    <input
                      v-model="selectedModels"
                      class="atlas-check"
                      type="checkbox"
                      :value="item.model_id"
                      :disabled="saving || !currentProvider.configurable"
                    />
                    <span>{{ item.display_name }}</span>
                  </label>
                </div>
              </div>
            </div>
            <div v-else class="byok-models-grid">
              <label v-for="item in currentProvider.models" :key="item.model_id">
                <input
                  v-model="selectedModels"
                  class="atlas-check"
                  type="checkbox"
                  :value="item.model_id"
                  :disabled="saving || !currentProvider.configurable"
                />
                <span>{{ item.display_name }}</span>
              </label>
            </div>
          </div>
        </div>
        <div v-if="isGoogleCloud && currentProvider?.configurable" class="byok-field">
          <div class="byok-field-head">
            <label class="byok-label" for="byok-google-credential">
              {{ t("portal.settings.llm.serviceAccountJson") }}
            </label>
            <button
              type="button"
              class="atlas-btn atlas-btn-ghost byok-import-btn"
              :disabled="saving"
              @click="googleJsonInputRef?.click()"
            >
              {{ t("portal.settings.llm.importJson") }}
            </button>
          </div>
          <textarea
            id="byok-google-credential"
            v-model="apiKey"
            class="atlas-input byok-textarea"
            rows="4"
            autocomplete="off"
            spellcheck="false"
            :disabled="saving"
            :required="requiresNewKey"
            :placeholder="requiresNewKey ? t('portal.settings.llm.serviceAccountPlaceholder') : t('portal.settings.llm.keepKey')"
          />
          <input
            ref="googleJsonInputRef"
            type="file"
            accept="application/json,.json"
            hidden
            @change="onGoogleJsonPicked"
          />
        </div>
        <label v-else-if="currentProvider?.configurable" class="byok-field">
          <span class="byok-label">API Key</span>
          <input
            v-model="apiKey"
            class="atlas-input"
            type="password"
            autocomplete="new-password"
            spellcheck="false"
            :disabled="saving"
            :required="requiresNewKey"
            :placeholder="requiresNewKey ? '' : t('portal.settings.llm.keepKey')"
          />
        </label>
      </form>

      <template
        v-if="!loading && !byokLoadFailed && providerOptions.length && (currentProvider?.configured || currentProvider?.configurable)"
        #footer
      >
        <div class="byok-actions">
          <button
            v-if="currentProvider?.configured"
            type="button"
            class="atlas-btn atlas-btn-ghost"
            :disabled="saving"
            @click="removeByok"
          >
            {{ t("portal.settings.llm.remove") }}
          </button>
          <button
            v-if="currentProvider?.configurable"
            type="submit"
            form="personal-llm-form"
            class="atlas-btn atlas-btn-primary"
            :disabled="!canSaveByok"
          >
            {{ saving ? t("common.saving") : t("portal.settings.llm.saveKey") }}
          </button>
        </div>
      </template>
    </BaseDialog>
  </Teleport>
</template>

<script lang="ts">
export interface ByokModelOption {
  model_id: string;
  display_name: string;
  provider_id?: string;
  provider_name?: string;
}

export interface ByokProvider {
  provider_id: string;
  display_name: string;
  credential_kind?: "api_key" | "google_service_account" | "custom_openai";
  endpoint?: string | null;
  project_id?: string | null;
  configurable: boolean;
  configured: boolean;
  requires_key: boolean;
  models: ByokModelOption[];
  selected_model_ids: string[];
}
</script>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import { apiFetch } from "@/api/client";
import { useModelSelection } from "@/composables/useModelSelection";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

const props = defineProps<{
  open: boolean;
  initialProviderId?: string;
}>();

const emit = defineEmits<{
  close: [];
  changed: [payload: { providers: ByokProvider[]; available: boolean }];
}>();

const auth = useAuthStore();
const toast = useToast();
const { refreshModels } = useModelSelection();

const providers = ref<ByokProvider[]>([]);
const byokAvailable = ref<boolean | null>(null);
const byokLoadFailed = ref(false);
const loading = ref(false);
const providerId = ref("");
const selectedModels = ref<string[]>([]);
const apiKey = ref("");
const googleProject = ref("");
const customName = ref("");
const customUrl = ref("");
const saving = ref(false);
const googleJsonInputRef = ref<HTMLInputElement | null>(null);

const GOOGLE_PROJECT_RE = /^(?:[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20})$/;
const MAX_GOOGLE_JSON_BYTES = 32 * 1024;

const providerOptions = computed(() =>
  providers.value.map((p) => ({
    value: p.provider_id,
    label:
      p.credential_kind === "custom_openai"
        ? p.configured
          ? t("portal.settings.llm.customProviderLabel", { name: p.display_name })
          : t("portal.settings.llm.addCustomOpenAi")
        : p.display_name,
  })),
);

const currentProvider = computed(() =>
  providers.value.find((p) => p.provider_id === providerId.value),
);
const isGoogleCloud = computed(
  () => currentProvider.value?.credential_kind === "google_service_account",
);
const isCustom = computed(() => currentProvider.value?.credential_kind === "custom_openai");

function extractGoogleProjectId(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (parsed.type !== "service_account" || typeof parsed.project_id !== "string") return null;
    const project = parsed.project_id.trim();
    return GOOGLE_PROJECT_RE.test(project) ? project : null;
  } catch {
    return null;
  }
}

async function onGoogleJsonPicked(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  if (file.size > MAX_GOOGLE_JSON_BYTES) {
    toast.danger(t("portal.settings.llm.invalidServiceAccountJson"));
    return;
  }
  const text = (await file.text()).trim();
  const detected = extractGoogleProjectId(text);
  if (!detected) {
    toast.danger(t("portal.settings.llm.invalidServiceAccountJson"));
    return;
  }
  apiKey.value = text;
  googleProject.value = detected;
}

const groupedModels = computed(() => {
  const models = currentProvider.value?.models ?? [];
  if (!isCustom.value || !models.some((m) => m.provider_name)) return [];
  const groups = new Map<string, ByokModelOption[]>();
  for (const model of models) {
    const label = model.provider_name || model.provider_id || "";
    const list = groups.get(label);
    if (list) list.push(model);
    else groups.set(label, [model]);
  }
  return [...groups.entries()].map(([provider, list]) => ({ provider, models: list }));
});

const effectiveGoogleProject = computed(() => {
  const explicit = googleProject.value.trim();
  if (explicit) return explicit;
  return extractGoogleProjectId(apiKey.value) ?? "";
});

const requiresNewKey = computed(
  () =>
    currentProvider.value?.requires_key ||
    (isGoogleCloud.value &&
      googleProject.value.trim() !== (currentProvider.value?.project_id ?? "")) ||
    (isCustom.value &&
      customUrl.value.replace(/\/+$/, "") !== (currentProvider.value?.endpoint ?? "")),
);

const canSaveByok = computed(() => {
  if (
    !currentProvider.value?.configurable ||
    saving.value ||
    (requiresNewKey.value && !apiKey.value.trim())
  ) {
    return false;
  }
  if (selectedModels.value.length === 0) return false;
  if (isGoogleCloud.value) {
    return GOOGLE_PROJECT_RE.test(effectiveGoogleProject.value);
  }
  if (isCustom.value) {
    return /^https:\/\//i.test(customUrl.value);
  }
  return true;
});

watch(apiKey, (value) => {
  if (!isGoogleCloud.value) return;
  const detected = extractGoogleProjectId(value);
  if (detected && !googleProject.value.trim()) {
    googleProject.value = detected;
  }
});

watch(currentProvider, (provider, previous) => {
  selectedModels.value =
    provider?.models
      .filter((model) => provider.selected_model_ids.includes(model.model_id))
      .map((model) => model.model_id) ?? [];
  apiKey.value = "";
  googleProject.value = provider?.project_id ?? "";
  customName.value =
    provider?.credential_kind === "custom_openai" && provider.configured
      ? provider.display_name
      : "";
  customUrl.value =
    provider?.credential_kind === "custom_openai" ? (provider.endpoint ?? "") : "";
  if (
    byokAvailable.value &&
    provider &&
    !provider.configurable &&
    (provider.provider_id !== previous?.provider_id || previous?.configurable)
  ) {
    toast.warning(t("portal.settings.llm.providerUnavailable"));
  }
});

watch(
  () => auth.sessionRevision,
  () => {
    providers.value = [];
    providerId.value = "";
    apiKey.value = "";
    googleProject.value = "";
    customName.value = "";
    customUrl.value = "";
    byokAvailable.value = null;
    byokLoadFailed.value = false;
  },
);

async function loadByok(preferredProviderId?: string) {
  if (!auth.authSessionId) return;
  const revision = auth.sessionRevision;
  byokLoadFailed.value = false;
  loading.value = true;
  try {
    const res = await apiFetch("/api/auth/llm-byok");
    if (!res.ok) throw new Error();
    const settings = await res.json();
    if (auth.sessionRevision !== revision) return;
    byokAvailable.value = Boolean(settings.available);
    providers.value = settings.providers || [];
    if (
      preferredProviderId &&
      providers.value.some((p) => p.provider_id === preferredProviderId)
    ) {
      providerId.value = preferredProviderId;
    } else if (!currentProvider.value) {
      providerId.value = providers.value[0]?.provider_id || "";
    }
    if (!byokAvailable.value) toast.warning(t("portal.settings.llm.unavailable"));
    else if (!providers.value.length) toast.warning(t("portal.settings.llm.empty"));
  } catch {
    if (auth.sessionRevision !== revision) return;
    byokLoadFailed.value = true;
    toast.danger(t("portal.settings.llm.loadFailed"));
  } finally {
    loading.value = false;
  }
}

async function saveByok() {
  if (!canSaveByok.value) return;
  const key = apiKey.value.trim();
  const project = googleProject.value.trim();
  apiKey.value = "";
  await updateByok("POST", {
    provider_id: providerId.value,
    model_ids: selectedModels.value,
    ...(isGoogleCloud.value && project ? { project_id: project } : {}),
    ...(isCustom.value ? { base_url: customUrl.value } : {}),
    ...(isCustom.value && customName.value ? { display_name: customName.value } : {}),
    ...(key ? { api_key: key } : {}),
  });
}

async function removeByok() {
  await updateByok("DELETE");
}

async function updateByok(method: "POST" | "DELETE", body?: object) {
  const revision = auth.sessionRevision;
  const url =
    method === "POST"
      ? "/api/auth/llm-byok"
      : `/api/auth/llm-byok/${encodeURIComponent(providerId.value)}`;
  saving.value = true;
  try {
    const res = await apiFetch(url, {
      method,
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (!res.ok) {
      const failure = await res.json().catch(() => undefined);
      if (auth.sessionRevision !== revision) return;
      toast.danger(
        failure?.detail?.code === "byok_unsafe_endpoint"
          ? t("portal.settings.llm.unsafeEndpoint")
          : t("common.error.save"),
      );
      return;
    }
    const result = method === "POST" ? await res.json().catch(() => undefined) : undefined;
    if (auth.sessionRevision !== revision) return;
    const savedProviderId =
      typeof result?.provider_id === "string" && result.provider_id
        ? result.provider_id
        : providerId.value;
    if (method === "POST" && savedProviderId) {
      providerId.value = savedProviderId;
    }
    toast.success(
      t(method === "POST" ? "portal.settings.llm.saved" : "portal.settings.llm.removed"),
    );
    const [, models] = await Promise.allSettled([
      loadByok(method === "POST" ? savedProviderId : undefined),
      refreshModels(),
    ]);
    if (auth.sessionRevision !== revision) return;
    if (models.status === "rejected" && !byokLoadFailed.value) {
      toast.danger(t("portal.models.loadFailed"));
    }
    emit("changed", {
      providers: providers.value,
      available: Boolean(byokAvailable.value),
    });
    emit("close");
  } catch {
    if (auth.sessionRevision !== revision) return;
    toast.danger(t("common.error.save"));
  } finally {
    saving.value = false;
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      apiKey.value = "";
      void loadByok(props.initialProviderId);
    } else {
      apiKey.value = "";
    }
  },
);

onMounted(() => {
  if (props.open) void loadByok(props.initialProviderId);
});
</script>

<style scoped>
.personal-llm-dialog :deep(.dialog) {
  width: min(100%, 40rem);
  padding: 0;
}

.personal-llm-dialog :deep(.dialog-header) {
  margin: 0;
  padding: 18px 22px 14px;
  align-items: center;
}

.personal-llm-dialog :deep(.dialog-header h3) {
  font-size: 16px;
  font-weight: 650;
  line-height: 28px;
}

.personal-llm-dialog :deep(.close-btn:hover) {
  background: var(--atlas-surface-hover);
  color: var(--atlas-fg);
}

.personal-llm-dialog :deep(.dialog-body) {
  display: block;
  padding: 4px 22px 16px;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.personal-llm-dialog :deep(footer) {
  margin: 0;
  padding: 4px 22px 18px;
  flex: none;
}

.byok-state {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 112px;
  color: var(--atlas-fg-muted);
  font-size: 13.5px;
}

.byok-form {
  display: grid;
  gap: 16px;
  min-width: 0;
}

.byok-field {
  display: grid;
  gap: 8px;
  min-width: 0;
}

.byok-label {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--atlas-fg);
}

.byok-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.personal-llm-dialog :deep(.atlas-input) {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  height: 38px;
  padding: 0 15px;
  font-size: 14px;
  line-height: 36px;
  border-radius: 999px;
  background: var(--bg, var(--atlas-input-bg));
  color: var(--ink, var(--atlas-fg));
  border: 1px solid var(--line, var(--atlas-border));
  box-shadow: none;
  transition: border-color 0.15s ease;
}

.personal-llm-dialog :deep(.atlas-input:hover:not(:focus):not(:disabled)) {
  border-color: var(--line-strong, var(--atlas-border-strong));
}

.personal-llm-dialog :deep(.atlas-input:focus),
.personal-llm-dialog :deep(.atlas-input:focus-visible) {
  outline: none;
  background: var(--bg, var(--atlas-input-bg));
  border-color: var(--line-strong, var(--atlas-border-strong));
  box-shadow: none;
}

.personal-llm-dialog :deep(.atlas-input:disabled) {
  opacity: 0.6;
  cursor: not-allowed;
}

.personal-llm-dialog :deep(.byok-textarea) {
  height: auto;
  min-height: 96px;
  padding: 10px 14px;
  border-radius: 16px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
  resize: vertical;
}

.personal-llm-dialog :deep(.atlas-select-trigger.atlas-select-trigger) {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  min-height: 38px;
  height: 38px;
  padding: 0 15px;
  border-radius: 999px;
  font-size: 14px;
  background: var(--bg, var(--atlas-input-bg));
  border: 1px solid var(--line, var(--atlas-border));
  transition: border-color 0.15s ease;
}

.personal-llm-dialog :deep(.atlas-select-trigger:hover:not(:disabled)) {
  border-color: var(--line-strong, var(--atlas-border-strong));
}

.personal-llm-dialog :deep(.atlas-select-trigger:focus),
.personal-llm-dialog :deep(.atlas-select-trigger:focus-visible),
.personal-llm-dialog :deep(.atlas-select-root.open .atlas-select-trigger) {
  background: var(--bg, var(--atlas-input-bg));
  border-color: var(--line-strong, var(--atlas-border-strong));
  box-shadow: none;
}

.personal-llm-dialog :deep(.atlas-select-value) {
  flex: 1;
}

.personal-llm-dialog :deep(.atlas-btn) {
  height: 34px;
  padding: 0 16px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  box-shadow: none;
}

.personal-llm-dialog :deep(.atlas-btn-ghost) {
  background: var(--atlas-surface);
  border: 1px solid var(--atlas-border);
  color: var(--atlas-fg);
}

.personal-llm-dialog :deep(.atlas-btn-ghost:hover:not(:disabled)) {
  background: var(--atlas-surface-hover);
  border-color: var(--atlas-border-strong);
}

.personal-llm-dialog :deep(.atlas-btn-primary) {
  border-color: transparent;
}

.personal-llm-dialog :deep(.atlas-btn:focus-visible) {
  outline: none;
  box-shadow: 0 0 0 3px var(--atlas-accent-muted);
}

.personal-llm-dialog :deep(.byok-import-btn) {
  height: 28px;
  padding: 0 12px;
  font-size: 12px;
}

.byok-models {
  min-width: 0;
  padding: 10px 14px;
  border: 1px solid var(--line, var(--atlas-border));
  border-radius: 16px;
  background: var(--surface, var(--atlas-surface));
}

.byok-models--grouped {
  padding: 12px 6px 12px 14px;
}

.byok-models--disabled {
  opacity: 0.65;
}

.byok-models-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr));
  gap: 4px 16px;
}

.byok-models-scroll {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 220px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 2px 10px 2px 0;
}

.byok-model-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.byok-model-group-title {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--atlas-fg-muted);
}

.byok-model-group-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr));
  gap: 4px 16px;
}

.byok-models label {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 30px;
  overflow-wrap: anywhere;
  font-size: 13.5px;
  font-weight: 450;
  color: var(--atlas-fg);
  cursor: pointer;
}

.byok-models--disabled label {
  cursor: not-allowed;
}

.byok-models input {
  flex: none;
  margin: 0;
}

.byok-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  width: 100%;
}
</style>
