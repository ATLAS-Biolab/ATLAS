import { afterEach, describe, expect, it } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { formatClockHHMM, formatMessageRangeTime } from "./formatTime";
import {
  buildNavRailEntries,
  formatNavGroupRowText,
  NAV_GROUP_SIZE,
  type ChatMessageNavItem,
} from "./messageNavGroups";

function makeItems(count: number): ChatMessageNavItem[] {
  return Array.from({ length: count }, (_, idx) => ({
    id: `m-${idx + 1}`,
    index: idx + 1,
    preview: `Message ${idx + 1}`,
    detail: `Full text for message ${idx + 1}`,
  }));
}

afterEach(() => {
  __resetLocaleForTests();
});

describe("buildNavRailEntries", () => {
  it("keeps fewer than 20 messages as individual single dashes", () => {
    const entries = buildNavRailEntries(makeItems(19), "m-5");
    expect(entries).toHaveLength(19);
    expect(entries.every((e) => e.kind === "single")).toBe(true);
    expect(entries[4].active).toBe(true);
    expect(entries[0].active).toBe(false);
  });

  it("collapses exact multiples of 20 into dot groups with no trailing dashes", () => {
    const entries = buildNavRailEntries(makeItems(NAV_GROUP_SIZE * 2), "m-27");
    expect(entries).toHaveLength(2);
    expect(entries[0]).toMatchObject({
      kind: "group",
      groupIndex: 1,
      startIndex: 1,
      endIndex: 20,
      active: false,
    });
    expect(entries[1]).toMatchObject({
      kind: "group",
      groupIndex: 2,
      startIndex: 21,
      endIndex: 40,
      active: true,
    });
    if (entries[1].kind === "group") {
      expect(entries[1].items).toHaveLength(20);
      expect(entries[1].items[0].id).toBe("m-21");
      expect(entries[1].items[19].id).toBe("m-40");
    }
  });

  it("collapses completed 20-message chunks into dots and keeps trailing remainder as singles", () => {
    const entries = buildNavRailEntries(makeItems(43), "m-42");
    expect(entries).toHaveLength(5); // 2 dots + 3 dashes
    expect(entries.slice(0, 2).map((e) => e.kind)).toEqual(["group", "group"]);
    expect(entries.slice(2).map((e) => e.kind)).toEqual(["single", "single", "single"]);
    expect(entries[0].active).toBe(false);
    expect(entries[1].active).toBe(false);
    expect(entries[3].active).toBe(true);
  });

  it("flattens multi-line detail into a clean single-line group row label", () => {
    expect(
      formatNavGroupRowText({
        id: "m-1",
        index: 1,
        preview: "short...",
        detail: "Line 1\n\n  Line 2\tLine 3",
      }),
    ).toBe("Line 1 Line 2 Line 3");
  });
});

describe("group time formatting helpers", () => {
  it("formats HH:MM and same-day / cross-day ranges cleanly", () => {
    setLocalePreference("zh-CN");
    const t1 = new Date(2026, 10, 21, 19, 21, 0).toISOString();
    const t2 = new Date(2026, 10, 21, 23, 47, 0).toISOString();
    const t3 = new Date(2026, 10, 22, 9, 5, 0).toISOString();

    expect(formatClockHHMM(t1)).toBe("19:21");
    expect(formatClockHHMM(undefined)).toBe("");

    const sameDay = formatMessageRangeTime(t1, t2);
    expect(sameDay).toContain("19:21 – 23:47");

    const singleTime = formatMessageRangeTime(t1, t1);
    expect(singleTime).toContain("19:21");
    expect(singleTime).not.toContain("–");

    const crossDay = formatMessageRangeTime(t1, t3);
    expect(crossDay).toContain("19:21");
    expect(crossDay).toContain("09:05");
    expect(crossDay).toContain("–");

    expect(formatMessageRangeTime(undefined, undefined)).toBe("");
  });
});
