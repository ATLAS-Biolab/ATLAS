import { describe, expect, it } from "vitest";
import { estimateColumnWidths, visibleRowWindow } from "@/lib/virtualRows";

const base = { viewportHeight: 280, offsetTop: 56, rowHeight: 28, total: 100_000, overscan: 5 };

describe("visibleRowWindow", () => {
  it("renders the first screen plus overscan at the top", () => {
    const w = visibleRowWindow({ ...base, scrollTop: 0 });
    expect(w).toEqual({ start: 0, end: 15, padTop: 0, padBottom: (100_000 - 15) * 28 });
  });

  it("keeps total height constant while scrolling", () => {
    const w = visibleRowWindow({ ...base, scrollTop: 56 + 28 * 5000 });
    expect(w.start).toBe(4995);
    expect(w.end).toBe(5015);
    expect(w.padTop + (w.end - w.start) * 28 + w.padBottom).toBe(100_000 * 28);
  });

  it("clamps at the end and handles empty tables", () => {
    const w = visibleRowWindow({ ...base, total: 3, scrollTop: 99_999 });
    expect(w).toEqual({ start: 0, end: 3, padTop: 0, padBottom: 0 });
    expect(visibleRowWindow({ ...base, total: 0, scrollTop: 0 }).end).toBe(0);
  });
});

describe("estimateColumnWidths", () => {
  it("clamps to min/max and widens for CJK text", () => {
    const [short, long, cjk] = estimateColumnWidths(
      ["id", "description", "名称"],
      [["1", "x".repeat(200), "化合物名称很长"]],
    );
    expect(short).toBe(96);
    expect(long).toBe(280);
    expect(cjk).toBeGreaterThan(estimateColumnWidths(["n"], [["abcdefg"]])[0]!);
  });
});
