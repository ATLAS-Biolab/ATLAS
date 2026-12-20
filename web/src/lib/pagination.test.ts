import { describe, expect, it } from "vitest";
import { buildPageWindow } from "@/lib/pagination";

describe("buildPageWindow", () => {
  it("lists every page when the total fits the window", () => {
    expect(buildPageWindow(1, 4, 5)).toEqual([1, 2, 3, 4]);
  });

  it("keeps a fixed-width window around the active page", () => {
    expect(buildPageWindow(6, 20, 5)).toEqual([4, 5, 6, 7, 8]);
  });

  it("clamps to the start and end instead of growing", () => {
    expect(buildPageWindow(1, 20, 5)).toEqual([1, 2, 3, 4, 5]);
    expect(buildPageWindow(20, 20, 5)).toEqual([16, 17, 18, 19, 20]);
  });
});
