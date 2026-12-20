import { createApp, h, nextTick } from "vue";
import { createPinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComposerMentionPicker from "./ComposerMentionPicker.vue";
import ComposerSlashMenu from "./ComposerSlashMenu.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  document.body.querySelectorAll(".slash-menu, .mention-picker").forEach((el) => el.remove());
  app = null;
  root = null;
  vi.unstubAllGlobals();
});

beforeEach(() => {
  root = document.createElement("div");
  root.className = "chat-host";
  document.body.appendChild(root);
});

function mount(component: object, props: Record<string, unknown>) {
  app = createApp({
    render: () => h(component, props),
  });
  app.use(createPinia());
  app.mount(root!);
}

describe("composer floating menus", () => {
  it("teleports slash command menu outside the chat host", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ items: [{ name: "help", description: "帮助", scope: "ui", args_schema: null }] }),
      })),
    );
    mount(ComposerSlashMenu, {
      visible: true,
      query: "",
      position: { top: 120, left: 24, width: 420, maxHeight: 420 },
    });
    await nextTick();

    expect(root?.querySelector(".slash-menu")).toBeNull();
    expect(document.body.querySelector(".slash-menu")).not.toBeNull();
  });

  it("teleports mention picker outside the chat host", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        json: async () => ({ items: [] }),
      })),
    );
    mount(ComposerMentionPicker, {
      visible: true,
      query: "",
      position: { top: 120, left: 24, width: 420, maxHeight: 420 },
      projectId: null,
      sessionId: "chat_1",
    });
    await nextTick();

    expect(root?.querySelector(".mention-picker")).toBeNull();
    expect(document.body.querySelector(".mention-picker")).not.toBeNull();
  });

  it("exposes a 插件 category for packs, hides redundant Connector/scope controls, and keeps bare MCP under 全部", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo) => {
        const url = String(input);
        if (url.includes("/mentions/suggest")) {
          return {
            ok: true,
            json: async () => ({
              items: [
                {
                  kind: "resource",
                  id: "res_pluginpack01",
                  label: "ExampleHub",
                  slug: "examplehub",
                  resource_kind: "plugin",
                  scope_type: "public",
                  icon_url: "/api/resources/plugin-packs/examplehub/icon?v=0.1.0",
                },
                {
                  kind: "resource",
                  id: "res_baremcp0001",
                  label: "Bare MCP",
                  slug: "bare-mcp",
                  resource_kind: "mcp_server",
                  scope_type: "user",
                },
              ],
            }),
          };
        }
        return {
          ok: true,
          headers: { get: () => "image/svg+xml" },
          blob: async () => new Blob(["<svg/>"], { type: "image/svg+xml" }),
        };
      }),
    );
    mount(ComposerMentionPicker, {
      visible: true,
      query: "",
      position: { top: 120, left: 24, width: 420, maxHeight: 420 },
      projectId: null,
      sessionId: "chat_1",
    });
    await nextTick();
    await new Promise((resolve) => setTimeout(resolve, 180));
    await nextTick();

    const chipLabels = [...document.body.querySelectorAll(".filter-chip")].map((el) =>
      (el.textContent || "").replace(/\s+/g, " ").trim(),
    );
    expect(chipLabels.some((label) => label.includes("插件"))).toBe(true);
    expect(chipLabels.some((label) => label.includes("Connector"))).toBe(false);
    expect(document.body.querySelector(".scope-switch")).toBeNull();

    const allLabels = [...document.body.querySelectorAll(".item-label")].map((el) => el.textContent);
    expect(allLabels).toContain("ExampleHub");
    expect(allLabels).toContain("Bare MCP");

    const pluginChip = [...document.body.querySelectorAll(".filter-chip")].find((el) =>
      (el.textContent || "").includes("插件"),
    ) as HTMLButtonElement | undefined;
    pluginChip?.click();
    await nextTick();

    const pluginLabels = [...document.body.querySelectorAll(".item-label")].map((el) => el.textContent);
    expect(pluginLabels).toContain("ExampleHub");
    expect(pluginLabels).not.toContain("Bare MCP");
  });

  it("emits pack icon_url and resource_kind when a plugin mention is chosen", async () => {
    const selected: Array<{ icon_url?: string; resource_kind?: string; intent?: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo) => {
        const url = String(input);
        if (url.includes("/mentions/suggest")) {
          return {
            ok: true,
            json: async () => ({
              items: [
                {
                  kind: "resource",
                  id: "res_pluginpack01",
                  label: "ExampleHub",
                  slug: "examplehub",
                  resource_kind: "plugin",
                  scope_type: "public",
                  icon_url: "/api/resources/plugin-packs/examplehub/icon?v=0.1.0",
                },
              ],
            }),
          };
        }
        return {
          ok: true,
          headers: { get: () => "image/svg+xml" },
          blob: async () => new Blob(["<svg/>"], { type: "image/svg+xml" }),
        };
      }),
    );
    app = createApp({
      render: () =>
        h(ComposerMentionPicker, {
          visible: true,
          query: "",
          position: { top: 120, left: 24, width: 420, maxHeight: 420 },
          projectId: null,
          sessionId: "chat_1",
          onSelect: (mention: { icon_url?: string; resource_kind?: string; intent?: string }) => {
            selected.push(mention);
          },
        }),
    });
    app.use(createPinia());
    app.mount(root!);
    await nextTick();
    await new Promise((resolve) => setTimeout(resolve, 180));
    await nextTick();

    const item = [...document.body.querySelectorAll(".picker-item")].find((el) =>
      (el.textContent || "").includes("ExampleHub"),
    );
    item?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    expect(selected).toHaveLength(1);
    expect(selected[0]?.icon_url).toBe("/api/resources/plugin-packs/examplehub/icon?v=0.1.0");
    expect(selected[0]?.resource_kind).toBe("plugin");
    expect(selected[0]?.intent).toBe("invoke");
  });
});
