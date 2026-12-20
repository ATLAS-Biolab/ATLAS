import { describe, expect, it } from "vitest";
import { svgFitSize, svgNativeSize, zoomAboutPoint } from "./svgLightboxFit";

describe("svgFitSize", () => {
  it("scales a preview-sized diagram up to fill the lightbox", () => {
    expect(svgFitSize(800, 500, 1600, 900)).toEqual({ width: 1440, height: 900 });
  });

  it("does not overflow the available box", () => {
    expect(svgFitSize(2000, 400, 1000, 800)).toEqual({ width: 1000, height: 200 });
  });
});

describe("zoomAboutPoint", () => {
  it("zooms in toward the cursor and resets pan at 1x", () => {
    const zoomed = zoomAboutPoint(1, 0, 0, 100, 40, -100, 0);
    expect(zoomed.scale).toBeGreaterThan(1);
    expect(zoomed.tx).not.toBe(0);
    const back = zoomAboutPoint(zoomed.scale, zoomed.tx, zoomed.ty, 100, 40, 4000, 0);
    expect(back).toEqual({ scale: 1, tx: 0, ty: 0 });
  });
});

describe("svgNativeSize", () => {
  it("prefers viewBox over percentage width attributes", () => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 640 400");
    svg.setAttribute("width", "100%");
    expect(svgNativeSize(svg)).toEqual({ width: 640, height: 400 });
  });
});
