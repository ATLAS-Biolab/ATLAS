/** How far to move the scroller so a box sits fully in view. */
export function comfortScrollDelta(input: {
  cardTop: number;
  cardBottom: number;
  viewTop: number;
  viewBottom: number;
  padding?: number;
}): number {
  const pad = input.padding ?? 16;
  const visibleTop = input.viewTop + pad;
  const visibleBottom = input.viewBottom - pad;
  const viewHeight = visibleBottom - visibleTop;
  const cardHeight = input.cardBottom - input.cardTop;
  if (viewHeight <= 0 || cardHeight <= 0) return 0;
  // Taller than the pane: park the start at the inset so reading begins at the top.
  if (cardHeight > viewHeight) return input.cardTop - visibleTop;
  if (input.cardTop < visibleTop) return input.cardTop - visibleTop;
  if (input.cardBottom > visibleBottom) return input.cardBottom - visibleBottom;
  return 0;
}
