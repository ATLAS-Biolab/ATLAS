/** Sliding window of page numbers around the active page. Width is fixed. */
export function buildPageWindow(
  current: number,
  pages: number,
  windowSize = 5,
): number[] {
  const total = Math.max(1, Math.trunc(pages) || 1);
  const size = Math.max(1, Math.trunc(windowSize) || 5);
  const active = Math.min(Math.max(1, Math.trunc(current) || 1), total);
  if (total <= size) {
    return Array.from({ length: total }, (_, i) => i + 1);
  }
  const half = Math.floor(size / 2);
  let start = active - half;
  let end = start + size - 1;
  if (start < 1) {
    start = 1;
    end = size;
  }
  if (end > total) {
    end = total;
    start = total - size + 1;
  }
  return Array.from({ length: end - start + 1 }, (_, i) => start + i);
}
