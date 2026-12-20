import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useModelSelection } from "@/composables/useModelSelection";
import { useAuthStore } from "@/stores/auth";
import { useLlmStore } from "@/stores/llm";

function jsonResponse(body: unknown, ok = true, status = ok ? 200 : 400): Response {
  return {
    ok,
    status,
    json: async () => body,
  } as Response;
}

describe("useModelSelection", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useAuthStore().setSession("auth_test", "tester");
    vi.restoreAllMocks();
  });

  it("applies server-normalized settings on load without issuing a write-on-read POST", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/llm-settings")) {
        return jsonResponse({
          default_selection: "auto",
          pinned_models: ["keep"],
          thinking: { keep: { enabled: true, effort: "high" } },
        });
      }
      if (url.includes("/llm-models")) {
        return jsonResponse({ items: [{ id: "keep", display_name: "Keep" }] });
      }
      return jsonResponse({ items: [{ has_credentials: true }] });
    });

    const { loadSettings, llm } = useModelSelection();
    await loadSettings();

    expect(llm.selection).toBe("auto");
    expect(llm.pinnedModels).toEqual(["keep"]);
    expect(llm.thinking).toEqual({ keep: { enabled: true, effort: "high" } });
    expect(
      fetchMock.mock.calls.some((call) => (call[1] as RequestInit | undefined)?.method === "POST"),
    ).toBe(false);
  });

  it("persists model choice via single REST POST and applies server-normalized response", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/llm-settings") && init?.method === "POST") {
        return jsonResponse({
          default_selection: "minimax-m4",
          pinned_models: [],
          thinking: { "minimax-m4": { enabled: true, effort: "high" } },
        });
      }
      return jsonResponse({});
    });

    const { applyLlmChoice, llm } = useModelSelection();
    const ok = await applyLlmChoice({ selection: "minimax-m4", thinkingEnabled: true });

    expect(ok).toBe(true);
    expect(llm.selection).toBe("minimax-m4");
    expect(llm.thinking["minimax-m4"]).toEqual({ enabled: true, effort: "high" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/auth/llm-settings");
    expect((fetchMock.mock.calls[0]?.[1] as RequestInit)?.method).toBe("POST");
  });

  it("rolls back optimistic selection and notifies onSaveError when POST fails", async () => {
    const onSaveError = vi.fn();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.includes("/llm-settings") && init?.method === "POST") {
        return jsonResponse({ detail: "unknown model" }, false, 400);
      }
      if (url.includes("/llm-settings")) {
        return jsonResponse({
          default_selection: "keep",
          pinned_models: [],
          thinking: {},
        });
      }
      if (url.includes("/llm-models")) {
        return jsonResponse({ items: [{ id: "keep", display_name: "Keep" }] });
      }
      return jsonResponse({ items: [{ has_credentials: true }] });
    });

    const { loadSettings, applyLlmChoice, llm } = useModelSelection({ onSaveError });
    await loadSettings();
    expect(llm.selection).toBe("keep");

    const ok = await applyLlmChoice({ selection: "disabled-model" });
    expect(ok).toBe(false);
    expect(llm.selection).toBe("keep");
    expect(onSaveError).toHaveBeenCalledTimes(1);
  });

  it("prevents an in-flight loadSettings GET from clobbering a newer user selection", async () => {
    let deliverGet!: (res: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.includes("/llm-settings") && init?.method === "POST") {
        return Promise.resolve(
          jsonResponse({ default_selection: "minimax-m4", pinned_models: [], thinking: {} }),
        );
      }
      if (url.includes("/llm-settings")) {
        return new Promise((resolve) => {
          deliverGet = resolve;
        });
      }
      if (url.includes("/llm-models")) {
        return Promise.resolve(
          jsonResponse({ items: [{ id: "minimax-m4", display_name: "MiniMax" }] }),
        );
      }
      return Promise.resolve(jsonResponse({ items: [{ has_credentials: true }] }));
    });

    const { loadSettings, selectModel, llm } = useModelSelection();
    const loading = loadSettings();
    const saved = await selectModel("minimax-m4");
    expect(saved).toBe(true);
    expect(llm.selection).toBe("minimax-m4");

    deliverGet(jsonResponse({ default_selection: "auto", pinned_models: [], thinking: {} }));
    await loading;
    expect(llm.selection).toBe("minimax-m4");
  });

  it("serializes remount loadSettings behind an in-flight save from a previous view", async () => {
    const order: string[] = [];
    let releasePost!: (res: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.includes("/llm-settings") && init?.method === "POST") {
        order.push("POST:start");
        return new Promise((resolve) => {
          releasePost = (res) => {
            order.push("POST:done");
            resolve(res);
          };
        });
      }
      if (url.includes("/llm-settings")) {
        order.push("GET:settings");
        return Promise.resolve(
          jsonResponse({ default_selection: "minimax-m4", pinned_models: [], thinking: {} }),
        );
      }
      if (url.includes("/llm-models")) {
        return Promise.resolve(
          jsonResponse({ items: [{ id: "minimax-m4", display_name: "MiniMax" }] }),
        );
      }
      return Promise.resolve(jsonResponse({ items: [{ has_credentials: true }] }));
    });

    const viewA = useModelSelection();
    const savePromise = viewA.selectModel("minimax-m4");
    expect(viewA.pendingSave()).not.toBeNull();

    // Simulate navigating to another view (new composable instance) while save is in-flight.
    const viewB = useModelSelection();
    const loadPromise = viewB.loadSettings();
    await Promise.resolve();
    expect(order).toEqual(["POST:start"]);

    releasePost(jsonResponse({ default_selection: "minimax-m4", pinned_models: [], thinking: {} }));
    await Promise.all([savePromise, loadPromise]);
    expect(order).toEqual(["POST:start", "POST:done", "GET:settings"]);
    expect(useLlmStore().selection).toBe("minimax-m4");
    expect(viewB.pendingSave()).toBeNull();
  });

  it("ignores a model list from a previous account when cookie sessions switch", async () => {
    const auth = useAuthStore();
    auth.setSession("cookie", "alice", null, null, null, null, "alice-id");
    let deliver!: (response: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation(
      () =>
        new Promise((resolve) => {
          deliver = resolve;
        }),
    );
    const { llm, refreshModels } = useModelSelection();
    llm.selection = "personal:gpt";
    const loading = refreshModels();
    auth.setSession("cookie", "bob", null, null, null, null, "bob-id");
    deliver(jsonResponse({ items: [{ id: "personal:gpt" }] }));
    await loading;
    expect(llm.selection).toBe("auto");
    expect(llm.models).toEqual([]);
  });

  it("preserves A/B/C isolation: session binding vs Last Used for new drafts", async () => {
    let activeSid = "web_aaaaaaaaaaaa";
    let persisted = false;
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> | null }> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = String(init?.method || "GET").toUpperCase();
      const body =
        typeof init?.body === "string"
          ? (JSON.parse(init.body) as Record<string, unknown>)
          : null;
      calls.push({ url, method, body });
      if (url.includes("/llm-settings") && method === "GET") {
        return jsonResponse({
          default_selection: "auto",
          platform_default_selection: "deepseek-v4-pro",
          pinned_models: [],
          thinking: {},
        });
      }
      if (url.includes("/llm-settings") && method === "POST") {
        return jsonResponse({
          default_selection: body?.default_selection ?? "auto",
          pinned_models: [],
          thinking: body?.thinking ?? {},
        });
      }
      if (url.includes("/preferences") && method === "PATCH") {
        return jsonResponse({
          language: "zh-CN",
          selection: body?.selection ?? "auto",
          thinking_payload:
            body?.thinking_effort || body?.thinking_enabled !== undefined
              ? {
                  selection: body?.selection ?? "deepseek-v4-pro",
                  thinking_enabled: body?.thinking_enabled,
                  thinking_effort: body?.thinking_effort,
                }
              : null,
        });
      }
      if (url.includes("/llm-models")) {
        return jsonResponse({
          items: [
            { id: "deepseek-v4-pro", display_name: "DeepSeek Pro" },
            { id: "qwen3.8-flash", display_name: "Qwen Flash" },
          ],
        });
      }
      return jsonResponse({ items: [{ has_credentials: true }] });
    });

    const ms = useModelSelection({
      getSessionId: () => activeSid,
      isSessionPersisted: () => persisted,
    });
    await ms.loadSettings();
    expect(ms.llm.platformDefaultSelection).toBe("deepseek-v4-pro");

    // Draft A: pick deepseek-v4-pro (no PATCH yet; updates Last Used).
    ms.bindSession("web_aaaaaaaaaaaa");
    expect(await ms.applyLlmChoice({ selection: "deepseek-v4-pro" })).toBe(true);
    expect(ms.llm.selection).toBe("deepseek-v4-pro");
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");
    expect(calls.some((c) => c.url.includes("/preferences"))).toBe(false);
    expect(ms.turnSeedPreferences()).toEqual({ selection: "deepseek-v4-pro" });

    // First turn accepted locks session A on server.
    persisted = true;
    ms.markSessionPinned("web_aaaaaaaaaaaa", "deepseek-v4-pro");
    expect(ms.turnSeedPreferences()).toEqual({});

    // Open brand-new draft B: inherits Last Used ("deepseek-v4-pro").
    activeSid = "web_bbbbbbbbbbbb";
    persisted = false;
    ms.bindSession(activeSid);
    expect(ms.llm.selection).toBe("deepseek-v4-pro");

    // B switches to qwen3.8-flash -> Last Used becomes qwen3.8-flash.
    expect(await ms.applyLlmChoice({ selection: "qwen3.8-flash" })).toBe(true);
    expect(ms.llm.selection).toBe("qwen3.8-flash");
    expect(ms.llm.defaultSelection).toBe("qwen3.8-flash");
    // platformDefaultSelection is preserved across POST responses that omit it.
    expect(ms.llm.platformDefaultSelection).toBe("deepseek-v4-pro");

    // Switch back to A and hydrate snapshot: A stays deepseek-v4-pro, Last Used stays qwen3.8-flash.
    activeSid = "web_aaaaaaaaaaaa";
    persisted = true;
    ms.bindSession(activeSid);
    ms.hydrateSessionPreferences(
      { language: "zh-CN", selection: "deepseek-v4-pro", thinking_payload: null },
      activeSid,
    );
    expect(ms.llm.selection).toBe("deepseek-v4-pro");
    expect(ms.llm.defaultSelection).toBe("qwen3.8-flash");

    // Open new draft C: inherits qwen3.8-flash (viewing A did NOT rewrite Last Used).
    activeSid = "web_cccccccccccc";
    persisted = false;
    ms.bindSession(activeSid);
    expect(ms.llm.selection).toBe("qwen3.8-flash");
  });

  it("PATCHes persisted session preferences, supports max effort, keeps /model session-only, and rolls back on failure", async () => {
    const activeSid = "web_111122223333";
    const onSaveError = vi.fn();
    let failPatch = false;
    const calls: Array<{ url: string; method: string; body: Record<string, unknown> | null }> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = String(init?.method || "GET").toUpperCase();
      const body =
        typeof init?.body === "string"
          ? (JSON.parse(init.body) as Record<string, unknown>)
          : null;
      calls.push({ url, method, body });
      if (url.includes("/preferences") && method === "PATCH") {
        if (failPatch) {
          return jsonResponse({ detail: { code: "invalid_request", message: "bad" } }, false, 400);
        }
        return jsonResponse({
          language: "zh-CN",
          selection: body?.selection ?? "deepseek-v4-pro",
          thinking_payload: {
            selection: body?.selection ?? "deepseek-v4-pro",
            thinking_enabled: body?.thinking_enabled ?? true,
            thinking_effort: body?.thinking_effort ?? "max",
          },
        });
      }
      if (url.includes("/llm-settings") && method === "POST") {
        return jsonResponse({
          default_selection: body?.default_selection ?? "auto",
          pinned_models: [],
          thinking: body?.thinking ?? {},
        });
      }
      return jsonResponse({});
    });

    const ms = useModelSelection({
      onSaveError,
      getSessionId: () => activeSid,
      isSessionPersisted: () => true,
    });
    ms.bindSession(activeSid);
    ms.hydrateSessionPreferences(
      { language: "zh-CN", selection: "auto", thinking_payload: null },
      activeSid,
    );

    // Dropdown switch updates session via PATCH (with "max") and updates Last Used.
    expect(
      await ms.applyLlmChoice({
        selection: "deepseek-v4-pro",
        thinkingEnabled: true,
        thinkingEffort: "max",
      }),
    ).toBe(true);
    await ms.pendingSave();
    expect(ms.llm.selection).toBe("deepseek-v4-pro");
    expect(ms.llm.thinking["deepseek-v4-pro"]).toEqual({ enabled: true, effort: "max" });
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");

    // /model (updateLastUsed: false) PATCHes session only, does NOT POST /llm-settings.
    const postCountBefore = calls.filter((c) => c.method === "POST").length;
    expect(await ms.selectModel("qwen3.8-flash", { updateLastUsed: false })).toBe(true);
    expect(ms.llm.selection).toBe("qwen3.8-flash");
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");
    expect(calls.filter((c) => c.method === "POST").length).toBe(postCountBefore);

    // Failed PATCH rolls back session selection and does NOT poison Last Used.
    failPatch = true;
    expect(await ms.applyLlmChoice({ selection: "bad-model" })).toBe(false);
    expect(ms.llm.selection).toBe("qwen3.8-flash");
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");
    expect(onSaveError).toHaveBeenCalledTimes(1);
    expect(calls.filter((c) => c.method === "POST").length).toBe(postCountBefore);

    // Same-session session.updated from sibling tab syncs session without touching Last Used.
    ms.applySessionPreferenceEvent(
      {
        selection: "auto",
        thinking_payload: null,
        route_reason: "session_selection",
      },
      activeSid,
    );
    expect(ms.llm.selection).toBe("auto");
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");
  });

  it("ignores non-model session.updated events and preserves recency across concurrent session PATCHes", async () => {
    let activeSid = "web_aaaaaaaa1111";
    let resolvePatchA!: (res: Response) => void;
    let resolvePatchB!: (res: Response) => void;
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      const method = String(init?.method || "GET").toUpperCase();
      if (url.includes("web_aaaaaaaa1111/preferences") && method === "PATCH") {
        return new Promise((resolve) => {
          resolvePatchA = resolve;
        });
      }
      if (url.includes("web_bbbbbbbb2222/preferences") && method === "PATCH") {
        return new Promise((resolve) => {
          resolvePatchB = resolve;
        });
      }
      if (url.includes("/llm-settings") && method === "POST") {
        const body = JSON.parse(String(init?.body || "{}")) as Record<string, unknown>;
        return Promise.resolve(
          jsonResponse({ default_selection: body.default_selection ?? "auto", pinned_models: [], thinking: {} }),
        );
      }
      return Promise.resolve(jsonResponse({}));
    });

    const ms = useModelSelection({
      getSessionId: () => activeSid,
      isSessionPersisted: () => true,
    });
    ms.bindSession("web_aaaaaaaa1111");
    ms.hydrateSessionPreferences(
      {
        language: "zh-CN",
        selection: "auto",
        thinking_payload: null,
      },
      "web_aaaaaaaa1111",
    );

    // Non-model session.updated events (MCP mount, compaction, fallback) must NOT overwrite selection.
    ms.applySessionPreferenceEvent(
      { selection: "mcp:plugin_pack", route_reason: "mcp_mount" },
      "web_aaaaaaaa1111",
    );
    ms.applySessionPreferenceEvent(
      { selection: "context:compacted", route_reason: "compaction" },
      "web_aaaaaaaa1111",
    );
    ms.applySessionPreferenceEvent(
      { selection: "deepseek-v4-pro", route_reason: "fallback:transient" },
      "web_aaaaaaaa1111",
    );
    expect(ms.llm.selection).toBe("auto");

    // Switching model via session.updated clears stale thinking for the previous model.
    ms.hydrateSessionPreferences(
      {
        language: "zh-CN",
        selection: "deepseek-v4-pro",
        thinking_payload: { selection: "deepseek-v4-pro", thinking_enabled: true, thinking_effort: "max" },
      },
      "web_aaaaaaaa1111",
    );
    ms.applySessionPreferenceEvent(
      { selection: "qwen3.8-flash", route_reason: "slash_command:/model" },
      "web_aaaaaaaa1111",
    );
    expect(ms.llm.selection).toBe("qwen3.8-flash");
    expect(ms.llm.sessionThinking).toBeNull();

    // Start slow PATCH on A -> qwen3.8-flash, switch to B and finish PATCH B -> deepseek-v4-pro first,
    // then switch back to A and resolve slow PATCH A: A settles on qwen3.8-flash while Last Used stays deepseek-v4-pro!
    const patchA = ms.applyLlmChoice({ selection: "qwen3.8-flash" });
    activeSid = "web_bbbbbbbb2222";
    ms.bindSession(activeSid);
    ms.hydrateSessionPreferences(
      { language: "zh-CN", selection: "auto", thinking_payload: null },
      activeSid,
    );
    const patchB = ms.applyLlmChoice({ selection: "deepseek-v4-pro" });
    resolvePatchB(
      jsonResponse({ language: "zh-CN", selection: "deepseek-v4-pro", thinking_payload: null }),
    );
    expect(await patchB).toBe(true);
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");

    activeSid = "web_aaaaaaaa1111";
    ms.bindSession(activeSid);
    resolvePatchA(
      jsonResponse({ language: "zh-CN", selection: "qwen3.8-flash", thinking_payload: null }),
    );
    expect(await patchA).toBe(true);
    expect(ms.llm.selection).toBe("qwen3.8-flash");
    expect(ms.llm.sessionPinnedOnServer).toBe(true);
    expect(ms.llm.defaultSelection).toBe("deepseek-v4-pro");
  });
});
