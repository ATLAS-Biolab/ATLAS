import { describe, expect, it } from "vitest";
import { createChipHost, composeQuotedContentFromEditor } from "./composerInlineEditor";
import { applyDraftUpdates, readDraftSnapshot } from "./draftEditor";

describe("protected Composer draft edits", () => {
  it("keeps a chip used as a slash argument instead of consuming its placeholder", () => {
    const root = document.createElement("div");
    const chip = createChipHost("mention", "m1");
    root.append("/skill ", chip, " 分析数据");
    const mention = { kind: "resource" as const, id: "m1", label: "analysis" };
    const snapshot = readDraftSnapshot(root, () => mention, () => undefined, {});
    expect(snapshot.hosts.size).toBe(1);
    applyDraftUpdates(snapshot, snapshot.parts.filter((p) => p.type === "text")
      .map((p) => ({ id: p.id, text: p.text! })));
    expect(root.contains(chip)).toBe(true);
    expect(root.textContent).toBe("/skill  分析数据");
  });

  it("preserves live chips, quote content and send serialization through apply and undo", () => {
    const root = document.createElement("div");
    const mention = createChipHost("mention", "skill");
    mention.textContent = "@analysis";
    const quote = createChipHost("quote", "q1");
    quote.textContent = "notes.md";
    root.append("使用 ", mention, " 查看 ", quote, " 并分析");
    const detail = { kind: "resource" as const, id: "skill", label: "analysis", intent: "cite" as const };
    const excerpt = { path: "/workspace/notes.md", excerpt: "不得修改原始数据" };
    const snapshot = readDraftSnapshot(root, (host) => host === mention ? detail : undefined,
      (host) => host === quote ? excerpt : undefined, { attachment: "image1" });
    const updates = snapshot.parts.filter((p) => p.type === "text")
      .map((p, i) => ({ id: p.id, text: ["使用 ", " 分析以下材料 ", "，输出报告。"][i] }));
    expect(applyDraftUpdates(snapshot, updates)).toBe(true);
    expect(root.querySelectorAll("[data-chip-kind]")[0]).toBe(mention);
    expect(root.querySelectorAll("[data-chip-kind]")[1]).toBe(quote);
    const wire = composeQuotedContentFromEditor(root, () => excerpt, () => detail.label);
    expect(wire).toContain("使用 @analysis 分析以下材料");
    expect(wire).toContain("不得修改原始数据");
    expect(applyDraftUpdates(snapshot, snapshot.parts.filter((p) => p.type === "text")
      .map((p) => ({ id: p.id, text: p.text! })))).toBe(true);
    expect(root.textContent).toBe("使用 @analysis 查看 notes.md 并分析");
  });

  it("rejects missing, reordered and forged parts without touching the editor", () => {
    const root = document.createElement("div"); root.textContent = "original";
    const snapshot = readDraftSnapshot(root, () => undefined, () => undefined, {});
    expect(applyDraftUpdates(snapshot, [{ id: "anchor0", text: "changed" }])).toBe(false);
    expect(root.textContent).toBe("original");
  });

  it("protects slash command arguments and inserts model text as text rather than HTML", () => {
    const root = document.createElement("div"); root.textContent = "/skill analysis 帮我分析";
    const snapshot = readDraftSnapshot(root, () => undefined, () => undefined, {});
    expect(snapshot.parts[0].label).toBe("/skill analysis ");
    applyDraftUpdates(snapshot, [{ id: "text0", text: '<img src=x onerror="alert(1)">' }]);
    expect(root.querySelector("img")).toBeNull();
    expect(root.textContent?.startsWith("/skill analysis ")).toBe(true);
  });

  it("reads and serializes a draft when crypto.randomUUID is missing", () => {
    const cryptoObj = globalThis.crypto;
    const original = cryptoObj.randomUUID?.bind(cryptoObj);
    Object.defineProperty(cryptoObj, "randomUUID", { configurable: true, value: undefined });
    try {
      const root = document.createElement("div");
      const mention = createChipHost("mention", "skill");
      mention.textContent = "@analysis";
      root.append("使用 ", mention, " 分析");
      const snapshot = readDraftSnapshot(
        root,
        () => ({ kind: "resource", id: "skill", label: "analysis" }),
        () => undefined,
        {},
      );
      expect(snapshot.parts.map((part) => part.text ?? part.label).join("")).toContain("使用 ");
      const wire = composeQuotedContentFromEditor(root, () => undefined, () => "analysis");
      expect(wire).toContain("使用 @analysis 分析");
    } finally {
      Object.defineProperty(cryptoObj, "randomUUID", { configurable: true, value: original });
    }
  });
});
