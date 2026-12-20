/** Windowing math for fixed-height row grids (CSV preview). */

export type RowWindow = { start: number; end: number; padTop: number; padBottom: number };

export function visibleRowWindow(opts: {
  scrollTop: number;
  viewportHeight: number;
  /** Space above the first body row (sticky header rows). */
  offsetTop: number;
  rowHeight: number;
  total: number;
  overscan: number;
}): RowWindow {
  const { rowHeight, total, overscan } = opts;
  if (total <= 0) return { start: 0, end: 0, padTop: 0, padBottom: 0 };
  const top = Math.max(0, opts.scrollTop - opts.offsetTop);
  const first = Math.min(total - 1, Math.floor(top / rowHeight));
  const visible = Math.ceil(Math.max(opts.viewportHeight, rowHeight) / rowHeight);
  const start = Math.max(0, first - overscan);
  const end = Math.min(total, first + visible + overscan);
  return { start, end, padTop: start * rowHeight, padBottom: (total - end) * rowHeight };
}

const WIDE_CHAR = /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]/;

function textWidth(text: string, narrowPx: number, widePx: number): number {
  let width = 0;
  // Cells clamp at the max width anyway; long strings need not be scanned in full.
  const limit = Math.min(text.length, 64);
  for (let i = 0; i < limit; i++) width += WIDE_CHAR.test(text[i]!) ? widePx : narrowPx;
  return width;
}

/**
 * Column widths fixed once from the header and a row sample, so virtual scrolling
 * never re-lays out columns as different rows come into view.
 */
export function estimateColumnWidths(
  headers: string[],
  rows: string[][],
  opts: { sample?: number; min?: number; max?: number; narrowPx?: number; widePx?: number; padding?: number } = {},
): number[] {
  const { sample = 200, min = 96, max = 280, narrowPx = 7.2, widePx = 13, padding = 22 } = opts;
  return headers.map((header, col) => {
    let widest = textWidth(header, narrowPx + 0.6, widePx);
    for (let r = 0; r < Math.min(sample, rows.length); r++) {
      widest = Math.max(widest, textWidth(rows[r]![col] ?? "", narrowPx, widePx));
    }
    return Math.round(Math.min(max, Math.max(min, widest + padding)));
  });
}
