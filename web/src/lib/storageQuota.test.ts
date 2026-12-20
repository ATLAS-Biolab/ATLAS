import { describe, expect, it } from "vitest";
import {
  GIB,
  formatQuotaPercent,
  formatStorageAmount,
  parseQuotaInputToBytes,
  quotaChartMax,
  quotaExceededText,
  quotaExcessBytes,
  quotaIsOver,
  quotaMeterLabel,
  quotaRatio,
  quotaRemainingBytes,
  quotaState,
  quotaUsageText,
  splitBytesForInput,
  splitStorageAmount,
} from "@/lib/storageQuota";

describe("storageQuota", () => {
  it("reports no ratio when unlimited and a full bar for a zero quota", () => {
    expect(quotaRatio({ used_bytes: 5, quota_bytes: null })).toBeNull();
    expect(quotaRatio({ used_bytes: 0, quota_bytes: 0 })).toBe(1);
    expect(quotaRatio({ used_bytes: 3 * GIB, quota_bytes: 2 * GIB })).toBe(1);
    expect(quotaRatio({ used_bytes: GIB, quota_bytes: 4 * GIB })).toBe(0.25);
  });

  it("keeps an over-quota bar full against the limit, not the larger usage", () => {
    const over = { used_bytes: 49 * 1024 ** 2, quota_bytes: 1024 ** 2 };
    expect(quotaIsOver(over)).toBe(true);
    expect(quotaChartMax(over)).toBe(1024 ** 2);
    expect(quotaIsOver({ used_bytes: 49 * 1024 ** 2, quota_bytes: null })).toBe(false);
    expect(quotaChartMax({ quota_bytes: null })).toBe(1);
  });

  it("shows the limit only when one exists", () => {
    const limited = quotaUsageText({ used_bytes: GIB, quota_bytes: 20 * GIB });
    expect(limited).toContain("1.0 GB");
    expect(limited).toContain("20 GB");
    expect(quotaUsageText({ used_bytes: GIB, quota_bytes: null })).not.toContain("20 GB");
  });

  it("marks usage that is still being counted", () => {
    const settled = quotaUsageText({ used_bytes: GIB, quota_bytes: null, pending: false });
    const pending = quotaUsageText({ used_bytes: GIB, quota_bytes: null, pending: true });
    expect(pending).toContain(settled);
    expect(pending).not.toBe(settled);
  });

  it("writes gigabytes with two decimals once usage reaches 1 GiB", () => {
    expect(formatStorageAmount(49 * 1024 ** 2)).toBe("49 MB");
    expect(formatStorageAmount(1.5 * GIB)).toBe("1.50 GB");
    expect(formatStorageAmount(20 * GIB)).toBe("20.00 GB");
    expect(quotaMeterLabel({ used_bytes: 49 * 1024 ** 2, quota_bytes: null })).toBe("49 MB/无限制");
    expect(quotaMeterLabel({ used_bytes: 1.25 * GIB, quota_bytes: 20 * GIB })).toBe("1.25 GB/20.00 GB");
  });

  it("only maps quota_exceeded details", () => {
    const text = quotaExceededText({ code: "quota_exceeded", used_bytes: GIB, quota_bytes: GIB });
    expect(text).toContain("1.0 GB");
    expect(quotaExceededText({ code: "insufficient_storage" })).toBeNull();
    expect(quotaExceededText("quota_exceeded")).toBeNull();
    expect(quotaExceededText(null)).toBeNull();
  });

  it("classifies quota semantic states and remaining/excess bytes", () => {
    expect(quotaState({ used_bytes: 100, quota_bytes: null })).toBe("unlimited");
    expect(quotaState({ used_bytes: 500, quota_bytes: 1000 })).toBe("normal");
    expect(quotaState({ used_bytes: 900, quota_bytes: 1000 })).toBe("warning");
    expect(quotaState({ used_bytes: 1000, quota_bytes: 1000 })).toBe("over");
    expect(quotaState({ used_bytes: 1200, quota_bytes: 1000 })).toBe("over");
    expect(quotaState({ used_bytes: 0, quota_bytes: 0 })).toBe("over");

    expect(quotaRemainingBytes({ used_bytes: 400, quota_bytes: 1000 })).toBe(600);
    expect(quotaRemainingBytes({ used_bytes: 1200, quota_bytes: 1000 })).toBe(0);
    expect(quotaRemainingBytes({ used_bytes: 400, quota_bytes: null })).toBeNull();

    expect(quotaExcessBytes({ used_bytes: 400, quota_bytes: 1000 })).toBe(0);
    expect(quotaExcessBytes({ used_bytes: 1250, quota_bytes: 1000 })).toBe(250);
    expect(quotaExcessBytes({ used_bytes: 1250, quota_bytes: null })).toBe(0);
  });

  it("formats percentages and splits storage amounts cleanly", () => {
    expect(formatQuotaPercent({ used_bytes: 100, quota_bytes: null })).toBeNull();
    expect(formatQuotaPercent({ used_bytes: 0, quota_bytes: 5 * GIB })).toBe("0%");
    expect(formatQuotaPercent({ used_bytes: 1024, quota_bytes: 5 * GIB })).toBe("< 0.1%");
    expect(formatQuotaPercent({ used_bytes: 623 * 1024 ** 2, quota_bytes: 5 * GIB })).toBe("12.2%");
    expect(formatQuotaPercent({ used_bytes: 9 * GIB, quota_bytes: 10 * GIB })).toBe("90%");
    expect(formatQuotaPercent({ used_bytes: 11 * GIB, quota_bytes: 10 * GIB })).toBe("110%");
    expect(formatQuotaPercent({ used_bytes: 0, quota_bytes: 0 })).toBe("100%");
    expect(formatQuotaPercent({ used_bytes: 200 * GIB, quota_bytes: 10 * GIB })).toBe("> 999%");

    expect(splitStorageAmount(623 * 1024 ** 2)).toEqual({ value: "623", unit: "MB" });
    expect(splitStorageAmount(5 * GIB)).toEqual({ value: "5.00", unit: "GB" });
  });

  it("parses and splits integer-safe quota inputs without float drift", () => {
    expect(parseQuotaInputToBytes("0", "GiB")).toBe(0);
    expect(parseQuotaInputToBytes("5", "GiB")).toBe(5 * GIB);
    expect(parseQuotaInputToBytes("1.5", "GiB")).toBe(1.5 * GIB);
    expect(parseQuotaInputToBytes("512", "MiB")).toBe(512 * 1024 ** 2);
    expect(parseQuotaInputToBytes("-1", "GiB")).toBeNull();
    expect(parseQuotaInputToBytes("1.3", "B")).toBeNull();
    expect(parseQuotaInputToBytes("99999999", "TiB")).toBeNull();
    expect(parseQuotaInputToBytes("", "GiB")).toBeNull();

    expect(splitBytesForInput(0)).toEqual({ value: "0", unit: "GiB" });
    expect(splitBytesForInput(20 * GIB)).toEqual({ value: "20", unit: "GiB" });
    expect(splitBytesForInput(1024 * GIB)).toEqual({ value: "1", unit: "TiB" });
    expect(splitBytesForInput(12345)).toEqual({ value: "12345", unit: "B" });
  });
});
