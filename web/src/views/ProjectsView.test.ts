import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { formatDateTime, formatRunClock } from "@/lib/formatTime";
import { useAuthStore } from "@/stores/auth";
import type { ProjectItem } from "@/types/project";
import ProjectsView from "./ProjectsView.vue";

vi.mock("vue-router", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/composables/useAuth", () => ({ authHeaders: () => ({}) }));

let app: ReturnType<typeof createApp> | undefined;
let root: HTMLDivElement;

function makeProject(partial: Partial<ProjectItem> & { id: string; name: string }): ProjectItem {
  return {
    slug: partial.id,
    owner_id: "u1",
    created_at: "2026-01-01T08:00:00+00:00",
    updated_at: "2026-01-01T08:00:00+00:00",
    member_count: 1,
    members_preview: [{ user_id: "u1", username: "alice", nickname: "Alice" }],
    ...partial,
  };
}

async function mountProjects(items: ProjectItem[], locale: "zh-CN" | "en-US" = "zh-CN") {
  setLocalePreference(locale);
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.setSession("auth_test", "alice", null, "user", "Alice", null, "u1");
  const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      const body = JSON.parse(String(init.body || "{}")) as { name?: string };
      const target = items.find((item) => input.endsWith(`/${item.id}`)) ?? items[0];
      const updated = {
        id: target.id,
        name: body.name || target.name,
        slug: target.slug,
        owner_id: target.owner_id,
        settings: target.settings,
        created_at: target.created_at,
        updated_at: "2026-06-15T11:55:00+00:00",
      };
      items = items.map((item) => (item.id === target.id ? { ...item, ...updated } : item));
      return { ok: true, json: async () => ({ project: updated }) };
    }
    return {
      ok: true,
      json: async () => ({ items, total: items.length }),
    };
  });
  vi.stubGlobal("fetch", fetchMock);
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(ProjectsView) });
  app.use(pinia);
  app.mount(root);
  await vi.waitUntil(() => root.querySelectorAll(".pcard").length === items.length);
  await nextTick();
  return fetchMock;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-06-15T12:00:00+00:00"));
  const memory = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => memory.get(key) ?? null,
    setItem: (key: string, value: string) => {
      memory.set(key, value);
    },
    removeItem: (key: string) => {
      memory.delete(key);
    },
    clear: () => memory.clear(),
  });
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  __resetLocaleForTests();
});

describe("ProjectsView activity timestamps", () => {
  it("renders bare activity timestamps without prefix text", async () => {
    const todayAt = "2026-06-15T10:30:00+00:00";
    const recentAt = "2026-06-13T09:15:00+00:00";
    const createdAt = "2026-01-01T08:00:00+00:00";

    await mountProjects([
      makeProject({
        id: "proj_today",
        name: "Today Project",
        created_at: createdAt,
        updated_at: createdAt,
        last_activity_at: todayAt,
        last_task_completed_at: todayAt,
        last_session_updated_at: todayAt,
      }),
      makeProject({
        id: "proj_recent",
        name: "Recent Project",
        created_at: createdAt,
        updated_at: createdAt,
        last_activity_at: recentAt,
        last_task_completed_at: null,
        last_session_updated_at: recentAt,
      }),
      makeProject({
        id: "proj_fallback",
        name: "Fallback Project",
        created_at: createdAt,
        updated_at: createdAt,
      }),
    ]);

    const cards = [...root.querySelectorAll(".pcard")];
    const stamps = cards.map((card) => card.querySelector(".pc-created")?.textContent?.trim());
    const titles = cards.map((card) => card.querySelector(".pc-created")?.getAttribute("title"));

    expect(stamps).toEqual([
      formatRunClock(todayAt),
      formatRunClock(recentAt),
      formatRunClock(createdAt),
    ]);
    expect(titles).toEqual([
      formatDateTime(todayAt),
      formatDateTime(recentAt),
      formatDateTime(createdAt),
    ]);
  });

  it("formats bare timestamps for en-US locale", async () => {
    const todayAt = "2026-06-15T10:30:00+00:00";
    const createdAt = "2026-01-01T08:00:00+00:00";

    await mountProjects(
      [
        makeProject({
          id: "proj_today",
          name: "Today Project",
          created_at: createdAt,
          updated_at: createdAt,
          last_activity_at: todayAt,
        }),
        makeProject({
          id: "proj_old",
          name: "Old Project",
          created_at: createdAt,
          updated_at: createdAt,
          last_activity_at: createdAt,
        }),
      ],
      "en-US",
    );

    const stamps = [...root.querySelectorAll(".pc-created")].map((el) => el.textContent?.trim());
    expect(stamps).toEqual([formatRunClock(todayAt), formatRunClock(createdAt)]);
  });

  it("preserves activity timestamp and reloads page after editing a project", async () => {
    const activeAt = "2026-06-15T10:30:00+00:00";
    const fetchMock = await mountProjects([
      makeProject({
        id: "proj_edit",
        name: "Before Rename",
        last_activity_at: activeAt,
        last_task_completed_at: activeAt,
        last_session_updated_at: activeAt,
      }),
    ]);

    root.querySelector<HTMLButtonElement>(".pc-menu-btn")?.click();
    await nextTick();
    const editBtn = [...document.querySelectorAll<HTMLButtonElement>(".pc-dropdown button")].find(
      (btn) => btn.textContent?.includes("编辑"),
    );
    expect(editBtn).toBeTruthy();
    editBtn?.click();
    await nextTick();

    const editCreated = document.querySelector(".edit-created-at");
    expect(editCreated?.textContent?.trim()).toBe(
      `创建时间：${formatDateTime("2026-01-01T08:00:00+00:00")}`,
    );

    const nameInput = document.querySelector<HTMLInputElement>(".edit-name-input");
    expect(nameInput).toBeTruthy();
    if (nameInput) {
      nameInput.value = "After Rename";
      nameInput.dispatchEvent(new Event("input"));
    }
    await nextTick();

    const saveBtn = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
      (btn) => btn.textContent?.trim() === "保存",
    );
    expect(saveBtn).toBeTruthy();
    saveBtn?.click();

    await vi.waitUntil(() => fetchMock.mock.calls.length >= 3);
    await nextTick();

    expect(root.querySelector(".pcard h3")?.textContent?.trim()).toBe("After Rename");
    expect(root.querySelector(".pc-created")?.textContent?.trim()).toBe(formatRunClock(activeAt));
    expect(root.querySelectorAll(".astack > span")).toHaveLength(1);
  });

  it("renders dot for single unread session and count pill for multiple unread sessions", async () => {
    const activeAt = "2026-06-15T10:30:00+00:00";
    await mountProjects([
      makeProject({
        id: "proj_zero",
        name: "No Unread",
        last_activity_at: activeAt,
        unread_session_count: 0,
        unread_tone: null,
      }),
      makeProject({
        id: "proj_one",
        name: "One Done Unread",
        last_activity_at: activeAt,
        unread_session_count: 1,
        unread_tone: "done",
      }),
      makeProject({
        id: "proj_bad",
        name: "Three Bad Unread",
        last_activity_at: activeAt,
        unread_session_count: 3,
        unread_tone: "bad",
      }),
      makeProject({
        id: "proj_many",
        name: "Overflow Unread",
        last_activity_at: activeAt,
        unread_session_count: 120,
        unread_tone: "done",
      }),
    ]);

    const cards = [...root.querySelectorAll(".pcard")];
    expect(cards[0].querySelector(".pc-unread")).toBeNull();

    const one = cards[1].querySelector(".pc-unread");
    expect(one).not.toBeNull();
    expect(one?.getAttribute("data-tone")).toBe("done");
    expect(one?.getAttribute("title")).toBe("1 个未读会话");
    expect(one?.querySelector(".pc-unread-count")).toBeNull();

    const bad = cards[2].querySelector(".pc-unread");
    expect(bad?.getAttribute("data-tone")).toBe("bad");
    expect(bad?.getAttribute("title")).toBe("3 个未读会话");
    expect(bad?.querySelector(".pc-unread-count")?.textContent?.trim()).toBe("3");

    const many = cards[3].querySelector(".pc-unread");
    expect(many?.querySelector(".pc-unread-count")?.textContent?.trim()).toBe("99+");
  });
});
