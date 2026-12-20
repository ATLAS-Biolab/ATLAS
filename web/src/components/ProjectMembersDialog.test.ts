import { createApp, h } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ProjectMembersDialog from "./ProjectMembersDialog.vue";
import { useAuthStore } from "@/stores/auth";

function jsonResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as Response;
}

function member(userId: string, role: "owner" | "member", isMe: boolean) {
  return {
    user_id: userId,
    username: userId,
    nickname: userId === "admin" ? "Admin" : "Demo",
    role,
    added_at: "2026-09-01T00:00:00+00:00",
    is_me: isMe,
  };
}

async function settle(): Promise<void> {
  for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().setSession("auth_test", "admin");
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

describe("ProjectMembersDialog", () => {
  it("does not render the leave warning until an action is chosen", async () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(ProjectMembersDialog, { open: false, projectId: null, projectName: "" }),
    });
    app.use(createPinia());
    app.mount(root);
    await settle();
    expect(document.body.textContent || "").not.toContain("确定退出");
  });

  it("refreshes the member list from the server after removing a member", async () => {
    let removed = false;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "DELETE" && url.includes("/members/demo")) {
        removed = true;
        return jsonResponse({ removed: true, cleanup: { id: "j1", kind: "member", status: "done" } });
      }
      if (url.includes("/departure-impact")) {
        return jsonResponse({ session_count: 0, owned_shared_files: 0, is_owner: false });
      }
      if (url.endsWith("/members")) {
        const items = [member("admin", "owner", true)];
        if (!removed) items.push(member("demo", "member", false));
        return jsonResponse({ items, my_role: "owner" });
      }
      return jsonResponse({ items: [] });
    });

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () => h(ProjectMembersDialog, { open: true, projectId: "p1", projectName: "P" }),
    });
    app.use(createPinia());
    app.mount(root);
    await settle();

    const names = () => [...root!.querySelectorAll(".pm-name")].map((el) => el.textContent?.trim());
    expect(names()[0]).toContain("Admin");
    expect(names()[1]).toContain("Demo");

    expect(document.querySelector(".pm-menu")).toBeNull();
    root.querySelector<HTMLButtonElement>(".pm-more-btn")!.click();
    await settle();
    document.querySelector<HTMLButtonElement>(".pm-menu-item.danger")!.click();
    await settle();
    expect(document.querySelector(".pm-menu")).toBeNull();
    document.querySelector<HTMLButtonElement>(".atlas-alert-btn--danger")!.click();
    await settle();

    expect(removed).toBe(true);
    expect(names()).toHaveLength(1);
    expect(names()[0]).toContain("Admin");
  });

  it("resets invite links and emits changed on member removal and approval", async () => {
    let resetCalls = 0;
    let changedCalls = 0;
    const reqs = [
      {
        id: "jreq_1",
        status: "pending",
        created_at: "2026-09-02T00:00:00+00:00",
        user: {
          user_id: "u2",
          nickname: "Bob",
          display_identifier: "bo***ob",
        },
      },
    ];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (method === "POST" && url.endsWith("/invites/reset")) {
        resetCalls += 1;
        return jsonResponse({ reset: true, join_mode: "direct", ttl_days: 7 });
      }
      if (method === "POST" && url.includes("/join-requests/jreq_1/approve")) {
        return jsonResponse({ request: { ...reqs[0], status: "approved" }, member: true });
      }
      if (url.endsWith("/members")) {
        return jsonResponse({ items: [member("admin", "owner", true)], my_role: "owner" });
      }
      if (url.endsWith("/invite-settings")) {
        return jsonResponse({ join_mode: "direct", ttl_days: 7 });
      }
      if (url.endsWith("/join-requests")) {
        return jsonResponse({ items: reqs });
      }
      return jsonResponse({});
    });

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(ProjectMembersDialog, {
          open: true,
          projectId: "p1",
          projectName: "P",
          onChanged: () => {
            changedCalls += 1;
          },
        }),
    });
    app.use(createPinia());
    app.mount(root);
    await settle();

    expect(root.textContent).toContain("bo***ob");
    root.querySelector<HTMLButtonElement>(".pm-reset")!.click();
    await settle();
    expect(resetCalls).toBe(1);

    root.querySelector<HTMLButtonElement>(".pm-action.accent")!.click();
    await settle();
    expect(changedCalls).toBe(1);
  });
});
