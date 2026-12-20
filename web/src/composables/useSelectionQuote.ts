import { onMounted, onUnmounted, ref, type Ref } from "vue";
import { canInsertIntoComposer, insertIntoComposer } from "@/composables/useComposerInsert";
import {
  formatSelectionQuote,
  MIN_QUOTE_CHARS,
  quoteButtonPosition,
  type QuoteSource,
} from "@/lib/selectionQuote";

export type QuoteBarState = {
  text: string;
  source: QuoteSource;
  top: number;
  left: number;
};

const SKIP_CLOSEST = "textarea, input, select, option, [contenteditable], .composer";

export function resolveQuoteSource(
  node: Node | null,
  resolve: (el: Element) => QuoteSource | null,
): QuoteSource | null {
  const el = node instanceof Element ? node : node?.parentElement;
  if (!el) return null;
  if (el.closest(SKIP_CLOSEST)) return null;
  return resolve(el);
}

export function readQuoteSelection(
  root: HTMLElement | null,
  resolve: (el: Element) => QuoteSource | null,
  viewport: { width: number; height: number } = {
    width: typeof window === "undefined" ? 800 : window.innerWidth,
    height: typeof window === "undefined" ? 600 : window.innerHeight,
  },
): QuoteBarState | null {
  if (!root) return null;
  const sel = typeof window === "undefined" ? null : window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount < 1) return null;
  const range = sel.getRangeAt(0);
  if (!root.contains(range.commonAncestorContainer)) return null;
  const source = resolveQuoteSource(range.commonAncestorContainer, resolve);
  if (!source) return null;
  const text = sel.toString();
  if (text.trim().length < MIN_QUOTE_CHARS) return null;
  const rect = range.getBoundingClientRect();
  if (rect.width <= 0 && rect.height <= 0) return null;
  const pos = quoteButtonPosition(rect, viewport, { width: 88, height: 28 });
  return { text, source, top: pos.top, left: pos.left };
}

export function iframeQuoteBarState(
  text: string,
  rangeRect: Pick<DOMRect, "top" | "left" | "right" | "bottom" | "width" | "height">,
  iframeRect: Pick<DOMRect, "top" | "left">,
  source: QuoteSource,
  viewport: { width: number; height: number } = {
    width: typeof window === "undefined" ? 800 : window.innerWidth,
    height: typeof window === "undefined" ? 600 : window.innerHeight,
  },
): QuoteBarState | null {
  if (text.trim().length < MIN_QUOTE_CHARS) return null;
  if (rangeRect.width <= 0 && rangeRect.height <= 0) return null;
  const mapped = {
    top: iframeRect.top + rangeRect.top,
    left: iframeRect.left + rangeRect.left,
    right: iframeRect.left + rangeRect.right,
    bottom: iframeRect.top + rangeRect.bottom,
    width: rangeRect.width,
  };
  const pos = quoteButtonPosition(mapped, viewport, { width: 88, height: 28 });
  return { text, source, top: pos.top, left: pos.left };
}

export function useSelectionQuote(options: {
  root: Ref<HTMLElement | null>;
  resolve: (el: Element) => QuoteSource | null;
}): {
  quoteBar: Ref<QuoteBarState | null>;
  commitQuote: () => void;
  dismissQuote: () => void;
  applyExternalQuote: (next: QuoteBarState | null) => void;
} {
  const quoteBar = ref<QuoteBarState | null>(null);

  function sync(): void {
    quoteBar.value = canInsertIntoComposer()
      ? readQuoteSelection(options.root.value, options.resolve)
      : null;
  }

  function onMouseUp(event: MouseEvent): void {
    const target = event.target as Node | null;
    if (target instanceof Element && target.closest(".selection-quote-bar")) return;
    requestAnimationFrame(sync);
  }

  function onKeyUp(event: KeyboardEvent): void {
    if (event.key === "Escape") {
      quoteBar.value = null;
      return;
    }
    if (event.shiftKey || event.key.startsWith("Arrow")) sync();
  }

  function onScroll(event: Event): void {
    const root = options.root.value;
    const target = event.target;
    if (root && target instanceof Node && (target === root || root.contains(target))) {
      quoteBar.value = null;
    }
  }

  function commitQuote(): void {
    const current = quoteBar.value;
    if (!current) return;
    const chunk = formatSelectionQuote(current.text, current.source);
    insertIntoComposer(chunk);
    window.getSelection()?.removeAllRanges();
    quoteBar.value = null;
  }

  function dismissQuote(): void {
    quoteBar.value = null;
  }

  function applyExternalQuote(next: QuoteBarState | null): void {
    quoteBar.value = canInsertIntoComposer() ? next : null;
  }

  onMounted(() => {
    document.addEventListener("mouseup", onMouseUp);
    document.addEventListener("keyup", onKeyUp);
    document.addEventListener("scroll", onScroll, true);
  });

  onUnmounted(() => {
    document.removeEventListener("mouseup", onMouseUp);
    document.removeEventListener("keyup", onKeyUp);
    document.removeEventListener("scroll", onScroll, true);
  });

  return { quoteBar, commitQuote, dismissQuote, applyExternalQuote };
}
