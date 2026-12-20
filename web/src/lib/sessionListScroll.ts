/** Session picker lists: near-bottom infinite scroll + fill when the first page does not overflow. */

export function isNearListBottom(target: EventTarget | null, thresholdPx = 48): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  return el.scrollTop + el.clientHeight >= el.scrollHeight - thresholdPx;
}

export function listNeedsMoreFill(el: HTMLElement | null): boolean {
  if (!el || el.clientHeight <= 0) return false;
  return el.scrollHeight <= el.clientHeight + 8;
}

export function maybeFillSessionList(
  el: HTMLElement | null,
  opts: { hasMore: boolean; loadingMore: boolean; loadMore: () => void },
): void {
  if (!opts.hasMore || opts.loadingMore) return;
  if (listNeedsMoreFill(el)) opts.loadMore();
}
