import { createPinia, setActivePinia } from "pinia";
import { createApp, defineComponent } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearNotificationsOnLogout,
  markAllNotificationsRead,
  markNotificationRead,
  performNotificationAction,
  refreshNotificationSummary,
  resetNotificationRuntimeState,
  useNotifications,
} from "@/composables/useNotifications";
import { toastItems } from "@/composables/useToast";
import { useAuthStore } from "@/stores/auth";
import { useNotificationsStore, type AnnouncementItem } from "@/stores/notifications";

function makeAnn(id: string): AnnouncementItem {
  return {
    id,
    kind: "announcement",
    event_type: "announcement",
    title: `Title ${id}`,
    content: "Body",
    category: "announcement",
    created_at: new Date().toISOString(),
  };
}

function jsonRes(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().setSession("auth_1", "alice");
  useNotificationsStore().reset();
  resetNotificationRuntimeState();
  toastItems().length = 0;
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useNotifications", () => {
  it("首次拉取摘要不弹 Toast 且不再额外请求 /history；退出与切换账号清空状态", async () => {
    const ann = makeAnn("ann_1");
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonRes({
        unread_count: 5,
        pending_modal: ann,
        latest_inbox: {
          id: "inb_old",
          kind: "inbox",
          event_type: "project.member_joined",
          data: { project_id: "p1", project_name: "Bio", actor_name: "Bob" },
          created_at: new Date().toISOString(),
        },
      }),
    );
    await refreshNotificationSummary();
    const store = useNotificationsStore();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(store.unreadCount).toBe(5);
    expect(store.pendingModal?.id).toBe("ann_1");
    expect(toastItems()).toHaveLength(0);

    // 切换账号触发 onAuthSessionChanged 自动清空旧状态并恢复可用
    useAuthStore().setSession("auth_2", "bob");
    expect(store.unreadCount).toBe(0);
    expect(store.pendingModal).toBeNull();
    expect(store.stopped).toBe(false);

    // 登出清空并停止
    useAuthStore().clear();
    expect(store.stopped).toBe(true);
    clearNotificationsOnLogout();
    expect(store.stopped).toBe(true);
  });

  it("有公告弹窗时不额外弹 Toast（消灭双弹）", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    fetchSpy.mockResolvedValueOnce(jsonRes({ unread_count: 0, pending_modal: null, latest_inbox: null }));
    await refreshNotificationSummary();

    fetchSpy.mockResolvedValueOnce(
      jsonRes({ unread_count: 2, pending_modal: makeAnn("ann_2"), latest_inbox: null }),
    );
    await refreshNotificationSummary();
    expect(toastItems()).toHaveLength(0);
  });

  it("markRead 遇 404 自动清空待弹公告防锁死", async () => {
    const store = useNotificationsStore();
    store.setSummary(1, makeAnn("ann_gone"));
    vi.spyOn(globalThis, "fetch").mockResolvedValue(jsonRes({ detail: "not found" }, 404));

    const result = await markNotificationRead("ann_gone");
    expect(result).toBe("not_found");
    expect(store.pendingModal).toBeNull();
  });

  it("并发 refreshNotificationSummary 去重，仅发一次请求", async () => {
    let resolveFetch!: (res: Response) => void;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const p1 = refreshNotificationSummary({ silent: true });
    const p2 = refreshNotificationSummary();
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    resolveFetch(jsonRes({ unread_count: 1, pending_modal: null, latest_inbox: null }));
    await Promise.all([p1, p2]);
    expect(useNotificationsStore().unreadCount).toBe(1);
  });

  it("markAllNotificationsRead 一键清零未读并关闭弹窗，且忽略旧在途 /read 回写", async () => {
    const store = useNotificationsStore();
    store.setSummary(5, makeAnn("ann_1"));
    let resolveRead!: (res: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/read-all")) return Promise.resolve(jsonRes({ ok: true }));
      return new Promise<Response>((resolve) => {
        resolveRead = resolve;
      });
    });

    const slowRead = markNotificationRead("ann_1", { keepModal: true });
    expect(await markAllNotificationsRead()).toBe(true);
    expect(store.unreadCount).toBe(0);
    expect(store.pendingModal).toBeNull();

    resolveRead(jsonRes({ id: "ann_1", read: true }));
    await slowRead;
    expect(store.unreadCount).toBe(0);
    expect(store.pendingModal).toBeNull();
    expect(store.sessionReadId).toBeNull();
  });

  it("performNotificationAction 409 按服务端 read 字段扣减未读且不额外请求 /summary", async () => {
    const store = useNotificationsStore();
    store.setSummary(2, null);
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonRes({ detail: { code: "action_unavailable", state: "approved", read: true } }, 409),
    );

    const view = await performNotificationAction("inb_1", "approve", true);
    expect(view).toEqual({ actions: [], state: "approved", read: true });
    expect(store.unreadCount).toBe(1);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it("并发 markNotificationRead 对同一 ID 去重，仅发一次请求", async () => {
    const store = useNotificationsStore();
    store.setSummary(2, null);
    let resolveFetch!: (res: Response) => void;
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      () =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    const p1 = markNotificationRead("inb_dup");
    const p2 = markNotificationRead("inb_dup");
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    resolveFetch(jsonRes({ id: "inb_dup", read: true }));
    expect(await Promise.all([p1, p2])).toEqual(["ok", "ok"]);
    expect(store.unreadCount).toBe(1);
  });

  it("门户挂载后收到新项目通知直接弹出 Toast，点击跳转且全程不请求 /history", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuthStore().setSession("auth_1", "alice");
    resetNotificationRuntimeState();
    toastItems().length = 0;

    let unread = 0;
    let latestInbox: Record<string, unknown> | null = null;
    let firstSummaryDone: (() => void) | null = null;
    const firstSummaryReady = new Promise<void>((resolve) => {
      firstSummaryDone = resolve;
    });
    const inboxItem = {
      id: "inb_new",
      kind: "inbox",
      event_type: "project.member_joined",
      data: { project_id: "p1", project_name: "Bio", actor_name: "Bob" },
      created_at: new Date().toISOString(),
    };
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      expect(String(input)).toBe("/api/notifications/summary");
      const res = jsonRes({
        unread_count: unread,
        pending_modal: null,
        latest_inbox: latestInbox,
      });
      if (firstSummaryDone) {
        const done = firstSummaryDone;
        firstSummaryDone = null;
        queueMicrotask(() => queueMicrotask(done));
      }
      return res;
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: { template: "<div />" } },
        { path: "/agent", component: { template: "<div />" } },
      ],
    });
    const pushSpy = vi.spyOn(router, "push").mockResolvedValue();
    const Host = defineComponent({
      setup() {
        useNotifications();
        return {};
      },
      template: "<div />",
    });
    const root = document.createElement("div");
    const app = createApp(Host);
    app.use(pinia);
    app.use(router);
    app.mount(root);
    try {
      await firstSummaryReady;
      await vi.waitFor(() => expect(fetchSpy).toHaveBeenCalledTimes(1));
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(toastItems()).toHaveLength(0);

      unread = 1;
      latestInbox = inboxItem;
      await refreshNotificationSummary();
      expect(toastItems()).toHaveLength(1);
      toastItems()[0].onClick?.();
      expect(pushSpy).toHaveBeenCalledWith("/agent?project=p1");

      // 再次拉取同一未读项不会重复弹 Toast，且全程未请求 /history
      unread = 2;
      await refreshNotificationSummary();
      expect(toastItems()).toHaveLength(1);
      expect(fetchSpy).toHaveBeenCalledTimes(3);
    } finally {
      app.unmount();
    }
  });
});
