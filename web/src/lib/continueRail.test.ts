import { describe, expect, it } from "vitest";
import {
  asContinueRail,
  extractContinueRail,
  parseContinueRail,
  stripContinueRail,
} from "./continueRail";

const BLOCK = `--- CONTINUE ---
1. 用 Foldseek 搜索与该预测结构最相似的已知 PDB 结构
2. 画出这次 AlphaFold 结果的逐残基 pLDDT 曲线
--- END ---`;

const ITEMS = [
  "用 Foldseek 搜索与该预测结构最相似的已知 PDB 结构",
  "画出这次 AlphaFold 结果的逐残基 pLDDT 曲线",
];

describe("extractContinueRail", () => {
  it("strips a continue block", () => {
    const parsed = extractContinueRail(`结构已算完。\n\n${BLOCK}`);
    expect(parsed.visible).toBe("结构已算完。");
    expect(parsed.rail).toEqual({ kind: "continue", items: ITEMS });
  });

  it("reads the kind from the CHOOSE marker", () => {
    const parsed = extractContinueRail(`先定路线。

--- CHOOSE ---
1. 对刚才的 top-10 提交对接
2. 先补 ADMET 过滤
--- END ---`);
    expect(parsed.visible).toBe("先定路线。");
    expect(parsed.rail?.kind).toBe("choose");
    expect(parsed.rail?.items).toHaveLength(2);
  });

  it("tolerates bullets, case and end-marker variants", () => {
    const parsed = extractContinueRail(`正文

--- continue ---
- 第一条
- 第二条
--- END CONTINUE ---`);
    expect(parsed.visible).toBe("正文");
    expect(parsed.rail?.items).toEqual(["第一条", "第二条"]);
  });

  it("tolerates split-line opening markers emitted by models", () => {
    for (const [opener, kind] of [
      ["---\nCONTINUE", "continue"],
      ["---\nCONTINUE ---", "continue"],
      ["---\nCHOOSE", "choose"],
      ["---\nCHOOSE ---", "choose"],
    ] as const) {
      const parsed = extractContinueRail(`结论正文。\n\n${opener}\n1. 下一步一\n2. 下一步二\n--- END ---`);
      expect(parsed.visible).toBe("结论正文。");
      expect(parsed.rail).toEqual({ kind, items: ["下一步一", "下一步二"] });
    }
  });

  it("removes every block and keeps the last one as the rail", () => {
    const parsed = extractContinueRail(`示例

--- CONTINUE ---
1. 旧的
--- END ---

真正的回答。

--- CHOOSE ---
1. 新的选项
--- END ---`);
    expect(parsed.visible).toBe("示例\n\n真正的回答。");
    expect(parsed.rail?.kind).toBe("choose");
    expect(parsed.rail?.items).toEqual(["新的选项"]);
  });

  it("caps at four items", () => {
    const parsed = extractContinueRail(`--- CONTINUE ---
1. a
2. b
3. c
4. d
5. e
--- END ---`);
    expect(parsed.rail?.items).toEqual(["a", "b", "c", "d"]);
  });

  it("keeps text after the end marker visible", () => {
    const parsed = extractContinueRail(`正文\n\n${BLOCK}\n\n补充一句。`);
    expect(parsed.visible).toBe("正文\n\n补充一句。");
    expect(parsed.rail?.items).toEqual(ITEMS);
  });
});

describe("blocks that fail to parse are hidden, not rendered", () => {
  it("hides an unclosed block", () => {
    expect(extractContinueRail("正文\n\n--- CONTINUE ---\n1. 还没写完")).toEqual({
      visible: "正文",
      rail: null,
    });
  });

  it("hides a streamed marker with no item yet", () => {
    expect(extractContinueRail("正文\n\n--- CONTINUE ---")).toEqual({
      visible: "正文",
      rail: null,
    });
  });

  it("hides a closed block with no list items", () => {
    expect(extractContinueRail("正文\n\n--- CONTINUE ---\n这不是列表。\n--- END ---")).toEqual({
      visible: "正文",
      rail: null,
    });
  });

  it("leaves plain text and horizontal rules untouched", () => {
    expect(extractContinueRail("")).toEqual({ visible: "", rail: null });
    expect(stripContinueRail("普通回答")).toBe("普通回答");
    expect(stripContinueRail("---\n分隔线\n---")).toBe("---\n分隔线\n---");
    expect(parseContinueRail("---\n分隔线\n---")).toBeNull();
  });

  it("recovers a bare rule + list closed by --- END ---", () => {
    const parsed = extractContinueRail(
      "结论正文。\n\n---\n1. 画出相互作用示意\n2. 对比同类分子活性谱\n--- END ---",
    );
    expect(parsed.visible).toBe("结论正文。");
    expect(parsed.rail).toEqual({
      kind: "continue",
      items: ["画出相互作用示意", "对比同类分子活性谱"],
    });
  });

  it("strips orphan --- END --- markers without deleting prose", () => {
    expect(extractContinueRail("第一段。\n\n---\n这是正常正文，不是列表。\n--- END ---")).toEqual({
      visible: "第一段。\n\n---\n这是正常正文，不是列表。",
      rail: null,
    });
    expect(extractContinueRail("正常回答。\n\n--- END ---")).toEqual({
      visible: "正常回答。",
      rail: null,
    });
  });
});

describe("asContinueRail", () => {
  it("accepts a projected payload", () => {
    expect(asContinueRail({ kind: "choose", items: ["a", "b"] })).toEqual({
      kind: "choose",
      items: ["a", "b"],
    });
    expect(asContinueRail({ kind: "continue", items: ["a"] })?.kind).toBe("continue");
  });

  it("rejects empty or malformed payloads", () => {
    expect(asContinueRail(null)).toBeNull();
    expect(asContinueRail({ kind: "continue", items: [] })).toBeNull();
    expect(asContinueRail({ kind: "continue" })).toBeNull();
  });
});

describe("stripContinueRail", () => {
  it("is idempotent", () => {
    expect(stripContinueRail(`ok\n\n${BLOCK}`)).toBe("ok");
    expect(stripContinueRail("ok")).toBe("ok");
  });
});
