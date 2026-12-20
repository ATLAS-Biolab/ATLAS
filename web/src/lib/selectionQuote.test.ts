import { describe, expect, it } from "vitest";
import {
  appendQuoteToDraft,
  composeQuotedContent,
  fileQuoteChipText,
  fenceLangForPath,
  formatSelectionQuote,
  inlineQuoteParts,
  normalizeQuoteExcerpt,
  parseFileQuoteFences,
  quoteButtonPosition,
  splitFileQuoteFences,
} from "./selectionQuote";

describe("formatSelectionQuote", () => {
  it("marks a document excerpt with lang:/workspace path", () => {
    expect(
      formatSelectionQuote("视角：平台通用能力建设", {
        kind: "file",
        path: "/workspace/docs/note.md",
      }),
    ).toBe("```markdown:/workspace/docs/note.md\n视角：平台通用能力建设\n```");
  });

  it("quotes pdf and office excerpts as text fences", () => {
    expect(
      formatSelectionQuote("摘要：TIMP1", {
        kind: "file",
        path: "/workspace/report.pdf",
      }),
    ).toBe("```text:/workspace/report.pdf\n摘要：TIMP1\n```");
  });

  it("rewrites host paths to /workspace", () => {
    const text = formatSelectionQuote("hello", {
      kind: "file",
      path: "docs/note.md",
    });
    expect(text.startsWith("```markdown:/workspace/docs/note.md\n")).toBe(true);
  });

  it("wraps an agent reply quote so the composer can show a chip", () => {
    expect(
      formatSelectionQuote("  已替换 HTML 和 JSON 图标。  ", { kind: "message" }),
    ).toBe("```quote:atlas-message\n已替换 HTML 和 JSON 图标。\n```");
  });

  it("lengthens the fence when the excerpt contains backticks", () => {
    const body = "use ```markdown inside";
    const quote = formatSelectionQuote(body, { kind: "file", path: "/workspace/a.md" });
    expect(quote.startsWith("````markdown:/workspace/a.md\n")).toBe(true);
    expect(quote.endsWith("\n````")).toBe(true);
  });
});

describe("quote helpers", () => {
  it("maps code files to fence languages", () => {
    expect(fenceLangForPath("/workspace/a.py")).toBe("python");
    expect(fenceLangForPath("/workspace/a.txt")).toBe("text");
    expect(fenceLangForPath("/workspace/report.pdf")).toBe("text");
    expect(fenceLangForPath("/workspace/notes.docx")).toBe("text");
    expect(fenceLangForPath("/workspace/deck.pptx")).toBe("text");
  });

  it("appends a quote below an existing draft", () => {
    expect(appendQuoteToDraft("请解释", "已替换图标")).toBe("请解释\n\n已替换图标");
    expect(appendQuoteToDraft("  ", "已替换图标")).toBe("已替换图标");
  });

  it("lifts file fences out of display text", () => {
    expect(
      parseFileQuoteFences(
        "```markdown:/workspace/docs/note.md\n视角：平台通用能力建设\n```\n\n这段什么意思",
      ),
    ).toEqual({
      quotes: [{ path: "/workspace/docs/note.md", excerpt: "视角：平台通用能力建设" }],
      rest: "这段什么意思",
    });
  });

  it("leaves ordinary code fences in the rest", () => {
    const raw = "```python\nprint(1)\n```";
    expect(parseFileQuoteFences(raw)).toEqual({ quotes: [], rest: raw });
  });

  it("keeps longer ticks when the excerpt contains backticks", () => {
    const quote = formatSelectionQuote("use ```markdown inside", {
      kind: "file",
      path: "/workspace/a.md",
    });
    expect(parseFileQuoteFences(`${quote}\n\n请解释`)).toEqual({
      quotes: [{ path: "/workspace/a.md", excerpt: "use ```markdown inside" }],
      rest: "请解释",
    });
  });

  it("shows an image-edit fence as a quote and sends it back as image-edit", () => {
    const excerpt = [
      "source: /workspace/generated/demo.png",
      "regions: /workspace/generated/demo.regions.abcd1234.json",
      "- #1 rect: make the title blue",
    ].join("\n");
    const raw = ["请按圈选修改这张图。", "", "```image-edit:/workspace/generated/demo.png", excerpt, "```"].join(
      "\n",
    );
    expect(parseFileQuoteFences(raw)).toEqual({
      quotes: [{ path: "/workspace/generated/demo.png", excerpt, fenceLang: "image-edit" }],
      rest: "请按圈选修改这张图。",
    });
    const wire = formatSelectionQuote(excerpt, {
      kind: "file",
      path: "/workspace/generated/demo.png",
      fenceLang: "image-edit",
    });
    expect(wire.startsWith("```image-edit:/workspace/generated/demo.png\n")).toBe(true);
    expect(wire).not.toContain("```text:");
    expect(wire).not.toContain("```markdown:");
  });

  it("keeps quote order when fences sit between typed words", () => {
    const raw =
      "请看\n```markdown:/workspace/docs/note.md\n视角：平台\n```\n这段什么意思";
    expect(inlineQuoteParts(splitFileQuoteFences(raw))).toEqual([
      { type: "text", text: "请看" },
      { type: "quote", quote: { path: "/workspace/docs/note.md", excerpt: "视角：平台" } },
      { type: "text", text: "这段什么意思" },
    ]);
  });

  it("falls back to fences ahead of the draft when the editor is gone", () => {
    expect(
      composeQuotedContent("这段什么意思", [
        { path: "/workspace/docs/note.md", excerpt: "视角：平台" },
      ]),
    ).toBe("```markdown:/workspace/docs/note.md\n视角：平台\n```\n\n这段什么意思");
  });

  it("lifts a reply quote into a chip payload and keeps the typed question", () => {
    expect(
      parseFileQuoteFences(
        "```quote:atlas-message\n结构与化学：2025 年 cryo-EM\n```\n\n这段什么意思",
      ),
    ).toEqual({
      quotes: [{ path: "atlas-message", excerpt: "结构与化学：2025 年 cryo-EM" }],
      rest: "这段什么意思",
    });
  });

  it("shows only a short snippet for a reply quote", () => {
    expect(
      fileQuoteChipText(
        "atlas-message",
        "结构与化学：2025 年 cryo-EM 结构（PDB 9J0B，UDPG 结合）",
      ),
    ).toBe("结构与化学：2025 年 cry…");
  });

  it("shows filename plus a short excerpt in the composer token", () => {
    expect(
      fileQuoteChipText(
        "/workspace/timp1/TIMP1_target_report.md",
        "靶点：TIMP1（组织金属蛋白酶抑制因子-1）",
      ),
    ).toBe("TIMP1_target_report.md 靶点：TIMP1（组织金属蛋白酶…");
  });

  it("trims and caps long excerpts", () => {
    expect(normalizeQuoteExcerpt("  a  ")).toBe("a");
    const long = "x".repeat(9000);
    expect(normalizeQuoteExcerpt(long).endsWith("…")).toBe(true);
    expect(normalizeQuoteExcerpt(long).length).toBeLessThan(long.length);
  });

  it("places the button above the selection when there is room", () => {
    expect(
      quoteButtonPosition(
        { top: 80, left: 40, right: 200, bottom: 100, width: 160 },
        { width: 800, height: 600 },
        { width: 72, height: 32 },
      ),
    ).toEqual({ top: 40, left: 84 });
  });
});
