/**
 * Compatibility helpers for MDL Molfile V3000 -> V2000 conversion so Mol* 4.x
 * (whose built-in `mol`/`sdf` parser only reads V2000 count/atom/bond tables)
 * can preview V3000 `.mol` and `.sdf` files cleanly.
 */

const V3000_MARKER_RE = /M\s+V30\s+BEGIN\s+CTAB/;
const MAX_V2000_COUNT = 999;

export function isV3000Molfile(text: string): boolean {
  return V3000_MARKER_RE.test(text);
}

function padLeft(value: string | number, width: number): string {
  const s = String(value);
  return s.length >= width ? s : " ".repeat(width - s.length) + s;
}

function padRight(value: string, width: number): string {
  return value.length >= width ? value.slice(0, width) : value + " ".repeat(width - value.length);
}

function formatCoord(n: number): string {
  return padLeft(Number.isFinite(n) ? n.toFixed(4) : "0.0000", 10);
}

/** Merge V3000 line continuations (lines ending with `-` inside `M  V30 ...`). */
function unwrapV30Lines(rawLines: string[]): string[] {
  const out: string[] = [];
  let buf = "";
  for (const line of rawLines) {
    if (!line.startsWith("M  V30 ")) {
      if (buf) {
        out.push(buf);
        buf = "";
      }
      out.push(line);
      continue;
    }
    const body = line.slice(7);
    const trimmedRight = body.trimEnd();
    if (trimmedRight.endsWith("-")) {
      buf += trimmedRight.slice(0, -1);
    } else {
      out.push(`M  V30 ${buf}${body}`);
      buf = "";
    }
  }
  if (buf) out.push(`M  V30 ${buf}`);
  return out;
}

/** Tokenize a V3000 line respecting quoted strings (e.g. `"C"` or `"[C, N]"`). */
export function tokenizeV30(body: string): string[] {
  const tokens: string[] = [];
  let i = 0;
  const len = body.length;
  while (i < len) {
    while (i < len && /\s/.test(body[i]!)) i += 1;
    if (i >= len) break;
    if (body[i] === '"') {
      i += 1;
      let val = "";
      while (i < len && body[i] !== '"') {
        val += body[i];
        i += 1;
      }
      if (i < len && body[i] === '"') i += 1;
      tokens.push(val);
    } else {
      let start = i;
      while (i < len && !/\s/.test(body[i]!)) i += 1;
      tokens.push(body.slice(start, i));
    }
  }
  return tokens;
}

function convertSingleV3000Block(block: string): string | null {
  const normalized = block.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!isV3000Molfile(normalized)) return block;

  const rawLines = normalized.split("\n");
  const titleLine = rawLines[0] ?? "";
  const progLine = rawLines[1] ?? "  ATLAS-V2000";
  const commentLine = rawLines[2] ?? "";

  const lines = unwrapV30Lines(rawLines);
  const atoms: Array<{ id: number; symbol: string; x: number; y: number; z: number; chg: number }> =
    [];
  const bonds: Array<{ a1: number; a2: number; type: number; stereo: number }> = [];
  const atomIdToIndex = new Map<number, number>();
  const trailingData: string[] = [];

  let section: "none" | "atom" | "bond" | "after_end" = "none";
  for (const line of lines) {
    if (section === "after_end") {
      trailingData.push(line);
      continue;
    }
    if (line.trim() === "M  END") {
      section = "after_end";
      continue;
    }
    if (!line.startsWith("M  V30 ")) continue;
    const body = line.slice(7).trim();
    if (body === "BEGIN ATOM") {
      section = "atom";
      continue;
    }
    if (body === "END ATOM") {
      section = "none";
      continue;
    }
    if (body === "BEGIN BOND") {
      section = "bond";
      continue;
    }
    if (body === "END BOND") {
      section = "none";
      continue;
    }

    if (section === "atom") {
      const tok = tokenizeV30(body);
      if (tok.length < 5) continue;
      const id = Number(tok[0]);
      const symbol = (tok[1] || "C").slice(0, 3);
      const x = Number(tok[2]);
      const y = Number(tok[3]);
      const z = Number(tok[4]);
      if (!Number.isFinite(id)) continue;
      let chg = 0;
      for (let k = 6; k < tok.length; k += 1) {
        const kv = tok[k]!;
        if (kv.startsWith("CHG=")) {
          const parsed = Number(kv.slice(4));
          if (Number.isFinite(parsed)) chg = Math.trunc(parsed);
        }
      }
      atomIdToIndex.set(id, atoms.length + 1);
      atoms.push({ id, symbol, x, y, z, chg });
      continue;
    }

    if (section === "bond") {
      const tok = tokenizeV30(body);
      if (tok.length < 4) continue;
      const rawType = Number(tok[1]);
      const rawA1 = Number(tok[2]);
      const rawA2 = Number(tok[3]);
      if (!Number.isFinite(rawA1) || !Number.isFinite(rawA2)) continue;
      const type = rawType >= 1 && rawType <= 8 ? Math.trunc(rawType) : 1;
      let stereo = 0;
      for (let k = 4; k < tok.length; k += 1) {
        const kv = tok[k]!;
        if (kv.startsWith("CFG=")) {
          const cfg = Number(kv.slice(4));
          if (cfg === 1) stereo = 1; // Up (wedged)
          else if (cfg === 3) stereo = 6; // Down (hashed)
          else if (cfg === 2) stereo = 4; // Either
        }
      }
      bonds.push({ a1: rawA1, a2: rawA2, type, stereo });
    }
  }

  if (atoms.length === 0 || atoms.length > MAX_V2000_COUNT || bonds.length > MAX_V2000_COUNT) {
    return null;
  }

  const out: string[] = [
    titleLine,
    progLine,
    commentLine,
    `${padLeft(atoms.length, 3)}${padLeft(bonds.length, 3)}  0  0  0  0  0  0  0  0999 V2000`,
  ];

  const charges: Array<{ idx: number; chg: number }> = [];
  for (let i = 0; i < atoms.length; i += 1) {
    const a = atoms[i]!;
    out.push(
      `${formatCoord(a.x)}${formatCoord(a.y)}${formatCoord(a.z)} ${padRight(a.symbol, 3)} 0  0  0  0  0  0  0  0  0  0  0  0`,
    );
    if (a.chg !== 0 && a.chg >= -15 && a.chg <= 15) {
      charges.push({ idx: i + 1, chg: a.chg });
    }
  }

  for (const b of bonds) {
    const i1 = atomIdToIndex.get(b.a1);
    const i2 = atomIdToIndex.get(b.a2);
    if (!i1 || !i2) continue;
    out.push(
      `${padLeft(i1, 3)}${padLeft(i2, 3)}${padLeft(b.type, 3)}${padLeft(b.stereo, 3)}  0  0  0`,
    );
  }

  for (let i = 0; i < charges.length; i += 8) {
    const batch = charges.slice(i, i + 8);
    const pairs = batch.map((c) => ` ${padLeft(c.idx, 3)} ${padLeft(c.chg, 3)}`).join("");
    out.push(`M  CHG${padLeft(batch.length, 3)}${pairs}`);
  }

  out.push("M  END");
  if (trailingData.length) {
    out.push(...trailingData);
  }
  return out.join("\n");
}

/**
 * Convert a V3000 `.mol` or `.sdf` text to V2000 so Mol* can render it.
 * Returns `null` when input is already V2000 or cannot be downgraded (>999 atoms).
 */
export function convertV3000ToV2000(text: string): string | null {
  if (!isV3000Molfile(text)) return null;
  const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (!/^\$\$\$\$[ \t]*$/m.test(normalized)) {
    return convertSingleV3000Block(normalized);
  }
  const records = normalized.split(/^\$\$\$\$[ \t]*$/m);
  const converted: string[] = [];
  for (const rec of records) {
    const body = rec.startsWith("\n") ? rec.slice(1) : rec;
    if (!body.trim()) continue;
    const v2000 = convertSingleV3000Block(body);
    if (!v2000) return null;
    converted.push(`${v2000.trimEnd()}\n$$$$`);
  }
  return converted.length ? `${converted.join("\n")}\n` : null;
}
