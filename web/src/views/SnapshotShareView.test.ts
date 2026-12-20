import { createPinia } from "pinia";
import { createApp, h } from "vue";
import { createMemoryHistory, createRouter, RouterView } from "vue-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import SnapshotShareView from "@/views/SnapshotShareView.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

const detail = {
  id: "snap_1",
  title: "P2Y14 review",
  audience: "link",
  message_count: 2,
  created_at: "2026-09-01T08:00:00Z",
  revoked_at: null,
  creator: { id: "u1", username: "alice", nickname: "Alice" },
  is_creator: false,
  messages: [
    {
      id: "m1",
      message_type: "user_input",
      display_content: "Analyse P2Y14",
      is_error: false,
      tool_name: null,
      created_at: null,
      data: {},
    },
    {
      id: "m2",
      message_type: "assistant_response",
      display_content: "P2Y14 is worth pursuing.",
      is_error: false,
      tool_name: null,
      created_at: null,
      data: {},
    },
  ],
  files: [],
};

async function settle() {
  for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setTimeout(resolve, 0));
}

async function mountShare(body: unknown) {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(
    async (input) =>
      ({
        ok: true,
        status: 200,
        json: async () => body,
        text: async () => `content of ${String(input)}`,
        blob: async () => new Blob(["x"]),
      }) as Response,
  );
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { render: () => null } },
      { path: "/login", component: { render: () => null } },
      { path: "/s/:token", component: SnapshotShareView },
    ],
  });
  await router.push("/s/tok");
  await router.isReady();

  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(RouterView) });
  app.use(createPinia());
  app.use(router);
  app.mount(root);
  await settle();
  return { el: root, fetchMock };
}

describe("SnapshotShareView", () => {
  it("opens shared files in the same resizable workspace as the chat page", async () => {
    let seq = 0;
    vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:snap/${++seq}`);
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
    const files = [
      { id: "f1", name: "figs/plot.png", mime_type: "image/png", size_bytes: 1, sha256: "" },
      { id: "f2", name: "report.md", mime_type: "text/markdown", size_bytes: 1, sha256: "" },
    ];
    const { el, fetchMock } = await mountShare({ ...detail, files });

    const toggle = [...el.querySelectorAll<HTMLButtonElement>(".assistant-bar button")].find(
      (button) => button.querySelector("use")?.getAttribute("href") === "#i-panel-right",
    );
    toggle?.click();
    await settle();

    expect(el.querySelector(".ws-drawer .pane-resize")).not.toBeNull();
    expect(el.querySelector(".ws-split .tree-resize")).not.toBeNull();
    const rows = [...el.querySelectorAll(".ws-tree .tree-row .item-label")].map((n) => n.textContent);
    expect(rows).toEqual(["figs", "report.md"]);
    expect(fetchMock.mock.calls.map((call) => String(call[0]))).toContain(
      "/api/snapshot-links/tok/files/f1",
    );
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/filesystem"))).toBe(
      false,
    );
  });

  it("renders a public snapshot for guests with login and sign-up entry points", async () => {
    const { el: root, fetchMock } = await mountShare(detail);

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/snapshot-links/tok");
    expect((init?.headers as Record<string, string>).Authorization).toBeUndefined();

    expect(root.textContent).toContain("P2Y14 is worth pursuing.");
    expect(root.querySelector(".guest-card")).not.toBeNull();
    // 与会话页同一布局；访客没有对话能力，不渲染任何输入框。
    expect(root.querySelector(".assistant-main .assistant-chat")).not.toBeNull();
    expect(root.querySelector(".composer")).toBeNull();
    expect(root.querySelector("textarea")).toBeNull();
    const hrefs = [...root.querySelectorAll<HTMLAnchorElement>(".assistant-bar a")].map((a) =>
      a.getAttribute("href"),
    );
    expect(hrefs).toContain("/login?next=/s/tok");
    expect(hrefs).toContain("/login?next=/s/tok&mode=register");
  });

  it("shows sign-in prompt on 401 authenticated snapshot and mounts robots noindex meta", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ detail: { code: "auth_required", message: "sign in" } }),
    } as Response);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", component: { render: () => null } },
        { path: "/login", component: { render: () => null } },
        { path: "/s/:token", component: SnapshotShareView },
      ],
    });
    await router.push("/s/private-tok");
    await router.isReady();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({ render: () => h(RouterView) });
    app.use(createPinia());
    app.use(router);
    app.mount(root);
    await settle();

    const meta = document.head.querySelector<HTMLMetaElement>('meta[name="robots"]');
    expect(meta?.content).toBe("noindex, nofollow");
    const loginLink = root.querySelector<HTMLAnchorElement>(".snapshot-empty a");
    expect(loginLink?.getAttribute("href")).toBe("/login?next=/s/private-tok");
  });
});
