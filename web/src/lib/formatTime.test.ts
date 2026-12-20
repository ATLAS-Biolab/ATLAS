import { afterEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import {
  formatDate,
  formatDateTime,
  formatRunClock,
  formatRunDuration,
  formatSessionUpdated,
  formatTimeOfDay,
  timeAgo,
} from "./formatTime";

describe("timeAgo", () => {
  it("returns 刚刚 for recent timestamps", () => {
    vi.useFakeTimers().setSystemTime(new Date("2026-07-07T00:00:00Z"));
    expect(timeAgo(new Date("2026-07-07T00:00:30Z"))).toBe("刚刚");
    vi.useRealTimers();
  });

  it("returns relative units", () => {
    vi.useFakeTimers().setSystemTime(new Date("2026-07-07T05:00:00Z"));
    expect(timeAgo(new Date("2026-07-07T05:00:00Z"))).toBe("刚刚");
    expect(timeAgo(new Date("2026-07-07T04:55:00Z"))).toBe("5 分钟前");
    expect(timeAgo(new Date("2026-07-07T03:00:00Z"))).toBe("2 小时前");
    expect(timeAgo(new Date("2026-07-04T05:00:00Z"))).toBe("3 天前");
    vi.useRealTimers();
  });

  it("returns empty string for invalid input", () => {
    expect(timeAgo("not-a-date")).toBe("");
  });

  it("follows the active locale (I18N-4)", () => {
    vi.useFakeTimers().setSystemTime(new Date("2026-07-07T05:00:00Z"));
    setLocalePreference("en-US");
    expect(timeAgo(new Date("2026-07-07T04:55:00Z"))).toBe("5m ago");
    expect(timeAgo(new Date("2026-07-07T03:00:00Z"))).toBe("2h ago");
    vi.useRealTimers();
  });
});

describe("absolute formatters", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("returns empty string for invalid input", () => {
    expect(formatDateTime("not-a-date")).toBe("");
    expect(formatDate("not-a-date")).toBe("");
    expect(formatTimeOfDay("not-a-date")).toBe("");
  });

  it("renders the same instant differently per locale", () => {
    const instant = new Date("2026-07-07T05:06:07Z");
    setLocalePreference("zh-CN");
    const zh = formatDateTime(instant, { dateStyle: "medium" });
    setLocalePreference("en-US");
    expect(formatDateTime(instant, { dateStyle: "medium" })).not.toBe(zh);
  });

  it("formatDate is day precision without a clock time", () => {
    const instant = new Date("2026-09-04T08:39:16+00:00");
    setLocalePreference("zh-CN");
    const zh = formatDate(instant);
    expect(zh).toMatch(/2026/);
    expect(zh).toMatch(/9/);
    expect(zh).toMatch(/4/);
    expect(zh).not.toMatch(/\d{1,2}:\d{2}/);
  });
});

describe("run timing", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("formats a turn as compact hours, minutes and seconds", () => {
    expect(formatRunDuration(400)).toBe("");
    expect(formatRunDuration(5_000)).toBe("5s");
    expect(formatRunDuration(60_000)).toBe("1m");
    expect(formatRunDuration(66_000)).toBe("1m 6s");
    expect(formatRunDuration(3_600_000)).toBe("1h");
    expect(formatRunDuration(3_661_000)).toBe("1h 1m 1s");
  });

  it("shows a clock, a weekday, or a date depending on how old the run is", () => {
    const now = new Date(2026, 8, 24, 18, 0, 0);
    setLocalePreference("zh-CN");
    expect(formatRunClock(new Date(2026, 8, 24, 12, 4), now)).toBe("12:04");
    const recent = new Date(2026, 8, 21, 11, 48);
    const weekday = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"][recent.getDay()];
    expect(formatRunClock(recent, now)).toBe(`${weekday}11:48`);
    expect(formatRunClock(new Date(2026, 8, 17, 11, 48), now)).toBe("9月17日 11:48");
    expect(formatRunClock(new Date(2026, 7, 2, 15, 15), now)).toBe("8月2日 15:15");
    expect(formatRunClock(new Date(2025, 8, 24, 15, 15), now)).toBe("2025年9月24日 15:15");
    expect(formatRunClock("not-a-date", now)).toBe("");

    setLocalePreference("en-US");
    const enWeek = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][recent.getDay()];
    expect(formatRunClock(new Date(2026, 8, 24, 12, 4), now)).toBe("12:04");
    expect(formatRunClock(recent, now)).toBe(`${enWeek} 11:48`);
    expect(formatRunClock(new Date(2026, 7, 2, 15, 15), now)).toBe("Aug 2, 15:15");
    expect(formatRunClock(new Date(2025, 8, 24, 15, 15), now)).toBe("Sep 24, 2025, 15:15");
  });
});

describe("formatSessionUpdated", () => {
  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("returns empty string for invalid input", () => {
    expect(formatSessionUpdated("not-a-date")).toBe("");
  });

  it("shows clock time for updates on the same calendar day", () => {
    // Local Date parts: same-day vs clock time must not depend on runner TZ.
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 13, 22, 0, 0));
    setLocalePreference("zh-CN");
    const text = formatSessionUpdated(new Date(2026, 8, 13, 18, 10, 0));
    expect(text).toMatch(/18:10/);
    expect(text).not.toMatch(/09|13/);
  });

  it("includes month and day when the update is on another day", () => {
    vi.useFakeTimers().setSystemTime(new Date(2026, 8, 13, 22, 0, 0));
    setLocalePreference("zh-CN");
    const text = formatSessionUpdated(new Date(2026, 8, 10, 14, 32, 0));
    expect(text).toMatch(/14:32/);
    expect(text).toMatch(/10/);
  });
});
