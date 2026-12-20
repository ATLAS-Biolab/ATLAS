import { getActivePinia } from "pinia";
import { computed, onMounted, onUnmounted } from "vue";
import { useRouter } from "vue-router";
import { apiFetch, readResponseJson } from "@/api/client";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import {
  notificationBody,
  notificationTitle,
  resolveNotificationRoute,
} from "@/lib/notificationList";
import { onAuthSessionChanged, useAuthStore } from "@/stores/auth";
import {
  useNotificationsStore,
  type AnnouncementItem,
  type InboxNotificationItem,
  type NotificationActionView,
  type NotificationItem,
  type NotificationTab,
} from "@/stores/notifications";

export type NotificationWriteResult = "ok" | "not_found" | "error";

export interface NotificationHistoryPage {
  items: NotificationItem[];
  total: number;
}

/** 仅在门户 `AppShell` 且页面可见时轮询：60 秒。 */
const POLL_INTERVAL_MS = 60_000;
const SYNC_CHANNEL_NAME = "atlas:notifications";

let initialized = false;
let summarySeq = 0;
let readAllSeq = 0;
let lastSeenInboxAt: string | null = null;
let lastSeenInboxId: string | null = null;
let inFlightSummary: Promise<void> | null = null;
const inFlightReads = new Map<string, Promise<NotificationWriteResult>>();
let syncChannel: BroadcastChannel | null = null;
let navigateFn: ((path: string) => void) | null = null;

function broadcastSync() {
  const userId = useAuthStore().userId;
  if (!syncChannel || !userId) return;
  try {
    syncChannel.postMessage({ type: "sync", userId });
  } catch {
    /* 浏览器不支持或通道已关闭时静默忽略 */
  }
}

function openSyncChannel() {
  if (syncChannel || typeof BroadcastChannel === "undefined") return;
  try {
    syncChannel = new BroadcastChannel(SYNC_CHANNEL_NAME);
    syncChannel.onmessage = (event: MessageEvent) => {
      const payload = event.data as { type?: string; userId?: string } | null;
      if (!payload || payload.type !== "sync") return;
      if (!payload.userId || payload.userId !== useAuthStore().userId) return;
      useNotificationsStore().bumpHistory();
      void refreshNotificationSummary({ silent: true });
    };
  } catch {
    syncChannel = null;
  }
}

function closeSyncChannel() {
  if (!syncChannel) return;
  try {
    syncChannel.close();
  } catch {
    /* ignore */
  }
  syncChannel = null;
}

export function resetNotificationRuntimeState() {
  initialized = false;
  summarySeq += 1;
  readAllSeq += 1;
  lastSeenInboxAt = null;
  lastSeenInboxId = null;
  inFlightSummary = null;
  inFlightReads.clear();
}

export function clearNotificationsOnLogout() {
  if (getActivePinia()) {
    useNotificationsStore().stopAndClear();
  }
  resetNotificationRuntimeState();
  closeSyncChannel();
}

// 复用仓库既有会话变更契约：登出、被踢、同标签页切换账号都会立刻清空旧状态。
onAuthSessionChanged(() => {
  if (!getActivePinia()) {
    resetNotificationRuntimeState();
    closeSyncChannel();
    return;
  }
  const auth = useAuthStore();
  const store = useNotificationsStore();
  store.stopAndClear();
  resetNotificationRuntimeState();
  closeSyncChannel();
  if (auth.authSessionId) {
    store.reset();
    if (navigateFn) {
      openSyncChannel();
      void refreshNotificationSummary({ silent: true });
    }
  }
});

function isNewerInbox(item: InboxNotificationItem): boolean {
  if (item.id === lastSeenInboxId) return false;
  if (lastSeenInboxAt === null) return true;
  if (item.created_at > lastSeenInboxAt) return true;
  return (
    item.created_at === lastSeenInboxAt &&
    (lastSeenInboxId === null || item.id > lastSeenInboxId)
  );
}

function showInboxToast(fresh: InboxNotificationItem) {
  const toast = useToast();
  const title = notificationTitle(fresh);
  const body = notificationBody(fresh).trim() || undefined;
  const route = resolveNotificationRoute(fresh);
  const onClick = () => {
    if (!navigateFn) return;
    if (route) navigateFn(route);
    else useNotificationsStore().setCenterOpen(true);
  };
  if (
    fresh.event_type === "project.member_removed" ||
    fresh.event_type === "project.deleted"
  ) {
    toast.warning(title, body, onClick);
  } else {
    toast.info(title, body, onClick);
  }
}

export function refreshNotificationSummary(opts?: { silent?: boolean }): Promise<void> {
  const auth = useAuthStore();
  const store = useNotificationsStore();
  if (!auth.authSessionId || store.stopped) return Promise.resolve();
  if (inFlightSummary) return inFlightSummary;
  const seq = ++summarySeq;
  const sessionRev = auth.sessionRevision;
  const task = (async () => {
    try {
      const res = await apiFetch("/api/notifications/summary");
      if (res.status === 401) {
        if (auth.sessionRevision === sessionRev) clearNotificationsOnLogout();
        return;
      }
      if (!res.ok) return;
      const data = await readResponseJson<{
        unread_count?: number;
        pending_modal?: AnnouncementItem | null;
        latest_inbox?: InboxNotificationItem | null;
      }>(res);
      if (!data || seq !== summarySeq || auth.sessionRevision !== sessionRev || store.stopped) {
        return;
      }
      const unread = typeof data.unread_count === "number" ? data.unread_count : 0;
      const modal = data.pending_modal ?? null;
      const wasInitialized = initialized;
      initialized = true;
      store.setSummary(unread, modal);

      const latest = data.latest_inbox ?? null;
      if (latest && isNewerInbox(latest)) {
        lastSeenInboxAt = latest.created_at;
        lastSeenInboxId = latest.id;
        // 首次冷启动不弹 Toast；有公告弹窗展示时绝不再弹 Toast，消灭双弹。
        if (
          wasInitialized &&
          !opts?.silent &&
          modal === null &&
          store.previewItem === null &&
          navigateFn
        ) {
          showInboxToast(latest);
        }
      }
    } catch {
      /* 网络抖动静默，等下次聚焦或轮询 */
    }
  })();
  inFlightSummary = task;
  void task.finally(() => {
    if (inFlightSummary === task) inFlightSummary = null;
  });
  return task;
}

export async function fetchNotificationHistory(
  page = 1,
  pageSize = 20,
  tab: NotificationTab = "all",
): Promise<NotificationHistoryPage | null> {
  const auth = useAuthStore();
  if (!auth.authSessionId) return null;
  const sessionRev = auth.sessionRevision;
  try {
    const params = new URLSearchParams({
      tab,
      page: String(Math.trunc(page)),
      page_size: String(Math.trunc(pageSize)),
    });
    const res = await apiFetch(`/api/notifications/history?${params.toString()}`);
    if (res.status === 401) {
      if (auth.sessionRevision === sessionRev) clearNotificationsOnLogout();
      return null;
    }
    if (!res.ok) return null;
    const data = await readResponseJson<{ items?: NotificationItem[]; total?: number }>(res);
    if (auth.sessionRevision !== sessionRev) return null;
    const items = Array.isArray(data?.items) ? data.items : [];
    for (const item of items) {
      if (item.kind === "inbox" && !item.read && isNewerInbox(item)) {
        lastSeenInboxAt = item.created_at;
        lastSeenInboxId = item.id;
      }
    }
    return { items, total: typeof data?.total === "number" ? data.total : 0 };
  } catch {
    return null;
  }
}

export async function markNotificationRead(
  id: string,
  opts?: { keepModal?: boolean; skipHistoryBump?: boolean },
): Promise<NotificationWriteResult> {
  const auth = useAuthStore();
  if (!auth.authSessionId) return "error";
  const store = useNotificationsStore();
  const existing = inFlightReads.get(id);
  if (existing) {
    const result = await existing;
    if (result === "ok" && !opts?.keepModal) store.clearModalIfMatches(id);
    return result;
  }
  const sessionRev = auth.sessionRevision;
  const startReadAllSeq = readAllSeq;
  const task = (async (): Promise<NotificationWriteResult> => {
    try {
      const res = await apiFetch(`/api/notifications/${encodeURIComponent(id)}/read`, {
        method: "POST",
      });
      if (auth.sessionRevision !== sessionRev || readAllSeq !== startReadAllSeq) return "ok";
      if (res.status === 404) {
        store.clearModalIfMatches(id);
        return "not_found";
      }
      if (!res.ok) return "error";
      if (opts?.keepModal) {
        if (store.pendingModal?.id === id) store.setSessionReadId(id);
      } else {
        store.clearModalIfMatches(id);
      }
      store.adjustUnread(-1);
      if (!opts?.skipHistoryBump) store.bumpHistory();
      broadcastSync();
      return "ok";
    } catch {
      return "error";
    }
  })();
  inFlightReads.set(id, task);
  void task.finally(() => {
    if (inFlightReads.get(id) === task) inFlightReads.delete(id);
  });
  return task;
}

export async function markAllNotificationsRead(): Promise<boolean> {
  const auth = useAuthStore();
  if (!auth.authSessionId) return false;
  try {
    const res = await apiFetch("/api/notifications/read-all", { method: "POST" });
    if (!res.ok) return false;
    summarySeq += 1;
    readAllSeq += 1;
    inFlightSummary = null;
    const store = useNotificationsStore();
    store.clearModal();
    store.setSummary(0, null);
    store.bumpHistory();
    broadcastSync();
    return true;
  } catch {
    return false;
  }
}

export async function performNotificationAction(
  id: string,
  actionId: string,
  wasUnread = true,
): Promise<NotificationActionView> {
  const res = await apiFetch(
    `/api/notifications/${encodeURIComponent(id)}/actions/${encodeURIComponent(actionId)}`,
    { method: "POST" },
  );
  const body =
    (await readResponseJson<
      NotificationActionView & { detail?: { state?: string | null; read?: boolean } }
    >(res)) ?? {};
  const store = useNotificationsStore();
  if (res.status === 409) {
    const wasMarkedRead = Boolean(body.detail?.read);
    if (wasMarkedRead) {
      if (wasUnread) store.adjustUnread(-1);
      store.bumpHistory();
      broadcastSync();
    }
    return { actions: [], state: body.detail?.state ?? null, read: wasMarkedRead };
  }
  if (!res.ok) throw new Error(t("notification.actionFailed"));
  if (wasUnread) store.adjustUnread(-1);
  store.bumpHistory();
  broadcastSync();
  return { actions: body.actions ?? [], state: body.state ?? null, read: true };
}

export function useNotificationState() {
  const store = useNotificationsStore();
  const isPreview = computed(() => store.previewItem !== null);
  const currentModal = computed<AnnouncementItem | null>(
    () => store.previewItem ?? store.pendingModal,
  );
  return { store, isPreview, currentModal };
}

/**
 * 门户通知纯 HTTP 拉取生命周期（仅 `AppShell` 挂载一次；`/agent` 不挂载，完全静默）：
 * 挂载 + 切回标签页 + 页面可见时每 60s 轮询 + BroadcastChannel 跨标签页同步。
 */
export function useNotifications() {
  const auth = useAuthStore();
  const router = useRouter();
  const state = useNotificationState();
  let pollTimer: number | undefined;

  function onVisibilityChange() {
    if (document.visibilityState === "visible") {
      void refreshNotificationSummary();
    }
  }

  onMounted(() => {
    navigateFn = (path: string) => {
      void router.push(path);
    };
    if (!auth.authSessionId) return;
    state.store.reset();
    resetNotificationRuntimeState();
    openSyncChannel();
    void refreshNotificationSummary({ silent: true });
    pollTimer = window.setInterval(() => {
      if (document.visibilityState === "visible") {
        void refreshNotificationSummary();
      }
    }, POLL_INTERVAL_MS);
    document.addEventListener("visibilitychange", onVisibilityChange);
  });

  onUnmounted(() => {
    navigateFn = null;
    if (pollTimer !== undefined) {
      window.clearInterval(pollTimer);
      pollTimer = undefined;
    }
    document.removeEventListener("visibilitychange", onVisibilityChange);
    closeSyncChannel();
    state.store.setCenterOpen(false);
    state.store.setPreview(null);
    if (state.store.sessionReadId) state.store.clearModalIfMatches(state.store.sessionReadId);
  });

  return state;
}
