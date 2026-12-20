import { normalizeWorkspacePath, virtualRootOf } from "@/composables/workspacePath";
import {
  fileQuoteChipText,
  inlineQuoteParts,
  isMessageQuote,
  parseFileQuoteFences,
  splitFileQuoteFences,
  type FileQuote,
} from "@/lib/selectionQuote";

/** Compact-time skill reminder heading (core/skills/session_tracker.RESTORE_HEADING). */
export const INVOKED_SKILLS_HEADING = "[Invoked skills]";

/** Model-only restore row after compaction — never a user chat bubble. */
export function isSkillRestoreMessage(msg: {
  display_content?: string;
  data?: Record<string, unknown>;
}): boolean {
  if (msg.data?.skill_restore === true) return true;
  return String(msg.display_content || "").trimStart().startsWith(INVOKED_SKILLS_HEADING);
}

/** Structured @mention stored on user_input DisplayMessage.data.composer_mentions. */
export interface UserMessageMention {
  kind: string;
  id: string;
  label: string;
  slug?: string;
  resource_kind?: string;
  /** Optimistic / local only; history reconstructs from resource_kind + slug. */
  icon_url?: string;
}

export type UserMessagePart =
  | { type: "text"; text: string }
  | { type: "quote"; quote: FileQuote }
  | { type: "mention"; mention: UserMessageMention };

export interface UserMessageProjection {
  text: string;
  mentions: UserMessageMention[];
  quotes: FileQuote[];
  parts?: UserMessagePart[];
}

const LEGACY_PATH_PREFIX = /^Referenced path resolves to:\s*(.+?)(?:\n\n([\s\S]*))?$/;

function basename(path: string): string {
  const cleaned = path.replace(/\\/g, "/").replace(/\/+$/, "");
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

function asMentions(raw: unknown): UserMessageMention[] {
  if (!Array.isArray(raw)) return [];
  const out: UserMessageMention[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const kind = String((item as { kind?: unknown }).kind || "").trim();
    const id = String((item as { id?: unknown }).id || "").trim();
    const label = String((item as { label?: unknown }).label || "").trim();
    if (!id && !label) continue;
    const key = id || `${kind}:${label}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const slug = String((item as { slug?: unknown }).slug || "").trim();
    const resourceKind = String((item as { resource_kind?: unknown }).resource_kind || "").trim();
    const iconUrl = String((item as { icon_url?: unknown }).icon_url || "").trim();
    const mention: UserMessageMention = {
      kind: kind || "workspace_path",
      id: id || label,
      label: label || basename(id),
    };
    if (slug) mention.slug = slug;
    if (resourceKind) mention.resource_kind = resourceKind;
    if (iconUrl) mention.icon_url = iconUrl;
    out.push(mention);
  }
  return out;
}

function bodyParts(raw: string): UserMessagePart[] {
  return inlineQuoteParts(splitFileQuoteFences(raw));
}

function withMentions(mentions: UserMessageMention[], body: UserMessagePart[]): UserMessagePart[] {
  if (!mentions.length) return body;
  return [...mentions.map((mention) => ({ type: "mention" as const, mention })), ...body];
}

function tokenContinues(ch: string | undefined): boolean {
  return Boolean(ch && /[A-Za-z0-9._+/-]/.test(ch));
}

/** Put `@label` chips back where the sent text has them. Unmatched mentions stay in front. */
function weaveMentions(raw: string, mentions: UserMessageMention[]): UserMessagePart[] {
  const quoted = inlineQuoteParts(splitFileQuoteFences(raw));
  if (!mentions.length) return quoted;
  const pool = mentions.map((mention) => ({ mention, used: false }));
  const out: UserMessagePart[] = [];
  const source = quoted.length ? quoted : [{ type: "text" as const, text: raw }];
  for (const part of source) {
    if (part.type !== "text") {
      out.push(part);
      continue;
    }
    out.push(...takeMentionTokens(part.text, pool));
  }
  const unused = pool.filter((item) => !item.used).map((item) => item.mention);
  const placed = unused.length
    ? [...unused.map((mention) => ({ type: "mention" as const, mention })), ...out]
    : out;
  return placed.filter((part) => part.type !== "text" || part.text);
}

function takeMentionTokens(
  text: string,
  pool: { mention: UserMessageMention; used: boolean }[],
): UserMessagePart[] {
  const parts: UserMessagePart[] = [];
  let buf = "";
  let index = 0;
  while (index < text.length) {
    const hit =
      text[index] === "@"
        ? pool
            .filter((item) => !item.used && item.mention.label)
            .map((item) => ({ item, token: `@${item.mention.label}` }))
            .sort((a, b) => b.token.length - a.token.length)
            .find(
              (candidate) =>
                text.startsWith(candidate.token, index) &&
                !tokenContinues(text[index + candidate.token.length]),
            )
        : undefined;
    if (!hit) {
      buf += text[index];
      index += 1;
      continue;
    }
    if (buf) parts.push({ type: "text", text: buf });
    buf = "";
    hit.item.used = true;
    parts.push({ type: "mention", mention: hit.item.mention });
    index += hit.token.length;
  }
  if (buf) parts.push({ type: "text", text: buf });
  return parts;
}

/** Project a user_input row into chip + text for the transcript bubble. */
export function projectUserMessage(msg: {
  display_content?: string;
  data?: Record<string, unknown>;
}): UserMessageProjection {
  const mentions = asMentions(msg.data?.composer_mentions);
  const raw = String(msg.display_content || "");
  const parsed = parseFileQuoteFences(raw);
  const quotes = parsed.quotes;
  const body = parsed.rest;

  if (mentions.length) {
    return { text: body, mentions, quotes, parts: weaveMentions(raw, mentions) };
  }

  // Legacy rows stored LLM injection in display_content before the split.
  const match = body.match(LEGACY_PATH_PREFIX);
  if (match) {
    const path = match[1]?.trim() || "";
    const rest = (match[2] || "").trim();
    if (path) {
      const mention: UserMessageMention = {
        kind: "workspace_path",
        id: path,
        label: basename(path),
      };
      return {
        text: rest,
        mentions: [mention],
        quotes,
        parts: withMentions([mention], rest ? [{ type: "text", text: rest }] : []),
      };
    }
  }

  return { text: body, mentions: [], quotes, parts: bodyParts(raw) };
}

function fallbackParts(projection: UserMessageProjection): UserMessagePart[] {
  if (projection.parts?.length) return projection.parts;
  const quoted = projection.quotes?.length
    ? [
        ...projection.quotes.map((quote) => ({ type: "quote" as const, quote })),
        ...(projection.text ? [{ type: "text" as const, text: projection.text }] : []),
      ]
    : bodyParts(projection.text);
  return withMentions(projection.mentions, quoted);
}

export function userMessageCopyText(projection: UserMessageProjection): string {
  const parts = fallbackParts(projection);
  let out = "";
  let prevType: UserMessagePart["type"] | "" = "";
  for (const part of parts) {
    const piece =
      part.type === "text"
        ? part.text
        : part.type === "quote"
          ? isMessageQuote(part.quote)
            ? part.quote.excerpt
            : `${basename(part.quote.path)}\n${part.quote.excerpt}`
          : `@${part.mention.label}`;
    if (!piece) continue;
    if (out) {
      if (part.type !== "text" && !/\s$/.test(out)) out += "\n";
      else if (prevType !== "text" && part.type === "text" && !/^\s/.test(piece)) out += "\n";
    }
    out += piece;
    prevType = part.type;
  }
  return out.replace(/\n{3,}/g, "\n\n").trim();
}

/** Nav preview: user-authored text, else the quoted excerpt — never the wire fence. */
export function userMessageNavText(projection: UserMessageProjection): string {
  const text = projection.text.trim();
  if (text) return text;
  const quotes = projection.quotes || [];
  if (quotes[0] && isMessageQuote(quotes[0])) {
    return fileQuoteChipText(quotes[0].path, quotes[0].excerpt);
  }
  const excerpt = quotes[0]?.excerpt?.trim() || "";
  if (excerpt) return excerpt;
  if (quotes[0]) return basename(quotes[0].path);
  return userMessageCopyText(projection);
}

/** Virtual workspace/public path that the preview pane can open, or null. */
export function openableMentionPath(mention: UserMessageMention): string | null {
  if (mention.kind && mention.kind !== "workspace_path") return null;
  const raw = String(mention.id || "").trim();
  if (!raw) return null;
  const path = normalizeWorkspacePath(raw);
  const root = virtualRootOf(path);
  return root && path !== root ? path : null;
}

/** Plugin-pack icon for a transcript chip. icon_url never rides WS query. */
export function mentionIconUrl(mention: UserMessageMention): string | undefined {
  if (mention.icon_url) return mention.icon_url;
  if (mention.resource_kind === "plugin" && mention.slug) {
    return `/api/resources/plugin-packs/${encodeURIComponent(mention.slug)}/icon`;
  }
  return undefined;
}
