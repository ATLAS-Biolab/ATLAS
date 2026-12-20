import { defineStore } from "pinia";
import { ref } from "vue";

export interface NotificationActionItem {
  id: string;
  tone: "primary" | "default";
}

export interface NotificationActionView {
  actions?: NotificationActionItem[];
  state?: string | null;
  read?: boolean;
}

export interface AnnouncementItem extends NotificationActionView {
  id: string;
  kind: "announcement";
  event_type: "announcement";
  title: string;
  content: string;
  cover_image_url?: string | null;
  category: string;
  expire_at?: string | null;
  created_at: string;
  read?: boolean;
  read_at?: string | null;
}

export interface InboxNotificationItem extends NotificationActionView {
  id: string;
  kind: "inbox";
  event_type: string;
  data: Record<string, unknown>;
  created_at: string;
  read?: boolean;
  read_at?: string | null;
}

export type NotificationItem = AnnouncementItem | InboxNotificationItem;
export type NotificationTab = "all" | "unread" | "actionable";

/**
 * 门户通知状态（Pinia 仅存状态；拉取/操作/跨标签页同步在 `composables/useNotifications.ts`）。
 */
export const useNotificationsStore = defineStore("notifications", () => {
  const unreadCount = ref(0);
  const pendingModal = ref<AnnouncementItem | null>(null);
  /** 当前弹窗展示并已自动标为已读的 id：避免 60s 轮询在用户阅读中途把弹窗抽走。 */
  const sessionReadId = ref<string | null>(null);
  const previewItem = ref<AnnouncementItem | null>(null);
  const centerOpen = ref(false);
  const historyRevision = ref(0);
  const stopped = ref(false);

  function setSummary(unread: number, modal: AnnouncementItem | null) {
    unreadCount.value = Math.max(0, unread);
    if (modal) {
      if (pendingModal.value?.id !== modal.id) sessionReadId.value = null;
      pendingModal.value = modal;
    } else if (!pendingModal.value || sessionReadId.value !== pendingModal.value.id) {
      pendingModal.value = null;
      sessionReadId.value = null;
    }
  }

  function setSessionReadId(id: string | null) {
    sessionReadId.value = id;
  }

  function clearModal() {
    pendingModal.value = null;
    sessionReadId.value = null;
  }

  function clearModalIfMatches(id: string) {
    if (pendingModal.value?.id === id) clearModal();
  }

  function adjustUnread(delta: number) {
    unreadCount.value = Math.max(0, unreadCount.value + delta);
  }

  function setPreview(item: AnnouncementItem | null) {
    previewItem.value = item;
  }

  function setCenterOpen(open: boolean) {
    centerOpen.value = open;
  }

  function bumpHistory() {
    historyRevision.value += 1;
  }

  function stopAndClear() {
    stopped.value = true;
    unreadCount.value = 0;
    pendingModal.value = null;
    sessionReadId.value = null;
    previewItem.value = null;
    centerOpen.value = false;
    historyRevision.value += 1;
  }

  function reset() {
    stopped.value = false;
  }

  return {
    unreadCount,
    pendingModal,
    sessionReadId,
    previewItem,
    centerOpen,
    historyRevision,
    stopped,
    setSummary,
    setSessionReadId,
    clearModal,
    clearModalIfMatches,
    adjustUnread,
    setPreview,
    setCenterOpen,
    bumpHistory,
    stopAndClear,
    reset,
  };
});
