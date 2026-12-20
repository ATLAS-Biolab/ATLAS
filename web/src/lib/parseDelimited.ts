/** Lightweight CSV/TSV parser for spreadsheet-style preview (RFC 4180-ish). */

export type DelimitedTable = {
  headers: string[];
  rows: string[][];
  truncatedRows: boolean;
  truncatedCols: boolean;
  totalRows: number;
  totalCols: number;
};

/** The preview grid is virtualised, so the cap bounds memory rather than DOM size. */
export const CSV_MAX_ROWS = 100_000;
export const CSV_MAX_COLS = 80;

/**
 * Split CSV/TSV text into a 2D grid. Handles quotes, "" escapes, CR/LF; blank lines
 * after the header are skipped. Rows beyond the cap are only counted, never materialised.
 */
export function parseDelimitedText(
  text: string,
  delimiter: "," | "\t" = ",",
  options?: { maxRows?: number; maxCols?: number },
): DelimitedTable {
  const maxRows = options?.maxRows ?? CSV_MAX_ROWS;
  const maxCols = options?.maxCols ?? CSV_MAX_COLS;
  const source = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  const length = source.length;
  const kept: string[][] = [];
  let totalRows = 0;
  let totalCols = 0;
  let row: string[] = [];
  let fieldCount = 0;
  let firstFieldEmpty = false;
  let i = 0;

  const keepRow = () => totalRows <= maxRows; // header + maxRows data rows
  const endRow = () => {
    const blank = fieldCount === 1 && firstFieldEmpty;
    if (!(blank && totalRows > 0)) {
      if (keepRow()) kept.push(row);
      totalRows += 1;
      totalCols = Math.max(totalCols, fieldCount);
    }
    row = [];
    fieldCount = 0;
  };
  const pushField = (value: string) => {
    if (fieldCount === 0) firstFieldEmpty = value === "";
    if (keepRow() && fieldCount < maxCols) row.push(value);
    fieldCount += 1;
  };

  while (i < length) {
    let value: string;
    if (source[i] === '"') {
      // Quoted field: collect slices between "" escapes.
      let start = ++i;
      value = "";
      while (i < length) {
        if (source[i] === '"') {
          value += source.slice(start, i);
          if (source[i + 1] === '"') {
            value += '"';
            i += 2;
            start = i;
            continue;
          }
          i += 1;
          start = -1;
          break;
        }
        i += 1;
      }
      if (start !== -1) value += source.slice(start, i); // unterminated quote runs to EOF
      // Tolerate stray characters between the closing quote and the delimiter.
      const tail = i;
      while (i < length && source[i] !== delimiter && source[i] !== "\n" && source[i] !== "\r") i += 1;
      if (i > tail) value += source.slice(tail, i);
    } else {
      const start = i;
      while (i < length && source[i] !== delimiter && source[i] !== "\n" && source[i] !== "\r") i += 1;
      value = source.slice(start, i);
    }
    pushField(value);
    if (i >= length) {
      endRow();
      break;
    }
    const ch = source[i];
    i += 1;
    if (ch === delimiter) {
      if (i >= length) {
        pushField("");
        endRow();
      }
      continue;
    }
    if (ch === "\r" && source[i] === "\n") i += 1;
    endRow();
  }

  if (kept.length === 0) {
    return { headers: [], rows: [], truncatedRows: false, truncatedCols: false, totalRows: 0, totalCols: 0 };
  }
  const width = Math.min(totalCols, maxCols);
  for (const cells of kept) {
    while (cells.length < width) cells.push("");
  }
  return {
    headers: kept[0]!,
    rows: kept.slice(1),
    truncatedRows: totalRows > maxRows + 1,
    truncatedCols: totalCols > maxCols,
    totalRows: Math.max(0, totalRows - 1),
    totalCols,
  };
}

/** Excel-style column label: 0 → A, 25 → Z, 26 → AA. */
export function columnLetter(index: number): string {
  let n = index;
  let label = "";
  do {
    label = String.fromCharCode(65 + (n % 26)) + label;
    n = Math.floor(n / 26) - 1;
  } while (n >= 0);
  return label;
}

export function delimiterFromPath(path: string | null | undefined): "," | "\t" {
  const lower = (path || "").toLowerCase();
  if (lower.endsWith(".tsv") || lower.endsWith(".tab")) return "\t";
  return ",";
}
