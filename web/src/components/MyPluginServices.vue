<template>
  <section class="plugin-services">
    <p v-if="error && !keyDialogPack" class="state err">{{ error }}</p>
    <div v-if="loading && !packs.length" class="state">{{ t("common.loading") }}</div>
    <div v-else-if="!filtered.length && !error" class="state muted">
      {{ t("portal.pluginServices.empty") }}
    </div>
    <ul v-else class="plugin-list">
      <li v-for="pack in filtered" :key="pack.id" class="plugin-row">
        <div class="plugin-row-main">
          <div class="plugin-ic" aria-hidden="true">
            <PluginPackIcon :src="pack.icon_url" size="sm" />
          </div>
          <div class="plugin-copy">
            <h3>{{ pack.name }}</h3>
            <p>{{ pack.description || t("resources.noDescription") }}</p>
          </div>
          <div class="plugin-row-side">
            <button
              v-if="hasUserCredentialDialog(pack)"
              type="button"
              class="plugin-key-btn"
              :id="`plugin-configure-${pack.id}`"
              :aria-label="
                hasSavedUserConfig(pack)
                  ? t('portal.pluginServices.editKey')
                  : t('portal.pluginServices.needPersonalKey')
              "
              @click="openKeyDialog(pack)"
            >
              <AtlasIcon name="i-key" aria-hidden="true" />
            </button>
            <template v-else-if="isPlatformOAuth(pack)">
              <button
                v-if="pack.oauth_status === 'authorized'"
                type="button"
                class="btn sm ghost pill"
                :disabled="oauthBusyId === pack.id"
                @click="onDisconnectOAuth(pack)"
              >
                {{ t("portal.pluginServices.oauthDisconnect") }}
              </button>
              <button
                v-else-if="pack.oauth_status !== 'unconfigured'"
                type="button"
                class="btn sm primary pill"
                :disabled="oauthBusyId === pack.id || !pack.enabled"
                @click="onAuthorizeOAuth(pack)"
              >
                {{
                  pack.oauth_status === "expired"
                    ? t("portal.pluginServices.oauthReconnect")
                    : t("portal.pluginServices.oauthConnect")
                }}
              </button>
            </template>
            <span class="plugin-switch-wrap" :class="{ 'is-locked': keyLocked(pack) }">
              <AtlasSwitch
                :model-value="pack.user_enabled"
                :disabled="switchDisabled(pack)"
                :title="keyLocked(pack) ? '' : t('portal.pluginServices.toggle')"
                @update:model-value="(value) => onToggle(pack, value)"
              />
              <span v-if="keyLocked(pack)" class="plugin-switch-tip" role="tooltip">
                <AtlasIcon name="i-ban" size="xs" />
                {{ lockReason(pack) }}
              </span>
            </span>
          </div>
        </div>
      </li>
    </ul>

    <Teleport to="body">
      <BaseDialog
        class="plugin-key-dialog atlas-controls"
        :open="keyDialogPack != null"
        :title="dialogTitle"
        :aria-label="dialogTitle"
        :dismissible="savingId == null"
        :aria-busy="keyLoading || savingId != null || oauthBusyId != null"
        @close="closeKeyDialog"
        @keydown.esc="closeKeyDialog"
      >
        <p v-if="keyLoading" class="plugin-key-state" role="status">{{ t("common.loading") }}</p>
        <div v-else-if="detailError" class="plugin-key-load-error" role="alert">
          <p>{{ detailError }}</p>
          <button v-if="keyDialogPack" type="button" class="btn sm pill" @click="loadKeyDetail(keyDialogPack)">
            {{ t("common.retry") }}
          </button>
        </div>
        <div
          v-else-if="keyDialogPack && deviceAuth && deviceAuth.packId === keyDialogPack.id"
          class="plugin-oauth-device"
          role="status"
        >
          <div class="plugin-oauth-device-icon" aria-hidden="true">
            <PluginPackIcon :src="keyDialogPack.icon_url" size="lg" />
          </div>
          <div v-if="deviceAuth.userCode" class="plugin-oauth-code-block">
            <span class="plugin-oauth-code-label">{{ t("portal.pluginServices.oauthDeviceCodeLabel") }}</span>
            <button
              type="button"
              class="plugin-oauth-code-btn"
              :title="copiedDeviceCode ? t('common.copied') : t('common.copy')"
              @click="copyDeviceCode(deviceAuth.userCode)"
            >
              <code class="plugin-oauth-code">{{ deviceAuth.userCode }}</code>
              <span class="plugin-oauth-code-copy">
                {{ copiedDeviceCode ? t("common.copied") : t("common.copy") }}
              </span>
            </button>
          </div>
          <p class="plugin-oauth-device-text">{{ t("portal.pluginServices.oauthDeviceWaiting") }}</p>
          <p v-if="saveError" class="plugin-key-error" role="alert">{{ saveError }}</p>
        </div>
        <form
          v-else-if="keyDialogPack && keyDetail"
          id="plugin-key-dialog"
          class="plugin-key-form"
          @submit.prevent="saveKeys(keyDialogPack)"
        >
          <div
            v-if="keyDetail.auth_method === 'oauth' && hasSavedCredentials"
            class="plugin-oauth-bar"
          >
            <span
              class="plugin-oauth-status"
              :class="{
                'is-ok': keyDetail.oauth_status === 'authorized',
                'is-warn': keyDetail.oauth_status === 'expired',
              }"
            >
              <span class="plugin-oauth-dot" aria-hidden="true" />
              {{
                keyDetail.oauth_status === "authorized"
                  ? t("portal.pluginServices.oauthConnected")
                  : keyDetail.oauth_status === "expired"
                    ? t("portal.pluginServices.oauthExpiredHint")
                    : t("portal.pluginServices.needOAuth")
              }}
            </span>
            <div class="plugin-oauth-bar-actions">
              <button
                type="button"
                class="plugin-oauth-action"
                :class="{ 'is-primary': keyDetail.oauth_status !== 'authorized' }"
                :disabled="oauthBusyId === keyDialogPack.id || !keyDetail.enabled"
                @click="onAuthorizeOAuth(keyDetail)"
              >
                {{
                  keyDetail.oauth_status === "authorized" || keyDetail.oauth_status === "expired"
                    ? t("portal.pluginServices.oauthReconnect")
                    : t("portal.pluginServices.oauthConnect")
                }}
              </button>
              <template v-if="keyDetail.oauth_status === 'authorized'">
                <span class="plugin-oauth-sep" aria-hidden="true" />
                <button
                  type="button"
                  class="plugin-oauth-action is-danger"
                  :disabled="oauthBusyId === keyDialogPack.id"
                  @click="onDisconnectOAuth(keyDetail)"
                >
                  {{ t("portal.pluginServices.oauthDisconnect") }}
                </button>
              </template>
            </div>
          </div>
          <div
            v-if="keyDetail.auth_method === 'oauth' && keyDetail.oauth_redirect_uri"
            class="plugin-oauth-redirect"
          >
            <span class="plugin-oauth-redirect-label">{{ t("resources.pluginPacks.oauthRedirectUri") }}</span>
            <div class="plugin-oauth-redirect-row">
              <code>{{ keyDetail.oauth_redirect_uri }}</code>
              <button
                type="button"
                class="btn sm ghost pill"
                @click="copyRedirectUri(keyDetail.oauth_redirect_uri)"
              >
                {{ copiedRedirect ? t("common.copied") : t("common.copy") }}
              </button>
            </div>
            <p class="atlas-hint">{{ t("resources.pluginPacks.oauthRedirectHint") }}</p>
          </div>
          <PluginCredentialFields
            v-model="credentials[keyDialogPack.id]"
            :fields="keyDetail.config_fields"
            :id-prefix="`plugin-key-${keyDialogPack.id}`"
            :saved="hasSavedCredentials"
            :disabled="savingId != null"
          />
          <p v-if="saveError" class="plugin-key-error" role="alert">{{ saveError }}</p>
        </form>
        <template #footer>
          <button type="button" class="btn pill" :disabled="savingId != null" @click="closeKeyDialog">
            {{ t("common.cancel") }}
          </button>
          <a
            v-if="keyDialogPack && deviceAuth && deviceAuth.packId === keyDialogPack.id"
            class="btn primary pill plugin-oauth-open-btn"
            :href="deviceAuth.url"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ t("portal.pluginServices.oauthDeviceOpenLink") }}
            <span aria-hidden="true">↗</span>
          </a>
          <button
            v-else
            type="submit"
            form="plugin-key-dialog"
            class="btn primary pill"
            :disabled="savingId != null || !canSaveKey"
          >
            {{
              savingId
                ? t("common.saving")
                : keyDialogPack && isUserOAuthClient(keyDialogPack)
                  ? t("portal.pluginServices.saveAndAuthorize")
                  : t("portal.pluginServices.saveKey")
            }}
          </button>
        </template>
      </BaseDialog>
    </Teleport>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import PluginCredentialFields from "@/components/PluginCredentialFields.vue";
import PluginPackIcon from "@/components/PluginPackIcon.vue";
import {
  usePluginPacks,
  type PluginPackDetail,
  type PluginPackSummary,
} from "@/composables/usePluginPacks";
import { t } from "@/i18n";

const props = defineProps<{ search?: string }>();
const {
  packs,
  loading,
  error,
  fetchPacks,
  fetchDetail,
  saveOptIn,
  setUserEnabled,
  startOAuth,
  startOAuthDevice,
  pollOAuthDevice,
  disconnectOAuth,
} = usePluginPacks();
const details = ref<Record<string, PluginPackDetail>>({});
const credentials = reactive<Record<string, Record<string, string>>>({});
const togglingId = ref<string | null>(null);
const savingId = ref<string | null>(null);
const oauthBusyId = ref<string | null>(null);
const deviceAuth = ref<{ packId: string; sessionId: string; userCode: string; url: string } | null>(
  null,
);
let devicePollTimer: number | null = null;
const keyDialogId = ref<string | null>(null);
const keyLoading = ref(false);
const detailError = ref("");
const saveError = ref("");
const copiedRedirect = ref(false);
const copiedDeviceCode = ref(false);

const keyDialogPack = computed(() => packs.value.find((pack) => pack.id === keyDialogId.value) ?? null);
const keyDetail = computed(() => keyDialogId.value ? details.value[keyDialogId.value] : undefined);
const dialogTitle = computed(() => t("portal.pluginServices.keyDialogTitle", { name: keyDialogPack.value?.name || "" }));
const hasSavedCredentials = computed(() => {
  const detail = keyDetail.value;
  if (!detail) return false;
  if (isUserOAuthClient(detail)) return detail.has_user_credentials && detail.oauth_status !== "unconfigured";
  return Boolean(detail.has_user_credentials && !detail.needs_config);
});
const canSaveKey = computed(() => {
  const pack = keyDialogPack.value;
  const detail = keyDetail.value;
  if (!pack || !detail || keyLoading.value || detailError.value) return false;
  const values = credentials[pack.id] || {};
  if (!Object.values(values).some((value) => value.trim())) return false;
  return hasSavedCredentials.value || detail.config_fields.every((field) => !field.required || values[field.key]?.trim());
});

const filtered = computed(() => {
  const needle = (props.search || "").trim().toLowerCase();
  if (!needle) return packs.value;
  return packs.value.filter((pack) => [pack.name, pack.id, pack.description].filter(Boolean).join(" ").toLowerCase().includes(needle));
});

function isUserKey(pack: PluginPackSummary): boolean {
  return pack.auth_scope === "user" && pack.auth_method === "api_key";
}
function isOAuthPack(pack: PluginPackSummary): boolean {
  return pack.auth_method === "oauth";
}
function isUserOAuthClient(pack: PluginPackSummary): boolean {
  return pack.auth_method === "oauth" && pack.oauth_client_scope === "user";
}
function isPlatformOAuth(pack: PluginPackSummary): boolean {
  return pack.auth_method === "oauth" && pack.oauth_client_scope !== "user";
}
function hasUserCredentialDialog(pack: PluginPackSummary): boolean {
  return isUserKey(pack) || isUserOAuthClient(pack);
}
function hasSavedUserConfig(pack: PluginPackSummary): boolean {
  if (isUserOAuthClient(pack)) return pack.has_user_credentials && pack.oauth_status !== "unconfigured";
  return pack.has_user_credentials;
}
function keyLocked(pack: PluginPackSummary): boolean {
  if (isUserKey(pack)) return pack.needs_config && !pack.user_enabled;
  if (isOAuthPack(pack)) return pack.oauth_status !== "authorized" && !pack.user_enabled;
  return false;
}
function lockReason(pack: PluginPackSummary): string {
  if (isOAuthPack(pack)) {
    if (pack.oauth_status === "unconfigured") {
      return isUserOAuthClient(pack)
        ? t("portal.pluginServices.needPersonalKey")
        : t("portal.pluginServices.oauthUnconfigured");
    }
    if (pack.oauth_status === "expired") return t("portal.pluginServices.oauthExpiredHint");
    return t("portal.pluginServices.needOAuth");
  }
  return t("portal.pluginServices.needPersonalKey");
}
async function copyRedirectUri(uri: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(uri);
    copiedRedirect.value = true;
    window.setTimeout(() => { copiedRedirect.value = false; }, 1800);
  } catch {
    copiedRedirect.value = false;
  }
}
async function copyDeviceCode(code: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(code);
    copiedDeviceCode.value = true;
    window.setTimeout(() => { copiedDeviceCode.value = false; }, 1800);
  } catch {
    copiedDeviceCode.value = false;
  }
}
function switchDisabled(pack: PluginPackSummary): boolean {
  return togglingId.value === pack.id || !pack.enabled || keyLocked(pack);
}

async function loadKeyDetail(pack: PluginPackSummary): Promise<void> {
  keyLoading.value = true;
  detailError.value = "";
  const detail = await fetchDetail(pack.id);
  if (keyDialogId.value !== pack.id) return;
  if (detail) details.value = { ...details.value, [pack.id]: detail };
  else detailError.value = error.value || t("resources.pluginPacks.detailLoadFailed");
  keyLoading.value = false;
  await nextTick();
  document.querySelector<HTMLInputElement>("#plugin-key-dialog input")?.focus();
}

function openKeyDialog(pack: PluginPackSummary): void {
  cancelDeviceAuth();
  credentials[pack.id] = {};
  saveError.value = "";
  error.value = null;
  keyDialogId.value = pack.id;
  void loadKeyDetail(pack);
}
function closeKeyDialog(): void {
  if (savingId.value) return;
  cancelDeviceAuth();
  const id = keyDialogId.value;
  if (id) credentials[id] = {};
  keyDialogId.value = null;
  detailError.value = "";
  saveError.value = "";
  error.value = null;
  if (id) document.getElementById(`plugin-configure-${id}`)?.focus();
}

async function onToggle(pack: PluginPackSummary, enabled: boolean): Promise<void> {
  if (enabled && ((isUserKey(pack) && pack.needs_config) || (isOAuthPack(pack) && pack.oauth_status !== "authorized"))) return;
  togglingId.value = pack.id;
  try {
    const next = await setUserEnabled(pack.id, enabled);
    if (next) details.value = { ...details.value, [pack.id]: next };
  } finally { togglingId.value = null; }
}

function onOAuthMessage(event: MessageEvent): void {
  if (event.origin !== window.location.origin) return;
  const data = event.data;
  if (!data || typeof data !== "object") return;
  if (data.type === "atlas-oauth-complete") {
    void fetchPacks();
    if (keyDialogId.value && (!data.pack_id || data.pack_id === keyDialogId.value)) {
      closeKeyDialog();
    }
  } else if (data.type === "atlas-oauth-error" && typeof data.error === "string") {
    saveError.value = data.error;
    error.value = data.error;
  }
}

function cancelDeviceAuth(): void {
  if (devicePollTimer !== null) {
    window.clearTimeout(devicePollTimer);
    devicePollTimer = null;
  }
  deviceAuth.value = null;
}

function scheduleDevicePoll(packId: string, sessionId: string, intervalSec: number): void {
  if (devicePollTimer !== null) window.clearTimeout(devicePollTimer);
  devicePollTimer = window.setTimeout(async () => {
    if (!deviceAuth.value || deviceAuth.value.sessionId !== sessionId) return;
    const outcome = await pollOAuthDevice(packId, sessionId);
    if (!deviceAuth.value || deviceAuth.value.sessionId !== sessionId) return;
    if (!outcome) {
      saveError.value = error.value || t("portal.pluginServices.oauthStartFailed");
      cancelDeviceAuth();
      return;
    }
    if (outcome.status === "authorized") {
      if (outcome.pack) details.value = { ...details.value, [packId]: outcome.pack };
      closeKeyDialog();
      return;
    }
    scheduleDevicePoll(packId, sessionId, Math.max(2, outcome.interval || intervalSec));
  }, Math.max(2, intervalSec) * 1000);
}

async function onAuthorizeOAuth(pack: PluginPackSummary): Promise<void> {
  oauthBusyId.value = pack.id;
  saveError.value = "";
  try {
    if (pack.oauth_flow === "device_code") {
      cancelDeviceAuth();
      const started = await startOAuthDevice(pack.id);
      if (!started) {
        saveError.value = error.value || t("portal.pluginServices.oauthStartFailed");
        return;
      }
      const url = started.verification_uri_complete || started.verification_uri;
      keyDialogId.value = pack.id;
      deviceAuth.value = {
        packId: pack.id,
        sessionId: started.device_session_id,
        userCode: started.user_code || "",
        url,
      };
      window.open(url, "_blank", "noopener,noreferrer");
      scheduleDevicePoll(pack.id, started.device_session_id, started.interval || 5);
      return;
    }
    const url = await startOAuth(pack.id);
    if (!url) {
      saveError.value = error.value || t("portal.pluginServices.oauthStartFailed");
      return;
    }
    window.open(url, "atlas-oauth", "width=620,height=760");
  } finally {
    oauthBusyId.value = null;
  }
}

async function onDisconnectOAuth(pack: PluginPackSummary): Promise<void> {
  oauthBusyId.value = pack.id;
  saveError.value = "";
  try {
    const next = await disconnectOAuth(pack.id);
    if (next) details.value = { ...details.value, [pack.id]: next };
    else saveError.value = error.value || t("portal.pluginServices.oauthDisconnectFailed");
  } finally {
    oauthBusyId.value = null;
  }
}

async function saveKeys(pack: PluginPackSummary): Promise<void> {
  if (!canSaveKey.value || savingId.value) return;
  const filled = Object.fromEntries(Object.entries(credentials[pack.id] || {}).filter(([, value]) => value.trim()));
  saveError.value = "";
  savingId.value = pack.id;
  try {
    const next = await saveOptIn(pack.id, { credentials: filled });
    if (next) {
      details.value = { ...details.value, [pack.id]: next };
      savingId.value = null;
      if (isUserOAuthClient(pack)) {
        credentials[pack.id] = {};
        await onAuthorizeOAuth(next);
        if (next.oauth_flow !== "device_code" && !saveError.value) {
          closeKeyDialog();
        }
      } else {
        closeKeyDialog();
      }
    } else saveError.value = error.value || t("resources.pluginPacks.optInFailed");
  } finally { savingId.value = null; }
}

onMounted(() => {
  window.addEventListener("message", onOAuthMessage);
  void fetchPacks();
});
onUnmounted(() => {
  cancelDeviceAuth();
  window.removeEventListener("message", onOAuthMessage);
});
</script>

<style scoped>
.plugin-key-dialog :deep(.dialog) { width: min(100%, 28rem); padding: 24px; border-radius: var(--r-lg); }
.plugin-key-dialog :deep(.dialog-header) { margin-bottom: 20px; }
.plugin-key-dialog :deep(.title-row h3) { font-size: 18px; font-weight: 650; line-height: 26px; }
.plugin-key-dialog :deep(.dialog-body) { gap: 0; }
.plugin-key-dialog :deep(footer) { margin-top: 24px; gap: 8px; }
.plugin-key-dialog :deep(.close-btn:hover) { background: var(--surface-2); color: var(--ink); }
.plugin-key-dialog :deep(.close-btn:focus-visible) { outline: 2px solid var(--blue-line); outline-offset: 2px; }
.plugin-key-form { display: grid; gap: 16px; }
.plugin-key-state { margin: 0; color: var(--muted); font-size: 13px; line-height: 20px; }
.plugin-key-error, .plugin-key-load-error p { margin: 0; color: var(--err); font-size: 13px; line-height: 20px; }
.plugin-key-load-error { display: grid; justify-items: start; gap: 12px; }
.plugin-oauth-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px 12px; padding-bottom: 14px; border-bottom: 1px solid var(--line);
}
.plugin-oauth-status {
  display: inline-flex; align-items: center; gap: 8px;
  font-size: 13px; font-weight: 500; color: var(--muted);
}
.plugin-oauth-status.is-ok { color: var(--ink-2, var(--ink)); }
.plugin-oauth-status.is-warn { color: var(--err); }
.plugin-oauth-dot {
  width: 7px; height: 7px; border-radius: 999px; flex: none;
  background: var(--muted);
}
.plugin-oauth-status.is-ok .plugin-oauth-dot {
  background: var(--blue);
}
.plugin-oauth-status.is-warn .plugin-oauth-dot {
  background: var(--err);
}
.plugin-oauth-bar-actions { display: inline-flex; align-items: center; gap: 10px; }
.plugin-oauth-sep { width: 1px; height: 12px; background: var(--line-2, var(--line)); }
.plugin-oauth-action {
  appearance: none; background: transparent; border: 0; padding: 2px 0;
  font: inherit; font-size: 12.5px; font-weight: 500; line-height: 18px;
  color: var(--ink-2, var(--muted)); cursor: pointer;
  transition: color var(--dur-1) var(--ease);
}
.plugin-oauth-action:hover:not(:disabled) { color: var(--ink); }
.plugin-oauth-action.is-primary { color: var(--blue); }
.plugin-oauth-action.is-primary:hover:not(:disabled) { color: var(--blue-press, var(--blue)); }
.plugin-oauth-action.is-danger { color: var(--muted); font-weight: 450; }
.plugin-oauth-action.is-danger:hover:not(:disabled) { color: var(--err); }
.plugin-oauth-action:disabled { opacity: 0.45; cursor: not-allowed; }
.plugin-oauth-redirect { display: grid; gap: 6px; padding: 10px 12px; border-radius: var(--r-md, 10px); border: 1px solid var(--line); }
.plugin-oauth-redirect-label { font-size: 12px; font-weight: 600; color: var(--ink); }
.plugin-oauth-redirect-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.plugin-oauth-redirect-row code { font-size: 12px; word-break: break-all; flex: 1; }
.plugin-oauth-device {
  display: grid; justify-items: center; text-align: center;
  gap: 16px; padding: 12px 4px 4px;
}
.plugin-oauth-device-icon {
  display: grid; place-items: center;
}
.plugin-oauth-device-icon :deep(.pack-icon) {
  width: 44px; height: 44px;
}
.plugin-oauth-code-block { display: grid; justify-items: center; gap: 6px; }
.plugin-oauth-code-label { font-size: 11.5px; color: var(--muted); letter-spacing: 0.04em; }
.plugin-oauth-code-btn {
  display: inline-flex; align-items: center; gap: 12px;
  padding: 9px 16px 9px 20px; border-radius: 12px;
  border: 1px solid var(--line-2, var(--line)); background: transparent;
  cursor: pointer; transition: border-color var(--dur-1) var(--ease);
}
.plugin-oauth-code-btn:hover { border-color: var(--line-strong, var(--blue-line)); }
.plugin-oauth-code {
  font-size: 20px; font-weight: 650; line-height: 24px;
  color: var(--ink); letter-spacing: 0.14em; font-variant-numeric: tabular-nums;
}
.plugin-oauth-code-copy {
  font-size: 12px; font-weight: 500; color: var(--blue);
  padding-left: 10px; border-left: 1px solid var(--line);
}
.plugin-oauth-device-text {
  margin: 0; max-width: 30ch; font-size: 13px; line-height: 20px; color: var(--muted);
}
.plugin-oauth-open-btn { display: inline-flex; align-items: center; gap: 5px; text-decoration: none; }
@media (max-width: 480px) {
  .plugin-key-dialog :deep(.dialog) { padding: 20px; }
}
</style>
