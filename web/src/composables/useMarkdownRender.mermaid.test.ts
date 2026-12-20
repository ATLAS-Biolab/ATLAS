import { afterEach, describe, expect, it, vi } from "vitest";
import mermaid from "mermaid";
import { renderMermaidIn } from "./useMarkdownRender";
import { repairMermaidSource } from "./repairMermaidSource";

function mountDiagrams(sources: string[]): HTMLElement {
  const root = document.createElement("div");
  for (const source of sources) {
    const pre = document.createElement("pre");
    pre.className = "mermaid";
    pre.textContent = repairMermaidSource(source);
    root.appendChild(pre);
  }
  document.body.appendChild(root);
  return root;
}

describe("renderMermaidIn", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders each root with a unique mermaid id so graphs cannot collide", async () => {
    const ids: string[] = [];
    vi.spyOn(mermaid, "render").mockImplementation(async (id: string, text: string) => {
      ids.push(id);
      const label = text.includes("虚拟筛选") ? "虚拟筛选" : "疾病/表型";
      return {
        svg: `<svg id="${id}"><text>${label}</text></svg>`,
        diagramType: "flowchart",
        width: 200,
        height: 100,
        warnings: [],
        bindFunctions: () => undefined,
      };
    });

    const fig2 = `flowchart TD
    A["疾病/表型"] --> B["人类遗传学"]`;
    const fig3 = `flowchart TD
    A["虚拟筛选"] --> B["命中确认"]`;
    const a = mountDiagrams([fig2]);
    const b = mountDiagrams([fig3]);
    await Promise.all([renderMermaidIn(a), renderMermaidIn(b)]);

    expect(ids).toHaveLength(2);
    expect(ids[0]).not.toBe(ids[1]);
    expect(a.querySelector("svg")?.id).toBe(ids[0]);
    expect(b.querySelector("svg")?.id).toBe(ids[1]);
    expect(a.innerHTML).toContain("疾病/表型");
    expect(a.innerHTML).not.toContain("虚拟筛选");
    expect(b.innerHTML).toContain("虚拟筛选");
    expect(b.innerHTML).not.toContain("疾病/表型");
    a.remove();
    b.remove();
  });

  it("does not leave mermaid's error diagram on document.body", async () => {
    const root = mountDiagrams(["this is not a diagram {{{"]);
    await renderMermaidIn(root);

    expect(document.body.textContent).not.toContain("Syntax error in text");
    expect(document.querySelector("[id^='datlas-mmd-']")).toBeNull();
    expect(document.querySelector("[id^='iatlas-mmd-']")).toBeNull();
    expect(root.querySelector("pre.mermaid")?.getAttribute("data-processed")).not.toBe("true");
    root.remove();
  });
});
