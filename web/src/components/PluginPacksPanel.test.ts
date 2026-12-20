import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import PluginPacksPanel from "./PluginPacksPanel.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;
const fetchMock = vi.fn();

const PACKS = [
  {
    id: "example-docs",
    name: "示例文档",
    description: "示例个人文档连接器，支持文档库与知识空间等。",
    version: "0.4.0",
    enabled: true,
    user_enabled: false,
    has_credentials: false,
    has_user_credentials: false,
    platform_configured: true,
    oauth_status: "unauthorized",
    oauth_client_scope: "user",
    needs_config: false,
    auth_scope: "user",
    auth_method: "oauth",
    health_status: "unknown",
  },
  {
    id: "examplehub",
    name: "ExampleHub",
    description: "公开文献知识图谱查询插件。",
    version: "0.1.0",
    enabled: true,
    user_enabled: false,
    has_credentials: true,
    has_user_credentials: false,
    platform_configured: true,
    needs_config: false,
    auth_scope: "platform",
    auth_method: "api_key",
    health_status: "unknown",
  },
];

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

beforeEach(() => {
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("tok", "admin", "csrf", "admin", "Admin", null, "u1");
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body || "{}"));
      return {
        ok: true,
        json: async () => ({ ...PACKS[0], enabled: body.enabled ?? true, config_fields: [], skills: [] }),
      };
    }
    if (String(url).endsWith("/plugin-packs/examplehub")) {
      return {
        ok: true,
        json: async () => ({
          ...PACKS[1],
          config_fields: [{ key: "api_key", label: "API Key", secret: true, required: true }],
          skills: [{ skill_id: "lit-query", name: "文献检索查询", description: "Long routing prompt text" }],
        }),
      };
    }
    return { ok: true, json: async () => ({ items: PACKS }) };
  });
  vi.stubGlobal("fetch", fetchMock);

  root = document.createElement("div");
  document.body.append(root);
  app = createApp({ render: () => h(PluginPacksPanel) });
  app.use(pinia);
  app.mount(root);
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

describe("PluginPacksPanel", () => {
  it("renders clean single-line inset rows without verbose descriptions or unknown health noise", async () => {
    await flush();
    const text = root!.textContent || "";
    expect(text).toContain("示例文档");
    expect(text).toContain("ExampleHub");
    expect(text).not.toContain("示例个人文档连接器");
    expect(text).not.toContain("未知");
    expect(text).not.toContain("v0.4.0");

    // Toggle switch directly PATCHes enabled without opening an accordion form.
    const docsSwitch = root!.querySelector<HTMLButtonElement>('[data-pack-id="example-docs"] [role="switch"]')!;
    docsSwitch.click();
    await flush();
    const patchCall = fetchMock.mock.calls.find(([, init]) => init?.method === "PATCH");
    expect(patchCall).toBeTruthy();
    expect(JSON.parse(String(patchCall![1].body))).toEqual({ enabled: false });

    // Platform plugin opens clean credential dialog showing skill chip without verbose skill description.
    const keyBtn = root!.querySelector<HTMLButtonElement>('[data-pack-id="examplehub"] .pack-action-btn')!;
    keyBtn.click();
    await flush();
    const dialog = document.body.querySelector(".plugin-admin-dialog");
    expect(dialog?.textContent).toContain("ExampleHub");
    expect(dialog?.textContent).toContain("文献检索查询");
    expect(dialog?.textContent).not.toContain("Long routing prompt text");
  });
});
