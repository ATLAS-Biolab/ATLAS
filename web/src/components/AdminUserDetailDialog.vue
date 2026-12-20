<template>
  <BaseDialog :open="true" size="lg" :title="t('admin.accounts.detail')" @close="$emit('close')">
    <p v-if="error" class="err-banner" role="alert">{{ error }}</p>
    <p v-if="loading" class="state-muted">{{ t("common.loading") }}</p>

    <div v-if="detail" class="detail-body">
      <!-- Identity header -->
      <section class="identity-head">
        <div class="identity-main">
          <span class="detail-avatar" aria-hidden="true">
            <img v-if="detail.user.avatar_url" :src="detail.user.avatar_url" alt="" class="detail-avatar-img" />
            <template v-else>{{ userInitial }}</template>
          </span>
          <div class="identity-copy">
            <div class="identity-name-row">
              <strong class="identity-name">{{ adminUserName(detail.user) }}</strong>
              <span class="role-chip">{{ roleLabel(detail.user.role) }}</span>
            </div>
            <div class="identity-sub">
              <span>{{ detail.user.email || "—" }}</span>
              <span v-if="!detail.user.email_verified" class="unverified-note">
                · {{ t("admin.accounts.unverified") }}
              </span>
            </div>
          </div>
        </div>
        <span class="detail-status" :data-state="statusKey">
          <span class="status-dot" aria-hidden="true" />
          {{ statusLabel }}
        </span>
      </section>

      <!-- Account deletion / cleanup notices (only when abnormal) -->
      <p
        v-if="detail.user.account_state && detail.user.account_state !== 'active'"
        class="notice-banner"
      >
        {{ t(detail.user.account_state === "deleted" ? "portal.accountData.stateDeleted" : "portal.accountData.stateDeleting") }}
      </p>
      <p v-if="detail.deletion?.state === 'failed'" class="err-banner" role="alert">
        {{ t("portal.accountData.cleanupFailed") }}
      </p>

      <!-- Grouped inset metadata card -->
      <dl class="meta-card">
        <div class="meta-item">
          <dt>{{ t("admin.accounts.organization") }}</dt>
          <dd>{{ detail.user.organization || "—" }}</dd>
        </div>
        <div class="meta-item">
          <dt>{{ t("admin.accounts.password") }}</dt>
          <dd>{{ t(detail.user.has_password ? "admin.accounts.configured" : "admin.accounts.notConfigured") }}</dd>
        </div>
        <div class="meta-item">
          <dt>{{ t("admin.users.colRegistered") }}</dt>
          <dd class="tabular">{{ formatDateTime(detail.user.created_at) }}</dd>
        </div>
        <div class="meta-item">
          <dt>{{ t("admin.accounts.lastLogin") }}</dt>
          <dd class="tabular">
            {{ detail.last_login ? formatDateTime(detail.last_login.created_at) : t("admin.accounts.noLogin") }}
          </dd>
        </div>
      </dl>

      <!-- Activity section with instant capsule filters -->
      <section class="activity-section">
        <div class="activity-head">
          <div class="activity-title">
            <h4>{{ t("admin.accounts.events") }}</h4>
            <span v-if="total > 0" class="activity-count">{{ total }}</span>
          </div>
          <div class="activity-filters">
            <div class="activity-select wide" data-detail-filter="action">
              <AtlasSelect
                :model-value="action"
                :options="actionOptions"
                size="sm"
                :aria-label="t('admin.accounts.action')"
                @update:model-value="onActionChange"
              />
            </div>
            <div class="activity-select" data-detail-filter="outcome">
              <AtlasSelect
                :model-value="outcome"
                :options="outcomeOptions"
                size="sm"
                :aria-label="t('admin.accounts.outcome')"
                @update:model-value="onOutcomeChange"
              />
            </div>
          </div>
        </div>

        <p v-if="eventsLoading" class="events-state">{{ t("common.loading") }}</p>
        <div v-else-if="events.length" class="events-list">
          <article v-for="event in events" :key="event.id" class="event-row">
            <div class="event-main">
              <div class="event-title-row">
                <span
                  class="event-dot"
                  :class="{ 'is-failure': event.outcome !== 'success' }"
                  aria-hidden="true"
                />
                <span class="event-title">{{ eventLabel(event.action) }}</span>
                <span v-if="event.outcome !== 'success'" class="event-fail-tag">
                  {{ t("admin.accounts.failure") }}
                </span>
              </div>
              <p v-if="event.actor_id" class="actor">{{ actorLabel(event) }}</p>
              <p v-if="event.reason" class="event-reason">{{ event.reason }}</p>
            </div>
            <time class="event-time">{{ formatDateTime(event.created_at) }}</time>
          </article>
        </div>
        <p v-else class="events-state">{{ t("admin.accounts.noEvents") }}</p>
      </section>
    </div>

    <template v-if="detail && total > 0" #footer>
      <div class="detail-footer">
        <AtlasPagination
          :page="page"
          :page-size="20"
          :total="total"
          :show-size-changer="false"
          @update:page="changePage"
        />
      </div>
    </template>
  </BaseDialog>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import BaseDialog from "./BaseDialog.vue";
import AtlasPagination from "./common/AtlasPagination.vue";
import AtlasSelect from "./common/AtlasSelect.vue";
import { apiFetch } from "@/api/client";
import { formatApiError } from "@/composables/useAuth";
import { t } from "@/i18n";
import { adminUserName } from "@/lib/adminUserDisplay";
import type { AdminUser } from "@/lib/adminUsers";
import { formatDateTime } from "@/lib/formatTime";

interface SecurityEvent {
  id: string;
  actor_id: string | null;
  actor_username?: string | null;
  actor_nickname?: string | null;
  action: string;
  outcome: string;
  reason: string;
  created_at: string;
}

const props = defineProps<{ userId: string }>();
defineEmits<{ close: [] }>();

const detail = ref<{
  user: AdminUser;
  deletion?: { state: string };
  last_login: { created_at: string } | null;
} | null>(null);
const error = ref("");
const loading = ref(true);
const eventsLoading = ref(false);
const events = ref<SecurityEvent[]>([]);
const total = ref(0);
const page = ref(1);
const action = ref("");
const outcome = ref("");

let filters = { action: "", outcome: "" };
let requestId = 0;
const controller = new AbortController();

const eventLabels: Record<string, string> = {
  "account.export_created": "eventExport",
  "account.export_downloaded": "eventDownload",
  "account.deletion_requested": "eventRetirement",
  "account.deletion_completed": "eventCleanup",
  "login.succeeded": "eventLogin",
  "login.failed": "eventLoginFailed",
  "reauth.failed": "eventReauthFailed",
  "account.enabled": "eventEnabled",
  "account.disabled": "eventDisabled",
  "account.banned": "eventBanned",
  "account.unbanned": "eventUnbanned",
  "password.changed": "eventPassword",
  "email.changed": "eventEmail",
  "email.verified": "eventEmailVerified",
};
const actionOptions = computed(() => [
  { value: "", label: t("admin.accounts.allActions") },
  ...Object.entries(eventLabels).map(([value, key]) => ({
    value,
    label: t(`admin.accounts.${key}`),
  })),
]);

const outcomeOptions = computed(() => [
  { value: "", label: t("admin.accounts.all") },
  { value: "success", label: t("admin.accounts.success") },
  { value: "failure", label: t("admin.accounts.failure") },
]);

const userInitial = computed(() =>
  detail.value ? adminUserName(detail.value.user, "?").slice(0, 1).toUpperCase() : "?",
);

const statusKey = computed(() => {
  const user = detail.value?.user;
  if (!user) return "disabled";
  if (user.account_state && user.account_state !== "active") return "disabled";
  return user.is_banned ? "banned" : user.is_active ? "ok" : "disabled";
});

const statusLabel = computed(() => {
  const user = detail.value?.user;
  if (!user) return "";
  if (user.account_state === "deleting") return t("portal.accountData.stateDeleting");
  if (user.account_state && user.account_state !== "active") return t("portal.accountData.stateDeleted");
  return t(user.is_banned ? "admin.users.banned" : user.is_active ? "admin.users.normal" : "common.disable");
});

function actorLabel(event: SecurityEvent) {
  if (event.actor_id === props.userId) return t("admin.accounts.actorSelf");
  const name = adminUserName({ nickname: event.actor_nickname, username: event.actor_username }, "");
  return name ? `${t("admin.accounts.actor")} · ${name}` : t("admin.accounts.actorOther");
}

function roleLabel(role: string) {
  return t(
    role === "user"
      ? "admin.users.roleUser"
      : role === "guest"
        ? "admin.accounts.guest"
        : ["admin", "platform_admin"].includes(role)
          ? "admin.users.roleAdmin"
          : "admin.accounts.legacyRole",
  );
}

function eventLabel(actionKey: string) {
  const roles = /^account\.role_changed\.([a-z_]+)_to_([a-z_]+)$/.exec(actionKey);
  if (roles) return t("admin.accounts.eventRole", { from: roleLabel(roles[1]), to: roleLabel(roles[2]) });
  return eventLabels[actionKey] ? t(`admin.accounts.${eventLabels[actionKey]}`) : actionKey;
}

async function get(path: string) {
  const res = await apiFetch(`/api/auth/admin/users/${encodeURIComponent(props.userId)}${path}`, {
    signal: controller.signal,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(formatApiError(data.detail, t("common.error.load")));
  return data;
}

async function loadEvents() {
  const id = ++requestId;
  eventsLoading.value = true;
  error.value = "";
  const query = new URLSearchParams({ page: String(page.value), page_size: "20" });
  if (filters.action) query.set("action", filters.action);
  if (filters.outcome) query.set("outcome", filters.outcome);
  try {
    const data = await get(`/events?${query}`);
    if (id === requestId) {
      events.value = data.items;
      total.value = data.total;
    }
  } catch (e) {
    if (id === requestId && !controller.signal.aborted) {
      error.value = e instanceof Error ? e.message : t("common.error.load");
    }
  } finally {
    if (id === requestId) eventsLoading.value = false;
  }
}

function applyEventFilters() {
  filters = { action: action.value.trim(), outcome: outcome.value };
  page.value = 1;
  void loadEvents();
}

function onActionChange(value: string) {
  action.value = value;
  applyEventFilters();
}

function onOutcomeChange(value: string) {
  outcome.value = value;
  applyEventFilters();
}

function changePage(value: number) {
  page.value = value;
  void loadEvents();
}

onMounted(async () => {
  try {
    detail.value = await get("");
    await loadEvents();
  } catch (e) {
    if (!controller.signal.aborted) {
      error.value = e instanceof Error ? e.message : t("common.error.load");
    }
  } finally {
    loading.value = false;
  }
});

onUnmounted(() => {
  controller.abort();
  requestId++;
});
</script>

<style scoped>
.detail-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
}

.state-muted {
  margin: 0;
  padding: 24px 0;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

.err-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--err-soft);
  color: var(--err);
  font-size: 13px;
}

.notice-banner {
  margin: 0;
  padding: 10px 14px;
  border-radius: 12px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 13px;
}

/* Identity summary */
.identity-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 4px 2px 2px;
}

.identity-main {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.detail-avatar {
  flex: none;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: var(--surface-2);
  color: var(--ink-2);
  display: grid;
  place-items: center;
  font-size: 15px;
  font-weight: 600;
  overflow: hidden;
}

.detail-avatar-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.identity-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.identity-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.identity-name {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.02em;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.role-chip {
  flex: none;
  padding: 2px 9px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 450;
}

.identity-sub {
  font-size: 13px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.unverified-note {
  color: var(--err);
}

.detail-status {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-2);
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted-2);
}

.detail-status[data-state="ok"] .status-dot {
  background: var(--ok);
}

.detail-status[data-state="disabled"] {
  color: var(--muted);
}

.detail-status[data-state="banned"] {
  color: var(--err);
}

.detail-status[data-state="banned"] .status-dot {
  background: var(--err);
}

/* Grouped inset facts card */
.meta-card {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px 20px;
  margin: 0;
  padding: 14px 18px;
  border-radius: 14px;
  background: var(--surface-2);
}

.meta-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.meta-item dt {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.35;
}

.meta-item dd {
  margin: 0;
  font-size: 13.5px;
  color: var(--ink);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.tabular {
  font-variant-numeric: tabular-nums;
}

/* Activity section */
.activity-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.activity-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}

.activity-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.activity-title h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.activity-count {
  padding: 1px 8px;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-2);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.activity-filters {
  display: flex;
  align-items: center;
  gap: 8px;
}

.activity-select {
  width: 116px;
}

.activity-select.wide {
  width: 158px;
}

.activity-select :deep(.atlas-select-trigger) {
  height: 32px;
  min-height: 32px;
  padding: 0 11px 0 13px;
  border-radius: var(--r-pill, 999px);
  font-size: 12.5px;
}

.events-list {
  display: flex;
  flex-direction: column;
}

.event-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 2px;
  border-bottom: 1px solid var(--line);
}

.event-row:last-child {
  border-bottom: 0;
}

.event-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.event-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.event-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--line-strong);
}

.event-dot.is-failure {
  background: var(--err);
}

.event-title {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--ink);
  line-height: 1.4;
}

.event-fail-tag {
  font-size: 12px;
  color: var(--err);
}

.actor {
  margin: 0;
  padding-left: 14px;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.4;
}

.event-reason {
  margin: 2px 0 0;
  padding-left: 14px;
  font-size: 12.5px;
  color: var(--ink-2);
  line-height: 1.5;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.event-time {
  flex: none;
  font-size: 12.5px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  line-height: 1.5;
}

.events-state {
  margin: 0;
  padding: 28px 12px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

.detail-footer {
  width: 100%;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}

.detail-footer :deep(.atlas-pagination) {
  margin: 0;
}

@media (max-width: 780px) {
  .meta-card {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .identity-head {
    flex-wrap: wrap;
  }
}

@media (max-width: 520px) {
  .meta-card {
    grid-template-columns: 1fr;
  }
  .event-row {
    flex-direction: column;
    gap: 4px;
  }
  .event-time {
    padding-left: 14px;
  }
}
</style>
