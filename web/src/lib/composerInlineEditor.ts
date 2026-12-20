import { formatSelectionQuote, isMessageQuote, type FileQuote } from "@/lib/selectionQuote";
import { randomUuid } from "@/utils/id";

export const COMPOSER_CHIP_ATTR = "data-chip-kind";

export function isChipHost(node: Node | null): node is HTMLElement {
  return node instanceof HTMLElement && Boolean(node.getAttribute(COMPOSER_CHIP_ATTR));
}

function visibleText(el: HTMLElement): string {
  const raw = (el.innerText ?? el.textContent ?? "").replace(/\u00a0/g, " ");
  return raw.replace(/\n$/, "");
}

export function readComposerPlainText(root: HTMLElement): string {
  if (root.childElementCount === 0) {
    return (root.textContent ?? "").replace(/\u00a0/g, " ").replace(/\n$/, "");
  }
  const clone = root.cloneNode(true) as HTMLElement;
  clone.querySelectorAll(`[${COMPOSER_CHIP_ATTR}]`).forEach((node) => {
    node.replaceWith("");
  });
  return visibleText(clone);
}

/**
 * Wire text with chips expanded where they sit.
 * Quote chips become fences; mention chips become `@label`.
 */
export function composeQuotedContentFromEditor(
  root: HTMLElement,
  quoteOf: (host: HTMLElement) => FileQuote | undefined,
  mentionLabel?: (host: HTMLElement) => string | undefined,
  mentionRange?: (host: HTMLElement, start: number, end: number) => void,
): string {
  const prefix = `%%ATLAS_${randomUuid().replaceAll("-", "")}_`;
  const originals = Array.from(root.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`));
  const values: Array<{ text: string; host?: HTMLElement }> = [];
  const clone = root.cloneNode(true) as HTMLElement;
  clone.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`).forEach((node, index) => {
    const host = originals[index];
    let text = "";
    let mention = false;
    if (host.getAttribute(COMPOSER_CHIP_ATTR) === "quote") {
      const quote = quoteOf(host);
      if (quote) text = `\n${formatSelectionQuote(quote.excerpt,
        isMessageQuote(quote)
          ? { kind: "message" }
          : { kind: "file", path: quote.path, fenceLang: quote.fenceLang })}\n`;
    } else if (host.getAttribute(COMPOSER_CHIP_ATTR) === "mention") {
      const label = (mentionLabel?.(host) || "").trim();
      text = label ? `@${label}` : "";
      mention = Boolean(text);
    }
    node.replaceWith(`${prefix}${values.length}%%`);
    values.push({ text, ...(mention ? { host } : {}) });
  });
  let delta = 0;
  return visibleText(clone).replace(new RegExp(`${prefix}(\\d+)%%`, "g"),
    (token, index: string, offset: number) => {
      const value = values[Number(index)];
      const text = value?.text || "";
      if (value?.host) mentionRange?.(value.host, offset + delta, offset + delta + text.length);
      delta += text.length - token.length;
      return text;
    }).replace(/\n+$/, "").trimEnd();
}

export function textBeforeCaret(root: HTMLElement): string {
  const sel = window.getSelection();
  const anchor = sel?.anchorNode;
  if (!sel || sel.rangeCount < 1 || !anchor || !root.contains(anchor)) {
    return readComposerPlainText(root);
  }
  const range = document.createRange();
  range.selectNodeContents(root);
  range.setEnd(anchor, sel.anchorOffset);
  const holder = document.createElement("div");
  holder.appendChild(range.cloneContents());
  holder.querySelectorAll(`[${COMPOSER_CHIP_ATTR}]`).forEach((node) => {
    node.replaceWith("");
  });
  return visibleText(holder);
}

export function composerEditorEmpty(root: HTMLElement): boolean {
  if (root.querySelector(`[${COMPOSER_CHIP_ATTR}]`)) return false;
  return !readComposerPlainText(root).trim();
}

/** Chips still in the editor. Native delete/cut/paste removes hosts without a remove callback. */
export function readLiveComposerRefs(root: ParentNode | null): {
  mentionIds: Set<string>;
  quoteHosts: HTMLElement[];
} {
  const mentionIds = new Set<string>();
  const quoteHosts: HTMLElement[] = [];
  root?.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`).forEach((host) => {
    const kind = host.getAttribute(COMPOSER_CHIP_ATTR);
    if (kind === "mention") {
      const id = host.dataset.chipId;
      if (id) mentionIds.add(id);
    } else if (kind === "quote") {
      quoteHosts.push(host);
    }
  });
  return { mentionIds, quoteHosts };
}

function selectionInRoot(root: HTMLElement): Range | null {
  const sel = window.getSelection();
  if (!sel) return null;
  if (sel.rangeCount < 1 || !root.contains(sel.anchorNode)) {
    const range = document.createRange();
    range.selectNodeContents(root);
    range.collapse(false);
    sel.removeAllRanges();
    sel.addRange(range);
    return range;
  }
  return sel.getRangeAt(0);
}

export function insertNodeAtCaret(root: HTMLElement, node: Node): void {
  root.focus();
  const sel = window.getSelection();
  const range = selectionInRoot(root);
  if (!sel || !range) {
    root.appendChild(node);
    return;
  }
  range.deleteContents();
  range.insertNode(node);
  const space = document.createTextNode(" ");
  node.parentNode?.insertBefore(space, node.nextSibling);
  range.setStart(space, 1);
  range.collapse(true);
  sel.removeAllRanges();
  sel.addRange(range);
}

export function insertTextAtCaret(root: HTMLElement, text: string): void {
  if (!text) return;
  root.focus();
  const sel = window.getSelection();
  const range = selectionInRoot(root);
  if (!sel || !range) {
    root.appendChild(document.createTextNode(text));
    return;
  }
  range.deleteContents();
  const node = document.createTextNode(text);
  range.insertNode(node);
  range.setStart(node, text.length);
  range.collapse(true);
  sel.removeAllRanges();
  sel.addRange(range);
}

export function placeCaretEnd(root: HTMLElement): void {
  root.focus();
  const sel = window.getSelection();
  if (!sel) return;
  const range = document.createRange();
  range.selectNodeContents(root);
  range.collapse(false);
  sel.removeAllRanges();
  sel.addRange(range);
}

export function captureSelection(root: HTMLElement): Range | null {
  const sel = window.getSelection();
  if (!sel || sel.rangeCount < 1 || !root.contains(sel.anchorNode)) return null;
  return sel.getRangeAt(0).cloneRange();
}

export function restoreSelection(root: HTMLElement, range: Range | null): void {
  root.focus();
  if (!range) {
    placeCaretEnd(root);
    return;
  }
  try {
    if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) {
      placeCaretEnd(root);
      return;
    }
    const sel = window.getSelection();
    if (!sel) return;
    sel.removeAllRanges();
    sel.addRange(range);
  } catch {
    placeCaretEnd(root);
  }
}

export function deletePlainBeforeCaret(root: HTMLElement, count: number): void {
  if (count <= 0) return;
  const sel = window.getSelection();
  const range = selectionInRoot(root);
  if (!sel || !range) return;
  range.collapse(true);
  let left = count;
  while (left > 0) {
    const node = range.startContainer;
    const offset = range.startOffset;
    if (node.nodeType === Node.TEXT_NODE && offset > 0) {
      const text = node as Text;
      const take = Math.min(left, offset);
      text.deleteData(offset - take, take);
      range.setStart(text, offset - take);
      range.collapse(true);
      left -= take;
      continue;
    }
    const prev = previousLeaf(node, offset, root);
    if (!prev || isChipHost(prev)) break;
    if (prev.nodeType === Node.TEXT_NODE) {
      range.setStart(prev, prev.textContent?.length ?? 0);
      range.collapse(true);
      continue;
    }
    break;
  }
  sel.removeAllRanges();
  sel.addRange(range);
}

function previousLeaf(node: Node, offset: number, root: HTMLElement): Node | null {
  if (node === root) {
    return offset > 0 ? leafAtEnd(root.childNodes[offset - 1] ?? null) : null;
  }
  if (node.nodeType === Node.TEXT_NODE) {
    return offset > 0 ? node : previousSiblingLeaf(node, root);
  }
  if (node instanceof HTMLElement && offset > 0) {
    return leafAtEnd(node.childNodes[offset - 1] ?? null);
  }
  return previousSiblingLeaf(node, root);
}

function previousSiblingLeaf(node: Node, root: HTMLElement): Node | null {
  let current: Node | null = node;
  while (current && current !== root) {
    if (current.previousSibling) return leafAtEnd(current.previousSibling);
    current = current.parentNode;
  }
  return null;
}

function leafAtEnd(node: Node | null): Node | null {
  if (!node) return null;
  if (isChipHost(node) || node.nodeType === Node.TEXT_NODE) return node;
  if (node.childNodes.length) return leafAtEnd(node.lastChild);
  return node;
}

/** Chip immediately before a collapsed caret, if Backspace should remove it. */
export function chipBeforeCaret(root: HTMLElement): HTMLElement | null {
  const sel = window.getSelection();
  if (!sel || sel.rangeCount < 1 || !sel.isCollapsed || !root.contains(sel.anchorNode)) {
    return null;
  }
  const node = sel.anchorNode;
  const offset = sel.anchorOffset;
  if (!node) return null;
  if (node === root && offset > 0) {
    const child = skipEmptyText(root.childNodes[offset - 1] ?? null, "prev");
    return isChipHost(child) ? child : null;
  }
  if (node.nodeType === Node.TEXT_NODE && offset === 0) {
    const prev = skipEmptyText(node.previousSibling, "prev") ?? previousSiblingLeaf(node, root);
    return isChipHost(prev) ? prev : null;
  }
  if (node.nodeType === Node.TEXT_NODE && offset > 0) {
    const text = node.textContent || "";
    if (!text.slice(0, offset).replace(/\s/g, "")) {
      const prev = skipEmptyText(node.previousSibling, "prev");
      return isChipHost(prev) ? prev : null;
    }
    return null;
  }
  if (node instanceof HTMLElement && offset > 0) {
    const child = skipEmptyText(node.childNodes[offset - 1] ?? null, "prev");
    return isChipHost(child) ? child : null;
  }
  return null;
}

function skipEmptyText(node: Node | null, dir: "prev" | "next"): Node | null {
  let current = node;
  while (current && current.nodeType === Node.TEXT_NODE && !(current.textContent || "").length) {
    current = dir === "prev" ? current.previousSibling : current.nextSibling;
  }
  return current;
}

export function createChipHost(kind: "mention" | "quote", id: string): HTMLElement {
  const host = document.createElement("span");
  host.className = "composer-chip-host";
  host.contentEditable = "false";
  host.setAttribute(COMPOSER_CHIP_ATTR, kind);
  host.dataset.chipId = id;
  return host;
}
