import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference, t } from "@/i18n";
import { formatDate } from "./formatTime";
import { skillUpdatedCardLabel } from "./skillUpdatedAt";

function isoAtLocal(year: number, month: number, day: number, hour = 15): string {
  return new Date(year, month - 1, day, hour, 0, 0).toISOString();
}

describe("skillUpdatedCardLabel", () => {
  beforeEach(() => {
    setLocalePreference("zh-CN");
  });

  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("uses 昨日更新 for the local calendar yesterday", () => {
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 10, 13, 5, 0));
    expect(skillUpdatedCardLabel(isoAtLocal(2026, 9, 9, 23))).toBe("昨日更新");
  });

  it("uses day-precision 更新于 for today and older days", () => {
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 10, 13, 5, 0));
    const todayIso = isoAtLocal(2026, 9, 10, 8);
    const olderIso = isoAtLocal(2026, 9, 4, 8);
    expect(skillUpdatedCardLabel(todayIso)).toBe(
      t("portal.skills.updatedAt", { time: formatDate(todayIso) }),
    );
    expect(skillUpdatedCardLabel(olderIso)).toBe(
      t("portal.skills.updatedAt", { time: formatDate(olderIso) }),
    );
    expect(skillUpdatedCardLabel(todayIso)).toMatch(/^更新于 /);
    expect(skillUpdatedCardLabel(todayIso)).not.toMatch(/\d{1,2}:\d{2}/);
    expect(skillUpdatedCardLabel(olderIso)).not.toMatch(/\d{1,2}:\d{2}/);
  });

  it("translates yesterday in en-US", () => {
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 10, 13, 5, 0));
    setLocalePreference("en-US");
    expect(skillUpdatedCardLabel(isoAtLocal(2026, 9, 9, 12))).toBe("Updated yesterday");
  });

  it("returns empty string for invalid input", () => {
    expect(skillUpdatedCardLabel("")).toBe("");
    expect(skillUpdatedCardLabel("not-a-date")).toBe("");
  });
});
