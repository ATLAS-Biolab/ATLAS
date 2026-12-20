/** Default line threshold above which a user message bubble collapses. */
export const USER_BUBBLE_COLLAPSE_LINES = 6;

/**
 * Count rendered visual lines inside an element (by line boxes, not raw pixel height).
 *
 * Uses `Range.getClientRects()` to count wrapped visual lines and tall-gap blank lines,
 * combined with explicit newline count so blank lines are never undercounted and slightly
 * taller inline chips (e.g. `@file` badges) do not trigger false wraps.
 * Falls back to `scrollHeight / lineHeight` + explicit newlines in non-layout environments.
 */
export function countVisualLines(el: HTMLElement): number {
  const style = getComputedStyle(el);
  const fontSize = parseFloat(style.fontSize) || 15;
  const lineHeight = parseFloat(style.lineHeight) || fontSize * 1.6;
  const text = el.textContent ?? "";
  const explicitLines = text ? text.split(/\r?\n/).length : 0;

  let rectLines = 0;
  if (typeof document.createRange === "function") {
    const range = document.createRange();
    range.selectNodeContents(el);
    const rects = Array.from(range.getClientRects()).filter(
      (rect) => rect.width > 0 && rect.height > 0,
    );
    if (rects.length) {
      const centers: number[] = [];
      for (const rect of rects) {
        const mid = (rect.top + rect.bottom) / 2;
        const tolerance = Math.max(4, Math.min(rect.height, lineHeight) * 0.45);
        if (!centers.some((y) => Math.abs(y - mid) < tolerance)) {
          centers.push(mid);
        }
      }
      centers.sort((a, b) => a - b);
      rectLines = 1;
      for (let i = 1; i < centers.length; i += 1) {
        const gap = centers[i]! - centers[i - 1]!;
        rectLines += Math.max(1, Math.round(gap / lineHeight));
      }
    }
  }

  if (rectLines > 0) {
    return Math.max(rectLines, explicitLines);
  }

  const heightLines =
    el.scrollHeight > 0 && lineHeight > 0 ? Math.round(el.scrollHeight / lineHeight) : 0;
  return Math.max(heightLines, explicitLines);
}
