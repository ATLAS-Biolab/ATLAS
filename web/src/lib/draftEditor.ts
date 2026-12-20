import { COMPOSER_CHIP_ATTR } from "@/lib/composerInlineEditor";
import { randomUuid } from "@/utils/id";
import type { ComposerMention } from "@/composables/useComposerContext";
import { fileQuoteChipText, type FileQuote } from "@/lib/selectionQuote";

export interface DraftPart {
  id: string;
  type: "text" | "protected";
  text?: string;
  label?: string;
  mention?: ComposerMention;
  excerpt?: string;
}

export interface DraftTextUpdate { id: string; text: string }
export interface DraftSnapshot {
  root: HTMLElement;
  parts: DraftPart[];
  hosts: Map<string, HTMLElement>;
  fingerprint: string;
}

/** Chips stay outside model output; even their DOM instances survive an edit. */
export function readDraftSnapshot(
  root: HTMLElement,
  mentionOf: (host: HTMLElement) => ComposerMention | undefined,
  quoteOf: (host: HTMLElement) => FileQuote | undefined,
  extra: unknown,
): DraftSnapshot {
  const hosts = new Map<string, HTMLElement>();
  const parts: DraftPart[] = [];
  const chips = Array.from(root.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`));
  const clone = root.cloneNode(true) as HTMLElement;
  const marker = `ATLAS_${randomUuid().replaceAll("-", "")}_`;
  clone.querySelectorAll(`[${COMPOSER_CHIP_ATTR}]`).forEach((host, index) => {
    host.replaceWith(`${marker}${index}END`);
  });
  let raw = (clone.innerText ?? clone.textContent ?? "").replace(/\u00a0/g, " ").replace(/\n$/, "");
  // Protect command syntax/arguments without rewriting the command into prose.
  let command = raw.match(/^\s*\/(?:skill|model|agent)\s+(?:"[^"]+"|'[^']+'|[^\s]+)[ \t]*|^\s*\/plan\b(?:[ \t]+off\b)?[ \t]*/);
  if (command?.[0].includes(marker)) command = raw.match(/^\s*\/(?:skill|model|agent)[ \t]+/);
  if (command) {
    parts.push({ id: "command", type: "protected", label: command[0] });
    raw = raw.slice(command[0].length);
  }
  const pattern = new RegExp(`${marker}(\\d+)END`, "g");
  let end = 0;
  let match: RegExpExecArray | null;
  let textIndex = 0;
  while ((match = pattern.exec(raw))) {
    parts.push({ id: `text${textIndex++}`, type: "text", text: raw.slice(end, match.index) });
    const host = chips[Number(match[1])];
    const id = `anchor${match[1]}`;
    hosts.set(id, host);
    const mention = mentionOf(host);
    const quote = quoteOf(host);
    parts.push({ id, type: "protected", label: mention ? `@${mention.label}` : quote ? fileQuoteChipText(quote.path, quote.excerpt) : (host.textContent || ""),
      ...(mention ? { mention } : {}), ...(quote ? { excerpt: quote.excerpt } : {}) });
    end = match.index + match[0].length;
  }
  parts.push({ id: `text${textIndex}`, type: "text", text: raw.slice(end) });
  return { root, parts, hosts, fingerprint: JSON.stringify({ parts, extra }) };
}

export function applyDraftUpdates(snapshot: DraftSnapshot, updates: DraftTextUpdate[]): boolean {
  const ids = snapshot.parts.filter((part) => part.type === "text").map((part) => part.id);
  if (updates.length !== ids.length || updates.some((update, i) => update.id !== ids[i])) return false;
  const values = new Map(updates.map((update) => [update.id, update.text]));
  const nodes = snapshot.parts.map((part) => {
    if (part.type === "text") return document.createTextNode(values.get(part.id)!);
    return snapshot.hosts.get(part.id) ?? document.createTextNode(part.label || "");
  });
  if ([...snapshot.hosts.values()].some((host) => !snapshot.root.contains(host))) return false;
  snapshot.root.replaceChildren(...nodes);
  return true;
}
