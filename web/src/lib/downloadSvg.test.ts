import { describe, expect, it, vi } from "vitest";
import { downloadSvgAsPng, safeDownloadName, serializeSvgForPng } from "./downloadSvg";

describe("safeDownloadName", () => {
  it("keeps cjk and strips punctuation", () => {
    expect(safeDownloadName("研发投入趋势", "chart", "png")).toBe("研发投入趋势.png");
    expect(safeDownloadName("a/b:c", "chart", "png")).toBe("a_b_c.png");
  });
});

describe("serializeSvgForPng", () => {
  it("adds xmlns and explicit pixel size from the live element", () => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 120 80");
    Object.defineProperty(svg, "getBoundingClientRect", {
      value: () => ({ width: 120, height: 80, top: 0, left: 0, right: 120, bottom: 80 }),
    });
    const xml = serializeSvgForPng(svg);
    expect(xml).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(xml).toContain('width="120"');
    expect(xml).toContain('height="80"');
  });
});

describe("downloadSvgAsPng", () => {
  it("rasterizes a live svg and triggers a png download", async () => {
    const clicks: string[] = [];
    class FakeImage {
      naturalWidth = 100;
      naturalHeight = 50;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_value: string) {
        queueMicrotask(() => this.onload?.());
      }
    }
    vi.stubGlobal("Image", FakeImage);

    const toBlob = vi.fn((cb: (b: Blob | null) => void) => {
      cb(new Blob(["png"], { type: "image/png" }));
    });
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      fillStyle: "",
      fillRect: vi.fn(),
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(toBlob as never);

    const appendChild = vi.spyOn(document.body, "appendChild");
    appendChild.mockImplementation((node: Node) => {
      const el = node as HTMLAnchorElement;
      if (el.tagName === "A") {
        clicks.push(el.download);
        el.remove = vi.fn();
      }
      return node;
    });

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 100 50");
    Object.defineProperty(svg, "getBoundingClientRect", {
      value: () => ({ width: 100, height: 50, top: 0, left: 0, right: 100, bottom: 50 }),
    });

    await downloadSvgAsPng(svg, "mermaid-diagram-1.svg");

    expect(clicks).toEqual(["mermaid-diagram-1.png"]);
    expect(toBlob).toHaveBeenCalled();

    appendChild.mockRestore();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });
});
