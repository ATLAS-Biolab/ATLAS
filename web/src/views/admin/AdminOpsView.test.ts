import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminOpsView from "./AdminOpsView.vue";
import { __resetAdminConfigForTests } from "@/composables/useAdminConfig";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const fetchMock = vi.fn();

async function flush() {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

beforeEach(() => {
  __resetAdminConfigForTests();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string) => {
    if (String(url).includes("/runtime/preflight")) {
      return {
        ok: true,
        json: async () => ({
          active_queries: 0,
          affected_users: 0,
          longest_running_seconds: 0,
          recent_start_rate_15m: 0,
          window_minutes: 15,
          instances: [],
          degraded: true,
        }),
      };
    }
    if (String(url).includes("/runtime/active")) {
      return { ok: true, json: async () => ({ items: [] }) };
    }
    return {
      ok: true,
      json: async () => ({
        effective: { "search.provider": "duckduckgo" },
        overrides: {},
        schema: [],
        ops_readonly: {
          "app.name": "atlas",
          "app.debug": false,
          "container.runtime": "sandbox",
          "monitoring.metrics_enabled": true,
          "search.tavily_api_key_configured": true,
        },
      }),
    };
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  __resetAdminConfigForTests();
  vi.unstubAllGlobals();
});

describe("AdminOpsView", () => {
  it("renders centered inset-grouped layout with 4 metric cards and hides descriptive filler", async () => {
    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminOpsView) });
    app.mount(root);
    await flush();

    expect(root.querySelectorAll(".pf-cards .metric-card")).toHaveLength(4);

    // Descriptive filler lines removed.
    const text = root.textContent || "";
    expect(text).not.toContain("发布前排查");
    expect(text).not.toContain("无法跨实例聚合");
    expect(text).not.toContain("当前没有任务在跑");
    expect(text).not.toContain("以下为运维层生效值");

    // Grouped inset cards with human-readable titles and hidden raw parameter keys.
    const titles = [...root.querySelectorAll(".group-title")].map((el) => el.textContent?.trim());
    expect(titles).toEqual(["应用与数据", "容器与算力", "模型与工具链", "监控与可观测"]);
    expect(text).toContain("应用名称");
    expect(text).toContain("已配置");
    expect(text).not.toContain("app.name");
    expect(text).not.toContain("monitoring.metrics_enabled");
  });
});
