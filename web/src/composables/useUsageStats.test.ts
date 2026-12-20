import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { resolveAdminUsageRange, useAdminUsageStats } from "./useUsageStats";

vi.mock("@/composables/useAuth", () => ({
  authHeaders: () => ({}),
}));

describe("useAdminUsageStats (T06)", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    __resetLocaleForTests();
    setLocalePreference("zh-CN");
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("uses inclusive 7/30 local calendar days and rejects custom start > end", () => {
    const now = new Date(2026, 2, 1, 10, 0, 0); // 2026-03-01 local (post month-end)
    const r7 = resolveAdminUsageRange("7d", "", "", now);
    expect(r7.ok).toBe(true);
    if (r7.ok) {
      expect(r7.range.dateKeys).toHaveLength(7);
      expect(r7.range.dateKeys[0]).toBe("2026-02-23");
      expect(r7.range.dateKeys[6]).toBe("2026-03-01");
      expect(r7.range.start.endsWith("+00:00")).toBe(true);
      expect(r7.range.end.endsWith(".999999+00:00")).toBe(true);
    }

    const r30 = resolveAdminUsageRange("30d", "", "", now);
    expect(r30.ok).toBe(true);
    if (r30.ok) {
      expect(r30.range.dateKeys).toHaveLength(30);
      expect(r30.range.dateKeys[29]).toBe("2026-03-01");
    }

    const bad = resolveAdminUsageRange("custom", "2026-03-05T12:00", "2026-03-04T12:00", now);
    expect(bad.ok).toBe(false);
  });

  it("passes tz_offset to both endpoints and never displays stale/zero data on failure", async () => {
    fetchMock
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            prompt_tokens: 100,
            completion_tokens: 50,
            total_tokens: 150,
            cached_tokens: 0,
            calls: 1,
            users: [],
            models: [],
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(new Response("trend down", { status: 502 }))
      .mockResolvedValueOnce(new Response("summary down", { status: 503 }));

    const stats = useAdminUsageStats();
    await stats.fetchGlobalUsage();
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("tz_offset=");
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain("tz_offset=");
    expect(stats.globalData.value?.total_tokens).toBe(150);
    expect(stats.trendData.value).toBeNull();
    expect(stats.trendError.value).toContain("502");

    await stats.fetchGlobalUsage();
    expect(stats.globalData.value).toBeNull();
    expect(stats.error.value).toContain("503");
  });
});
