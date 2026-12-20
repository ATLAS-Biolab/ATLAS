import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useAuthStore } from "@/stores/auth";
import { resetAdminConfigCache, useAdminConfig } from "./useAdminConfig";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
}));

const fetchMock = vi.fn();

describe("useAdminConfig cache isolation and truthfulness (A13 / T12)", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    resetAdminConfigCache();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    resetAdminConfigCache();
    vi.unstubAllGlobals();
  });

  it("clears cached snapshot and discards stale in-flight fetches on auth.clear / setSession", async () => {
    const auth = useAuthStore();
    auth.setSession("sess-a", "adminA", "csrf-a", "admin", null, null, "u-a");
    let resolveFirst!: (res: Response) => void;
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveFirst = resolve;
        }),
    );

    const cfg = useAdminConfig();
    const firstLoad = cfg.load();
    auth.clear();
    auth.setSession("sess-b", "userB", "csrf-b", "user", null, null, "u-b");
    resolveFirst(
      new Response(
        JSON.stringify({
          effective: { "auth.registration_mode": "closed" },
          overrides: { "auth.registration_mode": "closed" },
          ops_readonly: {},
          schema: [],
        }),
        { status: 200 },
      ),
    );
    await firstLoad;
    expect(cfg.snapshot.value).toBeNull();
    expect(cfg.loaded.value).toBe(false);
    expect(cfg.effective.value).toEqual({});
  });

  it("applies server-confirmed PATCH payload and flags stale when follow-up GET fails", async () => {
    const auth = useAuthStore();
    auth.setSession("sess-a", "adminA", "csrf-a", "admin", null, null, "u-a");
    fetchMock
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            effective: { "orchestration.max_iterations": 37 },
            overrides: { "orchestration.max_iterations": 37 },
            ops_readonly: {},
            schema: [],
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            key: "orchestration.max_iterations",
            value: 39,
            effective: { "orchestration.max_iterations": 39 },
            overrides: { "orchestration.max_iterations": 39 },
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(new Response("boom", { status: 503 }));

    const cfg = useAdminConfig();
    expect(await cfg.load()).toBe(true);
    expect(cfg.effective.value["orchestration.max_iterations"]).toBe(37);
    const result = await cfg.save("orchestration.max_iterations", 39);
    expect(result.refreshed).toBe(false);
    expect(cfg.stale.value).toBe(true);
    expect(cfg.effective.value["orchestration.max_iterations"]).toBe(39);
  });
});
