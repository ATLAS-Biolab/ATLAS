import { describe, expect, it } from "vitest";
import mermaid from "mermaid";
import { repairMermaidSource } from "@/composables/repairMermaidSource";

mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "base" });

describe("repairMermaidSource", () => {
  it("closes missing ] after a quoted node label", () => {
    const bad = `flowchart TD
    A["慢性肝损伤因子"] --> B["肝细胞损伤/死亡"]
    B --> C["Kupffer细胞活化<br>(炎症信号)"
    C --> D["肝星状细胞活化<br>(HSC, key driver)"]`;
    const fixed = repairMermaidSource(bad);
    expect(fixed).toContain('B --> C["Kupffer细胞活化<br>(炎症信号)"]');
    expect(fixed).toContain('C --> D["肝星状细胞活化<br>(HSC, key driver)"]');
  });

  it("is idempotent on valid diagrams", () => {
    const good = `flowchart TD
    A["P-loop (10-17)"] --> B["下游"]
    subgraph s2 ["S-II口袋"]
      B --> C["终点"]
    end`;
    expect(repairMermaidSource(good)).toBe(good.trim());
  });

  it("normalizes curly quotes used as label delimiters", () => {
    expect(repairMermaidSource('flowchart TD\nA[“甲”] --> B["乙"]')).toContain('A["甲"]');
  });

  it("strips decorative curly quotes inside ASCII-quoted labels", () => {
    const bad = `flowchart LR
    subgraph S1["“算” - 计算设计"]
        A1["Hermite® 药物计算平台"]
    end
    BASE["Uni-Family"] --> S1`;
    const fixed = repairMermaidSource(bad);
    expect(fixed).toContain('subgraph S1["算 - 计算设计"]');
    expect(fixed).not.toContain('""');
    expect(fixed).not.toContain("“");
    expect(fixed).not.toContain("”");
  });

  it("rewrites bare -> to --> without touching ->>", () => {
    const fixed = repairMermaidSource("flowchart TD\nA -> B\nC ->> D");
    expect(fixed).toContain("A --> B");
    expect(fixed).toContain("C ->> D");
  });

  it("does not corrupt dotted arrows -.-> into -.-->", async () => {
    const good = `flowchart TD
    A["x"] -.->|"结构/口袋"| B["y"]
    B -.->|"SAR 迭代"| B`;
    const fixed = repairMermaidSource(good);
    expect(fixed).toContain('A["x"] -.->|"结构/口袋"| B["y"]');
    expect(fixed).toContain('B -.->|"SAR 迭代"| B');
    expect(fixed).not.toContain("-.-->");
    await expect(mermaid.parse(fixed)).resolves.toBeTruthy();
  });
});
