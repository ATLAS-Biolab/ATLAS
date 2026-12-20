<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import MorphMenu from "@/components/common/MorphMenu.vue";
import NotificationActions from "@/components/NotificationActions.vue";
import {
  fetchNotificationHistory,
  markAllNotificationsRead,
  markNotificationRead,
  useNotificationState,
} from "@/composables/useNotifications";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import {
  groupNotificationsByDay,
  notificationClock,
  notificationGlyph,
  notificationInstant,
  notificationSummary,
  notificationTitle,
  resolveNotificationRoute,
  type NotificationGlyph,
} from "@/lib/notificationList";
import type {
  NotificationActionView,
  NotificationItem,
  NotificationTab,
} from "@/stores/notifications";

const router = useRouter();
const toast = useToast();
const { store } = useNotificationState();
const badgeLabel = computed(() =>
  store.unreadCount > 99 ? "99+" : String(store.unreadCount),
);

const tabs = computed(() => [
  { id: "all" as NotificationTab, label: t("notification.tabs.all") },
  { id: "unread" as NotificationTab, label: t("notification.tabs.unread") },
  { id: "actionable" as NotificationTab, label: t("notification.tabs.actionable") },
]);

const activeTab = ref<NotificationTab>("all");
const loading = ref(false);
const loadFailed = ref(false);
const markingAll = ref(false);
const items = ref<NotificationItem[]>([]);
const page = ref(1);
const pageSize = ref(15);
const total = ref(0);

let fetchSeq = 0;

const panelOpen = computed({
  get: () => store.centerOpen,
  set: (value: boolean) => store.setCenterOpen(value),
});

const emptyLabel = computed(() => {
  if (activeTab.value === "unread") return t("notification.emptyUnread");
  if (activeTab.value === "actionable") return t("notification.emptyActionable");
  return t("notification.empty");
});

async function loadHistory(opts?: { silent?: boolean }) {
  const seq = ++fetchSeq;
  const silent = Boolean(opts?.silent);
  if (!silent) loading.value = true;
  loadFailed.value = false;
  try {
    const data = await fetchNotificationHistory(page.value, pageSize.value, activeTab.value);
    if (seq !== fetchSeq) return;
    if (data === null) {
      if (!silent) loadFailed.value = true;
      return;
    }
    if (data.items.length === 0 && data.total > 0 && page.value > 1) {
      page.value = Math.max(1, Math.ceil(data.total / pageSize.value));
      await loadHistory({ silent });
      return;
    }
    items.value = data.items;
    total.value = data.total;
  } finally {
    if (seq === fetchSeq && !silent) loading.value = false;
  }
}

watch(
  [() => store.centerOpen, () => store.historyRevision],
  ([open], prev) => {
    if (!open) return;
    const wasOpen = prev ? prev[0] : false;
    if (!wasOpen) {
      page.value = 1;
      void loadHistory();
    } else {
      void loadHistory({ silent: true });
    }
  },
);

function selectTab(tab: NotificationTab) {
  if (activeTab.value === tab) return;
  activeTab.value = tab;
  page.value = 1;
  void loadHistory();
}

function closePanel() {
  panelOpen.value = false;
}

async function onMarkAllRead() {
  if (markingAll.value || store.unreadCount === 0) return;
  markingAll.value = true;
  try {
    const ok = await markAllNotificationsRead();
    if (!ok) toast.danger(t("notification.actionFailed"));
  } finally {
    markingAll.value = false;
  }
}

async function markOneRead(item: NotificationItem) {
  if (item.read) return;
  const res = await markNotificationRead(item.id, {
    skipHistoryBump: activeTab.value === "all",
  });
  if (res === "ok") {
    item.read = true;
    item.read_at = new Date().toISOString();
  }
}

async function openItem(item: NotificationItem) {
  if (item.kind === "announcement") {
    closePanel();
    store.setPreview(item);
    return;
  }
  const hasPendingActions = Boolean(item.actions?.length);
  if (!item.read && !hasPendingActions) {
    const res = await markNotificationRead(item.id, {
      skipHistoryBump: activeTab.value === "all",
    });
    if (res === "ok") item.read = true;
  }
  const route = resolveNotificationRoute(item);
  if (route) {
    closePanel();
    void router.push(route);
  }
}

function onActionUpdated(item: NotificationItem, view: NotificationActionView) {
  item.actions = view.actions;
  item.state = view.state;
  if (view.read) item.read = true;
}

const groups = computed(() => groupNotificationsByDay(items.value, new Date()));

function clockOf(item: NotificationItem): string {
  const date = notificationInstant(item);
  return date ? notificationClock(date) : "";
}

function glyphOf(item: NotificationItem): NotificationGlyph {
  return notificationGlyph(item);
}
</script>

<template>
  <MorphMenu v-model:open="panelOpen" :content-ready="!loading">
    <template #trigger>
      <button
        type="button"
        class="ntf-bell"
        :class="{ open: panelOpen }"
        :title="t('notification.center')"
        :aria-label="t('notification.center')"
        :aria-expanded="panelOpen"
        :aria-haspopup="true"
      >
        <AtlasIcon name="i-bell" size="sm" />
        <span v-if="store.unreadCount > 0" class="ntf-badge">{{ badgeLabel }}</span>
      </button>
    </template>

    <div class="ntf-center" :aria-label="t('notification.tabList')">
      <header class="ntf-center-head">
        <h3>{{ t("notification.tabList") }}</h3>
        <button
          type="button"
          class="ntf-center-close"
          :aria-label="t('common.close')"
          @click="closePanel"
        >
          <AtlasIcon name="i-x" size="sm" />
        </button>
      </header>

      <div class="ntf-tabs">
        <AtlasPillSwitch
          :count="tabs.length"
          :index="tabs.findIndex((tab) => tab.id === activeTab)"
        >
          <button
            v-for="tab in tabs"
            :key="tab.id"
            type="button"
            :class="{ active: activeTab === tab.id }"
            @click="selectTab(tab.id)"
          >
            {{ tab.label }}
          </button>
        </AtlasPillSwitch>
        <button
          v-if="store.unreadCount > 0"
          type="button"
          class="atlas-btn ntf-mark-all"
          :disabled="markingAll"
          @click="onMarkAllRead"
        >
          <AtlasIcon name="i-check" size="xs" />
          <span>{{ t("notification.markAllRead") }}</span>
        </button>
      </div>

      <div class="ntf-center-body">
        <p v-if="loading" class="ntf-center-state">{{ t("common.loading") }}</p>
        <div v-else-if="loadFailed" class="ntf-center-state">
          <p>{{ t("common.error.load") }}</p>
          <button type="button" class="atlas-btn" @click="() => loadHistory()">
            {{ t("common.retry") }}
          </button>
        </div>
        <p v-else-if="!items.length" class="ntf-center-state">
          {{ emptyLabel }}
        </p>
        <div v-else class="ntf-days">
          <section v-for="group in groups" :key="group.key" class="ntf-day">
            <h4 v-if="group.label" class="ntf-day-label">{{ group.label }}</h4>
            <ul class="ntf-list">
              <li
                v-for="item in group.items"
                :key="item.id"
                class="ntf-row"
                :class="{ read: item.read }"
              >
                <span class="ntf-kind" :data-kind="glyphOf(item)" aria-hidden="true">
                  <AtlasIcon v-if="glyphOf(item) === 'invite'" name="i-user-plus" size="sm" />
                  <AtlasIcon v-else-if="glyphOf(item) === 'warning'" name="i-status-warning" size="sm" />
                  <AtlasIcon v-else-if="glyphOf(item) === 'critical'" name="i-status-error" size="sm" />
                  <AtlasIcon v-else-if="glyphOf(item) === 'success'" name="i-status-success" size="sm" />
                  <AtlasIcon v-else name="i-status-info" size="sm" />
                </span>
                <div class="ntf-main">
                  <button type="button" class="ntf-entry" @click="openItem(item)">
                    <span class="ntf-line">
                      <span class="ntf-entry-title">
                        {{ notificationTitle(item) }}
                      </span>
                      <span class="ntf-meta">
                        <span v-if="clockOf(item)" class="ntf-clock">{{ clockOf(item) }}</span>
                        <span class="ntf-unread" :class="{ on: !item.read }" />
                      </span>
                    </span>
                    <span v-if="notificationSummary(item)" class="ntf-entry-summary">
                      {{ notificationSummary(item) }}
                    </span>
                  </button>
                  <NotificationActions
                    v-if="item.kind === 'inbox'"
                    class="ntf-entry-acts"
                    :id="item.id"
                    :view="item"
                    @update="(view) => onActionUpdated(item, view)"
                  />
                </div>
                <button
                  v-if="!item.read"
                  type="button"
                  class="ntf-read-toggle"
                  :title="t('notification.markRead')"
                  :aria-label="t('notification.markRead')"
                  @click.stop="markOneRead(item)"
                >
                  <AtlasIcon name="i-check" size="xs" />
                </button>
              </li>
            </ul>
          </section>
        </div>
      </div>

      <div v-if="!loading && !loadFailed && total > pageSize" class="ntf-center-foot">
        <AtlasPagination
          v-model:page="page"
          v-model:page-size="pageSize"
          :total="total"
          :show-size-changer="false"
          compact
          @change="() => loadHistory()"
        />
      </div>
    </div>
  </MorphMenu>
</template>

<style scoped>
.ntf-bell {
  position: relative;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted-2, #888);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.ntf-bell:hover,
.ntf-bell:active,
.ntf-bell.open {
  background: var(--surface-2, #f0f1f3);
  color: var(--ink, #1a1a1a);
}

.ntf-badge {
  position: absolute;
  top: -2px;
  right: -4px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--err);
  color: #fff;
  font-size: 10px;
  font-weight: 600;
  line-height: 15px;
  text-align: center;
  box-sizing: border-box;
}

.ntf-center {
  height: auto;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: transparent;
  color: var(--ink);
}

.ntf-center-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 0;
}

.ntf-center-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  line-height: 22px;
}

.ntf-center-close {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  border-radius: 999px;
}

.ntf-center-close:hover {
  color: var(--ink);
  background: var(--surface-2);
}

.ntf-tabs {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 18px 6px;
}

.ntf-mark-all {
  flex: none;
  height: 32px;
  padding: 0 13px;
  gap: 5px;
  border: 1px solid var(--line-strong, var(--line));
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink);
  font-size: 12.5px;
  font-weight: 550;
}

.ntf-mark-all:hover:not(:disabled) {
  background: var(--surface-3, var(--overlay-hover, var(--surface-2)));
  border-color: var(--muted);
}

.ntf-center-body {
  flex: none;
  flex-shrink: 0;
  min-height: 160px;
  max-height: calc(min(72vh, 640px) - 148px);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
}

.ntf-center-foot {
  flex: none;
  padding: 4px 18px 14px;
}

.ntf-center-state {
  margin: auto;
  padding: 2.2rem 1rem;
  text-align: center;
  font-size: 0.85rem;
  color: var(--muted);
}

.ntf-center-state .atlas-btn {
  margin-top: 10px;
}

.ntf-days {
  padding: 2px 10px 14px;
}

.ntf-day-label {
  margin: 14px 10px 6px;
  font-size: 12px;
  font-weight: 500;
  line-height: 16px;
  color: var(--muted);
}

.ntf-day:first-child .ntf-day-label {
  margin-top: 6px;
}

.ntf-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.ntf-row {
  position: relative;
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr) 24px;
  column-gap: 10px;
  align-items: start;
  padding: 11px 8px 11px 10px;
  border-radius: 10px;
}

.ntf-row:hover {
  background: var(--surface-2);
}

.ntf-kind {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  color: #3b82f6;
}

.ntf-kind[data-kind="warning"] {
  color: #f5a524;
}

.ntf-kind[data-kind="critical"] {
  color: #dc2626;
}

.ntf-kind[data-kind="success"] {
  color: #16a34a;
}

.ntf-kind[data-kind="invite"] {
  color: var(--ink-2, #3f3f46);
}

.ntf-main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ntf-entry {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
  color: inherit;
}

.ntf-line {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}

.ntf-entry-title {
  flex: 1;
  min-width: 0;
  font-size: 14px;
  font-weight: 620;
  line-height: 21px;
  color: var(--ink);
  word-break: break-word;
}

.ntf-meta {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 21px;
  color: var(--muted-2, var(--muted));
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

.ntf-unread {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: transparent;
}

.ntf-unread.on {
  background: #ef4444;
}

.ntf-entry-summary {
  font-size: 13px;
  line-height: 1.5;
  color: var(--muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.ntf-entry-acts {
  align-self: flex-start;
}

.ntf-row.read .ntf-entry-title {
  color: var(--ink-2, var(--muted));
  font-weight: 500;
}

.ntf-read-toggle {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.12s ease, background 0.12s ease, color 0.12s ease;
}

.ntf-row:hover .ntf-read-toggle,
.ntf-row:focus-within .ntf-read-toggle,
.ntf-read-toggle:focus-visible {
  opacity: 1;
}

.ntf-read-toggle:hover {
  background: var(--bg);
  color: var(--ink);
}
</style>
