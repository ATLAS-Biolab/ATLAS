import { describe, expect, it } from "vitest";
import { computeComposerMenuPosition } from "./composerMenuPosition";

describe("computeComposerMenuPosition", () => {
  it("docks above a bottom composer with bottom, not a reserved top gap", () => {
    const pos = computeComposerMenuPosition(
      { top: 800, bottom: 880, left: 40, width: 480 },
      { width: 1200, height: 1000 },
    );
    expect(pos.bottom).toBe(1000 - 800 + 6);
    expect(pos.top).toBeUndefined();
    expect(pos.width).toBe(480);
    expect(pos.left).toBe(40);
    expect(pos.maxHeight).toBeLessThanOrEqual(800 - 6 - 8);
  });

  it("matches the composer width instead of a fixed minimum", () => {
    const pos = computeComposerMenuPosition(
      { top: 800, bottom: 880, left: 80, width: 720 },
      { width: 1200, height: 1000 },
    );
    expect(pos.width).toBe(720);
    expect(pos.left).toBe(80);
  });

  it("opens below when more room exists under the composer", () => {
    const pos = computeComposerMenuPosition(
      { top: 40, bottom: 100, left: 40, width: 480 },
      { width: 1200, height: 1000 },
    );
    expect(pos.top).toBe(100 + 6);
    expect(pos.bottom).toBeUndefined();
  });
});
