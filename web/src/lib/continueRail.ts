/** Parse / strip the optional continue-rail block on assistant text.

Mirrors ``core/messages/continue_rail.py``. The canonical projection is
``DisplayMessage.data.continue_rail``; this module covers streamed text and
acts as a display fallback. Parsing never throws, and an unclosed or item-less
block is hidden rather than rendered as raw markers.
*/

export type ContinueKind = "continue" | "choose";

export interface ContinueRail {
  kind: ContinueKind;
  items: string[];
}

const MARKER =
  /^[ \t]*-{2,}[ \t]*(?:(CONTINUE|CHOOSE)[ \t]*-{2,}|\r?\n[ \t]*(CONTINUE|CHOOSE)(?:[ \t]*-{2,})?)[ \t]*$/gim;
const END_MARKER = /^[ \t]*-{2,}[ \t]*END(?:[ \t_-]*(?:CONTINUE|CHOOSE))?[ \t]*-{2,}[ \t]*$/im;
const END_MARKER_ALL = /^[ \t]*-{2,}[ \t]*END(?:[ \t_-]*(?:CONTINUE|CHOOSE))?[ \t]*-{2,}[ \t]*$/gim;
const BARE_RULE_ALL = /^[ \t]*-{3,}[ \t]*$/gm;
const ITEM = /^\s*(?:\d+[\.\)、]|[-*])\s+(.+?)\s*$/;

const MAX_ITEMS = 4;
const MAX_ITEM_LEN = 240;

/**
 * Split text into visible prose and the trailing continue rail. Every marked
 * block is removed (raw markers must never reach the user); the last parseable
 * one becomes the rail.
 */
export function extractContinueRail(text: string): { visible: string; rail: ContinueRail | null } {
  let visible = text || "";
  let rail: ContinueRail | null = null;
  for (;;) {
    const marker = lastMarker(visible);
    if (!marker) return extractOrphanEndRail(visible, rail);

    const head = visible.slice(0, marker.index).replace(/\s+$/, "");
    const rest = visible.slice(marker.index + marker[0].length);
    const end = END_MARKER.exec(rest);
    if (!end || end.index == null) {
      // Unclosed (still streaming, or the model dropped `--- END ---`): hide it.
      visible = head;
      continue;
    }

    const items = parseItems(rest.slice(0, end.index));
    if (!rail && items.length) {
      const kindToken = (marker[1] || marker[2] || "").toLowerCase();
      const kind: ContinueKind = kindToken === "choose" ? "choose" : "continue";
      rail = { kind, items };
    }
    const tail = rest.slice(end.index + end[0].length).trim();
    visible = head && tail ? `${head}\n\n${tail}` : head || tail;
  }
}

export function stripContinueRail(text: string): string {
  return extractContinueRail(text).visible;
}

export function parseContinueRail(text: string): ContinueRail | null {
  return extractContinueRail(text).rail;
}

/** Validate a projected `data.continue_rail` payload from the backend. */
export function asContinueRail(raw: unknown): ContinueRail | null {
  if (!raw || typeof raw !== "object") return null;
  const rec = raw as { kind?: unknown; items?: unknown };
  const kind: ContinueKind =
    String(rec.kind || "").toLowerCase() === "choose" ? "choose" : "continue";
  if (!Array.isArray(rec.items)) return null;
  const items: string[] = [];
  for (const entry of rec.items) {
    const item = clip(String(entry ?? "").trim());
    if (item) items.push(item);
    if (items.length >= MAX_ITEMS) break;
  }
  return items.length ? { kind, items } : null;
}

function lastMatch(re: RegExp, text: string): RegExpExecArray | null {
  re.lastIndex = 0;
  let last: RegExpExecArray | null = null;
  let hit: RegExpExecArray | null;
  while ((hit = re.exec(text)) !== null) {
    last = hit;
    if (hit[0].length === 0) re.lastIndex += 1;
  }
  return last;
}

function lastMarker(text: string): RegExpExecArray | null {
  return lastMatch(MARKER, text);
}

function parseStrictItems(body: string): string[] {
  const items: string[] = [];
  for (const raw of body.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const item = ITEM.exec(line);
    if (!item) return [];
    if (items.length < MAX_ITEMS) items.push(clip((item[1] || "").trim()));
  }
  return items;
}

function extractOrphanEndRail(
  initialVisible: string,
  initialRail: ContinueRail | null,
): { visible: string; rail: ContinueRail | null } {
  let visible = initialVisible;
  let rail = initialRail;
  for (;;) {
    const end = lastMatch(END_MARKER_ALL, visible);
    if (!end || end.index == null) return { visible, rail };

    const before = visible.slice(0, end.index);
    const tail = visible.slice(end.index + end[0].length).trim();
    const bareOpen = lastMatch(BARE_RULE_ALL, before);
    if (bareOpen && bareOpen.index != null && !tail) {
      const items = parseStrictItems(before.slice(bareOpen.index + bareOpen[0].length));
      if (items.length) {
        if (!rail) rail = { kind: "continue", items };
        visible = before.slice(0, bareOpen.index).replace(/\s+$/, "");
        continue;
      }
    }

    const head = before.replace(/\s+$/, "");
    visible = head && tail ? `${head}\n\n${tail}` : head || tail;
  }
}

function parseItems(body: string): string[] {
  const items: string[] = [];
  for (const raw of body.split("\n")) {
    const line = raw.trim();
    if (!line || items.length >= MAX_ITEMS) continue;
    const item = ITEM.exec(line);
    if (item) items.push(clip((item[1] || "").trim()));
  }
  return items;
}

function clip(value: string): string {
  if (value.length <= MAX_ITEM_LEN) return value;
  return `${value.slice(0, MAX_ITEM_LEN - 1).trimEnd()}…`;
}
