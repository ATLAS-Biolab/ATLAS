import { describe, expect, it } from "vitest";
import { molstarLayoutRegionState, molstarViewerCreateOptions } from "@/lib/loadMolstar";

describe("molstarViewerCreateOptions", () => {
  it("enables the sequence strip and residue picking", () => {
    const options = molstarViewerCreateOptions();
    expect(options.layoutShowSequence).toBe(true);
    expect(options.viewportShowSelectionMode).toBe(true);
    expect(options.layoutShowLog).toBe(false);
  });
});

describe("molstarLayoutRegionState", () => {
  it("keeps the sequence region open when the left panel is closed", () => {
    expect(molstarLayoutRegionState({ showLeftPanel: false, showSequence: true })).toEqual({
      top: "full",
      left: "hidden",
      right: "hidden",
      bottom: "hidden",
    });
  });

  it("can show both sequence and the structure panel", () => {
    expect(molstarLayoutRegionState({ showLeftPanel: true, showSequence: true })).toEqual({
      top: "full",
      left: "full",
      right: "hidden",
      bottom: "hidden",
    });
  });

  it("hides the sequence region for volume maps", () => {
    expect(molstarLayoutRegionState({ showLeftPanel: false, showSequence: false })).toEqual({
      top: "hidden",
      left: "hidden",
      right: "hidden",
      bottom: "hidden",
    });
  });
});
