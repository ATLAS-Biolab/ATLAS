import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminMonitoringView from "./AdminMonitoringView.vue";
import AdminOpsView from "./AdminOpsView.vue";
import AdminUsageView from "./AdminUsageView.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

vi.mock("vue-chartjs", () => ({
  Bar: { name: "BarStub", render: () => null },
  Doughnut: { name: "DoughnutStub", render: () => null },
}));

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
  formatApiError: (d: { message?: string } | undefined, f: string) => d?.message || f,
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const fetchMock = vi.fn();

async function flush() {
  for (let i = 0; i < 12; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

async function mount(component: object) {
  root = document.createElement("div");
  document.body.append(root);
  app = createApp({ render: () => h(component as never) });
  app.mount(root);
  await flush();
}

beforeEach(() => {
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  app?.unmount();
  app = null;
  root?.remove();
  root = null;
  vi.unstubAllGlobals();
});

describe("admin user display priority (nickname -> username)", () => {
  it("shows nickname before username in monitoring table and session history drawer", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes("/messages")) {
        return {
          ok: true,
          json: async () => ({
            session: {
              id: "web_s1",
              user_id: "user_secret_1",
              username: "u914f8c5c5a",
              nickname: "Dr. Lin",
              title: "RISC 作图",
              parent_session_id: null,
              created_at: "2026-11-26T01:00:00+00:00",
              updated_at: "2026-11-26T01:00:00+00:00",
            },
            items: [],
            total: 0,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          items: [
            {
              id: "web_s1",
              user_id: "user_secret_1",
              kind: "chat",
              username: "u914f8c5c5a",
              nickname: "Dr. Lin",
              project_id: null,
              parent_session_id: null,
              title: "RISC 作图",
              is_active: true,
              settings: {},
              metadata: {},
              created_at: "2026-11-26T01:00:00+00:00",
              updated_at: "2026-11-26T01:00:00+00:00",
              message_count: 2,
              model_id: null,
              has_error: false,
              activity: "done",
            },
            {
              id: "web_s2",
              user_id: "user_secret_2",
              kind: "chat",
              username: "LP12138",
              nickname: "",
              project_id: null,
              parent_session_id: null,
              title: "PRLR 靶点",
              is_active: true,
              settings: {},
              metadata: {},
              created_at: "2026-11-26T01:00:00+00:00",
              updated_at: "2026-11-26T01:00:00+00:00",
              message_count: 1,
              model_id: null,
              has_error: false,
              activity: "done",
            },
          ],
          total: 2,
        }),
      };
    });

    await mount(AdminMonitoringView);
    const cells = [...root!.querySelectorAll("td.cell-user")].map((el) => el.textContent?.trim());
    expect(cells).toEqual(["Dr. Lin", "LP12138"]);
    expect(root!.textContent).not.toContain("u914f8c5c5a");
    expect(root!.textContent).not.toContain("user_secret_1");

    root!.querySelector<HTMLTableRowElement>("tbody tr.data-row")!.click();
    await flush();
    const drawer = root!.querySelector('[role="dialog"]');
    expect(drawer?.textContent).toContain("Dr. Lin");
    expect(drawer?.textContent).not.toContain("u914f8c5c5a");
    expect(drawer?.textContent).not.toContain("user_secret_1");
  });

  it("shows nickname before username in ops active-runs table instead of user_id", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes("/runtime/active")) {
        return {
          ok: true,
          json: async () => ({
            items: [
              {
                run_id: "run_1",
                session_id: "web_1",
                session_title: "Run A",
                user_id: "user_secret_1",
                username: "u914f8c5c5a",
                nickname: "Dr. Lin",
                project_id: null,
                phase: "llm",
                iteration: 1,
                started_at: "2026-11-26T01:00:00+00:00",
                elapsed_seconds: 5,
                instance_id: "inst-1",
              },
              {
                run_id: "run_2",
                session_id: "web_2",
                session_title: "Run B",
                user_id: "user_secret_2",
                username: "LP12138",
                nickname: "",
                project_id: null,
                phase: "tool",
                iteration: 2,
                started_at: "2026-11-26T01:00:00+00:00",
                elapsed_seconds: 8,
                instance_id: "inst-1",
              },
            ],
            total: 2,
            degraded: false,
          }),
        };
      }
      if (String(url).includes("/runtime/preflight")) {
        return {
          ok: true,
          json: async () => ({
            active_queries: 2,
            affected_users: 2,
            longest_running_seconds: 8,
            recent_start_rate_15m: 2,
            window_minutes: 15,
            instances: [],
            degraded: false,
          }),
        };
      }
      return { ok: true, json: async () => ({ effective: {}, overrides: {}, ops_readonly: {} }) };
    });

    await mount(AdminOpsView);
    const text = root!.textContent || "";
    expect(text).toContain("Dr. Lin");
    expect(text).toContain("LP12138");
    expect(text).not.toContain("u914f8c5c5a");
    expect(text).not.toContain("user_secret_1");
    expect(text).not.toContain("user_secret_2");
  });

  it("shows nickname before username in usage table while keeping username as filter key", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (String(url).includes("/admin/usage/trend")) {
        return {
          ok: true,
          json: async () => ({
            buckets: [],
            prompt_tokens: 800,
            completion_tokens: 200,
            total_tokens: 1000,
            cached_tokens: 0,
            calls: 2,
          }),
        };
      }
      return {
        ok: true,
        json: async () => ({
          prompt_tokens: 1200,
          completion_tokens: 300,
          total_tokens: 1500,
          cached_tokens: 0,
          calls: 3,
          users: [
            {
              username: "u914f8c5c5a",
              nickname: "Dr. Lin",
              prompt_tokens: 800,
              completion_tokens: 200,
              total_tokens: 1000,
              cached_tokens: 0,
              calls: 2,
              models: [],
            },
            {
              username: "LP12138",
              nickname: "",
              prompt_tokens: 400,
              completion_tokens: 100,
              total_tokens: 500,
              cached_tokens: 0,
              calls: 1,
              models: [],
            },
          ],
          models: [],
        }),
      };
    });

    await mount(AdminUsageView);
    const text = root!.textContent || "";
    expect(text).toContain("Dr. Lin");
    expect(text).toContain("LP12138");
    expect(text).not.toContain("u914f8c5c5a");

    // 勾选用户后，发给 trend 接口的仍是稳定的 username 筛选键
    root!.querySelector<HTMLInputElement>("tbody tr.user-row input[type='checkbox']")!.click();
    await flush();
    const trendCall = fetchMock.mock.calls.find((call) =>
      String(call[0]).includes("/admin/usage/trend?"),
    );
    const lastTrend = [...fetchMock.mock.calls]
      .reverse()
      .find((call) => String(call[0]).includes("/admin/usage/trend?"));
    expect(trendCall).toBeDefined();
    expect(String(lastTrend?.[0])).toContain("usernames=u914f8c5c5a");
  });
});
