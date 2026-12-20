import { createPinia } from "pinia";
import { createApp, h } from "vue";
import { createMemoryHistory, createRouter, RouterView } from "vue-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import ProjectInviteView from "@/views/ProjectInviteView.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

async function settle() {
  for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("ProjectInviteView", () => {
  it("renders minimal expired preview and reloads when token route param changes", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/expired-tok")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({ status: "expired" }),
        } as Response;
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          status: "active",
          project: { id: "p2", name: "Beta" },
          owner: { nickname: "Alice" },
          expires_at: "2027-01-01T00:00:00Z",
          join_mode: "direct",
          already_member: false,
          request_status: null,
        }),
      } as Response;
    });

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/invite/:token", component: ProjectInviteView },
        { path: "/projects", component: { render: () => null } },
      ],
    });
    await router.push("/invite/expired-tok");
    await router.isReady();

    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({ render: () => h(RouterView) });
    app.use(createPinia());
    app.use(router);
    app.mount(root);
    await settle();

    expect(root.querySelector(".invite-note.err")).not.toBeNull();
    expect(root.textContent).not.toContain("Beta");

    await router.push("/invite/active-tok");
    await settle();
    expect(fetchMock.mock.calls.some((c) => String(c[0]).endsWith("/active-tok"))).toBe(true);
    expect(root.textContent).toContain("Beta");
    expect(root.textContent).toContain("Alice");
  });
});
