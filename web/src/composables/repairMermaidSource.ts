/**
 * Best-effort fixes for common LLM Mermaid slips.
 * Keep transforms idempotent on already-valid diagrams.
 */

/** Close `["label"` that has a closing quote but missing `]`. */
function closeQuotedNodeLabels(source: string): string {
  // ["..."] with trailing " not followed by ] → insert ]
  return source.replace(/\["((?:[^"\\]|\\.)*)"(?!\])/g, '["$1"]');
}

/**
 * Normalize fullwidth punctuation agents sometimes emit.
 *
 * - Curly quotes used as label delimiters (`A[“甲”]`) → ASCII (`A["甲"]`).
 * - Decorative curly quotes inside already-quoted labels are stripped (not
 *   converted to `"`), so `S1["“算”"]` becomes `S1["算"]` instead of `S1[""算""]`.
 */
function normalizePunctuation(source: string): string {
  return (
    source
      // Curly quotes as outer delimiters for node / decision / stadium labels.
      .replace(/\[[“”]([^\]\n]*)[“”]\]/g, '["$1"]')
      .replace(/\([“”]([^)\n]*)[“”]\)/g, '("$1")')
      .replace(/\{[“”]([^}\n]*)[“”]\}/g, '{"$1"}')
      // Leftover decorative curly quotes — drop, do not turn into ASCII ".
      .replace(/[“”]/g, "")
      .replace(/【/g, "[")
      .replace(/】/g, "]")
  );
}

/** flowchart/graph often get a bare `->`; leave `->>` / `-->` / `-.->` alone. */
function normalizeBareArrows(source: string): string {
  // Do not touch `-->` (preceded by -) or dotted `-.->` (preceded by .).
  return source.replace(/(?<![.\-])->(?!>)/g, "-->");
}

export function repairMermaidSource(source: string): string {
  const text = String(source || "").trim();
  if (!text) return text;
  return closeQuotedNodeLabels(normalizeBareArrows(normalizePunctuation(text)));
}
