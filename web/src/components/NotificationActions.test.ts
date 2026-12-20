import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick, reactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import NotificationActions from "@/components/NotificationActions.vue";
import { useAuthStore } from "@/stores/auth";
import type { NotificationActionView } from "@/stores/notifications";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().setSession("auth_test", "tester");
});

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

async function mount(view: NotificationActionView) {
  const state = reactive({ view });
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(NotificationActions, {
        id: "ntf_1",
        view: state.view,
        onUpdate: (next: NotificationActionView) => (state.view = next),
      }),
  });
  app.use(createPinia());
  app.mount(root);
  await nextTick();
  return root;
}

function reply(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const PENDING: NotificationActionView = {
  actions: [
    { id: "approve", tone: "primary" },
    { id: "reject", tone: "default" },
  ],
  state: null,
};

describe("NotificationActions", () => {
  it("renders server-provided actions and switches to the resulting state", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (input) =>
        String(input).includes("/actions/")
          ? reply(200, { id: "ntf_1", actions: [], state: "approved" })
          : reply(200, { items: [] }),
      );
    const el = await mount(PENDING);

    const buttons = el.querySelectorAll("button");
    expect(buttons).toHaveLength(2);
    expect(buttons[0].classList.contains("atlas-btn-primary")).toBe(true);

    buttons[0].click();
    await vi.waitFor(() => expect(el.querySelector(".ntf-acts-state")).not.toBeNull());
    expect(el.querySelector(".ntf-acts-state")?.getAttribute("data-state")).toBe("approved");
    expect(el.querySelectorAll("button")).toHaveLength(0);
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/notifications/ntf_1/actions/approve");
  });

  it("shows the outcome when the item was already handled elsewhere", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      reply(409, { detail: { code: "action_unavailable", state: "rejected" } }),
    );
    const el = await mount(PENDING);

    el.querySelector("button")!.click();
    await vi.waitFor(() =>
      expect(el.querySelector(".ntf-acts-state")?.getAttribute("data-state")).toBe("rejected"),
    );
  });

  it("renders nothing for notifications without actions", async () => {
    const el = await mount({ actions: [], state: null });
    expect(el.querySelector(".ntf-acts")).toBeNull();
  });
});
