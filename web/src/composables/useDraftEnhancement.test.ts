import { createApp, h } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { readDraftSnapshot } from "@/lib/draftEditor";
import { useDraftEnhancement } from "./useDraftEnhancement";

vi.mock("@/composables/useAuth", () => ({ authHeaders: () => ({ "Content-Type": "application/json" }) }));
vi.mock("@/i18n", () => ({ t: (key: string) => key }));
afterEach(() => { vi.unstubAllGlobals(); });

function harness() {
  const root = document.createElement("div"); root.textContent = "分析数据";
  let session = "chat1";
  let state!: ReturnType<typeof useDraftEnhancement>;
  const app = createApp({ setup() {
    state = useDraftEnhancement({ read: () => readDraftSnapshot(root, () => undefined,
      () => undefined, { session }), scope: () => ({ session_id: session, project_id: null, model_selection: "auto" }),
      afterApply: () => {} });
    return () => h("div");
  } });
  app.mount(document.createElement("div"));
  return { root, state, app, changeSession: () => { session = "chat2"; state.invalidate(); } };
}

function response(init: RequestInit) {
  const request = JSON.parse(init.body as string);
  return { ok: true, json: async () => ({ draft_revision: request.draft_revision,
    updates: [{ id: "text0", text: "分析数据并输出主要发现" }] }) };
}

describe("draft enhancement lifecycle", () => {
  it("directly replaces the draft on success and restores the original", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url, init) => response(init)));
    const { root, state, app } = harness();
    await state.enhance();
    expect(root.textContent).toBe("分析数据并输出主要发现");
    expect(state.undoState.value).not.toBeNull();
    state.undo(); expect(root.textContent).toBe("分析数据");
    app.unmount();
  });

  it.each(["typing", "session"])("discards a late response after %s", async (change) => {
    let finish!: () => void;
    vi.stubGlobal("fetch", vi.fn((_url, init) => new Promise((resolve) => {
      finish = () => resolve(response(init));
    })));
    const { root, state, app, changeSession } = harness();
    const pending = state.enhance();
    if (change === "typing") { root.textContent = "新的需求"; state.invalidate(); }
    else changeSession();
    finish(); await pending;
    expect(state.undoState.value).toBeNull();
    expect(root.textContent).toBe(change === "typing" ? "新的需求" : "分析数据");
    app.unmount();
  });

  it("preserves the draft on failure and never undoes subsequent user edits", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false,
      json: async () => ({ detail: { code: "draft_enhancement_timeout" } }) })));
    const { root, state, app } = harness();
    await state.enhance(); expect(state.error.value).toContain("timeout");
    expect(root.textContent).toBe("分析数据");
    vi.stubGlobal("fetch", vi.fn(async (_url, init) => response(init)));
    await state.enhance();
    root.textContent = "用户继续修改";
    state.undo(); expect(root.textContent).toBe("用户继续修改");
    app.unmount();
  });

  it("does not offer restoration when the model leaves the draft unchanged", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url, init) => {
      const result = response(init);
      const body = await result.json();
      return { ok: true, json: async () => ({ ...body,
        updates: [{ id: "text0", text: "分析数据" }] }) };
    }));
    const { root, state, app } = harness();
    await state.enhance();
    expect(root.textContent).toBe("分析数据");
    expect(state.undoState.value).toBeNull();
    app.unmount();
  });

  it("cancels an in-flight polish without replacing the draft", async () => {
    let finish!: () => void;
    vi.stubGlobal("fetch", vi.fn((_url, init) => new Promise((resolve) => {
      finish = () => resolve(response(init));
    })));
    const { root, state, app } = harness();
    const pending = state.enhance();
    expect(state.loading.value).toBe(true);
    state.dismiss(); finish(); await pending;
    expect(root.textContent).toBe("分析数据");
    expect(state.loading.value).toBe(false);
    expect(state.undoState.value).toBeNull();
    app.unmount();
  });
});
