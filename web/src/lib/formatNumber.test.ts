import { describe, expect, it, afterEach } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { compareText, formatCount, formatTokens } from "./formatNumber";

describe("formatNumber (I18N-4)", () => {
  afterEach(() => {
    localStorage.clear();
    __resetLocaleForTests();
  });

  it("groups thousands and honours number options", () => {
    expect(formatCount(1234567)).toBe("1,234,567");
    expect(formatCount(0.5, { style: "percent" })).toBe("50%");
    expect(formatCount(Number.NaN)).toBe("");
  });

  it("abbreviates token counts", () => {
    expect(formatTokens(999)).toBe("999");
    expect(formatTokens(1500)).toBe("1.5K");
    expect(formatTokens(2_400_000)).toBe("2.4M");
  });

  it("sorts text through a locale collator", () => {
    setLocalePreference("en-US");
    expect(["banana", "apple", "cherry"].sort(compareText)).toEqual([
      "apple",
      "banana",
      "cherry",
    ]);
    expect(compareText("a", "a")).toBe(0);
  });
});
