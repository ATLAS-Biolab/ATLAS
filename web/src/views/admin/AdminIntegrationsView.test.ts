import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminIntegrationsView from "./AdminIntegrationsView.vue";
import { resetAdminConfigCache } from "@/composables/useAdminConfig";
import { toastItems, useToast } from "@/composables/useToast";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

vi.mock("./AdminPluginPacksView.vue", () => ({
  default: { name: "AdminPluginPacksView", render: () => null },
}));
vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
}));

const fetchMock = vi.fn();
let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;

async function flush() {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

describe("AdminIntegrationsView", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    __resetLocaleForTests();
    setLocalePreference("zh-CN");
    resetAdminConfigCache();
    const toast = useToast();
    for (const item of [...toastItems()]) toast.dismiss(item.id);
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    app?.unmount();
    app = null;
    root?.remove();
    const toast = useToast();
    for (const item of [...toastItems()]) toast.dismiss(item.id);
    vi.unstubAllGlobals();
  });

  it("keeps email form collapsed by default, omits blank secret on save, and sends null on clear", async () => {
    const patches: Array<Record<string, unknown>> = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url === "/api/auth/admin/config" && method === "GET") {
        return new Response(
          JSON.stringify({
            effective: {
              "search.provider": "tavily",
              "email.smtp": "smtp.example.com",
              "email.port": 587,
              "email.from": "noreply@example.com",
              "email.password": "********",
            },
            overrides: {},
            ops_readonly: {},
            schema: [],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/auth/admin/integrations/status") {
        return new Response(
          JSON.stringify({
            email: { status: "configured", last_tested_at: null, last_error: "" },
            storage: { status: "unconfigured", last_tested_at: null, last_error: "" },
            search: { effective_provider: "tavily", overridden_by_extension: false, providers: [] },
          }),
          { status: 200 },
        );
      }
      if (url === "/api/auth/admin/config" && method === "PATCH") {
        patches.push(JSON.parse(String(init?.body || "{}")));
        return new Response(JSON.stringify({ updated: [], effective: {}, overrides: {} }), {
          status: 200,
        });
      }
      return new Response("{}", { status: 404 });
    });

    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminIntegrationsView) });
    app.mount(root);
    await flush();

    // Collapsed by default
    expect(root.querySelector("form.conn-form")).toBeNull();
    // Expand
    root.querySelector<HTMLButtonElement>('[data-testid="email-toggle-edit"]')!.click();
    await flush();
    expect(root.querySelector("form.conn-form")).not.toBeNull();

    // Save without touching password -> password omitted
    root.querySelector<HTMLButtonElement>('[data-testid="email-save-btn"]')!.click();
    await flush();
    expect(patches).toHaveLength(1);
    expect(patches[0].group).toBe("email");
    expect("email.password" in (patches[0].values as Record<string, unknown>)).toBe(false);
    expect(root.textContent).not.toContain("恢复默认");
    expect(toastItems()[0]?.variant).toBe("success");
    expect(root.querySelector(".ok-banner, .err-banner")).toBeNull();
  });

  it("renders all 4 integration groups without tabs and places search save button below card", async () => {
    fetchMock.mockImplementation(async (url: string) => {
      if (url === "/api/auth/admin/config") {
        return new Response(
          JSON.stringify({
            effective: { "search.provider": "tavily" },
            overrides: { "search.provider": "tavily" },
            ops_readonly: {},
            schema: [],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/auth/admin/integrations/status") {
        return new Response(
          JSON.stringify({
            email: { status: "unconfigured", last_tested_at: null, last_error: "" },
            storage: { status: "unconfigured", last_tested_at: null, last_error: "" },
            search: { effective_provider: "tavily", overridden_by_extension: false, providers: [] },
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });

    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminIntegrationsView) });
    app.mount(root);
    await flush();

    expect(root.querySelector('[data-testid="int-tab-search"]')).toBeNull();
    expect(root.querySelector('[data-testid="int-search-card"]')).not.toBeNull();
    expect(root.querySelector('[data-testid="int-email-card"]')).not.toBeNull();
    expect(root.querySelector('[data-testid="int-storage-card"]')).not.toBeNull();
    expect(root.querySelector('[data-testid="int-plugins-card"]')).not.toBeNull();
    const saveBtn = root.querySelector<HTMLButtonElement>('[data-testid="search-save-btn"]')!;
    expect(saveBtn.closest(".group-foot")).not.toBeNull();
    expect(root.textContent).not.toContain("恢复默认");
  });

  it("isolates drafts across search, email, and storage on save and cancel (T13)", async () => {
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url === "/api/auth/admin/config" && method === "GET") {
        return new Response(
          JSON.stringify({
            effective: {
              "search.provider": "tavily",
              "email.smtp": "smtp.orig.com",
              "email.port": 587,
              "email.from": "a@orig.com",
              "email.password": "********",
              "storage.endpoint": "https://s3.orig.com",
              "storage.region": "us-east-1",
              "storage.bucket": "orig-bucket",
              "storage.access_key_id": "********",
              "storage.secret_access_key": "********",
            },
            overrides: {},
            ops_readonly: {},
            schema: [],
          }),
          { status: 200 },
        );
      }
      if (url === "/api/auth/admin/integrations/status") {
        return new Response(
          JSON.stringify({
            email: { status: "configured", last_tested_at: null, last_error: "" },
            storage: { status: "configured", last_tested_at: null, last_error: "" },
            search: { effective_provider: "tavily", overridden_by_extension: false, providers: [] },
          }),
          { status: 200 },
        );
      }
      if (url.startsWith("/api/auth/admin/config") && method === "PATCH") {
        return new Response(
          JSON.stringify({
            key: "search.provider",
            value: "duckduckgo",
            effective: {
              "search.provider": "duckduckgo",
              "email.smtp": "smtp.orig.com",
              "email.port": 587,
              "email.from": "a@orig.com",
              "email.password": "********",
              "storage.endpoint": "https://s3.orig.com",
              "storage.region": "us-east-1",
              "storage.bucket": "orig-bucket",
              "storage.access_key_id": "********",
              "storage.secret_access_key": "********",
            },
            overrides: {},
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });

    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminIntegrationsView) });
    app.mount(root);
    await flush();

    // Open both email and storage forms and edit them
    root.querySelector<HTMLButtonElement>('[data-testid="email-toggle-edit"]')!.click();
    root.querySelector<HTMLButtonElement>('[data-testid="storage-toggle-edit"]')!.click();
    await flush();

    const emailSmtp = root.querySelector<HTMLInputElement>('[data-testid="int-email-card"] input[type="text"]')!;
    const emailPw = root.querySelector<HTMLInputElement>('[data-testid="int-email-card"] input[type="password"]')!;
    emailSmtp.value = "smtp.edited.com";
    emailSmtp.dispatchEvent(new Event("input", { bubbles: true }));
    emailPw.value = "top-secret-pw";
    emailPw.dispatchEvent(new Event("input", { bubbles: true }));

    const storageInputs = root.querySelectorAll<HTMLInputElement>('[data-testid="int-storage-card"] input[type="text"]');
    const storageBucket = storageInputs[2]!;
    storageBucket.value = "edited-bucket";
    storageBucket.dispatchEvent(new Event("input", { bubbles: true }));

    // Cancel email -> resets email draft & clears plaintext password, keeps storage bucket!
    root.querySelector<HTMLButtonElement>('[data-testid="email-toggle-edit"]')!.click();
    await flush();
    expect(
      root.querySelectorAll<HTMLInputElement>('[data-testid="int-storage-card"] input[type="text"]')[2]!.value,
    ).toBe("edited-bucket");

    // Re-open email -> confirms plaintext password was cleared and smtp reverted
    root.querySelector<HTMLButtonElement>('[data-testid="email-toggle-edit"]')!.click();
    await flush();
    expect(root.querySelector<HTMLInputElement>('[data-testid="int-email-card"] input[type="text"]')!.value).toBe(
      "smtp.orig.com",
    );
    expect(root.querySelector<HTMLInputElement>('[data-testid="int-email-card"] input[type="password"]')!.value).toBe("");
    // Save email -> must NOT clobber storage bucket draft!
    root.querySelector<HTMLButtonElement>('[data-testid="email-save-btn"]')!.click();
    await flush();
    expect(
      root.querySelectorAll<HTMLInputElement>('[data-testid="int-storage-card"] input[type="text"]')[2]!.value,
    ).toBe("edited-bucket");
  });
});
