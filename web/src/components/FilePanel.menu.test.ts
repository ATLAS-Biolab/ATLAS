import { createPinia, setActivePinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FilePanel from "./FilePanel.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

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
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/filesystem/list")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                name: "LICENSE",
                path: "/workspace/LICENSE",
                is_dir: false,
                size: 1024,
                updated_at: "2026-11-13T08:00:00.000Z",
              },
              {
                name: "main.py",
                path: "/workspace/main.py",
                is_dir: false,
                size: 200,
                updated_at: "2026-11-16T08:00:00.000Z",
              },
            ],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 404 });
    }),
  );
});

  afterEach(() => {
  app?.unmount();
  host?.remove();
  document.body
    .querySelectorAll(".atlas-popover-panel, .file-row-menu, .atlas-alert-backdrop, .dlg-backdrop")
    .forEach((node) => {
      node.remove();
    });
  app = null;
  host = null;
  vi.unstubAllGlobals();
  __resetLocaleForTests();
});

async function mountPanel() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const pinia = createPinia();
  setActivePinia(pinia);
  useAuthStore(pinia).setSession("session_abcdefghij", "demo", "csrf", "user", null, null, "user-1");
  app = createApp({
    render: () => h(FilePanel, { projectId: "project-1", sessionId: "session-1" }),
  });
  app.use(pinia);
  app.mount(host);
  await vi.waitFor(() => {
    expect(host?.querySelectorAll(".tree-row").length).toBe(2);
  });
}

function hover(el: Element | null) {
  el?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
}

describe("FilePanel row menu", () => {
  it("drops the file detail popover so the action menu can be used", async () => {
    await mountPanel();
    const preview = host?.querySelector(".atlas-popover");
    hover(preview ?? null);
    await vi.waitFor(() => {
      expect(document.body.querySelector("[role=tooltip]")?.textContent).toContain("1.0 KB");
    });

    const more = host?.querySelector(".row-menu-btn") as HTMLButtonElement;
    more.click();
    await nextTick();
    await nextTick();

    expect(document.body.querySelector("[role=tooltip]")).toBeNull();
    const menu = document.body.querySelector(".file-row-menu");
    expect(menu).toBeTruthy();
    expect(menu?.textContent).not.toContain("1.0 KB");
    expect(menu?.textContent).not.toContain("大小");
    expect(menu?.textContent).toContain("删除");
    expect(menu?.textContent).toContain("上传到共享区");

    hover(host?.querySelectorAll(".atlas-popover")[1] ?? null);
    await new Promise((resolve) => setTimeout(resolve, 280));
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();

    const remove = [...(menu?.querySelectorAll("button") ?? [])].find((button) =>
      button.textContent?.includes("删除"),
    );
    expect(remove).toBeTruthy();
    remove?.click();
    await nextTick();
    expect(document.body.textContent).toContain("删除文件");
    expect(document.body.querySelector(".file-row-menu")).toBeNull();
  });

  it("copies another member's shared Markdown file to workspace cleanly with overwrite", async () => {
    const copyBodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.includes("/api/filesystem/list") && url.includes("path=%2Fshared")) {
          return new Response(
            JSON.stringify({
              items: [
                {
                  name: "q3.md",
                  path: "/shared/q3.md",
                  is_dir: false,
                  size: 120,
                  updated_at: "2026-11-16T08:00:00.000Z",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/filesystem/list")) {
          return new Response(
            JSON.stringify({
              items: [
                {
                  name: "LICENSE",
                  path: "/workspace/LICENSE",
                  is_dir: false,
                  size: 1024,
                  updated_at: "2026-11-13T08:00:00.000Z",
                },
                {
                  name: "demo-share",
                  path: "/workspace/demo-share",
                  is_dir: true,
                  size: 0,
                  updated_at: "2026-11-16T08:00:00.000Z",
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/shared/files")) {
          return new Response(
            JSON.stringify({
              project_owner_id: "user-2",
              items: [
                {
                  id: "shf_1",
                  path: "/shared/q3.md",
                  version: 1,
                  sha256: "abc",
                  size_bytes: 120,
                  created_at: "2026-11-16T08:00:00.000Z",
                  updated_at: "2026-11-16T08:00:00.000Z",
                  owner: { user_id: "user-2", username: "alice", nickname: "Alice" },
                  published_by: { user_id: "user-2", username: "alice", nickname: "Alice" },
                },
              ],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/shared/copy-to-workspace")) {
          const payload = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
          copyBodies.push(payload);
          if (!payload.overwrite) {
            return new Response(
              JSON.stringify({ detail: { code: "conflict", message: "/workspace/q3.md already exists" } }),
              { status: 409, headers: { "Content-Type": "application/json" } },
            );
          }
          return new Response(
            JSON.stringify({
              source: "/shared/q3.md",
              target: "/workspace/q3.md",
              is_dir: false,
              files: [{ source: "/shared/q3.md", path: "/workspace/q3.md", size_bytes: 120, created: false }],
              assets: [
                {
                  source: "/shared/figures/a.png",
                  path: "/workspace/figures/a.png",
                  size_bytes: 64,
                  created: true,
                },
              ],
              created: 1,
              warnings: [],
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response("{}", { status: 404 });
      }),
    );

    await mountPanel();
    const sharedTab = [...(host?.querySelectorAll("button") ?? [])].find((button) =>
      button.textContent?.includes("共享区"),
    );
    expect(sharedTab).toBeTruthy();
    sharedTab?.click();
    await vi.waitFor(() => {
      expect(host?.textContent).toContain("q3.md");
    });

    const more = host?.querySelector(".row-menu-btn") as HTMLButtonElement;
    more.click();
    await nextTick();
    await nextTick();

    const menu = document.body.querySelector(".file-row-menu");
    expect(menu?.textContent).toContain("复制到工作区");
    expect(menu?.textContent).not.toContain("删除");

    const copyBtn = [...(menu?.querySelectorAll("button") ?? [])].find((button) =>
      button.textContent?.includes("复制到工作区"),
    );
    copyBtn?.click();
    await nextTick();

    const dialog = document.body.querySelector(".dialog.dialog-md");
    expect(dialog).toBeTruthy();
    expect(dialog?.textContent).not.toContain("这些引用不会复制");
    expect(dialog?.textContent).not.toContain("将同时复制");

    // Folder picker opens without the redundant hint paragraph.
    const browseBtn = document.body.querySelector(".sf-target-browse") as HTMLButtonElement;
    browseBtn.click();
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("选择工作区文件夹");
    });
    expect(document.body.textContent).not.toContain("名称仍可修改");
    const pickerClose = document.body.querySelectorAll(".dialog-header .close-btn")[1] as HTMLButtonElement;
    pickerClose.click();
    await nextTick();

    const confirmBtn = [...document.body.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "复制到工作区",
    );
    expect(confirmBtn).toBeTruthy();
    confirmBtn?.click();

    await vi.waitFor(() => {
      const alert = document.body.querySelector("[role=alertdialog]");
      expect(alert?.textContent).toContain("工作区目标位置已有同名文件");
    });
    const alertDialog = document.body.querySelector("[role=alertdialog]")!;
    const overwriteBtn = [...alertDialog.querySelectorAll("button")].find(
      (button) => button.textContent?.trim() === "覆盖已有文件",
    );
    expect(overwriteBtn).toBeTruthy();
    overwriteBtn?.click();

    await vi.waitFor(() => {
      expect(copyBodies).toHaveLength(2);
      expect(document.body.querySelector("[role=alertdialog]")).toBeNull();
    });
    expect(copyBodies[0]).toEqual({
      source: "/shared/q3.md",
      target: "/workspace/q3.md",
      overwrite: false,
      include_assets: true,
    });
    expect(copyBodies[1]).toEqual({
      source: "/shared/q3.md",
      target: "/workspace/q3.md",
      overwrite: true,
      include_assets: true,
    });
  });
});
