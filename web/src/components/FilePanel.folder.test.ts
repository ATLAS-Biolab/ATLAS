import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FilePanel from "./FilePanel.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

async function flush() {
  for (let i = 0; i < 8; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

function setInput(input: HTMLInputElement, value: string) {
  input.value = value;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function openCreateFolderFromSplitMenu() {
  const caret = host?.querySelector('button[aria-label="更多操作"]') as HTMLButtonElement;
  expect(caret).toBeTruthy();
  caret.click();
  await flush();
  const item = [...document.body.querySelectorAll('.ws-split-menu [role="menuitem"]')].find((el) =>
    el.textContent?.includes("创建文件夹"),
  ) as HTMLButtonElement | undefined;
  expect(item).toBeTruthy();
  item!.click();
  await flush();
}

describe("FilePanel create folder in workspace", () => {
  beforeEach(() => {
    setLocalePreference("zh-CN");
    window.matchMedia = ((query: string) => ({
      matches: query.includes("prefers-reduced-motion"),
      media: query,
      onchange: null,
      addListener() {},
      removeListener() {},
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent() {
        return false;
      },
    })) as typeof window.matchMedia;
  });

  afterEach(() => {
    app?.unmount();
    host?.remove();
    document.body.querySelectorAll(".ws-split-menu").forEach((el) => el.remove());
    app = null;
    host = null;
    vi.unstubAllGlobals();
    __resetLocaleForTests();
  });

  async function mountPanel(props: Record<string, unknown> = {}) {
    host = document.createElement("div");
    document.body.appendChild(host);
    const pinia = createPinia();
    setActivePinia(pinia);
    useAuthStore(pinia).setSession("session_abcdefghij", "demo", "csrf", "user", null, null, "user-1");
    app = createApp({
      render: () => h(FilePanel, { projectId: "project-1", sessionId: "session-1", ...props }),
    });
    app.use(pinia);
    app.mount(host);
    await flush();
  }

  it("shows split upload/new-folder control only on writable /workspace and hides it on /shared and /data", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200 })),
    );

    await mountPanel();
    expect(host?.querySelector('button[aria-label="更多操作"]')).not.toBeNull();

    const tabs = [...(host?.querySelectorAll('button[role="tab"]') ?? [])] as HTMLButtonElement[];
    const sharedTab = tabs.find((btn) => btn.textContent?.includes("共享"))!;
    const dataTab = tabs.find((btn) => btn.textContent?.includes("云盘"))!;

    sharedTab.click();
    await flush();
    expect(host?.querySelector('button[aria-label="更多操作"]')).toBeNull();

    dataTab.click();
    await flush();
    expect(host?.querySelector('button[aria-label="更多操作"]')).toBeNull();
  });

  it("validates folder names inline, submits mkdir, and refreshes workspace entries", async () => {
    const items = [
      { name: "existing", path: "/workspace/existing", is_dir: true },
      { name: "notes.md", path: "/workspace/notes.md", is_dir: false, size: 12 },
    ];
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/filesystem/list")) {
        return new Response(JSON.stringify({ items: [...items] }), { status: 200 });
      }
      if (url === "/api/filesystem/mkdir") {
        const body = JSON.parse(String(init?.body || "{}"));
        const name = String(body.path).split("/").pop() || "";
        items.unshift({ name, path: body.path, is_dir: true });
        return new Response(JSON.stringify({ path: body.path, ok: true }), { status: 200 });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetcher);

    await mountPanel();
    await openCreateFolderFromSplitMenu();

    const input = host?.querySelector(".prompt-input") as HTMLInputElement;
    const confirmBtn = host?.querySelector(".prompt-actions .atlas-btn-primary") as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);

    setInput(input, "raw/sub");
    await flush();
    expect(host?.querySelector(".prompt-error")?.textContent).toContain("不能包含");
    expect(confirmBtn.disabled).toBe(true);

    setInput(input, ".memory");
    await flush();
    expect(host?.querySelector(".prompt-error")?.textContent).toContain("不能以 . 开头");
    expect(confirmBtn.disabled).toBe(true);

    setInput(input, "existing");
    await flush();
    expect(host?.querySelector(".prompt-error")?.textContent).toContain("已有同名");
    expect(confirmBtn.disabled).toBe(true);

    setInput(input, "ligands");
    await flush();
    expect(host?.querySelector(".prompt-error")).toBeNull();
    expect(confirmBtn.disabled).toBe(false);

    confirmBtn.click();
    await flush();

    const mkdirCall = fetcher.mock.calls.find(([url]) => url === "/api/filesystem/mkdir");
    expect(mkdirCall).toBeTruthy();
    expect(JSON.parse(String(mkdirCall?.[1]?.body))).toEqual({
      path: "/workspace/ligands",
      project_id: "project-1",
      session_id: null,
    });
    expect(host?.querySelector(".prompt-input")).toBeNull();
    expect(host?.textContent).toContain("ligands");
  });

  it("keeps dialog open and shows server error detail when mkdir fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/filesystem/list")) {
          return new Response(JSON.stringify({ items: [] }), { status: 200 });
        }
        if (url === "/api/filesystem/mkdir") {
          return new Response(JSON.stringify({ detail: "path is not writable" }), { status: 403 });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    await mountPanel();
    await openCreateFolderFromSplitMenu();

    const input = host?.querySelector(".prompt-input") as HTMLInputElement;
    setInput(input, "outputs");
    await flush();
    (host?.querySelector(".prompt-actions .atlas-btn-primary") as HTMLButtonElement).click();
    await flush();

    expect(host?.querySelector(".prompt-input")).not.toBeNull();
    expect(host?.querySelector(".prompt-error")?.textContent).toContain("path is not writable");
  });
});
