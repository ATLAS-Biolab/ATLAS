import { describe, expect, it } from "vitest";
import {
  benchCenterOpenWidth,
  benchPaneGridTemplate,
  benchThreeColumns,
  type BenchPaneGridInput,
} from "./benchPaneGrid";

const base: BenchPaneGridInput = {
  narrow: false,
  leftVisible: true,
  centerOpen: false,
  chatVisible: true,
  panesWidth: 1200,
  leftWidth: 268,
  rightWidth: 420,
  leftShare: 0.25,
};

describe("benchPaneGridTemplate", () => {
  it("keeps three pixel tracks when preview is closed so opening can interpolate", () => {
    expect(benchPaneGridTemplate(base)).toBe("300px 0px 900px");
    expect(benchThreeColumns(base)).toEqual([300, 0, 900]);
  });

  it("opens the center track as leftover between left and chat", () => {
    const open = { ...base, centerOpen: true };
    expect(benchPaneGridTemplate(open)).toBe("268px 512px 420px");
    expect(benchThreeColumns(open)).toEqual([268, 512, 420]);
    expect(benchCenterOpenWidth(open)).toBe(512);
  });

  it("skips interpolation template on narrow viewports", () => {
    expect(benchPaneGridTemplate({ ...base, narrow: true })).toBeUndefined();
  });

  it("falls back to fr tracks before the pane width is measured", () => {
    expect(benchPaneGridTemplate({ ...base, panesWidth: 0 })).toBe("0.25fr 0px 0.75fr");
    expect(benchPaneGridTemplate({ ...base, panesWidth: 0, centerOpen: true })).toBe(
      "268px minmax(0, 1fr) 420px",
    );
  });
});
