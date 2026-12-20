<template>
  <BaseDialog
    class="settings-dialog"
    :open="open"
    :title="t('portal.settings.title')"
    size="lg"
    fill
    @close="$emit('close')"
  >
    <div class="settings-shell">
      <nav class="settings-tabs" :aria-label="t('portal.settings.tabsAria')">
        <button
          v-for="tab in tabs"
          :key="tab.id"
          type="button"
          class="settings-nav-item"
          :class="{ active: activeTab === tab.id }"
          @click="activeTab = tab.id"
        >
          <AtlasIcon :name="tab.icon" />
          <span>{{ tab.label }}</span>
        </button>
      </nav>

      <section v-if="activeTab === 'profile'" class="settings-section profile-section">
        <div class="settings-pagehead">
          <h4>{{ t('portal.settings.profile.title') }}</h4>
        </div>
        <div class="account-list">
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.settings.profile.avatar") }}</div>
              <p class="account-hint">{{ avatarUploading ? t("portal.settings.profile.avatarUploading") : t("portal.settings.profile.avatarAction") }}</p>
              <p v-if="avatarMessage" :class="avatarSuccess ? 'ok' : 'err'">{{ avatarMessage }}</p>
            </div>
            <button
              type="button"
              class="profile-avatar"
              :disabled="avatarUploading"
              :title="t('portal.settings.profile.changeAvatar')"
              @click="avatarInputRef?.click()"
            >
              <img v-if="profile.avatarUrl" :src="profile.avatarUrl" alt="" class="profile-avatar-img" />
              <span v-else>{{ profileInitial }}</span>
            </button>
          </div>
          <form class="profile-form" @submit.prevent="saveProfile">
            <label class="account-row">
              <span class="account-copy">
                <span class="account-title">{{ t("portal.settings.profile.nickname") }}</span>
                <span class="account-hint">{{ t("portal.settings.profile.nicknameHint") }}</span>
              </span>
              <input class="atlas-input" type="text" v-model="profile.nickname" maxlength="32" @blur="saveProfile" />
            </label>
            <label class="account-row">
              <span class="account-copy">
                <span class="account-title">{{ t("portal.settings.profile.organizationTitle") }}</span>
                <span class="account-hint">{{ t("portal.settings.profile.organizationHint") }}</span>
              </span>
              <input v-model="profile.organization" class="atlas-input" type="text" maxlength="200"
                :placeholder="t('portal.settings.profile.organizationPlaceholder')" @blur="saveProfile" />
            </label>
            <p v-if="profileMessage && !profileSuccess" role="alert" class="err account-error">{{ profileMessage }}</p>
          </form>
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.settings.profile.email") }}</div>
              <p class="account-hint">{{ t("portal.settings.profile.emailHint") }}</p>
            </div>
            <div class="account-control">
              <span v-if="profile.email" class="account-value">{{ profile.email }}</span>
              <button type="button" class="atlas-btn atlas-btn-ghost row-action" @click="securityEditor = 'email_change'">
                {{ t(profile.email ? "portal.settings.profile.changeEmail" : "portal.security.bindEmail") }}
              </button>
            </div>
          </div>
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.security.password") }}</div>
              <p class="account-hint">{{ t("portal.settings.profile.passwordHint") }}</p>
            </div>
            <button type="button" class="atlas-btn atlas-btn-ghost row-action" @click="securityEditor = 'password_set'">
              {{ t(hasPassword === false ? "portal.security.setPassword" : "portal.security.changePassword") }}
            </button>
          </div>
        </div>
        <input
          ref="avatarInputRef"
          type="file"
          :accept="AVATAR_ACCEPT"
          hidden
          @change="onAvatarPicked"
        />
      </section>

      <section v-else-if="activeTab === 'usage'" class="settings-section">
        <div class="settings-pagehead">
          <h4>{{ t("portal.settings.tabs.usage") }}</h4>
        </div>
        <SettingsUsagePanel />
      </section>

      <section v-else-if="activeTab === 'appearance'" class="settings-section">
        <div class="settings-pagehead">
          <h4>{{ t("portal.settings.appearance.title") }}</h4>
        </div>
        <div class="account-list">
          <div class="account-row">
            <div class="account-title">{{ t("portal.settings.appearance.theme") }}</div>
            <AtlasSelect
              :model-value="themeMode"
              :options="themeOptions"
              @update:model-value="onThemeChange"
            />
          </div>
          <div class="account-row">
            <div class="account-title">{{ t("common.language") }}</div>
            <AtlasSelect
              :model-value="localePreference"
              :options="localeOptions"
              @update:model-value="onLocaleChange"
            />
          </div>
        </div>
      </section>

      <section v-else-if="activeTab === 'permission'" class="settings-section">
        <div class="settings-pagehead">
          <h4>{{ t("portal.settings.permission.title") }}</h4>
        </div>
        <div class="perm-modes" role="radiogroup" :aria-label="t('portal.settings.tabs.permission')">
          <button
            v-for="mode in permissionModes"
            :key="mode.id"
            type="button"
            class="perm-mode"
            :class="{ active: permissionLevel === mode.id }"
            role="radio"
            :aria-checked="permissionLevel === mode.id"
            @click="permissionLevel = mode.id"
          >
            <strong>{{ mode.title }}</strong>
            <span>{{ mode.desc }}</span>
          </button>
        </div>
        <form class="settings-form" @submit.prevent="savePermissionLevel">
          <div class="setting-row setting-row-end">
            <p v-if="permissionMessage" :class="permissionSuccess ? 'ok' : 'err'">
              {{ permissionMessage }}
            </p>
            <span v-else></span>
            <button type="submit" class="atlas-btn atlas-btn-primary" :disabled="savingPermission">
              {{ savingPermission ? t("common.saving") : t("portal.settings.permission.save") }}
            </button>
          </div>
        </form>
        <div class="account-list perm-reset-row">
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.settings.permission.resetTitle") }}</div>
              <p class="account-hint">{{ t("portal.settings.permission.resetHint") }}</p>
            </div>
            <button
              type="button"
              class="atlas-btn atlas-btn-ghost row-action"
              data-testid="reset-auto-approved"
              :disabled="resettingApprovals"
              @click="resetAutoApprovedTools"
            >
              {{ t("portal.settings.permission.resetAction") }}
            </button>
          </div>
          <p v-if="resetMessage" :class="resetSuccess ? 'ok' : 'err'" class="account-error">
            {{ resetMessage }}
          </p>
        </div>
      </section>

      <section v-else-if="activeTab === 'general'" class="settings-section">
        <div class="settings-pagehead">
          <h4>{{ t("portal.settings.tabs.general") }}</h4>
        </div>
        <div class="account-list">
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.settings.appearance.dreamTitle") }}</div>
              <p class="account-hint">{{ t("portal.settings.appearance.dreamDesc") }}</p>
            </div>
            <AtlasSelect
              :model-value="dreamEnabled ? 'on' : 'off'"
              :options="dreamOptions"
              :disabled="savingDream"
              @update:model-value="onDreamChange"
            />
          </div>
          <p v-if="dreamError" class="err account-error">{{ dreamError }}</p>
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("snapshots.links.title") }}</div>
              <p class="account-hint">{{ t("snapshots.links.settingsHint") }}</p>
            </div>
            <button
              type="button"
              class="atlas-btn atlas-btn-ghost row-action"
              data-testid="settings-manage-snapshots"
              @click="snapshotLinksOpen = true"
            >
              {{ t("portal.accountData.sharedLinks") }}
            </button>
          </div>
          <div class="account-row">
            <div class="account-copy">
              <div class="account-title">{{ t("portal.security.logoutAllTitle") }}</div>
              <p class="account-hint">{{ t("portal.security.logoutAllHint") }}</p>
            </div>
            <button
              type="button"
              class="atlas-btn atlas-btn-danger row-action"
              :disabled="logoutAllBusy"
              @click="openLogoutAllConfirm"
            >
              {{ t("portal.security.logoutAllAction") }}
            </button>
          </div>
        </div>
      </section>
    </div>
    <AccountSecurityPanel
      v-if="securityEditor"
      dialog-only
      :initial-action="securityEditor"
      @close="securityEditor = null"
      @changed="emit('close')"
    />
    <div
      v-if="confirmLogoutAll"
      class="confirm-pop"
      role="dialog"
      aria-modal="true"
      :aria-label="t('portal.security.logoutAllTitle')"
      @mousedown.self="closeLogoutAllConfirm"
      @keydown.escape="closeLogoutAllConfirm"
    >
      <div class="confirm-sheet">
        <header class="confirm-sheet-head">
          <h3>{{ t("portal.security.logoutAllTitle") }}</h3>
          <button
            type="button"
            class="confirm-sheet-close"
            :aria-label="t('common.close')"
            :disabled="logoutAllBusy"
            @click="closeLogoutAllConfirm"
          >×</button>
          <p>{{ t("portal.security.logoutAllConfirmLead") }}</p>
        </header>
        <p v-if="logoutAllError" role="alert" class="err">{{ logoutAllError }}</p>
        <div class="confirm-sheet-actions">
          <button
            type="button"
            class="atlas-btn atlas-btn-ghost"
            :disabled="logoutAllBusy"
            @click="closeLogoutAllConfirm"
          >
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-btn atlas-btn-danger"
            :disabled="logoutAllBusy"
            @click="submitLogoutAll"
          >
            {{ t("portal.security.logoutAllAction") }}
          </button>
        </div>
      </div>
    </div>
  </BaseDialog>
  <SnapshotLinksDialog :open="snapshotLinksOpen" @close="snapshotLinksOpen = false" />
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import AccountSecurityPanel from "@/components/AccountSecurityPanel.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import SettingsUsagePanel from "@/components/SettingsUsagePanel.vue";
import SnapshotLinksDialog from "@/components/SnapshotLinksDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import { apiFetch } from "@/api/client";
import { formatApiError, useAuth } from "@/composables/useAuth";
import { useThemePreferences, type ThemeMode } from "@/composables/useThemePreferences";
import { AVATAR_ACCEPT, checkAvatarFile } from "@/lib/avatarFile";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import { localePreferenceOptions, t, useLocalePreference, type LocalePreference } from "@/i18n";

const props = defineProps<{
  open: boolean;
}>();

const emit = defineEmits<{
  close: [];
}>();

const TAB_IDS = [
  "profile",
  "usage",
  "appearance",
  "permission",
  "general",
] as const;

type SettingsTab = (typeof TAB_IDS)[number];

const TAB_ICONS: Record<SettingsTab, string> = {
  profile: "i-user",
  usage: "i-chart",
  appearance: "i-sun",
  permission: "i-shield",
  general: "i-settings",
};

const tabs = computed(() =>
  TAB_IDS.map((id) => ({
    id,
    label: t(`portal.settings.tabs.${id}`),
    icon: TAB_ICONS[id],
  })),
);

const router = useRouter();
const auth = useAuthStore();
const { mode: themeModeRef, setMode: setThemeMode } = useThemePreferences();
const { preference: localePref, setPreference: setLocalePreference } = useLocalePreference();
const themeMode = computed(() => themeModeRef.value);
const themeOptions = computed(() => [
  { value: "system", label: t("common.localeSystem") },
  { value: "light", label: t("portal.settings.appearance.themeLight") },
  { value: "dark", label: t("portal.settings.appearance.themeDark") },
]);
const localeOptions = computed(() => localePreferenceOptions());
const localePreference = computed(() => localePref.value);
const dreamEnabled = ref(true);
const savingDream = ref(false);
const dreamError = ref("");
const snapshotLinksOpen = ref(false);
const dreamOptions = computed(() => [
  { value: "on", label: t("portal.settings.appearance.dreamOn") },
  { value: "off", label: t("portal.settings.appearance.dreamOff") },
]);

function onLocaleChange(value: string) {
  setLocalePreference(value as LocalePreference);
}

async function onDreamChange(value: string) {
  const next = value === "on";
  if (next === dreamEnabled.value || savingDream.value) return;
  const previous = dreamEnabled.value;
  dreamEnabled.value = next;
  savingDream.value = true;
  dreamError.value = "";
  try {
    const res = await apiFetch("/api/assistant/dream-preference", {
      method: "PUT",
      body: JSON.stringify({ enabled: next }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(formatApiError(err.detail, t("common.error.save")));
    }
    const data = await res.json();
    dreamEnabled.value = Boolean(data.enabled);
  } catch (exc) {
    dreamEnabled.value = previous;
    dreamError.value = exc instanceof Error ? exc.message : t("common.error.save");
  } finally {
    savingDream.value = false;
  }
}
const activeTab = ref<SettingsTab>("profile");
const permissionLevel = ref<"auto" | "confirm">("auto");
const permissionModes = computed(() =>
  (["auto", "confirm"] as const).map((id) => ({
    id,
    title: t(`portal.settings.permission.modes.${id}.title`),
    desc: t(`portal.settings.permission.modes.${id}.desc`),
  })),
);
const savingPermission = ref(false);
const permissionMessage = ref("");
const permissionSuccess = ref(false);
const resettingApprovals = ref(false);
const resetMessage = ref("");
const resetSuccess = ref(false);
const profile = ref({
  username: "",
  nickname: "",
  email: "",
  organization: "",
  avatarUrl: "" as string,
});

const profileMessage = ref("");
const profileSuccess = ref(false);
const savedProfile = ref({ nickname: "", organization: "" });
function rememberProfile() {
  savedProfile.value = { nickname: profile.value.nickname, organization: profile.value.organization };
}
async function saveProfile() {
  if (
    profile.value.nickname === savedProfile.value.nickname
    && profile.value.organization === savedProfile.value.organization
  ) return;
  profileMessage.value = "";
  try {
    const res = await apiFetch("/api/auth/profile", {
      method: "PATCH",
      body: JSON.stringify({ nickname: profile.value.nickname, organization: profile.value.organization }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(formatApiError(data.detail, t("common.error.save")));
    auth.nickname = data.user.nickname;
    profile.value.nickname = String(data.user.nickname || "");
    profile.value.organization = data.user.organization || "";
    rememberProfile();
    profileSuccess.value = true;
  } catch (error) { profileSuccess.value = false; profileMessage.value = error instanceof Error ? error.message : t("common.error.save"); }
}

const profileInitial = computed(() => {
  const fallback = t("portal.settings.profile.initialFallback");
  const source = (profile.value.nickname || fallback).trim();
  return source.slice(0, 1).toUpperCase() || fallback;
});

const { uploadAvatar } = useAuth();

const securityEditor = ref<"password_set" | "email_change" | null>(null);
const hasPassword = ref<boolean | null>(null);
const confirmLogoutAll = ref(false);
const logoutAllBusy = ref(false);
const logoutAllError = ref("");

function openLogoutAllConfirm() {
  securityEditor.value = null;
  logoutAllError.value = "";
  confirmLogoutAll.value = true;
}

function closeLogoutAllConfirm() {
  if (logoutAllBusy.value) return;
  confirmLogoutAll.value = false;
  logoutAllError.value = "";
}

async function submitLogoutAll() {
  if (logoutAllBusy.value) return;
  logoutAllBusy.value = true;
  logoutAllError.value = "";
  try {
    const res = await apiFetch("/api/auth/logout-all", {
      method: "POST",
      body: JSON.stringify({ include_current: true }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(formatApiError(data.detail, t("common.error.save")));
    confirmLogoutAll.value = false;
    useChatStore().clearChatId({ forgetStored: true });
    auth.clear();
    auth.clearRevokeNotice();
    emit("close");
    await router.replace("/login");
  } catch (exc) {
    logoutAllError.value = exc instanceof Error ? exc.message : t("common.error.save");
  } finally {
    logoutAllBusy.value = false;
  }
}

const avatarInputRef = ref<HTMLInputElement | null>(null);
const avatarUploading = ref(false);
const avatarMessage = ref("");
const avatarSuccess = ref(false);

// 头像提示（成功/失败）自动消失：3 秒后清除，避免一直挂着
const AVATAR_MESSAGE_MS = 3000;
let avatarMessageTimer: ReturnType<typeof setTimeout> | null = null;

function setAvatarMessage(text: string, success: boolean) {
  avatarSuccess.value = success;
  avatarMessage.value = text;
  if (avatarMessageTimer) clearTimeout(avatarMessageTimer);
  avatarMessageTimer = setTimeout(() => {
    avatarMessage.value = "";
    avatarMessageTimer = null;
  }, AVATAR_MESSAGE_MS);
}

function clearAvatarMessage() {
  if (avatarMessageTimer) {
    clearTimeout(avatarMessageTimer);
    avatarMessageTimer = null;
  }
  avatarMessage.value = "";
}

onUnmounted(clearAvatarMessage);

async function onAvatarPicked(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  // 允许再次选择同一文件：change 只在值变化时触发
  input.value = "";
  if (!file) return;
  clearAvatarMessage();
  const check = checkAvatarFile(file);
  if (!check.ok) {
    setAvatarMessage(t(`common.error.auth.${check.code}`), false);
    return;
  }
  avatarUploading.value = true;
  try {
    const url = await uploadAvatar(file);
    profile.value = { ...profile.value, avatarUrl: url };
    setAvatarMessage(t("portal.settings.profile.avatarUpdated"), true);
  } catch (exc) {
    setAvatarMessage(exc instanceof Error ? exc.message : t("common.error.upload"), false);
  } finally {
    avatarUploading.value = false;
  }
}

async function load() {
  if (!auth.authSessionId) return;
  const [meRes, securityRes] = await Promise.all([
    apiFetch("/api/auth/me"),
    apiFetch("/api/auth/security/status"),
  ]);
  if (securityRes.ok) {
    const security = await securityRes.json();
    hasPassword.value = Boolean(security.has_password);
  }
  if (meRes.ok) {
    const meBody = await meRes.json();
    const user = meBody.user || {};
    profile.value = {
      username: String(user.username || auth.username || ""),
      nickname: String(user.nickname || auth.nickname || ""),
      email: String(user.email || ""),
      organization: String(user.organization || ""),
      avatarUrl: String(user.avatar_url || auth.avatarUrl || ""),
    };
    rememberProfile();
    const prefs = user.preferences || {};
    const lvl = prefs.tool_permission_level;
    if (lvl === "auto" || lvl === "confirm") {
      permissionLevel.value = lvl;
    } else {
      permissionLevel.value = "auto";
    }
    dreamEnabled.value = prefs.dream_enabled !== false;
    dreamError.value = "";
  } else {
    profile.value = {
      username: auth.username || "",
      nickname: auth.nickname || "",
      email: "",
      organization: "",
      avatarUrl: auth.avatarUrl || "",
    };
    rememberProfile();
  }
}

async function resetAutoApprovedTools() {
  if (resettingApprovals.value) return;
  resettingApprovals.value = true;
  resetMessage.value = "";
  try {
    const res = await apiFetch("/api/auth/auto-approved-tools", {
      method: "DELETE",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(formatApiError(err.detail, t("common.error.save")));
    }
    resetSuccess.value = true;
    resetMessage.value = t("portal.settings.permission.resetDone");
  } catch (exc) {
    resetSuccess.value = false;
    resetMessage.value = exc instanceof Error ? exc.message : t("common.error.save");
  } finally {
    resettingApprovals.value = false;
  }
}

async function savePermissionLevel() {
  savingPermission.value = true;
  permissionMessage.value = "";
  try {
    const res = await apiFetch("/api/auth/tool-permission-level", {
      method: "PUT",
      body: JSON.stringify({ level: permissionLevel.value }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(String(err.detail || "save failed"));
    }
    const data = await res.json();
    permissionLevel.value = data.level;
    permissionSuccess.value = true;
    permissionMessage.value = t("portal.settings.permission.saved");
  } catch (exc) {
    permissionSuccess.value = false;
    permissionMessage.value = exc instanceof Error ? exc.message : t("common.error.save");
  } finally {
    savingPermission.value = false;
  }
}

function onThemeChange(value: string) {
  setThemeMode(value as ThemeMode);
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      activeTab.value = "profile";
      void load();
    } else {
      clearAvatarMessage();
      permissionMessage.value = "";
      resetMessage.value = "";
      securityEditor.value = null;
      snapshotLinksOpen.value = false;
      confirmLogoutAll.value = false;
      logoutAllError.value = "";
    }
  },
);

onMounted(() => {
  if (props.open) void load();
});
</script>

<style scoped>
.settings-dialog :deep(.dialog) {
  width: min(100%, 52rem);
  padding: 0;
}

.settings-dialog :deep(.dialog-header) {
  margin: 0;
  padding: 16px 18px;
  align-items: center;
  border: none;
}

.settings-dialog :deep(.dialog-header h3) {
  font-size: 15px;
  font-weight: 650;
  line-height: 28px;
}

.settings-dialog :deep(.dialog-body) {
  padding: 0;
  gap: 0;
  min-height: 0;
}

.settings-dialog :deep(.close-btn) {
  width: 28px;
  height: 28px;
  margin: 0;
  border-radius: 999px;
  font-size: 18px;
}

.settings-dialog :deep(.close-btn:hover) {
  background: var(--atlas-surface-hover);
  color: var(--atlas-fg);
}

.settings-shell {
  display: grid;
  grid-template-columns: 196px minmax(0, 1fr);
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
}

.settings-tabs {
  display: grid;
  align-content: start;
  gap: 1px;
  padding: 14px 12px;
  border-right: 1px solid var(--atlas-border);
  background: var(--atlas-surface);
}

.settings-nav-item {
  display: flex;
  align-items: center;
  gap: 11px;
  height: auto;
  margin: 0;
  padding: 8px 10px;
  border: none;
  border-radius: 14px;
  background: transparent;
  color: var(--ink-2, var(--atlas-fg-muted));
  font-size: 13.5px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
}

.settings-nav-item :deep(.ico) {
  color: var(--muted, var(--atlas-fg-muted));
}

.settings-nav-item:hover {
  background: var(--surface-2, var(--atlas-surface-hover));
  color: var(--ink, var(--atlas-fg));
}

.settings-nav-item:hover :deep(.ico) {
  color: var(--ink-2, var(--atlas-fg));
}

.settings-nav-item.active {
  background: color-mix(in srgb, var(--surface-3, var(--atlas-bg-muted)) 42%, var(--surface, var(--atlas-surface)));
  color: var(--blue-press, var(--atlas-accent));
  box-shadow: none;
  font-weight: 500;
}

.settings-nav-item.active :deep(.ico) {
  color: var(--blue, var(--atlas-accent));
}

.settings-nav-item:focus-visible {
  outline: 2px solid var(--atlas-accent);
  outline-offset: 1px;
}

.settings-section {
  display: grid;
  align-content: start;
  min-width: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 18px 28px 22px;
}

.settings-pagehead {
  margin: 0 0 4px;
}

.settings-pagehead h4 {
  margin: 0;
  color: var(--atlas-fg);
  font-size: 16px;
  font-weight: 650;
}

.settings-pagehead p,
.settings-note {
  margin: 6px 0 0;
  line-height: 1.5;
}

.setting-row,
.setting-row-end {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  width: 100%;
  margin: 0;
  padding: 10px 0;
  border: none;
}

.profile-form {
  display: contents;
}

.account-list {
  display: flex;
  flex-direction: column;
}

.account-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  min-height: 68px;
  padding: 14px 0;
  border-bottom: 1px solid var(--atlas-border);
}

.account-copy {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.account-title {
  flex: none;
  font-size: 14px;
  font-weight: 600;
  color: var(--atlas-fg);
  white-space: nowrap;
}

.account-hint,
.account-copy .account-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.4;
  color: var(--atlas-fg-muted);
}

.account-control {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  min-width: 0;
}

.account-value {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  color: var(--atlas-fg-muted);
}

.account-row > .atlas-input,
.account-row .atlas-input {
  width: min(240px, 46vw);
  flex: none;
}

.account-error {
  margin: 0;
  padding: 0 0 8px;
  font-size: 13px;
}

.row-action {
  border-radius: 999px;
  padding-inline: 16px;
}

.confirm-pop {
  position: fixed;
  inset: 0;
  z-index: 230;
  display: grid;
  place-items: center;
  padding: 16px;
  background: var(--atlas-overlay);
}

.confirm-sheet {
  width: min(440px, 100%);
  padding: 18px 20px 16px;
  border-radius: 16px;
  background: var(--atlas-surface);
  box-shadow: 0 16px 40px rgb(0 0 0 / 0.16);
  display: grid;
  gap: 14px;
}

.confirm-sheet-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 28px;
  align-items: center;
  column-gap: 8px;
  row-gap: 4px;
  margin: 0;
  padding: 0;
  border: none;
}

.confirm-sheet-head h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  line-height: 28px;
  color: var(--atlas-fg);
}

.confirm-sheet-head p {
  grid-column: 1 / -1;
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--atlas-fg-muted);
}

.confirm-sheet-close {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--atlas-fg-muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.confirm-sheet-close:hover:not(:disabled) {
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
}

.confirm-sheet-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.setting-copy {
  min-width: 0;
}

.setting-label {
  font-size: 14px;
  font-weight: 500;
  color: var(--atlas-fg);
}

.setting-copy .atlas-hint {
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.setting-control-inline {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  width: auto;
  max-width: none;
  justify-self: end;
}

.field-caption {
  font-size: 12px;
  font-weight: 500;
  color: var(--atlas-fg-muted);
}

.field-note {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--atlas-fg-muted);
}

.profile-avatar {
  flex: none;
  width: 56px;
  height: 56px;
  padding: 0;
  border: 1px solid var(--atlas-border);
  border-radius: 999px;
  display: grid;
  place-items: center;
  font-size: 16px;
  font-weight: 650;
  color: var(--atlas-fg);
  background: var(--atlas-bg-muted);
  overflow: hidden;
  cursor: pointer;
}

.profile-avatar:hover:not(:disabled) {
  border-color: var(--atlas-border-strong);
}

.profile-avatar:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.profile-avatar-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.perm-modes {
  display: grid;
  gap: 8px;
  margin: 4px 0 8px;
}

.perm-mode {
  display: grid;
  gap: 2px;
  text-align: left;
  padding: 12px 14px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--atlas-fg);
  cursor: pointer;
}

.perm-mode strong {
  font-size: 14px;
  font-weight: 500;
}

.perm-mode span {
  font-size: 12px;
  color: var(--atlas-fg-muted);
  line-height: 1.45;
}

.perm-mode:hover {
  background: var(--atlas-bg-muted);
}

.perm-mode.active {
  background: var(--atlas-accent-muted);
}

.perm-reset-row {
  margin-top: 8px;
  border-top: 1px solid var(--atlas-border);
}

.perm-reset-row .account-row {
  border-bottom: none;
}

.meta,
.ok,
.err {
  margin: 0;
  font-size: 13px;
}

.ok {
  color: var(--atlas-success);
}

.err {
  color: var(--atlas-danger);
}

.meta {
  color: var(--atlas-fg-muted);
}

.settings-dialog :deep(.atlas-input) {
  box-sizing: border-box;
  height: 36px;
  padding: 0 14px;
  font-size: 14px;
  line-height: 34px;
  border-radius: 999px;
  background: var(--atlas-bg-muted);
  border: 1px solid transparent;
  box-shadow: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
}

.settings-dialog :deep(.atlas-input:hover:not(:focus):not(:disabled)) {
  background: color-mix(in srgb, var(--atlas-bg-muted) 70%, var(--atlas-border));
}

.settings-dialog :deep(.atlas-input:focus),
.settings-dialog :deep(.atlas-input:focus-visible) {
  outline: none;
  background: color-mix(in srgb, var(--atlas-fg) 6%, var(--atlas-bg-muted));
  border-color: color-mix(in srgb, var(--atlas-fg) 18%, transparent);
  box-shadow: none;
}

.settings-dialog :deep(.atlas-input:disabled) {
  opacity: 0.6;
  cursor: not-allowed;
}

.settings-dialog :deep(.security-sheet .atlas-input) {
  width: 100%;
  height: 40px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: var(--atlas-bg-muted);
  box-shadow: none;
}

.settings-dialog :deep(.code-field .atlas-input),
.settings-dialog :deep(.code-field .atlas-input:focus),
.settings-dialog :deep(.code-field .atlas-input:focus-visible) {
  height: 32px;
  padding: 0;
  background: transparent;
  border-color: transparent;
  box-shadow: none;
}

.settings-dialog :deep(.atlas-btn) {
  height: 32px;
  padding: 0 14px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  box-shadow: none;
}

.settings-dialog :deep(.atlas-btn-ghost),
.settings-dialog :deep(.atlas-btn-secondary) {
  background: var(--atlas-surface);
  border: 1px solid var(--atlas-border);
  color: var(--atlas-fg);
}

.settings-dialog :deep(.atlas-btn-ghost:hover:not(:disabled)),
.settings-dialog :deep(.atlas-btn-secondary:hover:not(:disabled)) {
  background: var(--atlas-surface-hover);
  border-color: var(--atlas-border-strong);
}

.settings-dialog :deep(.atlas-btn-primary) {
  border-color: transparent;
}

.settings-dialog :deep(.atlas-btn:focus-visible) {
  outline: none;
  box-shadow: 0 0 0 3px var(--atlas-accent-muted);
}

.settings-dialog :deep(.security-actions [aria-pressed="true"]) {
  background: var(--atlas-accent-muted);
  border-color: var(--atlas-accent);
  color: var(--atlas-fg);
}

.settings-dialog :deep(.atlas-select-root.atlas-select-root) {
  width: auto;
  flex: none;
  max-width: 100%;
}

.settings-dialog :deep(.atlas-select-trigger.atlas-select-trigger) {
  box-sizing: border-box;
  width: auto;
  min-height: 36px;
  height: 36px;
  padding: 0 16px;
  border-radius: 999px;
  font-size: 14px;
  background: var(--atlas-bg-muted);
  border-color: transparent;
}

.settings-dialog :deep(.atlas-select-value) {
  flex: none;
}

.settings-dialog :deep(.atlas-select-trigger:hover:not(:disabled)) {
  background: color-mix(in srgb, var(--atlas-bg-muted) 70%, var(--atlas-border));
  border-color: transparent;
}

.settings-dialog :deep(.atlas-select-trigger:focus),
.settings-dialog :deep(.atlas-select-trigger:focus-visible),
.settings-dialog :deep(.atlas-select-root.open .atlas-select-trigger) {
  background: color-mix(in srgb, var(--atlas-fg) 6%, var(--atlas-bg-muted));
  border-color: color-mix(in srgb, var(--atlas-fg) 18%, transparent);
  box-shadow: none;
}

@media (max-width: 760px) {
  .settings-shell {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
    min-height: 0;
  }

  .settings-tabs {
    display: flex;
    gap: 4px;
    overflow-x: auto;
    min-width: 0;
    border-right: none;
    border-bottom: 1px solid var(--atlas-border);
    padding: 8px 12px;
    background: transparent;
  }

  .settings-nav-item {
    flex: none;
  }

  .settings-section {
    padding: 16px;
  }

  .setting-row,
  .setting-row-end {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }

  .account-row {
    align-items: center;
    gap: 16px;
  }

  .account-row > .atlas-input,
  .account-row .atlas-input {
    width: min(240px, 52%);
  }

  .account-control {
    min-width: 0;
  }

  .setting-control-inline {
    justify-content: flex-start;
  }

  .setting-row-end .atlas-btn {
    justify-self: end;
  }
}
</style>
