<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import PersonalLlmDialog, { type ByokProvider } from "@/components/PersonalLlmDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { groupModelsByFamily, modelDescription } from "@/lib/modelPresentation";
import { useAuthStore } from "@/stores/auth";

interface ModelItem {
  id: string;
  model_id?: string;
  credential_source?: "personal" | "platform";
  provider_id: string;
  provider_label?: string;
  display_name: string;
  context_window?: number;
  tool_calling_mode?: string;
}

const auth = useAuthStore();
const models = ref<ModelItem[]>([]);
const byokProviders = ref<ByokProvider[]>([]);
const byokAvailable = ref<boolean | null>(null);
const loading = ref(false);
const error = ref("");
const byokDialogOpen = ref(false);
const byokTargetProvider = ref<string | undefined>(undefined);

const families = computed(() => groupModelsByFamily(models.value));
const configuredProviders = computed(() =>
  byokProviders.value.filter((provider) => provider.configured),
);
const byokActionDisabled = computed(
  () => byokAvailable.value === false && configuredProviders.value.length === 0,
);

function isPersonal(model: ModelItem): boolean {
  return model.credential_source === "personal";
}

function byokProviderIdFor(model: ModelItem): string {
  // Google Cloud 的 Claude / GPT 子通道在 BYOK 配置中统一归并到 google-cloud。
  if (
    model.provider_id === "google-cloud-claude" ||
    model.provider_id === "google-cloud-openai"
  ) {
    return "google-cloud";
  }
  return model.provider_id;
}

function providerSourceLabel(model: ModelItem): string {
  if (model.provider_label) return model.provider_label;
  const targetId = byokProviderIdFor(model);
  return (
    byokProviders.value.find((provider) => provider.provider_id === targetId)?.display_name ||
    targetId
  );
}

function openByokDialog(providerId?: string) {
  byokTargetProvider.value = providerId;
  byokDialogOpen.value = true;
}

function closeByokDialog() {
  byokDialogOpen.value = false;
  byokTargetProvider.value = undefined;
}

function onCardClick(model: ModelItem) {
  if (!isPersonal(model)) return;
  openByokDialog(byokProviderIdFor(model));
}

async function loadModels() {
  const revision = auth.sessionRevision;
  loading.value = true;
  error.value = "";
  try {
    const res = await apiFetch("/api/auth/llm-models");
    if (auth.sessionRevision !== revision) return;
    if (!res.ok) {
      error.value = t("common.error.withStatus", {
        message: t("portal.models.loadFailed"),
        status: res.status,
      });
      return;
    }
    const data = await res.json();
    if (auth.sessionRevision !== revision) return;
    models.value = (data.items || []) as ModelItem[];
  } catch (exc) {
    if (auth.sessionRevision !== revision) return;
    error.value = exc instanceof Error ? exc.message : t("portal.models.loadFailed");
  } finally {
    if (auth.sessionRevision === revision) loading.value = false;
  }
}

async function loadByokSummary() {
  if (!auth.authSessionId) return;
  const revision = auth.sessionRevision;
  try {
    const res = await apiFetch("/api/auth/llm-byok");
    if (!res.ok) return;
    const data = await res.json();
    if (auth.sessionRevision !== revision) return;
    byokAvailable.value = Boolean(data.available);
    byokProviders.value = (data.providers || []) as ByokProvider[];
  } catch {
    // BYOK 概览加载失败不阻断模型列表展示，用户仍可点击按钮在弹窗中重试。
  }
}

async function load() {
  await Promise.all([loadModels(), loadByokSummary()]);
}

function onByokChanged(payload: { providers: ByokProvider[]; available: boolean }) {
  byokProviders.value = payload.providers;
  byokAvailable.value = payload.available;
  void loadModels();
}

function fmtContext(n?: number): string {
  if (!n) return "";
  let size = String(n);
  if (n >= 1_000_000) {
    const millions = n / 1_000_000;
    const text = Number.isInteger(millions)
      ? String(millions)
      : millions.toFixed(2).replace(/0+$/, "").replace(/\.$/, "");
    size = `${text}M`;
  } else if (n >= 1000) {
    size = `${Math.round(n / 1000)}K`;
  }
  return t("portal.models.context", { size });
}

watch(
  () => auth.sessionRevision,
  () => {
    models.value = [];
    byokProviders.value = [];
    byokAvailable.value = null;
    closeByokDialog();
    void load();
  },
);

onMounted(load);
</script>

<template>
  <main class="main">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <h1>{{ t("portal.models.title") }}</h1>
          <div class="pagehead-actions">
            <div class="minirow">
              <div class="m">
                <div class="v">{{ models.length }}</div>
                <div class="l">{{ t("portal.models.statModels") }}</div>
              </div>
              <div class="m">
                <div class="v">{{ families.length }}</div>
                <div class="l">{{ t("portal.models.statProviders") }}</div>
              </div>
            </div>
            <button
              type="button"
              class="btn primary pill"
              :disabled="byokActionDisabled"
              @click="openByokDialog()"
            >
              {{ t("portal.models.configureByok") }}
            </button>
          </div>
        </div>
      </div>

      <div class="wrap">
        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading && !models.length" class="state">{{ t("common.loading") }}</div>
        <div v-else-if="!models.length" class="state">
          <AtlasIcon name="i-cpu" />
          <div>{{ t("portal.models.empty") }}</div>
        </div>

        <template v-else>
          <section v-for="group in families" :key="group.family.id" class="model-family">
            <div class="section-head">
              <img
                v-if="group.family.logo"
                class="family-mark"
                :src="group.family.logo"
                alt=""
              />
              <h2>{{ group.family.label }}</h2>
              <div class="line" />
            </div>
            <div class="cardgrid">
              <article
                v-for="model in group.list"
                :key="model.id"
                class="model-card"
                :class="{ 'model-card--personal': isPersonal(model) }"
                :role="isPersonal(model) ? 'button' : undefined"
                :tabindex="isPersonal(model) ? 0 : undefined"
                :title="
                  isPersonal(model)
                    ? t('portal.models.editProvider', { name: providerSourceLabel(model) })
                    : undefined
                "
                @click="onCardClick(model)"
                @keydown.enter.prevent="onCardClick(model)"
                @keydown.space.prevent="onCardClick(model)"
              >
                <div class="model-card-head">
                  <img
                    v-if="group.family.logo"
                    class="model-logo"
                    :src="group.family.logo"
                    alt=""
                  />
                  <div v-else class="model-logo model-logo-fallback">
                    <AtlasIcon name="i-cpu" />
                  </div>
                  <div class="model-card-title">
                    <h3>{{ model.display_name }}</h3>
                    <div v-if="isPersonal(model)" class="model-pills">
                      <span class="model-pill personal">
                        {{ t("chat.model.personal") }}
                      </span>
                    </div>
                  </div>
                </div>
                <p v-if="modelDescription(model.model_id || model.id)" class="model-desc">
                  {{ modelDescription(model.model_id || model.id) }}
                </p>
                <div v-if="model.context_window || isPersonal(model)" class="model-foot">
                  <span v-if="model.context_window">{{ fmtContext(model.context_window) }}</span>
                  <span v-if="isPersonal(model)" class="model-source">
                    {{ providerSourceLabel(model) }}
                  </span>
                </div>
              </article>
            </div>
          </section>
        </template>
      </div>
    </div>

    <PersonalLlmDialog
      :open="byokDialogOpen"
      :initial-provider-id="byokTargetProvider"
      @close="closeByokDialog"
      @changed="onByokChanged"
    />
  </main>
</template>

<style scoped>
.model-family + .model-family {
  margin-top: 8px;
}
.family-mark {
  width: 18px;
  height: 18px;
  object-fit: contain;
  flex: none;
}
.model-card {
  border: 1px solid var(--line);
  border-radius: var(--r-lg);
  background: var(--bg);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 176px;
}
.model-card--personal {
  cursor: pointer;
  transition: border-color var(--dur-1) var(--ease);
}
.model-card--personal:hover {
  border-color: var(--line-strong);
}
.model-card--personal:focus-visible {
  outline: 2px solid var(--blue-line);
  outline-offset: 2px;
}
.model-card-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
}
.model-logo {
  width: 40px;
  height: 40px;
  padding: 7px;
  border-radius: 12px;
  border: 1px solid var(--line);
  background: #fff;
  object-fit: contain;
  flex: none;
}
.model-logo-fallback {
  display: grid;
  place-items: center;
  color: var(--muted);
  padding: 0;
}
.model-card-title {
  min-width: 0;
  flex: 1;
}
.model-card-title h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 630;
  line-height: 1.35;
  letter-spacing: -0.01em;
}
.model-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.model-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 550;
  line-height: 1;
  background: var(--surface-2);
  color: var(--ink-2);
}
.model-pill.personal {
  background: transparent;
  border: 1px solid color-mix(in srgb, var(--blue) 40%, transparent);
  color: var(--blue);
}
.model-desc {
  margin: 0;
  flex: 1;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--muted);
}
.model-foot {
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--line);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
  font-weight: 550;
  color: var(--ink-2);
}
.model-source {
  color: var(--muted);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
