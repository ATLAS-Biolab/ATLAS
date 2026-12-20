import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AdminAgentPolicyView from "./AdminAgentPolicyView.vue";
import { resetAdminConfigCache } from "@/composables/useAdminConfig";
import { toastItems, useToast } from "@/composables/useToast";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";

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

function makeSnapshot(overrides: Record<string, unknown> = {}) {
  const effective: Record<string, unknown> = {
    "orchestration.max_iterations": 1024,
    "orchestration.subagent_max_iterations": 512,
    "orchestration.subagent_max_concurrency": 4,
    "orchestration.subagent_timeout_seconds": 600,
    "orchestration.subagent_max_summary_chars": 24000,
    "orchestration.compression.trigger_ratio": 0.85,
    "orchestration.compression.target_ratio": 0.7,
    "orchestration.compaction.retain_ratio": 0.16,
    "orchestration.default_permission_level": "auto",
    ...overrides,
  };
  return {
    effective,
    overrides,
    ops_readonly: {},
    schema: [],
  };
}

describe("AdminAgentPolicyView", () => {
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

  it("renders strictly 9 policy keys, blocks invalid ratio combinations, and saves dirty keys from bottom footer", async () => {
    let currentOverrides: Record<string, unknown> = {};
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      const method = (init?.method || "GET").toUpperCase();
      if (url === "/api/auth/admin/config" && method === "GET") {
        return new Response(JSON.stringify(makeSnapshot(currentOverrides)), { status: 200 });
      }
      if (url === "/api/auth/admin/config" && method === "PATCH") {
        const body = JSON.parse(String(init?.body || "{}"));
        currentOverrides = { ...currentOverrides, ...body.values };
        return new Response(
          JSON.stringify({ updated: Object.keys(body.values), ...makeSnapshot(currentOverrides) }),
          { status: 200 },
        );
      }
      if (url === "/api/auth/admin/config/reset" && method === "POST") {
        currentOverrides = {};
        return new Response(JSON.stringify({ reset: [], ...makeSnapshot({}) }), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });

    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminAgentPolicyView) });
    app.mount(root);
    await flush();

    expect(root.querySelectorAll("[data-policy-key]")).toHaveLength(9);
    const saveBtn = root.querySelector<HTMLButtonElement>('[data-testid="policy-save-btn"]')!;
    expect(saveBtn.disabled).toBe(true);
    expect(root.querySelector('[data-testid="policy-reset-btn"]')).toBeNull();
    expect(saveBtn.closest(".policy-foot")).not.toBeNull();

    // Invalid ratio combination: target >= trigger
    const targetInput = root.querySelector<HTMLInputElement>(
      '[data-testid="input-orchestration.compression.target_ratio"]',
    )!;
    targetInput.value = "90";
    targetInput.dispatchEvent(new Event("input", { bubbles: true }));
    await flush();
    expect(root.querySelector('[data-testid="policy-client-error"]')).not.toBeNull();
    expect(saveBtn.disabled).toBe(true);

    // Valid ratio combination + concurrency change
    targetInput.value = "65";
    targetInput.dispatchEvent(new Event("input", { bubbles: true }));
    const concInput = root.querySelector<HTMLInputElement>(
      '[data-testid="input-orchestration.subagent_max_concurrency"]',
    )!;
    concInput.value = "6";
    concInput.dispatchEvent(new Event("input", { bubbles: true }));
    await flush();
    expect(root.querySelector('[data-testid="policy-client-error"]')).toBeNull();
    expect(saveBtn.disabled).toBe(false);

    saveBtn.click();
    await flush();

    const patchCall = fetchMock.mock.calls.find(
      ([url, init]) => url === "/api/auth/admin/config" && init?.method === "PATCH",
    );
    expect(patchCall).toBeTruthy();
    const patchBody = JSON.parse(String(patchCall![1].body));
    expect(patchBody.group).toBe("agent_policy");
    // Only dirty keys are sent so untouched ratio defaults are not stamped as DB overrides.
    expect(patchBody.values).toEqual({
      "orchestration.compression.target_ratio": 0.65,
      "orchestration.subagent_max_concurrency": 6,
    });
    expect(toastItems()[0]?.variant).toBe("success");
    expect(root.querySelector(".ok-banner")).toBeNull();
  });

  it("shows error and retry instead of fake 1024 default when initial GET returns 503 (T12)", async () => {
    let attempt = 0;
    fetchMock.mockImplementation(async (url: string) => {
      if (url === "/api/auth/admin/config") {
        attempt += 1;
        if (attempt === 1) return new Response("unavailable", { status: 503 });
        return new Response(
          JSON.stringify(makeSnapshot({ "orchestration.max_iterations": 37 })),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 404 });
    });

    root = document.createElement("div");
    document.body.append(root);
    app = createApp({ render: () => h(AdminAgentPolicyView) });
    app.mount(root);
    await flush();

    expect(root.querySelector('[data-testid="policy-load-error"]')).not.toBeNull();
    expect(root.querySelector('[data-testid="input-orchestration.max_iterations"]')).toBeNull();
    expect(root.textContent).not.toContain("1024");

    root.querySelector<HTMLButtonElement>('[data-testid="policy-retry-btn"]')!.click();
    await flush();

    const maxIter = root.querySelector<HTMLInputElement>(
      '[data-testid="input-orchestration.max_iterations"]',
    )!;
    expect(maxIter.value).toBe("37");
  });
});
