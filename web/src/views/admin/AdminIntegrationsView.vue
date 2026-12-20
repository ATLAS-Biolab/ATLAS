<template>
  <div class="int-page-wrap">
    <div class="int-page">
      <header class="int-head">
        <h1>{{ t("admin.routes.integrations") }}</h1>
      </header>

      <p v-if="!loaded && (loading || (!error && !hasAttempted))" class="state-muted">{{ t("common.loading") }}</p>
      <div v-else-if="!loaded" class="err-banner" role="alert" data-testid="int-load-error">
        <span>{{ error || t("common.error.load") }}</span>
        <button type="button" class="btn sm" data-testid="int-retry-btn" @click="reloadConfig">
          {{ t("common.retry") }}
        </button>
      </div>

      <template v-else-if="ready">
        <div v-if="stale" class="warn-banner banner-row" role="status">
          <span>{{ t("admin.common.stale") }}</span>
          <button type="button" class="btn sm" @click="reloadConfig">
            {{ t("common.retry") }}
          </button>
        </div>
        <div v-if="statusError" class="warn-banner banner-row" role="alert">
          <span>{{ statusError }}</span>
          <button type="button" class="btn sm" @click="refreshStatus">
            {{ t("common.retry") }}
          </button>
        </div>

      <!-- Search -->
      <section class="int-group" data-testid="int-search-card">
        <h2 class="group-title">{{ t("admin.integrations.tabs.search") }}</h2>
        <p v-if="searchOverridden" class="warn-banner">
          {{ t("admin.integrations.search.extensionOverrideNotice") }}
        </p>
        <div class="group-card">
          <div class="int-row">
            <label class="field-label" for="search-provider-select">
              {{ t("admin.integrations.search.providerLabel") }}
            </label>
            <div class="select-wrap">
              <AtlasSelect
                id="search-provider-select"
                :model-value="draftSearch"
                :options="searchOptions"
                size="sm"
                :disabled="saving"
                @update:model-value="draftSearch = $event"
              />
            </div>
          </div>
          <div v-if="searchProviders.length" class="int-row">
            <div class="provider-badges">
              <span
                v-for="prov in searchProviders"
                :key="prov.id"
                class="status-pill"
                :data-state="prov.configured ? 'verified' : 'unconfigured'"
              >
                <span class="status-dot" />
                {{ prov.id }}: {{ prov.configured ? t("admin.ops.configured") : t("admin.ops.notConfigured") }}
              </span>
            </div>
          </div>
        </div>
        <div class="group-foot">
          <button
            type="button"
            class="btn primary"
            :disabled="saving || !searchDirty"
            data-testid="search-save-btn"
            @click="saveSearch"
          >
            {{ t("common.save") }}
          </button>
        </div>
      </section>

      <!-- Email SMTP -->
      <section class="int-group" data-testid="int-email-card">
        <h2 class="group-title">{{ t("admin.integrations.tabs.email") }}</h2>
        <div class="group-card">
          <div class="int-row">
            <div class="status-head">
              <div class="title-row">
                <span class="field-label">{{ t("admin.integrations.email.title") }}</span>
                <span class="status-pill" :data-state="emailStatus">
                  <span class="status-dot" />
                  {{ statusLabel(emailStatus) }}
                </span>
              </div>
              <p v-if="status?.email.last_error" class="err-inline">{{ status.email.last_error }}</p>
            </div>
            <div class="row-actions">
              <button
                type="button"
                class="btn sm"
                :disabled="testingEmail || saving || !status || emailStatus === 'unconfigured' || emailStatus === 'unknown'"
                data-testid="email-test-btn"
                @click="testEmail"
              >
                {{ testingEmail ? t("admin.integrations.testing") : t("admin.integrations.testConnection") }}
              </button>
              <button
                type="button"
                class="btn sm"
                :disabled="saving"
                data-testid="email-toggle-edit"
                @click="toggleEmailEdit"
              >
                {{ emailExpanded ? t("common.cancel") : t("admin.integrations.configure") }}
              </button>
            </div>
          </div>

          <form v-if="emailExpanded" class="conn-form" @submit.prevent="saveEmail">
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.email.smtp") }}</span>
              <input v-model="emailDraft.smtp" type="text" class="atlas-input input-ctrl" placeholder="smtp.example.com" />
            </label>
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.email.port") }}</span>
              <input v-model="emailDraft.port" type="number" min="1" max="65535" class="atlas-input num-ctrl" />
            </label>
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.email.from") }}</span>
              <input v-model="emailDraft.from" type="email" class="atlas-input input-ctrl" placeholder="noreply@example.com" />
            </label>
            <div class="int-row">
              <span class="field-label">{{ t("admin.integrations.email.password") }}</span>
              <div class="secret-row input-ctrl">
                <input
                  v-model="emailDraft.password"
                  type="password"
                  autocomplete="new-password"
                  class="atlas-input"
                  :disabled="emailClearPassword"
                  :placeholder="emailPasswordPlaceholder"
                />
                <button
                  v-if="emailPasswordConfigured"
                  type="button"
                  class="btn sm"
                  @click="emailClearPassword = !emailClearPassword"
                >
                  {{ emailClearPassword ? t("common.cancel") : t("admin.integrations.clearSecret") }}
                </button>
              </div>
            </div>
            <div class="form-foot">
              <button type="submit" class="btn primary" :disabled="saving" data-testid="email-save-btn">
                {{ t("common.save") }}
              </button>
            </div>
          </form>
        </div>
      </section>

      <!-- Object Storage S3 -->
      <section class="int-group" data-testid="int-storage-card">
        <h2 class="group-title">{{ t("admin.integrations.tabs.storage") }}</h2>
        <div class="group-card">
          <div class="int-row">
            <div class="status-head">
              <div class="title-row">
                <span class="field-label">{{ t("admin.integrations.storage.title") }}</span>
                <span class="status-pill" :data-state="storageStatus">
                  <span class="status-dot" />
                  {{ statusLabel(storageStatus) }}
                </span>
              </div>
              <p v-if="status?.storage.last_error" class="err-inline">{{ status.storage.last_error }}</p>
            </div>
            <div class="row-actions">
              <button
                type="button"
                class="btn sm"
                :disabled="testingStorage || saving || !status || storageStatus === 'unconfigured' || storageStatus === 'unknown'"
                data-testid="storage-test-btn"
                @click="testStorage"
              >
                {{ testingStorage ? t("admin.integrations.testing") : t("admin.integrations.testConnection") }}
              </button>
              <button
                type="button"
                class="btn sm"
                :disabled="saving"
                data-testid="storage-toggle-edit"
                @click="toggleStorageEdit"
              >
                {{ storageExpanded ? t("common.cancel") : t("admin.integrations.configure") }}
              </button>
            </div>
          </div>

          <form v-if="storageExpanded" class="conn-form" @submit.prevent="saveStorage">
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.storage.endpoint") }}</span>
              <input v-model="storageDraft.endpoint" type="text" class="atlas-input input-ctrl" placeholder="https://s3.example.com" />
            </label>
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.storage.region") }}</span>
              <input v-model="storageDraft.region" type="text" class="atlas-input input-ctrl" placeholder="us-east-1" />
            </label>
            <label class="int-row">
              <span class="field-label">{{ t("admin.integrations.storage.bucket") }}</span>
              <input v-model="storageDraft.bucket" type="text" class="atlas-input input-ctrl" placeholder="atlas-assets" />
            </label>
            <div class="int-row">
              <span class="field-label">{{ t("admin.integrations.storage.accessKeyId") }}</span>
              <div class="secret-row input-ctrl">
                <input
                  v-model="storageDraft.accessKeyId"
                  type="password"
                  autocomplete="new-password"
                  class="atlas-input"
                  :disabled="storageClearAk"
                  :placeholder="storageAkPlaceholder"
                />
                <button
                  v-if="storageAkConfigured"
                  type="button"
                  class="btn sm"
                  @click="storageClearAk = !storageClearAk"
                >
                  {{ storageClearAk ? t("common.cancel") : t("admin.integrations.clearSecret") }}
                </button>
              </div>
            </div>
            <div class="int-row">
              <span class="field-label">{{ t("admin.integrations.storage.secretAccessKey") }}</span>
              <div class="secret-row input-ctrl">
                <input
                  v-model="storageDraft.secretAccessKey"
                  type="password"
                  autocomplete="new-password"
                  class="atlas-input"
                  :disabled="storageClearSk"
                  :placeholder="storageSkPlaceholder"
                />
                <button
                  v-if="storageSkConfigured"
                  type="button"
                  class="btn sm"
                  @click="storageClearSk = !storageClearSk"
                >
                  {{ storageClearSk ? t("common.cancel") : t("admin.integrations.clearSecret") }}
                </button>
              </div>
            </div>
            <div class="form-foot">
              <button type="submit" class="btn primary" :disabled="saving" data-testid="storage-save-btn">
                {{ t("common.save") }}
              </button>
            </div>
          </form>
        </div>
      </section>
      </template>
      <p v-else class="state-muted">{{ t("common.loading") }}</p>

      <!-- Plugins & MCP -->
      <section class="int-group" data-testid="int-plugins-card">
        <h2 class="group-title">{{ t("admin.integrations.tabs.plugins") }}</h2>
        <AdminPluginPacksView embedded />
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AdminPluginPacksView from "./AdminPluginPacksView.vue";
import {
  fetchAdminIntegrationsStatus,
  testAdminEmailIntegration,
  testAdminStorageIntegration,
} from "@/api/admin";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { secretConfigured, secretPatchValue } from "@/lib/secretConfig";

type ConnState = "unconfigured" | "configured" | "verified" | "failed" | "unknown";

interface IntegrationsStatus {
  email: { status: ConnState; last_tested_at: string | null; last_error: string };
  storage: { status: ConnState; last_tested_at: string | null; last_error: string };
  search: {
    effective_provider: string;
    overridden_by_extension: boolean;
    providers: Array<{ id: string; configured: boolean }>;
  };
}

const toast = useToast();
const { effective, schema, opsReadonly, loading, loaded, error, stale, saving, load, save, saveMany } = useAdminConfig();
const ready = ref(false);
const hasAttempted = ref(false);
const status = ref<IntegrationsStatus | null>(null);
const statusError = ref("");
let statusSeq = 0;
const testingEmail = ref(false);
const testingStorage = ref(false);
const emailExpanded = ref(false);
const storageExpanded = ref(false);

function effectiveOrDefault(key: string): string {
  const val = effective.value[key];
  if (val !== undefined && val !== null) return String(val);
  const item = schema.value.find((s) => s.key === key);
  return item?.default !== undefined && item?.default !== null ? String(item.default) : "";
}

const draftSearch = ref("");
const searchOptions = [
  { value: "tavily", label: "Tavily" },
  { value: "anysearch", label: "AnySearch" },
  { value: "doubao", label: "Doubao" },
  { value: "duckduckgo", label: "DuckDuckGo" },
];
const searchOverridden = computed(
  () =>
    status.value?.search.overridden_by_extension ??
    Boolean(opsReadonly.value["search.provider_overridden_by_extension"]),
);
const searchProviders = computed(() =>
  status.value && !statusError.value ? status.value.search.providers : [],
);
const searchDirty = computed(() => draftSearch.value !== effectiveOrDefault("search.provider"));

const emailDraft = reactive({ smtp: "", port: "", from: "", password: "" });
const emailClearPassword = ref(false);
const storageDraft = reactive({ endpoint: "", region: "", bucket: "", accessKeyId: "", secretAccessKey: "" });
const storageClearAk = ref(false);
const storageClearSk = ref(false);

const emailPasswordConfigured = computed(() => secretConfigured(effective.value["email.password"]));
const storageAkConfigured = computed(() => secretConfigured(effective.value["storage.access_key_id"]));
const storageSkConfigured = computed(() => secretConfigured(effective.value["storage.secret_access_key"]));

const emailPasswordPlaceholder = computed(() =>
  emailClearPassword.value
    ? t("admin.integrations.willClear")
    : emailPasswordConfigured.value
      ? t("admin.integrations.keepUnchanged")
      : "",
);
const storageAkPlaceholder = computed(() =>
  storageClearAk.value
    ? t("admin.integrations.willClear")
    : storageAkConfigured.value
      ? t("admin.integrations.keepUnchanged")
      : "",
);
const storageSkPlaceholder = computed(() =>
  storageClearSk.value
    ? t("admin.integrations.willClear")
    : storageSkConfigured.value
      ? t("admin.integrations.keepUnchanged")
      : "",
);

const emailStatus = computed<ConnState>(() =>
  statusError.value || !status.value ? "unknown" : status.value.email.status,
);
const storageStatus = computed<ConnState>(() =>
  statusError.value || !status.value ? "unknown" : status.value.storage.status,
);
const emailDirty = computed(
  () =>
    emailDraft.smtp !== String(effective.value["email.smtp"] ?? "") ||
    emailDraft.port !== effectiveOrDefault("email.port") ||
    emailDraft.from !== String(effective.value["email.from"] ?? "") ||
    emailDraft.password !== "" ||
    emailClearPassword.value,
);
const storageDirty = computed(
  () =>
    storageDraft.endpoint !== String(effective.value["storage.endpoint"] ?? "") ||
    storageDraft.region !== String(effective.value["storage.region"] ?? "") ||
    storageDraft.bucket !== String(effective.value["storage.bucket"] ?? "") ||
    storageDraft.accessKeyId !== "" ||
    storageDraft.secretAccessKey !== "" ||
    storageClearAk.value ||
    storageClearSk.value,
);

function statusLabel(state: ConnState): string {
  return t(`admin.integrations.status.${state}`);
}

function syncSearchDraft() {
  draftSearch.value = effectiveOrDefault("search.provider");
}

function syncEmailDraft() {
  emailDraft.smtp = String(effective.value["email.smtp"] ?? "");
  emailDraft.port = effectiveOrDefault("email.port");
  emailDraft.from = String(effective.value["email.from"] ?? "");
  emailDraft.password = "";
  emailClearPassword.value = false;
}

function syncStorageDraft() {
  storageDraft.endpoint = String(effective.value["storage.endpoint"] ?? "");
  storageDraft.region = String(effective.value["storage.region"] ?? "");
  storageDraft.bucket = String(effective.value["storage.bucket"] ?? "");
  storageDraft.accessKeyId = "";
  storageDraft.secretAccessKey = "";
  storageClearAk.value = false;
  storageClearSk.value = false;
}

function syncAllDrafts() {
  syncSearchDraft();
  syncEmailDraft();
  syncStorageDraft();
}

function toggleEmailEdit() {
  if (emailExpanded.value) {
    syncEmailDraft();
    emailExpanded.value = false;
  } else {
    syncEmailDraft();
    emailExpanded.value = true;
  }
}

function toggleStorageEdit() {
  if (storageExpanded.value) {
    syncStorageDraft();
    storageExpanded.value = false;
  } else {
    syncStorageDraft();
    storageExpanded.value = true;
  }
}

async function refreshStatus() {
  const seq = ++statusSeq;
  statusError.value = "";
  try {
    const res = await fetchAdminIntegrationsStatus();
    if (seq !== statusSeq) return;
    if (res.ok) {
      const data = (await res.json()) as IntegrationsStatus;
      if (seq !== statusSeq) return;
      status.value = data;
    } else {
      status.value = null;
      statusError.value = t("common.error.withStatus", {
        message: t("admin.integrations.statusLoadFailed"),
        status: res.status,
      });
    }
  } catch (exc) {
    if (seq !== statusSeq) return;
    status.value = null;
    statusError.value = exc instanceof Error ? exc.message : t("admin.integrations.statusLoadFailed");
  }
}

async function reloadConfig() {
  const wasReady = ready.value;
  const [ok] = await Promise.all([load({ force: true, silent: wasReady }), refreshStatus()]);
  hasAttempted.value = true;
  if (!wasReady && (ok || loaded.value)) {
    syncAllDrafts();
    ready.value = true;
  } else if (ok) {
    if (!searchDirty.value) syncSearchDraft();
    if (!emailExpanded.value || !emailDirty.value) syncEmailDraft();
    if (!storageExpanded.value || !storageDirty.value) syncStorageDraft();
  }
}

watch(loaded, (isLoaded) => {
  if (!isLoaded) {
    statusSeq += 1;
    ready.value = false;
    status.value = null;
    statusError.value = "";
    draftSearch.value = "";
    emailExpanded.value = false;
    storageExpanded.value = false;
    emailDraft.smtp = "";
    emailDraft.port = "";
    emailDraft.from = "";
    emailDraft.password = "";
    emailClearPassword.value = false;
    storageDraft.endpoint = "";
    storageDraft.region = "";
    storageDraft.bucket = "";
    storageDraft.accessKeyId = "";
    storageDraft.secretAccessKey = "";
    storageClearAk.value = false;
    storageClearSk.value = false;
  }
});

async function saveSearch() {
  try {
    const result = await save("search.provider", draftSearch.value);
    if (result.aborted) return;
    syncSearchDraft();
    await refreshStatus();
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  }
}

async function saveEmail() {
  const port = Number(emailDraft.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    toast.danger(t("admin.integrations.email.invalidPort"));
    return;
  }
  const values: Record<string, unknown> = {
    "email.smtp": emailDraft.smtp.trim(),
    "email.port": port,
    "email.from": emailDraft.from.trim(),
  };
  const pw = secretPatchValue(emailDraft.password, { clear: emailClearPassword.value });
  if (pw.send) values["email.password"] = pw.value;
  try {
    const result = await saveMany(values, "email");
    if (result.aborted) return;
    syncEmailDraft();
    await refreshStatus();
    emailExpanded.value = false;
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  }
}

async function saveStorage() {
  const values: Record<string, unknown> = {
    "storage.endpoint": storageDraft.endpoint.trim(),
    "storage.region": storageDraft.region.trim(),
    "storage.bucket": storageDraft.bucket.trim(),
  };
  const ak = secretPatchValue(storageDraft.accessKeyId, { clear: storageClearAk.value });
  if (ak.send) values["storage.access_key_id"] = ak.value;
  const sk = secretPatchValue(storageDraft.secretAccessKey, { clear: storageClearSk.value });
  if (sk.send) values["storage.secret_access_key"] = sk.value;
  try {
    const result = await saveMany(values, "storage");
    if (result.aborted) return;
    syncStorageDraft();
    await refreshStatus();
    storageExpanded.value = false;
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  }
}

async function testEmail() {
  testingEmail.value = true;
  try {
    const res = await testAdminEmailIntegration();
    const data = await res.json().catch(() => ({}));
    await refreshStatus();
    if (res.ok && data.ok) toast.success(t("admin.integrations.testOk"));
    else toast.danger(String(data.error || t("admin.integrations.testFailed")));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("admin.integrations.testFailed"));
  } finally {
    testingEmail.value = false;
  }
}

async function testStorage() {
  testingStorage.value = true;
  try {
    const res = await testAdminStorageIntegration();
    const data = await res.json().catch(() => ({}));
    await refreshStatus();
    if (res.ok && data.ok) toast.success(t("admin.integrations.testOk"));
    else toast.danger(String(data.error || t("admin.integrations.testFailed")));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("admin.integrations.testFailed"));
  } finally {
    testingStorage.value = false;
  }
}

onMounted(() => {
  void reloadConfig();
});
</script>

<style scoped>
.int-page-wrap { width: 100%; }
.int-page {
  width: 100%;
  max-width: 780px;
  margin: 0 auto;
  padding: 6px 0 44px;
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.int-head h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  color: var(--ink);
}
.int-group {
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
.int-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 14px 18px;
  border-bottom: 1px solid var(--line);
}
.int-row:last-child { border-bottom: 0; }
.group-foot {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}
.status-head { display: flex; flex-direction: column; min-width: 0; }
.title-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.row-actions { display: flex; align-items: center; gap: 8px; flex: none; }
.field-label { font-size: 13.5px; font-weight: 600; color: var(--ink); }
.select-wrap { width: 196px; flex: none; }
.input-ctrl { width: 320px; max-width: 100%; flex: none; }
.num-ctrl { width: 112px; height: 34px; padding: 0 12px; font-size: 13px; text-align: right; font-variant-numeric: tabular-nums; flex: none; }
.int-row > .atlas-input { height: 34px; padding: 0 12px; font-size: 13px; }
.provider-badges { display: flex; flex-wrap: wrap; gap: 8px; }
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  background: var(--surface-2);
  color: var(--muted);
}
.status-pill[data-state="verified"] { background: var(--ok-soft); color: var(--ok); }
.status-pill[data-state="configured"] {
  background: color-mix(in srgb, var(--blue, #2f5bea) 12%, transparent);
  color: var(--blue, #2f5bea);
}
.status-pill[data-state="failed"] { background: var(--err-soft); color: var(--err); }
.status-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.conn-form { display: flex; flex-direction: column; }
.secret-row { display: flex; align-items: center; gap: 6px; }
.secret-row .atlas-input { flex: 1; min-width: 0; height: 34px; padding: 0 12px; font-size: 13px; }
.form-foot {
  display: flex;
  justify-content: flex-end;
  padding: 12px 18px;
}
.warn-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12.5px;
}
.err-inline { margin: 6px 0 0; font-size: 12px; color: var(--err); }
.err-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
}
.banner-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.state-muted { margin: 0; font-size: 13px; color: var(--muted); }
@media (max-width: 640px) {
  .int-row { flex-direction: column; align-items: stretch; gap: 10px; }
  .select-wrap, .input-ctrl { width: 100%; }
}
</style>
