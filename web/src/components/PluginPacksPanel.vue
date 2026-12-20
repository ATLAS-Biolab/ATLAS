<template>
  <div class="plugin-packs atlas-controls">
    <p v-if="error && !dialogPack" class="pack-error" role="alert">{{ error }}</p>
    <p v-if="loading && !packs.length" class="pack-muted">{{ t("common.loading") }}</p>
    <p v-else-if="!filtered.length && !error" class="pack-muted">{{ t("resources.pluginPacks.empty") }}</p>

    <ul v-else class="pack-list">
      <li
        v-for="pack in filtered"
        :key="pack.id"
        class="pack-item"
        :class="{ 'is-disabled': !pack.enabled }"
        :data-pack-id="pack.id"
      >
        <div class="pack-row">
          <span class="pack-icon-wrap" aria-hidden="true">
            <PluginPackIcon :src="pack.icon_url" size="sm" />
          </span>

          <div class="pack-meta">
            <div class="pack-title-row">
              <strong class="pack-name">{{ pack.name }}</strong>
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
                    <p v-if="pack.description" class="pop-desc">{{ pack.description }}</p>
                    <div class="pop-meta">
                      <code class="pop-key">{{ pack.id }} · v{{ pack.version }}</code>
                    </div>
                  </div>
                </AtlasPopover>
              </span>
            </div>
          </div>

          <div class="pack-side">
            <span
              v-if="pack.health_status === 'error' || pack.health_status === 'degraded'"
              class="health-badge"
              :data-health="pack.health_status"
              :title="pack.health_message || healthLabel(pack.health_status)"
            >
              <span class="health-dot" aria-hidden="true" />
              {{ healthLabel(pack.health_status) }}
            </span>

            <span v-if="statusPill(pack)" class="flag" :class="statusPill(pack)!.tone">
              {{ statusPill(pack)!.label }}
            </span>

            <button
              v-if="canEdit && hasPlatformCredentials(pack)"
              type="button"
              class="pack-action-btn"
              :class="{ 'needs-setup': needsPlatformSetup(pack) }"
              :aria-label="t('resources.pluginPacks.configurePlatform')"
              :title="t('resources.pluginPacks.configurePlatform')"
              @click="openDialog(pack)"
            >
              <AtlasIcon name="i-key" size="sm" />
            </button>
            <button
              v-else-if="pack.mcp_resource_id"
              type="button"
              class="pack-action-btn"
              :aria-label="t('resources.pluginPacks.inspectTools')"
              :title="t('resources.pluginPacks.inspectTools')"
              @click="openDialog(pack)"
            >
              <AtlasIcon name="i-mcp" size="sm" />
            </button>

            <AtlasSwitch
              v-if="canEdit"
              :model-value="pack.enabled"
              :disabled="togglingId === pack.id"
              :title="t('common.enabled')"
              @update:model-value="(value) => onToggleEnabled(pack, value)"
            />
          </div>
        </div>
      </li>
    </ul>

    <Teleport to="body">
      <BaseDialog
        :class="['plugin-admin-dialog', 'atlas-controls', { 'is-wide': toolsOpen }]"
        :open="dialogPack != null"
        :title="dialogPack?.name || ''"
        :aria-label="dialogPack?.name || ''"
        :dismissible="!saving"
        :aria-busy="detailLoading || saving"
        @close="closeDialog"
        @keydown.esc="closeDialog"
      >
        <p v-if="detailLoading" class="dialog-state" role="status">{{ t("common.loading") }}</p>
        <p v-else-if="dialogError && !detail" class="dialog-error" role="alert">{{ dialogError }}</p>
        <form
          v-else-if="detail"
          id="plugin-admin-dialog-form"
          class="dialog-form"
          novalidate
          @submit.prevent="saveDialog(detail)"
        >
          <div
            v-if="detail.auth_method === 'oauth' && detail.oauth_client_scope !== 'user' && detail.oauth_redirect_uri"
            class="pack-oauth-redirect"
          >
            <span class="pack-oauth-label">{{ t("resources.pluginPacks.oauthRedirectUri") }}</span>
            <div class="pack-oauth-redirect-row">
              <code>{{ detail.oauth_redirect_uri }}</code>
              <button
                type="button"
                class="btn sm ghost pill"
                @click="copyRedirectUri(detail.oauth_redirect_uri)"
              >
                {{ copiedRedirect ? t("common.copied") : t("common.copy") }}
              </button>
            </div>
            <p class="atlas-hint">{{ t("resources.pluginPacks.oauthRedirectHint") }}</p>
          </div>

          <PluginCredentialFields
            v-if="canEdit && hasPlatformCredentials(detail)"
            :key="credentialEditorVersion"
            v-model="credentials"
            :fields="detail.config_fields"
            :id-prefix="`plugin-admin-${detail.id}`"
            :saved="detail.has_credentials && Boolean(detail.platform_configured ?? !detail.needs_config)"
            :disabled="saving"
          />

          <div v-if="detail.skills.length" class="dialog-skills">
            <span class="dialog-section-label">{{ t("resources.pluginPacks.skills") }}</span>
            <div class="skill-chips">
              <span
                v-for="skill in detail.skills"
                :key="skill.skill_id"
                class="skill-chip"
                :title="skill.skill_id"
              >
                {{ skill.name || skill.skill_id }}
              </span>
            </div>
          </div>

          <div v-if="detail.mcp_resource_id" class="dialog-tools">
            <button
              v-if="canEdit && hasPlatformCredentials(detail)"
              type="button"
              class="btn sm ghost pill tools-toggle-btn"
              @click="toolsOpen = !toolsOpen"
            >
              {{ toolsOpen ? t("resources.mcp.hideTools") : t("resources.mcp.tools") }}
            </button>
            <McpToolsPanel v-if="toolsOpen" :resource-id="detail.mcp_resource_id" />
          </div>

          <p v-if="dialogError" class="dialog-error" role="alert">{{ dialogError }}</p>
        </form>

        <template #footer>
          <button type="button" class="btn pill" :disabled="saving" @click="closeDialog">
            {{ canEdit && detail && hasPlatformCredentials(detail) ? t("common.cancel") : t("common.close") }}
          </button>
          <button
            v-if="canEdit && detail && hasPlatformCredentials(detail)"
            type="submit"
            form="plugin-admin-dialog-form"
            class="btn primary pill"
            :disabled="saving || !hasFilledCredentials"
          >
            {{ saving ? t("common.saving") : t("common.save") }}
          </button>
        </template>
      </BaseDialog>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPopover from "@/components/common/AtlasPopover.vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import McpToolsPanel from "@/components/McpToolsPanel.vue";
import PluginCredentialFields from "@/components/PluginCredentialFields.vue";
import PluginPackIcon from "@/components/PluginPackIcon.vue";
import {
  usePluginPacks,
  type PluginPackDetail,
  type PluginPackSummary,
} from "@/composables/usePluginPacks";
import type { HealthStatus } from "@/composables/useResourceCatalog";
import { t, tEnum } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

const props = defineProps<{
  search?: string;
}>();

const auth = useAuthStore();
const canEdit = computed(() => auth.isAdmin);
const { packs, loading, error, fetchPacks, fetchDetail, patchPack } = usePluginPacks();

const togglingId = ref<string | null>(null);
const dialogPackId = ref<string | null>(null);
const detail = ref<PluginPackDetail | null>(null);
const detailLoading = ref(false);
const dialogError = ref("");
const saving = ref(false);
const credentials = ref<Record<string, string>>({});
const toolsOpen = ref(false);
const credentialEditorVersion = ref(0);
const copiedRedirect = ref(false);

const dialogPack = computed(() => packs.value.find((pack) => pack.id === dialogPackId.value) ?? null);
const hasFilledCredentials = computed(() =>
  Object.values(credentials.value).some((value) => value.trim().length > 0),
);

function hasPlatformCredentials(pack: Pick<PluginPackSummary, "auth_scope" | "auth_method" | "oauth_client_scope">): boolean {
  return (
    (pack.auth_scope === "platform" && pack.auth_method === "api_key") ||
    (pack.auth_method === "oauth" && pack.oauth_client_scope !== "user")
  );
}

function needsPlatformSetup(pack: PluginPackSummary): boolean {
  if (pack.auth_method === "oauth" && pack.oauth_client_scope !== "user") {
    return !pack.platform_configured;
  }
  return pack.auth_scope === "platform" && pack.needs_config;
}

function statusPill(pack: PluginPackSummary): { label: string; tone: "ok" | "warn" | "neutral" } | null {
  if (!pack.enabled) return { label: t("common.disabled"), tone: "neutral" };
  if (pack.auth_method === "oauth" && pack.oauth_client_scope !== "user" && !pack.platform_configured) {
    return { label: t("resources.pluginPacks.needsConfig"), tone: "warn" };
  }
  if (pack.auth_method === "oauth") {
    return { label: t("resources.pluginPacks.oauthFlag"), tone: "ok" };
  }
  if (pack.auth_scope === "user") {
    return { label: t("resources.pluginPacks.userScopedFlag"), tone: "neutral" };
  }
  if (pack.needs_config) {
    return { label: t("resources.pluginPacks.needsConfig"), tone: "warn" };
  }
  if (pack.has_credentials) {
    return { label: t("resources.configured"), tone: "ok" };
  }
  return null;
}

const filtered = computed(() => {
  const needle = (props.search || "").trim().toLowerCase();
  if (!needle) return packs.value;
  return packs.value.filter((pack) =>
    [pack.name, pack.id, pack.description, pack.version]
      .filter(Boolean)
      .join(" ")
      .toLowerCase()
      .includes(needle),
  );
});

function healthLabel(status: HealthStatus): string {
  return tEnum("enums.health", status);
}

async function copyRedirectUri(uri: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(uri);
    copiedRedirect.value = true;
    window.setTimeout(() => {
      copiedRedirect.value = false;
    }, 1800);
  } catch {
    copiedRedirect.value = false;
  }
}

async function onToggleEnabled(pack: PluginPackSummary, nextEnabled: boolean): Promise<void> {
  if (!canEdit.value || togglingId.value === pack.id) return;
  togglingId.value = pack.id;
  try {
    await patchPack(pack.id, { enabled: nextEnabled });
  } finally {
    togglingId.value = null;
  }
}

async function openDialog(pack: PluginPackSummary): Promise<void> {
  dialogPackId.value = pack.id;
  detail.value = null;
  dialogError.value = "";
  credentials.value = {};
  toolsOpen.value = !hasPlatformCredentials(pack);
  detailLoading.value = true;
  try {
    const next = await fetchDetail(pack.id);
    if (dialogPackId.value !== pack.id) return;
    if (next) detail.value = next;
    else dialogError.value = error.value || t("resources.pluginPacks.detailLoadFailed");
  } finally {
    if (dialogPackId.value === pack.id) detailLoading.value = false;
  }
}

function closeDialog(): void {
  if (saving.value) return;
  dialogPackId.value = null;
  detail.value = null;
  dialogError.value = "";
  credentials.value = {};
  toolsOpen.value = false;
}

async function saveDialog(current: PluginPackDetail): Promise<void> {
  if (!canEdit.value || saving.value) return;
  const filled: Record<string, string> = {};
  for (const [key, value] of Object.entries(credentials.value)) {
    if (value.trim()) filled[key] = value;
  }
  if (!Object.keys(filled).length) return;
  saving.value = true;
  dialogError.value = "";
  try {
    const next = await patchPack(current.id, { enabled: current.enabled, credentials: filled });
    if (next) {
      detail.value = next;
      credentials.value = {};
      credentialEditorVersion.value += 1;
      closeDialog();
    } else {
      dialogError.value = error.value || t("common.error.save");
    }
  } finally {
    saving.value = false;
  }
}

onMounted(() => {
  void fetchPacks();
});

defineExpose({ reload: fetchPacks });
</script>

<style scoped>
.plugin-packs {
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 100%;
}

.pack-error {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
}

.pack-muted {
  margin: 0;
  padding: 12px 4px;
  color: var(--muted);
  font-size: 13px;
}

/* Borderless inset-grouped list matching platform settings cards */
.pack-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 0;
  border-radius: 16px;
  background: var(--overlay-bg, var(--bg));
  overflow: hidden;
}

.pack-item {
  border-bottom: 1px solid var(--line);
  transition: opacity 150ms ease, background 140ms ease;
}

.pack-item:last-child {
  border-bottom: 0;
}

.pack-item.is-disabled .pack-icon-wrap,
.pack-item.is-disabled .pack-meta {
  opacity: 0.55;
}

.pack-row {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 60px;
  padding: 11px 18px;
}

.pack-icon-wrap {
  flex: none;
  width: 34px;
  height: 34px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  overflow: hidden;
  transition: opacity 150ms ease;
}

.pack-icon-wrap :deep(.pack-icon),
.pack-icon-wrap :deep(.ico) {
  width: 30px;
  height: 30px;
}

.pack-meta {
  flex: 1;
  min-width: 0;
  transition: opacity 150ms ease;
}

.pack-title-row {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.pack-name {
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
  gap: 8px;
}

.pop-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink);
}

.pop-meta {
  padding-top: 6px;
  border-top: 1px solid var(--line);
}

.pop-key {
  font-family: var(--mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 11px;
  color: var(--muted-2);
}

.pack-side {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
}

.flag {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1;
  white-space: nowrap;
  background: var(--surface-2);
  color: var(--muted);
}

.flag.ok {
  background: var(--ok-soft);
  color: var(--ok);
}

.flag.warn {
  background: var(--warn-soft);
  color: var(--warn);
}

.health-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.health-badge[data-health="degraded"] {
  background: var(--warn-soft);
  color: var(--warn);
}

.health-badge[data-health="error"] {
  background: var(--err-soft);
  color: var(--err);
}

.health-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.pack-action-btn {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.pack-action-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.pack-action-btn.needs-setup {
  color: var(--warn);
  background: var(--warn-soft);
}

.pack-action-btn :deep(.ico) {
  width: 15px;
  height: 15px;
}

/* Modal dialog aligned with foreground MyPluginServices */
.plugin-admin-dialog :deep(.dialog) {
  width: min(100%, 28rem);
  max-height: min(82vh, 46rem);
  padding: 24px;
  border-radius: var(--r-lg, 18px);
  transition: width 180ms ease;
}

.plugin-admin-dialog.is-wide :deep(.dialog) {
  width: min(100%, 42rem);
}

.plugin-admin-dialog :deep(.dialog-header) {
  margin-bottom: 18px;
}

.plugin-admin-dialog :deep(.title-row h3) {
  font-size: 17px;
  font-weight: 650;
  line-height: 24px;
}

.plugin-admin-dialog :deep(footer) {
  margin-top: 22px;
  gap: 8px;
}

.dialog-form {
  display: grid;
  gap: 16px;
}

.dialog-state {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}

.dialog-error {
  margin: 0;
  font-size: 13px;
  color: var(--err);
}

.pack-oauth-redirect {
  display: grid;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--line);
}

.pack-oauth-label,
.dialog-section-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-2);
}

.pack-oauth-redirect-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.pack-oauth-redirect-row code {
  flex: 1;
  font-size: 12px;
  word-break: break-all;
  color: var(--ink);
}

.dialog-skills {
  display: grid;
  gap: 8px;
}

.skill-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.skill-chip {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 500;
}

.dialog-tools {
  display: grid;
  justify-items: stretch;
  gap: 10px;
  width: 100%;
  min-width: 0;
}

.tools-toggle-btn {
  justify-self: start;
}

@media (max-width: 640px) {
  .pack-row {
    padding: 11px 14px;
    gap: 10px;
  }
  .pack-side {
    gap: 6px;
  }
}
</style>
