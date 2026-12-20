<template>
  <div class="users">
    <header class="users-heading">
      <div class="heading-title">
        <h1>{{ t("admin.accounts.title") }}</h1>
        <span class="count-badge">{{ total }}</span>
      </div>
      <button
        type="button"
        class="atlas-btn atlas-btn-primary invite-trigger"
        @click="showInvites = true"
      >
        {{ t("admin.users.registrationTitle") }}
      </button>
    </header>

    <BaseDialog
      v-if="showInvites"
      :open="true"
      size="xl"
      :title="t('admin.users.registrationTitle')"
      @close="showInvites = false"
    >
      <RegistrationInvitesPanel />
    </BaseDialog>
    <AdminUserChangeDialog
      v-if="pendingChange"
      :user="pendingChange.user"
      :changes="pendingChange.changes"
      :retire="pendingChange.retire"
      @close="pendingChange = null"
      @saved="changed"
    />
    <AdminUserDetailDialog
      v-if="detailId"
      :key="detailId"
      :user-id="detailId"
      @close="detailId = ''"
    />

    <section class="default-quota-bar" data-testid="default-quota-panel">
      <span class="dq-title">{{ t("admin.quota.defaultTitle") }}</span>
      <div v-if="!adminConfig.loaded.value && adminConfig.error.value" class="dq-error" role="alert">
        <span>{{ adminConfig.error.value }}</span>
        <button type="button" class="btn sm" @click="loadDefaultQuota">
          {{ t("common.retry") }}
        </button>
      </div>
      <span v-else-if="!adminConfig.loaded.value" class="dq-loading">{{ t("common.loading") }}</span>
      <div v-else class="dq-controls">
        <span v-if="adminConfig.stale.value" class="dq-stale" role="status">
          {{ t("admin.common.stale") }}
          <button type="button" class="btn sm" @click="loadDefaultQuota">
            {{ t("common.retry") }}
          </button>
        </span>
        <div class="dq-select">
          <AtlasSelect
            :model-value="defaultQuotaMode"
            :options="defaultQuotaModeOptions"
            size="sm"
            :disabled="defaultQuotaSaving || !defaultQuotaReady"
            :aria-label="t('admin.quota.defaultTitle')"
            @update:model-value="onDefaultQuotaModeChange"
          />
        </div>
        <template v-if="defaultQuotaMode === 'custom'">
          <input
            v-model="defaultQuotaValue"
            type="text"
            inputmode="decimal"
            class="atlas-input dq-input"
            :placeholder="t('admin.quota.amountPlaceholder')"
            :aria-label="t('admin.quota.amountPlaceholder')"
            :disabled="defaultQuotaSaving || !defaultQuotaReady"
            data-testid="default-quota-input"
          />
          <div class="dq-unit">
            <AtlasSelect
              :model-value="defaultQuotaUnit"
              :options="quotaUnitOptions"
              size="sm"
              :disabled="defaultQuotaSaving || !defaultQuotaReady"
              :aria-label="t('admin.quota.unitLabel')"
              @update:model-value="defaultQuotaUnit = $event as QuotaUnit"
            />
          </div>
        </template>
        <button
          type="button"
          class="atlas-btn atlas-btn-primary dq-save"
          :disabled="defaultQuotaSaving || !defaultQuotaReady || !defaultQuotaDirty"
          data-testid="default-quota-save"
          @click="saveDefaultQuota"
        >
          {{ t("common.save") }}
        </button>
      </div>
    </section>

    <form class="user-filters" @submit.prevent="applyFilters">
      <AtlasSearch
        v-model="filters.q"
        class="search-field"
        maxlength="200"
        :placeholder="t('admin.accounts.searchHint')"
        :aria-label="t('admin.accounts.searchHint')"
      />
      <div class="filter-group">
        <div class="filter-select" data-filter="role">
          <AtlasSelect
            :model-value="filters.role"
            :options="roleFilterOptions"
            size="sm"
            :aria-label="t('admin.users.colRole')"
            @update:model-value="filters.role = $event"
          />
        </div>
        <div class="filter-select" data-filter="status">
          <AtlasSelect
            :model-value="filters.status"
            :options="statusFilterOptions"
            size="sm"
            :aria-label="t('admin.users.colStatus')"
            @update:model-value="filters.status = $event"
          />
        </div>
        <div class="filter-select wide" data-filter="email">
          <AtlasSelect
            :model-value="filters.email_verified"
            :options="emailFilterOptions"
            size="sm"
            :aria-label="t('admin.accounts.email')"
            @update:model-value="filters.email_verified = $event"
          />
        </div>
        <button type="submit" class="atlas-btn filter-btn">
          {{ t("admin.accounts.search") }}
        </button>
        <button
          type="button"
          class="atlas-btn atlas-btn-ghost reset-btn"
          :class="{ 'is-active': hasActiveFilters }"
          @click="resetFilters"
        >
          {{ t("admin.accounts.resetFilters") }}
        </button>
      </div>
    </form>

    <p v-if="error" class="err" role="alert">{{ error }}</p>

    <AtlasTable class="users-table" fill :loading="loading" :empty="!items.length">
      <template #loading>
        <div class="loading-state" role="status" :aria-label="t('common.loading')">
          <div v-for="row in 6" :key="row" class="skeleton-row">
            <span class="skeleton-avatar" />
            <span class="skeleton-line" />
            <span class="skeleton-line short" />
            <span class="skeleton-line short" />
          </div>
        </div>
      </template>
      <template #empty>
        <div class="empty-state">
          <AtlasIcon name="i-users" size="lg" />
          <strong>{{ t("admin.users.empty") }}</strong>
          <button type="button" class="atlas-btn filter-btn" @click="resetFilters">
            {{ t("admin.accounts.resetFilters") }}
          </button>
        </div>
      </template>
      <template #head>
        <tr>
          <th>{{ t("admin.users.colUsername") }}</th>
          <th>{{ t("admin.accounts.organization") }}</th>
          <th>{{ t("admin.users.colRole") }}</th>
          <th>{{ t("admin.users.colStatus") }}</th>
          <th>{{ t("admin.users.colStorage") }}</th>
          <th>{{ t("admin.users.colRegistered") }}</th>
          <th class="col-actions cell-right">{{ t("agents.colActions") }}</th>
        </tr>
      </template>

      <tr v-for="user in items" :key="user.id">
        <td>
          <div class="user-cell">
            <span class="avatar" aria-hidden="true">
              <img v-if="user.avatar_url" :src="user.avatar_url" alt="" class="avatar-img" />
              <template v-else>{{ initialOf(user) }}</template>
            </span>
            <div class="user-text">
              <span class="username">{{ adminUserName(user) }}</span>
              <span v-if="user.email" class="email" :title="user.email">{{ user.email }}</span>
            </div>
          </div>
        </td>

        <td class="cell-org">
          <span
            v-if="user.organization"
            class="organization"
            :title="user.organization"
          >{{ user.organization }}</span>
          <span v-else class="muted-dash" :title="t('admin.accounts.noOrganization')">—</span>
        </td>

        <td class="cell-role">
          <div class="role-select">
            <AtlasSelect
              :model-value="assignableRole(user.role)"
              :options="roleOptions"
              :disabled="isAccountLocked(user)"
              size="sm"
              trigger-class="role-inline-trigger"
              :menu-min-width="136"
              :aria-label="t('admin.users.colRole')"
              @update:model-value="(value) => patchRole(user, value)"
            />
          </div>
        </td>

        <td>
          <div class="status-cell">
            <span class="status-text" :data-state="statusKey(user)">
              <span class="status-dot" aria-hidden="true" />
              {{ statusLabel(user) }}
            </span>
            <span
              v-if="(user.account_state === 'active' || !user.account_state) && !user.email_verified"
              class="email-state"
            >
              {{ t("admin.accounts.unverified") }}
            </span>
          </div>
        </td>

        <td class="cell-storage">
          <div class="storage-cell">
            <div class="storage-top">
              <span class="storage-nums" :class="{ warn: storageWarn(user) }">
                <template v-if="user.storage">
                  <strong class="storage-used">{{ storageUsedText(user) }}</strong>
                  <span class="storage-limit">/ {{ storageLimitText(user) }}</span>
                </template>
                <span v-else class="muted-dash">—</span>
              </span>
              <button
                type="button"
                class="storage-quota-btn"
                :class="{ 'is-open': storagePopover?.userId === user.id }"
                :data-storage-trigger="user.id"
                :disabled="savingId === user.id"
                :aria-expanded="storagePopover?.userId === user.id"
                aria-haspopup="dialog"
                :title="t('admin.users.storageQuotaTitle')"
                @click.stop="toggleStoragePopover(user, $event)"
              >
                <span>{{ storageQuotaShortLabel(user) }}</span>
                <AtlasIcon name="i-chevron" size="sm" class="quota-chev" />
              </button>
            </div>
            <div
              v-if="storageRatioOf(user) !== null"
              class="storage-bar"
              role="progressbar"
              aria-valuemin="0"
              aria-valuemax="100"
              :aria-valuenow="storagePercentOf(user)"
            >
              <span
                class="storage-bar-fill"
                :class="{ warn: storageWarn(user) }"
                :style="{ width: `${storagePercentOf(user)}%` }"
              />
            </div>
          </div>
        </td>

        <td class="cell-date">
          <span :title="formatDateTime(user.created_at)">
            {{ formatRegistered(user.created_at) }}
          </span>
        </td>

        <td class="col-actions cell-right">
          <div class="row-actions">
            <button type="button" class="row-detail-btn" @click="detailId = user.id">
              {{ t("admin.accounts.detailShort") }}
            </button>
            <button
              type="button"
              class="row-dots"
              :class="{ 'is-open': actionMenu?.userId === user.id }"
              :data-user-menu="user.id"
              aria-haspopup="menu"
              :aria-expanded="actionMenu?.userId === user.id"
              :aria-label="t('admin.users.moreActions')"
              @click.stop="toggleActionMenu(user, $event)"
            >
              <AtlasIcon name="i-dots" size="sm" />
            </button>
          </div>
        </td>
      </tr>
    </AtlasTable>

    <AtlasPagination
      v-if="!loading"
      v-model:page="currentPage"
      v-model:page-size="pageSize"
      :total="total"
    />

    <Teleport to="body">
      <AtlasMenu
        v-if="activeMenuUser && actionMenu"
        class="user-row-menu"
        :style="actionMenuStyle"
        :items="userMenuItems(activeMenuUser)"
        @select="(id) => onActionMenuSelect(activeMenuUser!, id)"
      />

      <div
        v-if="activeStorageUser && storagePopover"
        ref="storagePopoverRef"
        class="user-storage-popover"
        role="dialog"
        :aria-label="t('admin.users.storageQuotaTitle')"
        :style="storagePopoverStyle"
        @pointerdown.stop
        @click.stop
      >
        <div class="storage-pop-head">
          <span>{{ t("admin.users.storageQuotaTitle") }}</span>
          <span v-if="activeStorageUser.storage" class="storage-pop-usage">
            {{ storageUsedText(activeStorageUser) }} / {{ storageLimitText(activeStorageUser) }}
          </span>
        </div>
        <div class="storage-pop-options" role="radiogroup">
          <button
            v-for="option in storageOptions"
            :key="option.value"
            type="button"
            role="radio"
            class="storage-pop-opt"
            :aria-checked="storageChoice(activeStorageUser) === option.value"
            :class="{ selected: storageChoice(activeStorageUser) === option.value }"
            :disabled="savingId === activeStorageUser.id"
            @click="onStorageChoice(activeStorageUser, option.value)"
          >
            <span>{{ option.label }}</span>
          </button>
        </div>
        <form
          v-if="storageChoice(activeStorageUser) === 'custom'"
          class="storage-pop-custom"
          @submit.prevent="saveCustomQuota(activeStorageUser)"
        >
          <input
            ref="customInputRef"
            v-model="customDraft[activeStorageUser.id]"
            type="text"
            inputmode="decimal"
            class="atlas-input storage-gib-input"
            :placeholder="t('admin.quota.amountPlaceholder')"
            :aria-label="t('admin.quota.amountPlaceholder')"
            :disabled="savingId === activeStorageUser.id"
          />
          <select
            v-model="customUnit[activeStorageUser.id]"
            class="atlas-input storage-unit-select"
            :aria-label="t('admin.quota.unitLabel')"
            :disabled="savingId === activeStorageUser.id"
          >
            <option v-for="u in quotaUnits" :key="u" :value="u">{{ u }}</option>
          </select>
          <button
            type="submit"
            class="atlas-btn atlas-btn-primary storage-gib-save"
            :disabled="savingId === activeStorageUser.id"
          >
            {{ t("common.save") }}
          </button>
        </form>
        <div class="atlas-menu-sep" role="separator" />
        <button
          type="button"
          class="storage-pop-rescan"
          :disabled="savingId === activeStorageUser.id"
          @click="rescanFromPopover(activeStorageUser)"
        >
          <AtlasIcon name="i-refresh" size="sm" />
          <span>{{ t("admin.users.storageRescan") }}</span>
        </button>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import AdminUserChangeDialog from "@/components/AdminUserChangeDialog.vue";
import AdminUserDetailDialog from "@/components/AdminUserDetailDialog.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import RegistrationInvitesPanel from "@/components/RegistrationInvitesPanel.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasTable from "@/components/common/AtlasTable.vue";
import { apiFetch } from "@/api/client";
import { useAdminConfig } from "@/composables/useAdminConfig";
import { formatApiError } from "@/composables/useAuth";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import type { AdminUser, AdminUserChanges } from "@/lib/adminUsers";
import { formatBytes } from "@/lib/formatNumber";
import { formatDateTime, formatShortDateTime } from "@/lib/formatTime";
import {
  type AdminStorageQuota,
  parseQuotaInputToBytes,
  QUOTA_WARN_RATIO,
  type QuotaMode,
  quotaRatio,
  type QuotaUnit,
  splitBytesForInput,
} from "@/lib/storageQuota";

type DirectoryUser = AdminUser & { storage?: AdminStorageQuota };
type StorageChoice = QuotaMode;
type FloatingAnchor = { userId: string; top: number; left: number };

const roleOptions = computed(() => [
  { value: "user", label: t("admin.users.roleUser") },
  { value: "admin", label: t("admin.users.roleAdmin") },
]);
const roleFilterOptions = computed(() => [
  { value: "", label: t("admin.accounts.allRoles") },
  { value: "user", label: t("admin.users.roleUser") },
  { value: "admin", label: t("admin.users.roleAdmin") },
]);
const statusFilterOptions = computed(() => [
  { value: "", label: t("admin.accounts.allStatuses") },
  { value: "normal", label: t("admin.users.normal") },
  { value: "disabled", label: t("common.disable") },
  { value: "banned", label: t("admin.users.banned") },
  { value: "retired", label: t("portal.accountData.stateDeleted") },
]);
const emailFilterOptions = computed(() => [
  { value: "", label: t("admin.accounts.allEmails") },
  { value: "true", label: t("admin.accounts.verified") },
  { value: "false", label: t("admin.accounts.unverified") },
]);
const storageOptions = computed(() => [
  { value: "inherit", label: t("admin.users.storageInherit") },
  { value: "custom", label: t("admin.users.storageCustom") },
  { value: "unlimited", label: t("admin.quota.unlimited") },
]);
const quotaUnits: QuotaUnit[] = ["MiB", "GiB", "TiB", "B"];
const quotaUnitOptions = quotaUnits.map((u) => ({ value: u, label: u }));
const defaultQuotaModeOptions = computed(() => [
  { value: "unlimited", label: t("admin.quota.unlimited") },
  { value: "custom", label: t("admin.quota.customAmount") },
]);

const toast = useToast();
const adminConfig = useAdminConfig();
const defaultQuotaReady = ref(false);
const defaultQuotaSaving = ref(false);
const defaultQuotaSaved = ref<number | null>(null);
const defaultQuotaMode = ref<"unlimited" | "custom">("unlimited");
const defaultQuotaValue = ref("");
const defaultQuotaUnit = ref<QuotaUnit>("GiB");

const defaultQuotaDirty = computed(() => {
  if (!defaultQuotaReady.value) return false;
  if (defaultQuotaMode.value === "unlimited") return defaultQuotaSaved.value !== null;
  const parsed = parseQuotaInputToBytes(defaultQuotaValue.value, defaultQuotaUnit.value);
  return parsed === null ? defaultQuotaValue.value.trim() !== "" : parsed !== defaultQuotaSaved.value;
});

function syncDefaultQuotaDraft(bytes: number | null) {
  defaultQuotaSaved.value = bytes;
  if (bytes === null) {
    defaultQuotaMode.value = "unlimited";
    defaultQuotaValue.value = "";
    defaultQuotaUnit.value = "GiB";
  } else {
    defaultQuotaMode.value = "custom";
    const split = splitBytesForInput(bytes);
    defaultQuotaValue.value = split.value;
    defaultQuotaUnit.value = split.unit;
  }
}

async function loadDefaultQuota() {
  const ok = await adminConfig.load({ force: true, silent: defaultQuotaReady.value });
  if (!ok && !adminConfig.loaded.value) {
    defaultQuotaReady.value = false;
    return;
  }
  if (ok || (adminConfig.loaded.value && !defaultQuotaReady.value)) {
    const raw = adminConfig.effective.value["storage.default_quota_bytes"];
    syncDefaultQuotaDraft(typeof raw === "number" && Number.isSafeInteger(raw) ? raw : null);
    defaultQuotaReady.value = true;
  }
}

watch(
  () => adminConfig.loaded.value,
  (isLoaded) => {
    if (!isLoaded) defaultQuotaReady.value = false;
  },
);

function onDefaultQuotaModeChange(value: string) {
  defaultQuotaMode.value = value === "custom" ? "custom" : "unlimited";
  if (defaultQuotaMode.value === "custom" && !defaultQuotaValue.value) {
    defaultQuotaValue.value = "20";
    defaultQuotaUnit.value = "GiB";
  }
}

async function saveDefaultQuota() {
  if (!defaultQuotaReady.value) return;
  let nextBytes: number | null = null;
  if (defaultQuotaMode.value === "custom") {
    const parsed = parseQuotaInputToBytes(defaultQuotaValue.value, defaultQuotaUnit.value);
    if (parsed === null) {
      toast.danger(t("admin.quota.invalidAmount"));
      return;
    }
    nextBytes = parsed;
  }
  defaultQuotaSaving.value = true;
  try {
    const result = await adminConfig.save("storage.default_quota_bytes", nextBytes);
    if (result.aborted) return;
    const raw = adminConfig.effective.value["storage.default_quota_bytes"];
    syncDefaultQuotaDraft(typeof raw === "number" && Number.isSafeInteger(raw) ? raw : null);
    await load();
    if (result.refreshed) toast.success(t("admin.common.saved"));
    else toast.warning(t("admin.common.savedPendingRefresh"));
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : t("common.error.save"));
  } finally {
    defaultQuotaSaving.value = false;
  }
}

const items = ref<DirectoryUser[]>([]);
const total = ref(0);
const pendingChange = ref<{ user: DirectoryUser; changes: AdminUserChanges; retire?: boolean } | null>(null);
const savingId = ref("");
const customDraft = ref<Record<string, string>>({});
const customUnit = ref<Record<string, QuotaUnit>>({});
const showInvites = ref(false);
const detailId = ref("");
const loading = ref(true);
const error = ref("");
const currentPage = ref(1);
const pageSize = ref(20);
const filters = reactive({ q: "", role: "", status: "", email_verified: "" });
const appliedFilters = ref({ ...filters });

const actionMenu = ref<FloatingAnchor | null>(null);
const storagePopover = ref<FloatingAnchor | null>(null);
const storagePopoverRef = ref<HTMLElement | null>(null);
const customInputRef = ref<HTMLInputElement | null>(null);

let controller: AbortController | undefined;
let requestId = 0;

const hasActiveFilters = computed(
  () => Boolean(filters.q.trim() || filters.role || filters.status || filters.email_verified),
);

const activeMenuUser = computed(() =>
  actionMenu.value ? items.value.find((item) => item.id === actionMenu.value?.userId) ?? null : null,
);
const activeStorageUser = computed(() =>
  storagePopover.value
    ? items.value.find((item) => item.id === storagePopover.value?.userId) ?? null
    : null,
);

const actionMenuStyle = computed(() =>
  actionMenu.value
    ? { top: `${actionMenu.value.top}px`, left: `${actionMenu.value.left}px` }
    : {},
);
const storagePopoverStyle = computed(() =>
  storagePopover.value
    ? { top: `${storagePopover.value.top}px`, left: `${storagePopover.value.left}px` }
    : {},
);

function closeOverlays() {
  actionMenu.value = null;
  storagePopover.value = null;
}

function resetFilters() {
  Object.assign(filters, { q: "", role: "", status: "", email_verified: "" });
  applyFilters();
}

function applyFilters() {
  closeOverlays();
  currentPage.value = 1;
  appliedFilters.value = { ...filters };
}

function initialOf(user: DirectoryUser): string {
  return adminUserName(user, "?").slice(0, 1).toUpperCase();
}

function isAccountLocked(user: DirectoryUser): boolean {
  return Boolean(pendingChange.value) || Boolean(user.account_state && user.account_state !== "active");
}

function statusKey(user: DirectoryUser) {
  if (user.account_state && user.account_state !== "active") return "disabled";
  return user.is_banned ? "banned" : user.is_active ? "ok" : "disabled";
}

function statusLabel(user: DirectoryUser) {
  if (user.account_state === "deleting") return t("portal.accountData.stateDeleting");
  if (user.account_state && user.account_state !== "active") return t("portal.accountData.stateDeleted");
  return t(user.is_banned ? "admin.users.banned" : user.is_active ? "admin.users.normal" : "common.disable");
}

function formatRegistered(value: string) {
  return formatShortDateTime(value) || "—";
}

async function load() {
  closeOverlays();
  controller?.abort();
  controller = new AbortController();
  const current = ++requestId;
  loading.value = true;
  error.value = "";
  items.value = [];
  const query = new URLSearchParams({
    page: String(currentPage.value),
    page_size: String(pageSize.value),
  });
  for (const [key, value] of Object.entries(appliedFilters.value)) {
    if (value.trim()) query.set(key, value.trim());
  }
  try {
    const res = await apiFetch(`/api/auth/admin/users?${query}`, {
      signal: controller.signal,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(formatApiError(data.detail, t("common.error.load")));
    if (current !== requestId) return;
    items.value = data.items;
    total.value = data.total;
    const maxPage = Math.max(1, Math.ceil(data.total / pageSize.value));
    if (currentPage.value > maxPage) currentPage.value = maxPage;
  } catch (e) {
    if (current === requestId && !(e instanceof Error && e.name === "AbortError")) {
      error.value = e instanceof Error ? e.message : t("common.error.load");
    }
  } finally {
    if (current === requestId) loading.value = false;
  }
}
function assignableRole(role: string) {
  return role === "platform_admin" ? "admin" : role;
}

function patchRole(user: DirectoryUser, role: string) {
  if (role !== assignableRole(user.role)) pendingChange.value = { user, changes: { role } };
}

function toggleActive(user: DirectoryUser) {
  pendingChange.value = { user, changes: { is_active: !user.is_active } };
}

function toggleBan(user: DirectoryUser) {
  pendingChange.value = { user, changes: { is_banned: !user.is_banned } };
}

function retireUser(user: DirectoryUser) {
  pendingChange.value = { user, changes: {}, retire: true };
}

function placeAnchor(rect: DOMRect, panelWidth: number, panelHeight: number): { top: number; left: number } {
  const pad = 8;
  const gap = 6;
  const left = Math.max(
    pad,
    Math.min(rect.right - panelWidth, window.innerWidth - panelWidth - pad),
  );
  const spaceBelow = window.innerHeight - rect.bottom - gap - pad;
  const top =
    spaceBelow < panelHeight && rect.top - gap - pad > spaceBelow
      ? Math.max(pad, rect.top - panelHeight - gap)
      : Math.min(rect.bottom + gap, Math.max(pad, window.innerHeight - panelHeight - pad));
  return { top, left };
}

function toggleActionMenu(user: DirectoryUser, event: Event) {
  if (actionMenu.value?.userId === user.id) {
    actionMenu.value = null;
    return;
  }
  storagePopover.value = null;
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  actionMenu.value = { userId: user.id, ...placeAnchor(rect, 180, 190) };
}

function userMenuItems(user: DirectoryUser): AtlasMenuItem[] {
  const locked = isAccountLocked(user);
  return [
    {
      id: "rescan",
      icon: "i-refresh",
      label: t("admin.users.storageRescan"),
      disabled: savingId.value === user.id,
    },
    {
      id: "toggle-active",
      icon: "i-power",
      label: user.is_active ? t("common.disable") : t("common.enable"),
      disabled: locked,
      separator: true,
    },
    {
      id: "toggle-ban",
      icon: "i-shield",
      label: user.is_banned ? t("admin.users.unban") : t("admin.users.ban"),
      danger: !user.is_banned,
      disabled: locked,
    },
    {
      id: "retire",
      icon: "i-trash",
      label: t("admin.accounts.retire"),
      danger: true,
      disabled: locked,
      separator: true,
    },
  ];
}

function onActionMenuSelect(user: DirectoryUser, id: string) {
  actionMenu.value = null;
  if (id === "rescan") void rescanStorage(user);
  else if (id === "toggle-active") toggleActive(user);
  else if (id === "toggle-ban") toggleBan(user);
  else if (id === "retire") retireUser(user);
}

function toggleStoragePopover(user: DirectoryUser, event: Event) {
  if (storagePopover.value?.userId === user.id) {
    storagePopover.value = null;
    return;
  }
  actionMenu.value = null;
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  storagePopover.value = { userId: user.id, ...placeAnchor(rect, 280, 260) };
  if (storageChoice(user) === "custom" && !(user.id in customDraft.value)) {
    const current = user.storage?.custom_quota_bytes ?? user.storage?.quota_bytes;
    const split = current != null ? splitBytesForInput(current) : { value: "", unit: "GiB" as QuotaUnit };
    customDraft.value = { ...customDraft.value, [user.id]: split.value };
    customUnit.value = { ...customUnit.value, [user.id]: split.unit };
  }
}
function storageChoice(user: DirectoryUser): StorageChoice {
  if (user.id in customDraft.value) return "custom";
  return user.storage?.quota_mode ?? "inherit";
}

function storageUsedText(user: DirectoryUser): string {
  if (!user.storage) return "—";
  return formatBytes(user.storage.used_bytes);
}

function storageLimitText(user: DirectoryUser): string {
  if (!user.storage) return "";
  if (user.storage.quota_bytes === null) return t("admin.quota.unlimited");
  if (user.storage.quota_bytes === 0) return t("admin.quota.zeroForbidden");
  return formatBytes(user.storage.quota_bytes);
}

function storageQuotaShortLabel(user: DirectoryUser): string {
  const mode = user.storage?.quota_mode ?? "inherit";
  if (mode === "inherit") return t("admin.users.storageDefaultShort");
  if (mode === "custom") return t("admin.users.storageSourceCustom");
  return t("admin.quota.unlimited");
}

function storageRatioOf(user: DirectoryUser): number | null {
  return user.storage ? quotaRatio(user.storage) : null;
}

function storagePercentOf(user: DirectoryUser): number {
  const ratio = storageRatioOf(user);
  if (ratio === null) return 0;
  return Math.round(ratio * 100);
}

function storageWarn(user: DirectoryUser): boolean {
  const ratio = storageRatioOf(user);
  return ratio !== null && ratio >= QUOTA_WARN_RATIO;
}

async function send(user: DirectoryUser, suffix: string, method: string, body?: Record<string, unknown>) {
  savingId.value = user.id;
  error.value = "";
  try {
    const res = await apiFetch(`/api/auth/admin/users/${encodeURIComponent(user.id)}${suffix}`, {
      method,
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      const payload = await res.json().catch(() => ({}));
      throw new Error(formatApiError(payload.detail, t("common.error.update")));
    }
    await load();
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("common.error.update");
  } finally {
    savingId.value = "";
  }
}

function dropDraft(userId: string) {
  const { [userId]: _dropped, ...rest } = customDraft.value;
  customDraft.value = rest;
  const { [userId]: _u, ...restUnit } = customUnit.value;
  customUnit.value = restUnit;
}

async function onStorageChoice(user: DirectoryUser, value: string) {
  if (value === "custom") {
    const current = user.storage?.custom_quota_bytes ?? user.storage?.quota_bytes;
    const split = current != null ? splitBytesForInput(current) : { value: "", unit: "GiB" as QuotaUnit };
    customDraft.value = { ...customDraft.value, [user.id]: split.value };
    customUnit.value = { ...customUnit.value, [user.id]: split.unit };
    await nextTick();
    customInputRef.value?.focus();
    return;
  }
  dropDraft(user.id);
  storagePopover.value = null;
  await send(user, "/storage-quota", "PUT", {
    mode: value === "unlimited" ? "unlimited" : "inherit",
    quota_bytes: null,
  });
}

async function saveCustomQuota(user: DirectoryUser) {
  if (!(user.id in customDraft.value)) return;
  const raw = String(customDraft.value[user.id] ?? "").trim();
  const unit = customUnit.value[user.id] ?? "GiB";
  const bytes = parseQuotaInputToBytes(raw, unit);
  if (bytes === null) {
    error.value = t("admin.quota.invalidAmount");
    return;
  }
  dropDraft(user.id);
  storagePopover.value = null;
  await send(user, "/storage-quota", "PUT", {
    mode: "custom",
    quota_bytes: bytes,
  });
}

async function rescanStorage(user: DirectoryUser) {
  await send(user, "/storage-quota/rescan", "POST");
}

function rescanFromPopover(user: DirectoryUser) {
  storagePopover.value = null;
  void rescanStorage(user);
}

function changed() {
  pendingChange.value = null;
  void load();
}

function onDocPointerDown(event: PointerEvent) {
  if (!actionMenu.value && !storagePopover.value) return;
  const target = event.target;
  if (!(target instanceof Element)) {
    closeOverlays();
    return;
  }
  if (target.closest("[data-user-menu], .user-row-menu")) return;
  if (target.closest("[data-storage-trigger], .user-storage-popover")) return;
  closeOverlays();
}

function onDocKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && (actionMenu.value || storagePopover.value)) {
    closeOverlays();
  }
}

function onViewportScroll(event: Event) {
  if (!actionMenu.value && !storagePopover.value) return;
  if (
    event.target instanceof Node &&
    storagePopoverRef.value?.contains(event.target)
  ) {
    return;
  }
  closeOverlays();
}

watch(pageSize, () => {
  currentPage.value = 1;
});
watch(
  [currentPage, pageSize, appliedFilters],
  () => {
    void load();
  },
  { flush: "post" },
);

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointerDown, true);
  document.addEventListener("keydown", onDocKeydown);
  window.addEventListener("resize", closeOverlays);
  window.addEventListener("scroll", onViewportScroll, true);
  void load();
  void loadDefaultQuota();
});

onUnmounted(() => {
  document.removeEventListener("pointerdown", onDocPointerDown, true);
  document.removeEventListener("keydown", onDocKeydown);
  window.removeEventListener("resize", closeOverlays);
  window.removeEventListener("scroll", onViewportScroll, true);
  requestId++;
  controller?.abort();
});
</script>

<style scoped>
.users {
  flex: 1;
  min-height: 0;
  width: 100%;
  max-height: 100%;
  display: flex;
  flex-direction: column;
  gap: 16px;
  overflow: hidden;
  color: var(--ink);
}

.users-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 2px 0;
}

.heading-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  line-height: 1.3;
}

.count-badge {
  background: var(--surface-2);
  color: var(--muted);
  border-radius: var(--r-pill, 999px);
  padding: 2px 9px;
  font-size: 12px;
  font-weight: 550;
  font-variant-numeric: tabular-nums;
}

.invite-trigger {
  height: 36px;
  padding: 0 16px;
  font-size: 13px;
  font-weight: 550;
  flex: none;
}

/* Filter bar: unified 36px capsule controls grouped cohesively on the left */
.user-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: none;
}

.search-field {
  flex: 0 1 300px;
  min-width: 220px;
}

.filter-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.filter-select {
  width: 124px;
  flex: none;
}

.filter-select.wide {
  width: 142px;
}

.filter-select :deep(.atlas-select-trigger) {
  height: 36px;
  min-height: 36px;
  padding: 0 12px 0 14px;
  font-size: 13px;
  border-radius: var(--r-pill, 999px);
}

.filter-btn {
  height: 36px;
  padding: 0 16px;
  font-size: 13px;
}

.reset-btn {
  height: 36px;
  padding: 0 12px;
  border-color: transparent;
  font-size: 13px;
  color: var(--muted);
}

.reset-btn.is-active {
  color: var(--ink-2);
}

.reset-btn:hover:not(:disabled) {
  border-color: transparent;
  background: var(--surface-2);
  color: var(--ink);
}

.err {
  flex: none;
  color: var(--err);
  margin: 0;
  padding: 10px 14px;
  background: var(--err-soft);
  border-radius: 12px;
  font-size: 13px;
}

.users-table {
  min-height: 200px;
}

/* User cell */
.user-cell {
  display: flex;
  align-items: center;
  gap: 11px;
  min-width: 190px;
}

.avatar {
  flex: none;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12.5px;
  font-weight: 600;
  overflow: hidden;
}

.avatar-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.user-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.username {
  font-size: 13.5px;
  font-weight: 560;
  color: var(--ink);
  line-height: 1.35;
}

.email {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.3;
}

.username,
.email,
.organization {
  display: block;
  max-width: 240px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Organization cell */
.organization {
  font-size: 13px;
  color: var(--ink-2);
  max-width: 180px;
}

.muted-dash {
  color: var(--muted-2);
  font-size: 13px;
}

/* Inline ghost role selector */
.cell-role {
  width: 146px;
}

.role-select {
  display: inline-block;
  max-width: 100%;
}

.role-select :deep(.atlas-select-root) {
  width: auto;
}

.role-select :deep(.role-inline-trigger) {
  width: auto;
  min-height: 28px;
  height: 28px;
  padding: 0 8px 0 10px;
  margin-left: -10px;
  gap: 5px;
  border-radius: var(--r-pill, 999px);
  border: 1px solid transparent;
  background: transparent;
  color: var(--ink-2);
  font-size: 13px;
  font-weight: 400;
}

.role-select :deep(.atlas-select-chev) {
  opacity: 0.42;
  transition: opacity 140ms ease, transform 150ms ease;
}

.role-select :deep(.role-inline-trigger:hover:not(:disabled)),
.role-select :deep(.atlas-select-root.open .role-inline-trigger) {
  background: var(--surface-2);
  border-color: transparent;
  color: var(--ink);
}

.role-select :deep(.role-inline-trigger:hover:not(:disabled) .atlas-select-chev),
.role-select :deep(.atlas-select-root.open .atlas-select-chev) {
  opacity: 1;
}

/* Restrained status indicator */
.status-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  white-space: nowrap;
}

.status-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-2);
  line-height: 1.35;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex: none;
  background: var(--muted-2);
}

.status-text[data-state="ok"] .status-dot {
  background: var(--ok);
}

.status-text[data-state="disabled"] {
  color: var(--muted);
}

.status-text[data-state="banned"] {
  color: var(--err);
}

.status-text[data-state="banned"] .status-dot {
  background: var(--err);
}

.email-state {
  font-size: 11.5px;
  color: var(--err);
  line-height: 1.3;
  padding-left: 12px;
}

/* Compact 2-line storage meter + popover trigger */
.cell-storage {
  min-width: 196px;
}

.storage-cell {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: 230px;
}

.storage-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.storage-nums {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.storage-used {
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
}

.storage-nums.warn .storage-used {
  color: var(--err);
}

.storage-limit {
  font-size: 12px;
  color: var(--muted);
}

.storage-quota-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex: none;
  height: 22px;
  padding: 0 7px 0 8px;
  border: 0;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  font-weight: 450;
  white-space: nowrap;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.storage-quota-btn:hover:not(:disabled),
.storage-quota-btn.is-open {
  background: var(--surface-3);
  color: var(--ink);
}

.storage-quota-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.quota-chev {
  width: 12px;
  height: 12px;
  opacity: 0.65;
  transition: transform 150ms ease;
}

.storage-quota-btn.is-open .quota-chev {
  transform: rotate(180deg);
}

.storage-bar {
  height: 3px;
  width: 100%;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  overflow: hidden;
}

.storage-bar-fill {
  display: block;
  height: 100%;
  border-radius: var(--r-pill, 999px);
  background: var(--blue);
  transition: width 200ms ease;
}

.storage-bar-fill.warn {
  background: var(--err);
}

/* Date & Consolidated actions */
.cell-date {
  font-size: 13px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.col-actions {
  width: 1%;
  white-space: nowrap;
}

.row-actions {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.row-detail-btn {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--ink-2);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.row-detail-btn:hover {
  background: var(--surface-3);
  color: var(--ink);
}

.row-dots {
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: var(--r-pill, 999px);
  background: transparent;
  color: var(--muted);
  display: inline-grid;
  place-items: center;
  cursor: pointer;
  transition: background 140ms ease, color 140ms ease;
}

.row-dots:hover,
.row-dots.is-open {
  background: var(--surface-2);
  color: var(--ink);
}

.users :deep(.atlas-pagination) {
  flex: none;
  margin: 0;
  font-variant-numeric: tabular-nums;
}

.empty-state {
  flex: 1;
  min-height: 240px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--muted);
  padding: 32px;
  text-align: center;
}

.empty-state .ico {
  width: 28px;
  height: 28px;
  opacity: 0.55;
}

.empty-state strong {
  color: var(--ink-2);
  font-size: 14px;
  font-weight: 550;
}

.loading-state {
  padding: 0 20px;
}

.skeleton-row {
  display: flex;
  align-items: center;
  gap: 20px;
  min-height: 60px;
  border-bottom: 1px solid var(--line);
}

.skeleton-avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: var(--surface-2);
}

.skeleton-line {
  height: 10px;
  width: 24%;
  border-radius: 999px;
  background: var(--surface-2);
}

.skeleton-line.short {
  width: 14%;
}

@media (max-width: 1120px) {
  .search-field {
    flex: 1 1 240px;
  }
  .filter-select,
  .filter-select.wide {
    flex: 1;
    width: auto;
    min-width: 124px;
  }
}

@media (max-width: 660px) {
  .users {
    gap: 12px;
    overflow: auto;
  }
  h1 {
    font-size: 1.25rem;
  }
  .search-field {
    flex-basis: 100%;
  }
  .users-table {
    flex-shrink: 0;
    min-height: 300px;
  }
}
</style>

<!-- Teleported row menu & storage quota popover -->
<style>
.user-row-menu {
  position: fixed;
  z-index: 1200;
  min-width: 176px;
}

.user-storage-popover {
  position: fixed;
  z-index: 1200;
  box-sizing: border-box;
  width: 240px;
  padding: 6px;
  border: 1px solid var(--menu-line, var(--line));
  border-radius: 20px;
  background: var(--menu-bg, var(--bg, #fff));
  color: var(--ink, #18181b);
  box-shadow:
    0 2px 8px rgba(0, 0, 0, 0.06),
    0 14px 28px rgba(0, 0, 0, 0.08);
}

.storage-pop-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px 4px;
  font-size: 11.5px;
  font-weight: 550;
  color: var(--muted, #71717a);
}

.storage-pop-usage {
  font-variant-numeric: tabular-nums;
  font-weight: 500;
}

.storage-pop-options {
  display: grid;
  gap: 2px;
}

.storage-pop-opt,
.storage-pop-rescan {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 32px;
  padding: 5px 12px;
  border: 0;
  border-radius: 12px;
  background: transparent;
  color: var(--ink, #18181b);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.storage-pop-opt:hover:not(:disabled),
.storage-pop-rescan:hover:not(:disabled) {
  background: var(--menu-hover, var(--surface-2, #f4f4f5));
}

.storage-pop-opt.selected {
  color: var(--blue, #2f5bea);
  background: color-mix(in srgb, var(--blue, #2f5bea) 8%, transparent);
  font-weight: 560;
}

.storage-pop-opt:disabled,
.storage-pop-rescan:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.storage-pop-custom {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 6px 4px;
}

.storage-gib-input {
  flex: 1;
  min-width: 0;
  height: 32px;
  padding: 0 12px;
  font-size: 13px;
}

.storage-gib-save {
  flex: none;
  height: 32px;
  padding: 0 12px;
  font-size: 12.5px;
}

.storage-unit-select {
  flex: none;
  width: 72px;
  height: 32px;
  padding: 0 8px;
  font-size: 12.5px;
}

.default-quota-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  padding: 12px 16px;
  border-radius: 14px;
  border: 1px solid var(--line);
  background: var(--overlay-bg, var(--bg));
  flex: none;
}

.dq-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}

.dq-error {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  color: var(--err);
}
.dq-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.dq-select {
  width: 136px;
}

.dq-input {
  width: 100px;
  height: 34px;
  padding: 0 12px;
  font-size: 13px;
}

.dq-unit {
  width: 84px;
}

.dq-save {
  height: 34px;
  padding: 0 14px;
  font-size: 13px;
}

</style>
