import { describe, expect, it } from "vitest";
import {
  composerEditorEmpty,
  composeQuotedContentFromEditor,
  createChipHost,
  insertNodeAtCaret,
  readComposerPlainText,
  readLiveComposerRefs,
} from "./composerInlineEditor";

describe("composerInlineEditor", () => {
  it("calculates mention offsets after quote expansion and ignores literal @ labels", () => {
    const root = document.createElement("div");
    const quote = createChipHost("quote", "q1");
    const mention = createChipHost("mention", "m1");
    root.append("文字里的 @data.csv ", quote, " 再看 ", mention);
    let range = { start: -1, end: -1 };
    const content = composeQuotedContentFromEditor(root,
      () => ({ path: "/workspace/note.md", excerpt: "😀 原文" }),
      () => "data.csv", (_host, start, end) => { range = { start, end }; });
    expect(content.slice(range.start, range.end)).toBe("@data.csv");
    expect(range.start).toBe(content.lastIndexOf("@data.csv"));
  });

  it("reads typed text and skips chip hosts", () => {
    const root = document.createElement("div");
    root.append("请看");
    const chip = createChipHost("mention", "m1");
    chip.textContent = "@notes.md";
    root.append(chip);
    root.append(" 这段");
    expect(readComposerPlainText(root)).toBe("请看 这段");
    expect(composerEditorEmpty(root)).toBe(false);
  });

  it("treats an editor with only chips as non-empty", () => {
    const root = document.createElement("div");
    root.append(createChipHost("quote", "q1"));
    expect(readComposerPlainText(root)).toBe("");
    expect(composerEditorEmpty(root)).toBe(false);
  });

  it("treats a blank editor as empty", () => {
    const root = document.createElement("div");
    expect(composerEditorEmpty(root)).toBe(true);
  });

  it("creates an atomic inline chip host", () => {
    const host = createChipHost("quote", "q2");
    expect(host.contentEditable).toBe("false");
    expect(host.className).toBe("composer-chip-host");
    expect(host.getAttribute("data-chip-kind")).toBe("quote");
  });

  it("inserts a chip at the current caret without wrapping to a new line", () => {
    const root = document.createElement("div");
    document.body.append(root);
    root.contentEditable = "true";
    root.append("你好世界");
    root.focus();
    const sel = window.getSelection();
    const text = root.firstChild as Text;
    const range = document.createRange();
    range.setStart(text, 2);
    range.collapse(true);
    sel?.removeAllRanges();
    sel?.addRange(range);

    const chip = createChipHost("quote", "mid");
    chip.textContent = "note.md 摘录";
    insertNodeAtCaret(root, chip);

    expect(root.textContent).toContain("你好");
    expect(root.textContent).toContain("世界");
    expect(root.querySelector("[data-chip-kind='quote']")).toBe(chip);
    expect(readComposerPlainText(root).replace(/\s+/g, "")).toBe("你好世界");
    root.remove();
  });

  it("writes the file-quote fence where the chip sits", () => {
    const root = document.createElement("div");
    root.append("请看");
    const host = createChipHost("quote", "q1");
    root.append(host);
    root.append("这段");
    const wire = composeQuotedContentFromEditor(root, () => ({
      path: "/workspace/docs/note.md",
      excerpt: "视角：平台",
    }));
    expect(wire.startsWith("请看")).toBe(true);
    expect(wire.endsWith("这段")).toBe(true);
    expect(wire).toContain("```markdown:/workspace/docs/note.md\n视角：平台\n```");
    expect(wire.indexOf("请看")).toBeLessThan(wire.indexOf("```"));
    expect(wire.indexOf("```")).toBeLessThan(wire.indexOf("这段"));
  });

  it("keeps an image-edit chip from being rewritten as a file-language fence", () => {
    const root = document.createElement("div");
    root.append("请按圈选修改这张图。");
    root.append(createChipHost("quote", "q1"));
    const wire = composeQuotedContentFromEditor(root, () => ({
      path: "/workspace/generated/demo.png",
      excerpt: "source: /workspace/generated/demo.png\n- #1 point: label this node",
      fenceLang: "image-edit",
    }));
    expect(wire).toContain("```image-edit:/workspace/generated/demo.png\n");
    expect(wire).not.toContain("```text:");
    expect(wire).not.toContain("```markdown:");
  });

  it("forgets mention and quote chips once they leave the editor", () => {
    const root = document.createElement("div");
    const mention = createChipHost("mention", "skill_visualizer");
    const quote = createChipHost("quote", "q1");
    root.append(mention, " 只能用这个", quote);
    expect([...readLiveComposerRefs(root).mentionIds]).toEqual(["skill_visualizer"]);
    expect(readLiveComposerRefs(root).quoteHosts).toEqual([quote]);

    mention.remove();
    quote.remove();
    root.textContent = "111";

    const live = readLiveComposerRefs(root);
    expect([...live.mentionIds]).toEqual([]);
    expect(live.quoteHosts).toEqual([]);
  });

  it("writes @label where the mention chip sits", () => {
    const root = document.createElement("div");
    root.append("只能用 ");
    const host = createChipHost("mention", "skill_visualizer");
    host.textContent = "@visualizer-design-guide";
    root.append(host);
    root.append(" 这个skills");
    const wire = composeQuotedContentFromEditor(
      root,
      () => undefined,
      (node) => (node.dataset.chipId === "skill_visualizer" ? "visualizer-design-guide" : undefined),
    );
    expect(wire).toBe("只能用 @visualizer-design-guide 这个skills");
  });
});
