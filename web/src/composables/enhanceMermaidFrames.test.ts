import { describe, expect, it } from "vitest";
import { enhanceMermaidFrames, mermaidSvgFromTarget } from "./enhanceMermaidFrames";

describe("enhanceMermaidFrames", () => {
  it("wraps rendered mermaid svgs with zoom/download chrome", () => {
    const root = document.createElement("div");
    root.innerHTML =
      `<pre class="mermaid"><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg></pre>` +
      `<pre class="mermaid">flowchart TD; A-->B</pre>`;

    const count = enhanceMermaidFrames(root);
    expect(count).toBe(1);
    expect(root.querySelectorAll(".mermaid-frame").length).toBe(1);
    expect(root.querySelector('[data-mermaid-action="zoom"]')).not.toBeNull();
    expect(root.querySelector('[data-mermaid-action="download"]')).not.toBeNull();
    expect(root.querySelector("pre.mermaid")?.classList.contains("mermaid-zoomable")).toBe(true);

    // Idempotent.
    expect(enhanceMermaidFrames(root)).toBe(1);
    expect(root.querySelectorAll(".mermaid-frame").length).toBe(1);
  });

  it("resolves svg payload from action target", () => {
    const root = document.createElement("div");
    root.innerHTML =
      `<div class="mermaid-frame" data-mermaid-index="2">` +
      `<pre class="mermaid mermaid-zoomable">` +
      `<svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>` +
      `</pre>` +
      `<button type="button" data-mermaid-action="zoom">zoom</button>` +
      `</div>`;
    const btn = root.querySelector("button")!;
    const hit = mermaidSvgFromTarget(btn);
    expect(hit?.index).toBe("2");
    expect(hit?.svg).toBeInstanceOf(SVGSVGElement);
    expect(hit?.svgHtml).toContain("<circle");
  });
});
