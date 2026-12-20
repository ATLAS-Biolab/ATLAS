import { createPinia, setActivePinia } from "pinia";
import { createApp, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetNotificationRuntimeState } from "@/composables/useNotifications";
import { useAuthStore } from "@/stores/auth";
import { useNotificationsStore, type AnnouncementItem } from "@/stores/notifications";

vi.mock("@/components/MarkdownMessage.vue", () => ({
  default: {
    name: "MarkdownMessage",
    props: ["content", "interactive", "allowAppLinks"],
    template: '<div class="md-stub">{{ content }}</div>',
  },
}));

import NotificationModal from "@/components/NotificationModal.vue";

let app: ReturnType<typeof createApp> | null = null;

function jsonRes(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function ann(overrides: Partial<AnnouncementItem> = {}): AnnouncementItem {
  return {
    id: "ann_1",
    kind: "announcement",
    event_type: "announcement",
    title: "What's New",
    content: "Hello **world**",
    category: "feature_update",
    created_at: new Date(2026, 11, 1).toISOString(),
    ...overrides,
  };
}

function mountModal() {
  const root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  resetNotificationRuntimeState();
  app = createApp(NotificationModal);
  app.use(pinia);
  useAuthStore().setSession("auth_1", "alice");
  app.mount(root);
  return useNotificationsStore();
}

afterEach(() => {
  app?.unmount();
  app = null;
  document.body.innerHTML = "";
  resetNotificationRuntimeState();
  vi.restoreAllMocks();
});

describe("NotificationModal", () => {
  it("仅展示单条公告（无进度条/翻页），展示即自动标已读，关闭不再发额外请求", async () => {
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      calls.push(String(input));
      return jsonRes({ ok: true });
    });
    const store = mountModal();
    store.setSummary(1, ann({ id: "ann_1", title: "Latest" }));

    await vi.waitFor(() => expect(calls).toEqual(["/api/notifications/ann_1/read"]));
    expect(document.querySelector(".ntf-progress")).toBeNull();
    expect(document.querySelector(".ntf-view-all")).toBeNull();
    expect(document.querySelector(".ntf-dot")).toBeNull();
    expect(document.querySelector(".ntf-level")).toBeNull();
    expect(document.querySelector(".ntf-mark-all-btn")).toBeNull();
    expect(store.unreadCount).toBe(0);

    // 轮询返回 null 时，正在阅读的弹窗不会被抽走
    store.setSummary(0, null);
    await nextTick();
    expect(document.querySelector(".ntf-modal")).not.toBeNull();

    // 点「我知道了」直接关闭，0 次额外请求
    (document.querySelector(".ntf-primary-btn") as HTMLButtonElement).click();
    await nextTick();
    expect(store.pendingModal).toBeNull();
    expect(calls).toEqual(["/api/notifications/ann_1/read"]);
  });

  it("历史回看已读公告允许关闭且不发请求", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const store = mountModal();
    store.setSummary(3, null);
    store.setPreview(ann({ id: "ann_c", category: "incident", read: true }));
    await nextTick();

    expect(document.querySelector(".ntf-mark-all-btn")).toBeNull();
    const closeBtn = document.querySelector(".ntf-close") as HTMLButtonElement | null;
    expect(closeBtn).not.toBeNull();
    closeBtn!.click();
    await nextTick();
    expect(store.previewItem).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("任意分类弹窗均展示关闭按钮，若自动已读失败且确认遇 404 则自动清空防锁死", async () => {
    let readCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/summary")) return jsonRes({ unread_count: 0, pending_modal: null });
      readCalls += 1;
      if (readCalls === 1) return jsonRes({ detail: "boom" }, 500);
      return jsonRes({ detail: "not found" }, 404);
    });
    const store = mountModal();
    store.setSummary(1, ann({ id: "ann_c", category: "incident" }));
    await vi.waitFor(() => expect(readCalls).toBe(1));
    await nextTick();

    expect(document.querySelector(".ntf-close")).not.toBeNull();
    (document.querySelector(".ntf-primary-btn") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(store.pendingModal).toBeNull());
    expect(document.querySelector(".ntf-modal")).toBeNull();
  });

  it("预览未读公告打开即自动标已读，点 × 关闭后同步清空 pendingModal", async () => {
    const calls: string[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      calls.push(String(input));
      return jsonRes({ id: "ann_p", read: true });
    });
    const store = mountModal();
    const item = ann({ id: "ann_p", read: false });
    store.setSummary(1, item);
    store.setPreview(item);

    await vi.waitFor(() => expect(calls).toEqual(["/api/notifications/ann_p/read"]));
    expect(store.pendingModal).toBeNull();
    expect(store.unreadCount).toBe(0);

    (document.querySelector(".ntf-close") as HTMLButtonElement).click();
    await nextTick();
    expect(store.previewItem).toBeNull();
  });

  it("存在 .svg-lightbox 时按 Escape 不关闭公告弹窗", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => jsonRes({ ok: true }));
    const store = mountModal();
    store.setSummary(1, ann({ id: "ann_esc" }));
    await vi.waitFor(() => expect(store.sessionReadId).toBe("ann_esc"));

    const lightbox = document.createElement("div");
    lightbox.className = "svg-lightbox";
    document.body.appendChild(lightbox);

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await nextTick();
    expect(document.querySelector(".ntf-modal")).not.toBeNull();
    expect(store.pendingModal?.id).toBe("ann_esc");
  });
});
