import { afterEach, describe, expect, it } from "vitest";
import { readQuoteSelection, resolveQuoteSource, iframeQuoteBarState } from "./useSelectionQuote";
import type { QuoteSource } from "@/lib/selectionQuote";

afterEach(() => {
  window.getSelection()?.removeAllRanges();
  document.body.replaceChildren();
});

function resolveAgent(el: Element): QuoteSource | null {
  if (el.closest(".msg-block--user")) return null;
  if (el.closest(".msg-block--agent")) return { kind: "message" };
  return null;
}

describe("readQuoteSelection", () => {
  it("reads agent reply text and ignores user bubbles", () => {
    const root = document.createElement("div");
    root.innerHTML =
      `<div class="msg-block--user">user says hi</div>` +
      `<div class="msg-block--agent">agent original words</div>`;
    document.body.appendChild(root);
    const text = root.querySelector(".msg-block--agent")?.firstChild as Text;
    const range = document.createRange();
    range.setStart(text, 0);
    range.setEnd(text, text.length);
    range.getBoundingClientRect = () =>
      ({
        top: 80,
        left: 40,
        right: 200,
        bottom: 100,
        width: 160,
        height: 20,
        x: 40,
        y: 80,
        toJSON: () => ({}),
      }) as DOMRect;
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);

    const quoted = readQuoteSelection(root, resolveAgent);
    expect(quoted?.text).toBe("agent original words");
    expect(quoted?.source).toEqual({ kind: "message" });

    const user = root.querySelector(".msg-block--user")?.firstChild as Text;
    const userRange = document.createRange();
    userRange.setStart(user, 0);
    userRange.setEnd(user, 4);
    userRange.getBoundingClientRect = range.getBoundingClientRect;
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(userRange);
    expect(readQuoteSelection(root, resolveAgent)).toBeNull();
  });

  it("skips composer textareas", () => {
    const textarea = document.createElement("textarea");
    expect(resolveQuoteSource(textarea, resolveAgent)).toBeNull();
  });

  it("skips the contenteditable composer", () => {
    const editor = document.createElement("div");
    editor.setAttribute("contenteditable", "true");
    expect(resolveQuoteSource(editor, resolveAgent)).toBeNull();
  });

  it("maps iframe selection rects into viewport quote-bar coordinates", () => {
    const quoted = iframeQuoteBarState(
      "摘要：TIMP1",
      { top: 40, left: 20, right: 180, bottom: 60, width: 160, height: 20 },
      { top: 100, left: 50 },
      { kind: "file", path: "/workspace/notes.html" },
      { width: 800, height: 600 },
    );
    expect(quoted?.text).toBe("摘要：TIMP1");
    expect(quoted?.source).toEqual({ kind: "file", path: "/workspace/notes.html" });
    expect(quoted?.top).toBe(100 + 40 - 28 - 8);
    expect(quoted?.left).toBe(50 + 20 + 160 / 2 - 88 / 2);
  });
});
