import { describe, expect, it } from "vitest";
import {
  appendCanvasImage,
  BRUSH_WIDTH,
  brushWidthForView,
  buildImageEditHandoff,
  buildRegionDocument,
  containBox,
  displaySize,
  emptyCanvasDoc,
  nextNodeOrigin,
  normalizeRect,
  placeMarkPopover,
  rectIsDrawable,
  regionContentHash,
  regionsUploadTarget,
  simplifyPoints,
} from "@/lib/imageCanvas";

describe("image canvas placement", () => {
  it("keeps one picture inside the stage", () => {
    const wide = containBox(800, 600, 2000, 1000);
    expect(wide.w).toBeLessThanOrEqual(800 - 56);
    expect(wide.h).toBeLessThanOrEqual(600 - 56);
    expect(wide.w / wide.h).toBeCloseTo(2, 2);

    const tall = containBox(500, 400, 800, 1600);
    expect(tall.w).toBeLessThanOrEqual(500 - 56);
    expect(tall.h).toBeLessThanOrEqual(400 - 56);
    expect(tall.h / tall.w).toBeCloseTo(2, 2);
    expect(wide.w).toBeGreaterThan(0);
    expect(tall.h).toBeGreaterThan(0);
  });

  it("places a new image to the right and keeps a repeat", () => {
    const first = appendCanvasImage(emptyCanvasDoc(), "/workspace/generated/a.png", "n1");
    const second = appendCanvasImage(first.doc, "/workspace/generated/b.png", "n2");
    const again = appendCanvasImage(second.doc, "/workspace/generated/a.png", "n3");

    expect(first.id).toBe("n1");
    expect(second.doc.nodes.map((node) => node.path)).toEqual([
      "/workspace/generated/a.png",
      "/workspace/generated/b.png",
    ]);
    expect(second.doc.nodes[1]?.x).toBe(nextNodeOrigin(first.doc.nodes).x);
    expect(again.id).toBe("n1");
    expect(again.doc.nodes).toHaveLength(2);
    expect(again.doc.nodes[1]?.source).toBe("file");
    const generated = appendCanvasImage(emptyCanvasDoc(), "/workspace/generated/a.png", "n4", "generated");
    const repeated = appendCanvasImage(generated.doc, "/workspace/generated/a.png", "n5", "file");
    expect(generated.doc.nodes[0]?.source).toBe("generated");
    expect(repeated.id).toBe("n4");
    expect(repeated.doc.nodes[0]?.source).toBe("generated");
  });

  it("fits the long edge", () => {
    expect(displaySize(1000, 500)).toEqual({ w: 480, h: 240 });
    expect(displaySize(200, 800)).toEqual({ w: 120, h: 480 });
  });
});

describe("image canvas regions", () => {
  it("normalizes a dragged rectangle", () => {
    const rect = normalizeRect(0.8, 0.6, 0.2, 0.1);
    expect(rect.x).toBeCloseTo(0.2);
    expect(rect.y).toBeCloseTo(0.1);
    expect(rect.w).toBeCloseTo(0.6);
    expect(rect.h).toBeCloseTo(0.5);
    expect(rectIsDrawable(0.02, 0.02)).toBe(true);
    expect(rectIsDrawable(0.001, 0.2)).toBe(false);
  });

  it("writes a stable regions document and fence", async () => {
    const marks = [
      {
        id: "m2",
        n: 2,
        kind: "brush" as const,
        points: [
          [0.4, 0.5],
          [0.42, 0.55],
        ] as [number, number][],
        text: "remove the watermark",
      },
      {
        id: "m1",
        n: 1,
        kind: "rect" as const,
        x: 0.12,
        y: 0.2,
        w: 0.3,
        h: 0.18,
        text: "make the title blue",
      },
    ];
    const document = buildRegionDocument("/workspace/generated/demo.png", 2496, 1664, marks);
    expect(document.regions.map((region) => region.id)).toEqual([1, 2]);
    expect(document.regions[0]).toMatchObject({ shape: "rect", x: 0.12, y: 0.2, w: 0.3, h: 0.18 });
    expect(document.regions[1]).toMatchObject({ shape: "brush", width: BRUSH_WIDTH });
    expect(BRUSH_WIDTH).toBe(0.0031);
    expect(brushWidthForView(320, 2)).toBe(0.0023);
    const hash = await regionContentHash(document);
    expect(hash).toMatch(/^[0-9a-f]{8}$/);
    expect(await regionContentHash(document)).toBe(hash);
    const target = regionsUploadTarget("/workspace/generated/demo.png", hash);
    expect(target).toEqual({
      directory: "/workspace/.atlas/image-regions",
      filename: `demo.regions.${hash}.json`,
      path: `/workspace/.atlas/image-regions/demo.regions.${hash}.json`,
    });
    const text = buildImageEditHandoff("Edit the circled regions.", document.source, target.path, marks);
    expect(text.startsWith("Edit the circled regions.")).toBe(true);
    expect(text).toContain("```image-edit:/workspace/generated/demo.png");
    expect(text).toContain("origin: file");
    expect(text).toContain(`regions: ${target.path}`);
    expect(text).toContain("- #1 rect: make the title blue");
    expect(text.indexOf("#1")).toBeLessThan(text.indexOf("#2"));
    expect(text).not.toContain("marked:");
  });

  it("writes a clicked point into the regions document", () => {
    const marks = [
      { id: "m1", n: 1, kind: "point" as const, x: 0.64, y: 0.42, text: "label this node" },
    ];
    const document = buildRegionDocument("/workspace/generated/demo.png", 100, 100, marks);
    expect(document.regions[0]).toEqual({
      id: 1,
      shape: "point",
      x: 0.64,
      y: 0.42,
      instruction: "label this node",
    });
  });

  it("keeps the ends of a long brush stroke", () => {
    const points = Array.from({ length: 600 }, (_, index) => [index / 600, 0.2] as [number, number]);
    const simplified = simplifyPoints(points);
    expect(simplified.length).toBeLessThanOrEqual(512);
    expect(simplified[0]).toEqual([0, 0.2]);
    expect(simplified[simplified.length - 1]?.[0]).toBeCloseTo(599 / 600, 4);
  });

  it("keeps rounded rect bounds within [0, 1] at half-step edges", () => {
    // On an 800px image, 1px/800 = 0.00125 rounds up alongside w = 799/800 = 0.99875.
    const marks = [
      {
        id: "m1",
        n: 1,
        kind: "rect" as const,
        x: 1 / 800,
        y: 0.50005,
        w: 799 / 800,
        h: 0.49995,
        text: "fix edge",
      },
    ];
    const doc = buildRegionDocument("/workspace/generated/demo.png", 800, 600, marks);
    const rect = doc.regions[0];
    expect(rect?.shape).toBe("rect");
    if (rect?.shape === "rect") {
      expect(rect.x + rect.w).toBeLessThanOrEqual(1);
      expect(rect.y + rect.h).toBeLessThanOrEqual(1);
      expect(rect.w).toBeGreaterThan(0);
      expect(rect.h).toBeGreaterThan(0);
    }
  });

  it("places popover without covering rect, brush, or badge across edges", () => {
    const stage = { w: 800, h: 600 };
    const frame = { w: 600, h: 400 };
    const view = { x: 0, y: 0, k: 1 };

    // Mid-canvas rect: should sit cleanly below geoBottom (y=0.2+0.3=0.5 -> stageY=300), not over the rect.
    const mid = placeMarkPopover({
      mark: { id: "m1", n: 1, kind: "rect", x: 0.3, y: 0.2, w: 0.3, h: 0.3, text: "" },
      stage,
      frame,
      view,
    });
    expect(mid.top).toBeGreaterThanOrEqual(300 + 12);

    // Bottom-edge rect with tight bottom margin: cannot fit below (geoBottom=568.8),
    // should flip cleanly above the pin (badgeTop = 468 - 42 = 426).
    const bottom = placeMarkPopover({
      mark: { id: "m2", n: 2, kind: "rect", x: 0.3, y: 0.8, w: 0.3, h: 0.18, text: "" },
      stage,
      frame: { w: 600, h: 560 },
      view,
    });
    expect(bottom.top + 52).toBeLessThanOrEqual(426 - 12);

    // Tall left-side rect: spans vertical space (frame h=560 -> 48..552), should move to the right of geoRight (220).
    const tallLeft = placeMarkPopover({
      mark: { id: "m3", n: 3, kind: "rect", x: 0.05, y: 0.05, w: 0.15, h: 0.9, text: "" },
      stage,
      frame: { w: 600, h: 560 },
      view,
    });
    expect(tallLeft.left).toBeGreaterThanOrEqual(220 + 12);

    // Tall right-side rect: spans vertical space, should move to the left of badgeLeft/geoLeft (geoLeft=550, badgeLeft=532).
    const tallRight = placeMarkPopover({
      mark: { id: "m4", n: 4, kind: "rect", x: 0.75, y: 0.05, w: 0.2, h: 0.9, text: "" },
      stage,
      frame: { w: 600, h: 560 },
      view,
    });
    expect(tallRight.left + tallRight.width).toBeLessThanOrEqual(532 - 12);

    // Brush stroke extending well below its starting point: must clear lowest stroke point (y=0.6 -> stageY=340).
    const brush = placeMarkPopover({
      mark: {
        id: "m5",
        n: 5,
        kind: "brush",
        points: [
          [0.4, 0.2],
          [0.5, 0.6],
          [0.55, 0.45],
        ],
        text: "",
      },
      stage,
      frame,
      view,
    });
    expect(brush.top).toBeGreaterThanOrEqual(340 + 12);

    // Narrow stage (440x420): adaptive side width (>= 200px) avoids falling back on top of tall mark.
    const narrow = placeMarkPopover({
      mark: { id: "m6", n: 6, kind: "rect", x: 0.05, y: 0.05, w: 0.2, h: 0.9, text: "" },
      stage: { w: 440, h: 420 },
      frame: { w: 380, h: 380 },
      view,
    });
    // frame x = 30..410 -> geoRight = 30 + 0.25*380 = 125; right gap = 125 + 14 = 139, width = 289.
    expect(narrow.left).toBeGreaterThanOrEqual(125 + 14);
    expect(narrow.left + narrow.width).toBeLessThanOrEqual(440 - 12);
  });
});
