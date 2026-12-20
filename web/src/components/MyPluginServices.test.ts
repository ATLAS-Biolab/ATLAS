import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import MyPluginServices from "./MyPluginServices.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

const NOTES_KEY_HINT = "请打开示例笔记设置 → API 密钥 → 生成 API KEY";
const fields = [
  { key: "client_id", label: "Client ID", secret: true, required: true, setup_url: "https://notes.example.org/api-key", hint: NOTES_KEY_HINT },
  { key: "api_key", label: "API Key", secret: true, required: true, setup_url: "https://notes.example.org/api-key", hint: NOTES_KEY_HINT },
];
function pack(saved = false) {
  return { id: "example-notes", name: "example-notes", version: "0.1.1", enabled: true, user_enabled: false, has_credentials: false, has_user_credentials: saved, needs_config: !saved, auth_scope: "user", auth_method: "api_key", health_status: "unknown" };
}
let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;
let saved: boolean;
let failSave: boolean;
let failDetail: boolean;
let fetcher: ReturnType<typeof vi.fn>;
async function settle() { for (let i = 0; i < 5; i++) { await new Promise(resolve => setTimeout(resolve, 0)); await nextTick(); } }
function dialog() { return document.querySelector<HTMLElement>('[role="dialog"]')!; }
function saveButton() { return dialog().querySelector<HTMLButtonElement>('button[type="submit"]')!; }
function enter(key: string, value: string) {
  const input = dialog().querySelector<HTMLInputElement>(`#plugin-key-example-notes-${key}`)!;
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}
async function mountAndOpen() {
  const pinia = createPinia(); setActivePinia(pinia);
  root = document.createElement("div"); document.body.appendChild(root);
  app = createApp({ render: () => h(MyPluginServices) }); app.use(pinia); app.mount(root);
  await settle();
  root.querySelector<HTMLButtonElement>(".plugin-key-btn")!.click(); await settle();
}
beforeEach(() => {
  saved = false; failSave = false; failDetail = false;
  localStorage.clear(); __resetLocaleForTests(); setLocalePreference("zh-CN");
  fetcher = vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/opt-in")) {
      if (failSave) return new Response(JSON.stringify({ detail: "暂时无法保存，请重试。" }), { status: 503 });
      saved = true;
    }
    if (url.endsWith("/example-notes") && failDetail) return new Response(JSON.stringify({ detail: "配置加载失败" }), { status: 503 });
    return new Response(JSON.stringify(url.endsWith("/plugin-packs") ? { items: [pack(saved)] } : { ...pack(saved), config_fields: fields, skills: [], mcp: null }));
  });
  vi.stubGlobal("fetch", fetcher);
});
afterEach(() => { app?.unmount(); root?.remove(); app = null; vi.unstubAllGlobals(); });

describe("plugin connection configuration", () => {
  it("names the action and presents shared setup instructions once", async () => {
    await mountAndOpen();
    expect(dialog().getAttribute("aria-label")).toBe("配置 example-notes");
    expect(dialog().textContent).not.toContain("填写你的连接信息，保存后可启用插件。");
    expect(dialog().textContent).not.toContain("连接信息将加密保存，仅用于此插件。");
    const link = dialog().querySelector<HTMLAnchorElement>('a[href="https://notes.example.org/api-key"]')!;
    const apiKey = dialog().querySelector<HTMLInputElement>("#plugin-key-example-notes-api_key")!;
    expect(dialog().querySelectorAll('a[href="https://notes.example.org/api-key"]')).toHaveLength(1);
    expect(link.textContent).toContain("获取秘钥");
    expect(apiKey.compareDocumentPosition(link) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(dialog().textContent?.match(/请打开示例笔记设置 → API 密钥 → 生成 API KEY/g)).toHaveLength(1);
    for (const key of ["client_id", "api_key"]) {
      const input = dialog().querySelector<HTMLInputElement>(`#plugin-key-example-notes-${key}`)!;
      expect(input.required).toBe(true);
      expect(dialog().querySelector(`label[for="${input.id}"]`)).not.toBeNull();
      expect(input.autocomplete).toBe("new-password");
    }
  });
  it("requires every required field for a new connection and preserves explicit enablement", async () => {
    await mountAndOpen();
    expect(saveButton().disabled).toBe(true);
    enter("client_id", "client-test"); await settle();
    expect(saveButton().disabled).toBe(true);
    enter("api_key", "key-test"); await settle();
    expect(saveButton().disabled).toBe(false);
    dialog().querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await settle();
    const call = fetcher.mock.calls.find(([url]) => String(url).endsWith("/opt-in"))!;
    expect(JSON.parse((call[1] as RequestInit).body as string)).toEqual({ credentials: { client_id: "client-test", api_key: "key-test" } });
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });
  it("replaces one stored field without opening or resubmitting the other", async () => {
    saved = true; await mountAndOpen();
    expect(dialog().querySelectorAll("input")).toHaveLength(0);
    dialog().querySelector<HTMLButtonElement>('[aria-label="替换 Client ID"]')!.click(); await settle();
    expect(dialog().querySelectorAll("input")).toHaveLength(1);
    expect(dialog().querySelector('[aria-label="替换 API Key"]')).not.toBeNull();
    enter("client_id", "replacement-test"); await settle();
    dialog().querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); await settle();
    const call = fetcher.mock.calls.find(([url]) => String(url).endsWith("/opt-in"))!;
    expect(JSON.parse((call[1] as RequestInit).body as string)).toEqual({ credentials: { client_id: "replacement-test" } });
  });
  it("discards cancelled values when the configuration is reopened", async () => {
    await mountAndOpen(); enter("client_id", "discard-test"); await settle();
    [...dialog().querySelectorAll<HTMLButtonElement>("button")].find(b => b.textContent?.trim() === "取消")!.click(); await settle();
    root.querySelector<HTMLButtonElement>(".plugin-key-btn")!.click(); await settle();
    expect(dialog().querySelector<HTMLInputElement>("input")!.value).toBe("");
  });
  it("keeps entered values and shows save failures inside the dialog", async () => {
    failSave = true; await mountAndOpen(); enter("client_id", "client-test"); enter("api_key", "key-test"); await settle();
    dialog().querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); await settle();
    expect(dialog().querySelector('[role="alert"]')?.textContent).toContain("暂时无法保存");
    expect(dialog().querySelector<HTMLInputElement>("#plugin-key-example-notes-api_key")!.value).toBe("key-test");
    expect(root.querySelector(".plugin-list")).not.toBeNull();
    expect(saveButton().disabled).toBe(false);
  });
  it("can retry loading configuration without changing the plugin list", async () => {
    failDetail = true; await mountAndOpen();
    expect(dialog().querySelector('[role="alert"]')?.textContent).toContain("配置加载失败");
    expect(saveButton().disabled).toBe(true);
    failDetail = false;
    [...dialog().querySelectorAll<HTMLButtonElement>("button")].find(b => b.textContent?.trim() === "重试")!.click(); await settle();
    expect(dialog().querySelectorAll("input")).toHaveLength(2);
    expect(root.querySelector(".plugin-list")).not.toBeNull();
  });

  it("supports user-scoped OAuth configure, authorize popup, postMessage refresh, and disconnect", async () => {
    let oauthStatus: "unconfigured" | "unauthorized" | "authorized" = "unconfigured";
    const openSpy = vi.fn();
    vi.stubGlobal("open", openSpy);
    const docsFields = [
      { key: "client_id", label: "App ID", secret: false, required: true, setup_url: "https://docs.example.org/app" },
      { key: "client_secret", label: "App Secret", secret: true, required: true, setup_url: "https://docs.example.org/app" },
    ];
    const docsPack = () => ({
      id: "example-docs",
      name: "示例文档",
      version: "0.1.0",
      enabled: true,
      user_enabled: oauthStatus === "authorized",
      has_credentials: false,
      has_user_credentials: oauthStatus !== "unconfigured",
      platform_configured: true,
      oauth_status: oauthStatus,
      oauth_client_scope: "user" as const,
      needs_config: oauthStatus !== "authorized",
      auth_scope: "user" as const,
      auth_method: "oauth" as const,
      health_status: "unknown" as const,
    });
    fetcher.mockImplementation(async (input: string, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/example-docs/opt-in") && init?.method === "PATCH") {
        oauthStatus = "unauthorized";
        return new Response(
          JSON.stringify({
            ...docsPack(),
            config_fields: docsFields,
            oauth_redirect_uri: "https://atlas.example.com/api/resources/plugin-packs/oauth/callback",
            skills: [],
            mcp: null,
          }),
        );
      }
      if (url.endsWith("/example-docs/oauth/authorize") && init?.method === "POST") {
        return new Response(JSON.stringify({ authorize_url: "https://auth.example.org/auth?s=1", state: "s1" }));
      }
      if (url.endsWith("/example-docs/oauth") && init?.method === "DELETE") {
        oauthStatus = "unauthorized";
        return new Response(JSON.stringify({ ...docsPack(), config_fields: docsFields, skills: [], mcp: null }));
      }
      if (url.endsWith("/example-docs")) {
        return new Response(
          JSON.stringify({
            ...docsPack(),
            config_fields: docsFields,
            oauth_redirect_uri: "https://atlas.example.com/api/resources/plugin-packs/oauth/callback",
            skills: [],
            mcp: null,
          }),
        );
      }
      return new Response(JSON.stringify({ items: [docsPack()] }));
    });
    const pinia = createPinia(); setActivePinia(pinia);
    root = document.createElement("div"); document.body.appendChild(root);
    app = createApp({ render: () => h(MyPluginServices) }); app.use(pinia); app.mount(root);
    await settle();

    // Opens user OAuth config dialog via the key button (same uniform row as API-key packs).
    expect(root.textContent).not.toContain("配置并授权");
    root.querySelector<HTMLButtonElement>(".plugin-key-btn")!.click();
    await settle();
    expect(dialog().textContent).toContain("https://atlas.example.com/api/resources/plugin-packs/oauth/callback");
    const idInput = dialog().querySelector<HTMLInputElement>("#plugin-key-example-docs-client_id")!;
    idInput.value = "cli_user_1"; idInput.dispatchEvent(new Event("input", { bubbles: true }));
    const secInput = dialog().querySelector<HTMLInputElement>("#plugin-key-example-docs-client_secret")!;
    secInput.value = "sec_user_1"; secInput.dispatchEvent(new Event("input", { bubbles: true }));
    await settle();
    dialog().querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await settle();
    expect(openSpy).toHaveBeenCalledWith("https://auth.example.org/auth?s=1", "atlas-oauth", "width=620,height=760");

    oauthStatus = "authorized";
    window.dispatchEvent(
      new MessageEvent("message", {
        origin: window.location.origin,
        data: { type: "atlas-oauth-complete", pack_id: "example-docs" },
      }),
    );
    await settle();

    // Re-opening the key dialog shows authorized status & disconnect action cleanly inside the dialog.
    root.querySelector<HTMLButtonElement>(".plugin-key-btn")!.click();
    await settle();
    expect(dialog().textContent).toContain("已授权");

    const disconnectBtn = [...dialog().querySelectorAll<HTMLButtonElement>("button")].find(b => b.textContent?.trim() === "断开授权")!;
    disconnectBtn.click();
    await settle();
    expect(dialog().textContent).toContain("授权连接");
  });

  it("supports device_code OAuth flow inside key dialog without redirect URI", async () => {
    vi.useFakeTimers();
    const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
    let pollCount = 0;
    const docsDevice = {
      id: "example-docs",
      name: "示例文档",
      version: "0.3.0",
      enabled: true,
      user_enabled: false,
      has_credentials: false,
      has_user_credentials: true,
      platform_configured: true,
      oauth_status: "unauthorized",
      oauth_client_scope: "user",
      oauth_flow: "device_code",
      needs_config: true,
      auth_scope: "user",
      auth_method: "oauth",
      health_status: "unknown",
    };
    const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      const u = String(url);
      const method = (init?.method || "GET").toUpperCase();
      if (u === "/api/resources/plugin-packs") {
        return new Response(JSON.stringify({ items: [docsDevice] }));
      }
      if (u === "/api/resources/plugin-packs/example-docs" && method === "GET") {
        return new Response(
          JSON.stringify({
            ...docsDevice,
            config_fields: [
              { key: "client_id", label: "App ID", secret: false, required: true },
              { key: "client_secret", label: "App Secret", secret: true, required: true },
            ],
            skills: [],
            mcp: null,
          }),
        );
      }
      if (u === "/api/resources/plugin-packs/example-docs/oauth/device/start" && method === "POST") {
        return new Response(
          JSON.stringify({
            device_session_id: "ds_1",
            user_code: "DOCS-9999",
            verification_uri: "https://auth.example.org/oauth/v1/device",
            verification_uri_complete: "https://auth.example.org/oauth/v1/device?user_code=DOCS-9999",
            expires_in: 300,
            interval: 2,
          }),
        );
      }
      if (u === "/api/resources/plugin-packs/example-docs/oauth/device/poll" && method === "POST") {
        pollCount += 1;
        if (pollCount === 1) {
          return new Response(JSON.stringify({ status: "pending", interval: 2 }));
        }
        return new Response(
          JSON.stringify({
            status: "authorized",
            pack: {
              ...docsDevice,
              oauth_status: "authorized",
              user_enabled: true,
              needs_config: false,
            },
          }),
        );
      }
      throw new Error(`unexpected ${method} ${u}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const pinia = createPinia();
    setActivePinia(pinia);
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({ render: () => h(MyPluginServices) });
    app.use(pinia);
    app.mount(root);
    await vi.runOnlyPendingTimersAsync();
    await nextTick();

    // Open via key button, click authorize inside dialog -> shows waiting view with user_code.
    root.querySelector<HTMLButtonElement>(".plugin-key-btn")!.click();
    for (let i = 0; i < 6; i++) await Promise.resolve();
    await nextTick();
    const connectBtn = [...dialog().querySelectorAll<HTMLButtonElement>("button")].find(b => b.textContent?.trim() === "授权连接")!;
    connectBtn.click();
    for (let i = 0; i < 6; i++) await Promise.resolve();
    await nextTick();

    expect(openSpy).toHaveBeenCalledWith(
      "https://auth.example.org/oauth/v1/device?user_code=DOCS-9999",
      "_blank",
      "noopener,noreferrer",
    );
    expect(dialog().textContent).toContain("DOCS-9999");

    await vi.advanceTimersByTimeAsync(2000);
    await nextTick();
    expect(pollCount).toBe(1);

    await vi.advanceTimersByTimeAsync(2000);
    for (let i = 0; i < 6; i++) await Promise.resolve();
    await nextTick();
    expect(pollCount).toBe(2);
    // Dialog auto-closes upon authorization.
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    vi.useRealTimers();
  });
});
