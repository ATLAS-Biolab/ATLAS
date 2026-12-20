import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import RegistrationInvitesPanel from "./RegistrationInvitesPanel.vue";
import { __resetAdminConfigForTests } from "@/composables/useAdminConfig";
import { __resetLocaleForTests, setLocalePreference, t } from "@/i18n";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
  formatApiError: (detail: { message?: string } | undefined, fallback: string) => detail?.message || fallback,
}));

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;
const fetchMock = vi.fn();

async function flush() {
  for (let i = 0; i < 12; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

function invite(index: number) {
  return {
    id: `invite-${index}`,
    token: `A${String(index).padStart(7, "0")}`,
    label: `批次${index}`,
    uses: index === 1 ? 1 : 0,
    max_uses: 1,
    expires_at: Math.floor(Date.now() / 1000) + 7 * 86400,
    revoked: false,
  };
}

function config(mode: string) {
  return {
    ok: true,
    json: async () => ({ effective: { "auth.registration_mode": mode } }),
  };
}

async function mount(mode: string, items = [invite(1)]) {
  fetchMock.mockImplementation(async (url: string) => {
    if (String(url).includes("registration-invites") && !String(url).includes("redemptions")) {
      return { ok: true, json: async () => ({ items }) };
    }
    if (String(url).includes("redemptions")) {
      return {
        ok: true,
        json: async () => ({
          items: [
            { user_id: "u1", username: "u914f8c5c5a", nickname: "Alice", created_at: "2026-10-26T01:00:00+00:00" },
          ],
        }),
      };
    }
    return config(mode);
  });
  root = document.createElement("div");
  document.body.append(root);
  app = createApp({ render: () => h(RegistrationInvitesPanel) });
  app.mount(root);
  await flush();
}

beforeEach(() => {
  __resetAdminConfigForTests();
  __resetLocaleForTests();
  setLocalePreference("zh-CN");
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  vi.unstubAllGlobals();
});

it("hides the invite form when registration is open", async () => {
  await mount("open");
  expect(root.textContent).toContain("开放注册");
  expect(root.textContent).not.toContain("生成邀请码");
  expect(root.querySelector("table")).toBeNull();
});

it("labels the issue form and pages the invite table", async () => {
  const items = Array.from({ length: 11 }, (_, index) => invite(index + 1));
  await mount("invite_only", items);
  expect(root.textContent).toContain("备注名称");
  expect(root.textContent).toContain("可注册人数");
  expect(root.textContent).toContain("有效天数");
  expect(root.textContent).toContain("生成邀请码");
  const headers = [...root.querySelectorAll("thead th")].map((cell) => cell.textContent?.trim());
  expect(headers).toEqual(["备注名称", "邀请码", "名额", "到期时间", "状态", "操作"]);
  expect(root.textContent).toContain("A0000001");
  expect(root.textContent).toContain("1 / 1");
  expect(root.querySelectorAll("tbody > tr")).toHaveLength(10);
  root.querySelector<HTMLButtonElement>(`button[aria-label="${t("common.nextPage")}"]`)!.click();
  await flush();
  expect(root.textContent).toContain("A0000011");
  expect(root.textContent).not.toContain("A0000001");
});

it("opens who used an invite without leaving the table", async () => {
  await mount("invite_only", [invite(1)]);
  [...root.querySelectorAll("button")].find((button) => button.textContent?.trim() === "使用记录")!.click();
  await flush();
  expect(root.textContent).toContain("Alice");
  expect(root.textContent).not.toContain("u914f8c5c5a");
  expect(root.textContent).toContain("使用者");
});

it("updates registration mode with a single PATCH to auth.registration_mode (A07)", async () => {
  await mount("closed");
  root.querySelector<HTMLButtonElement>(".atlas-select-trigger")!.click();
  await flush();
  const openOpt = [...document.body.querySelectorAll<HTMLButtonElement>(".atlas-select-option")].find(
    (btn) => btn.textContent?.includes("开放注册"),
  )!;
  openOpt.click();
  await flush();
  const patches = fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH");
  expect(patches).toHaveLength(1);
  expect(String(patches[0][0])).toBe("/api/auth/admin/config/auth.registration_mode");
  expect(JSON.parse(String(patches[0][1].body))).toEqual({ value: "open" });
});
