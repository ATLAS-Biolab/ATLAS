import { describe, expect, it } from "vitest";
import { comfortScrollDelta } from "./comfortScroll";

const view = { viewTop: 0, viewBottom: 600 };

describe("comfortScrollDelta", () => {
  it("scrolls down just enough to show a card clipped by the bottom", () => {
    expect(comfortScrollDelta({ ...view, cardTop: 500, cardBottom: 900 })).toBe(900 - (600 - 16));
  });

  it("leaves a card that already fits", () => {
    expect(comfortScrollDelta({ ...view, cardTop: 40, cardBottom: 200 })).toBe(0);
  });

  it("scrolls up when the card starts above the pane", () => {
    expect(comfortScrollDelta({ ...view, cardTop: -100, cardBottom: 200 })).toBe(-100 - 16);
  });

  it("parks an oversized card at the top inset", () => {
    expect(comfortScrollDelta({ ...view, cardTop: 400, cardBottom: 1200 })).toBe(400 - 16);
  });
});
