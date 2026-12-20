import { describe, expect, it } from "vitest";
import {
  buildUsageRange,
  formatSharePercent,
  formatTokenCompact,
  normalizePersonalTokenUsage,
  shortDateLabel,
  splitTokenAmount,
} from "./tokenUsage";

describe("tokenUsage helpers", () => {
  it("builds local calendar ranges for today, 7d, 30d and null for all", () => {
    const now = new Date(2026, 11, 2, 15, 30, 0); // 2026-12-02 local time
    expect(buildUsageRange("all", now)).toBeNull();

    const today = buildUsageRange("today", now)!;
    expect(today.dateKeys).toEqual(["2026-12-02"]);
    expect(today.start).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$/);
    expect(today.end).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.999999\+00:00$/);

    const seven = buildUsageRange("7d", now)!;
    expect(seven.dateKeys).toHaveLength(7);
    expect(seven.dateKeys[0]).toBe("2026-11-26");
    expect(seven.dateKeys[6]).toBe("2026-12-02");

    const thirty = buildUsageRange("30d", now)!;
    expect(thirty.dateKeys).toHaveLength(30);
    expect(thirty.dateKeys[0]).toBe("2026-11-03");
    expect(thirty.dateKeys[29]).toBe("2026-12-02");
  });

  it("formats compact token counts, split hero amounts, and share percentages", () => {
    expect(formatTokenCompact(0)).toBe("0");
    expect(formatTokenCompact(850)).toBe("850");
    expect(formatTokenCompact(12_450)).toBe("12.4K");
    expect(formatTokenCompact(1_500_000)).toBe("1.5M");
    expect(formatTokenCompact(2_340_000_000)).toBe("2.34B");

    expect(splitTokenAmount(420)).toEqual({ value: "420", unit: "" });
    expect(splitTokenAmount(48_200)).toEqual({ value: "48.2", unit: "K" });
    expect(splitTokenAmount(3_200_000)).toEqual({ value: "3.2", unit: "M" });
    expect(splitTokenAmount(1_200_000_000)).toEqual({ value: "1.2", unit: "B" });

    expect(formatSharePercent(null)).toBe("0%");
    expect(formatSharePercent(0)).toBe("0%");
    expect(formatSharePercent(0.0004)).toBe("< 0.1%");
    expect(formatSharePercent(0.042)).toBe("4.2%");
    expect(formatSharePercent(0.463)).toBe("46%");
    expect(shortDateLabel("2026-12-02")).toBe("12/2");
  });

  it("normalizes bucketed range payloads, fills missing days, and aggregates sorted models", () => {
    const normalized = normalizePersonalTokenUsage(
      {
        total_tokens: 1500,
        cached_tokens: 500,
        calls: 4,
        buckets: [
          {
            bucket: "2026-11-30",
            prompt_tokens: 800,
            completion_tokens: 200,
            total_tokens: 1000,
            cached_tokens: 400,
            calls: 2,
            models: {
              "deepseek-v4-flash": {
                prompt_tokens: 600,
                completion_tokens: 150,
                total_tokens: 750,
                cached_tokens: 300,
                calls: 1,
              },
              "claude-sonnet-4-6": {
                prompt_tokens: 200,
                completion_tokens: 50,
                total_tokens: 250,
                cached_tokens: 100,
                calls: 1,
              },
            },
          },
          {
            bucket: "2026-12-02",
            prompt_tokens: 400,
            completion_tokens: 100,
            total_tokens: 500,
            cached_tokens: 100,
            calls: 2,
            models: {
              "claude-sonnet-4-6": {
                prompt_tokens: 400,
                completion_tokens: 100,
                total_tokens: 500,
                cached_tokens: 100,
                calls: 2,
              },
            },
          },
        ],
      },
      ["2026-11-30", "2026-12-01", "2026-12-02"],
    );

    expect(normalized.prompt_tokens).toBe(1200);
    expect(normalized.completion_tokens).toBe(300);
    expect(normalized.total_tokens).toBe(1500);
    expect(normalized.cached_tokens).toBe(500);
    expect(normalized.calls).toBe(4);
    expect(normalized.cache_hit_ratio).toBeCloseTo(500 / 1200, 4);

    expect(normalized.days).toHaveLength(3);
    expect(normalized.days[1]).toEqual({
      dateKey: "2026-12-01",
      label: "12/1",
      prompt_tokens: 0,
      completion_tokens: 0,
      total_tokens: 0,
      cached_tokens: 0,
      calls: 0,
    });

    expect(normalized.models.map((m) => m.model)).toEqual([
      "claude-sonnet-4-6",
      "deepseek-v4-flash",
    ]);
    expect(normalized.models[0].total_tokens).toBe(750);
    expect(normalized.models[0].calls).toBe(3);
    expect(normalized.models[0].share).toBeCloseTo(0.5, 4);
  });

  it("normalizes all-time summary responses even when top-level prompt/calls are omitted", () => {
    const normalized = normalizePersonalTokenUsage({
      total_tokens: 900,
      cached_tokens: 0,
      models: [
        {
          model: "small",
          prompt_tokens: 100,
          completion_tokens: 50,
          total_tokens: 150,
          cached_tokens: 0,
          calls: 1,
        },
        {
          model: "large",
          prompt_tokens: 500,
          completion_tokens: 250,
          total_tokens: 750,
          cached_tokens: 0,
          calls: 4,
        },
      ],
    });

    expect(normalized.days).toEqual([]);
    expect(normalized.prompt_tokens).toBe(600);
    expect(normalized.completion_tokens).toBe(300);
    expect(normalized.calls).toBe(5);
    expect(normalized.cache_hit_ratio).toBe(0);
    expect(normalized.models.map((m) => m.model)).toEqual(["large", "small"]);
  });
});
