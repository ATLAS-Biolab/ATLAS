import { createPinia, setActivePinia } from "pinia";
import { createApp, nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import NotificationCenter from "@/components/NotificationCenter.vue";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import { useNotificationsStore } from "@/stores/notifications";

let app: ReturnType<typeof createApp> | null = null;

function at(year: number, month: number, day: number, hour: number, minute: number) {
  return new Date(year, month - 1, day, hour, minute).toISOString();
}

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { template: "<div />" } },
      { path: "/agent", component: { template: "<div />" } },
    ],
  });
}

beforeEach(() => {
  const pinia = createPinia();
  setActivePinia(pinia);
});

afterEach(() => {
  app?.unmount();
  app = null;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

async function openCenter() {
  const root = document.createElement("div");
  document.body.appendChild(root);
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = makeRouter();
  app = createApp(NotificationCenter);
  app.use(pinia);
  app.use(router);
  useAuthStore().setSession("auth_test", "tester");
  useNotificationsStore().setSummary(2, null);
  app.mount(root);
  await nextTick();
  (document.querySelector(".ntf-bell") as HTMLButtonElement).click();
  await vi.waitFor(() => expect(document.querySelectorAll(".ntf-row").length).toBeGreaterThan(0));
}

describe("NotificationCenter", () => {
  it("渲染分组列表、结构化项目通知与全部已读，且不渲染已过期标签或标未读按钮", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(
        JSON.stringify({
          total: 2,
          items: [
            {
              id: "ann_old",
              kind: "announcement",
              event_type: "announcement",
              title: "旧维护公告",
              content: "已结束",
              category: "maintenance",
              created_at: at(2026, 10, 11, 8, 7),
              read: true,
            },
            {
              id: "inb_join",
              kind: "inbox",
              event_type: "project.join_requested",
              data: { project_id: "p1", project_name: "Bio", actor_name: "Bob", request_id: "r1" },
              created_at: at(2026, 10, 11, 9, 0),
              read: false,
              actions: [
                { id: "approve", tone: "primary" },
                { id: "reject", tone: "default" },
              ],
              state: null,
            },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    await openCenter();
    expect(document.querySelector(".ntf-expired")).toBeNull();
    expect(document.querySelector(".ntf-row.read .ntf-read-toggle")).toBeNull();
    expect(document.querySelectorAll(".ntf-read-toggle")).toHaveLength(1);
    expect(document.querySelector('.ntf-kind[data-kind="invite"]')).not.toBeNull();
    expect(document.querySelectorAll(".ntf-tabs .atlas-pill-switch button")).toHaveLength(3);
    expect(document.querySelector(".ntf-mark-all")).not.toBeNull();

    fetchSpy.mockResolvedValueOnce(
      new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    (document.querySelector(".ntf-mark-all") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(useNotificationsStore().unreadCount).toBe(0));
  });

  it("外部打开 centerOpen 自动拉取历史并在空尾页回退至有效页", async () => {
    const requestedPages: number[] = [];
    const oneItem = {
      id: "ann_1",
      kind: "announcement",
      event_type: "announcement",
      title: "唯一公告",
      content: "内容",
      category: "announcement",
      created_at: at(2026, 10, 11, 8, 0),
      read: false,
    };
    let totalCount = 25;
    let emptyPage2 = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = new URL(String(input), "http://localhost");
      const p = Number(url.searchParams.get("page") || "1");
      requestedPages.push(p);
      if (p === 2 && emptyPage2) {
        return new Response(JSON.stringify({ total: 1, items: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify({ total: totalCount, items: [oneItem] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    const root = document.createElement("div");
    document.body.appendChild(root);
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = makeRouter();
    app = createApp(NotificationCenter);
    app.use(pinia);
    app.use(router);
    useAuthStore().setSession("auth_test", "tester");
    const store = useNotificationsStore();
    app.mount(root);
    await nextTick();

    // 外部（如点击 Toast/查看全部）直接打开抽屉
    store.setCenterOpen(true);
    await vi.waitFor(() => expect(requestedPages).toEqual([1]));

    // 翻到第 2 页后模拟总量缩为 1，触发空页自动回退至第 1 页
    await nextTick();
    const nextBtn = document.querySelector(
      `button[aria-label="${t("common.nextPage")}"]`,
    ) as HTMLButtonElement | null;
    expect(nextBtn).not.toBeNull();
    nextBtn!.click();
    await vi.waitFor(() => expect(requestedPages).toEqual([1, 2]));
    totalCount = 1;
    emptyPage2 = true;
    store.bumpHistory();
    await vi.waitFor(() => expect(requestedPages).toEqual([1, 2, 2, 1]));
  });
});
