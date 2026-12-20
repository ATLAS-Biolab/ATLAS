import type { DisplayMessage } from "@/types/message";

export const LIVE_THINKING_ID = "stream-think";

export function reasoningTextOf(msg: DisplayMessage): string {
  const text = msg.data?.reasoning_content;
  return typeof text === "string" ? text.trim() : "";
}

export function isThinkingTrace(msg: DisplayMessage): boolean {
  return msg.display_style === "thinking";
}

/** 历史列表不带正文，只留 `reasoning_omitted`；展开后再向单条消息要原文。 */
export function thinkingCanExpand(msg: DisplayMessage): boolean {
  if (!isThinkingTrace(msg)) return false;
  if (msg.display_content.trim()) return true;
  return Boolean(msg.data?.reasoning_omitted);
}

/** Live `agent_container_message` rows parked on the parent transcript. */
export function isSubagentStreamRow(msg: DisplayMessage): boolean {
  return msg.display_style === "subagent";
}

export function thinkingRowForMessage(msg: DisplayMessage): DisplayMessage | null {
  const text = reasoningTextOf(msg);
  if (text) return makeThinkingMessage(thinkingIdFor(msg.id), text, { sessionId: msg.session_id });
  if (!msg.data?.reasoning_omitted) return null;
  return makeThinkingMessage(thinkingIdFor(msg.id), "", {
    sessionId: msg.session_id,
    sourceMessageId: msg.id,
    reasoningOmitted: true,
  });
}

export function makeThinkingMessage(
  id: string,
  text: string,
  options: {
    live?: boolean;
    sessionId?: string;
    sourceMessageId?: string;
    reasoningOmitted?: boolean;
  } = {},
): DisplayMessage {
  const data: Record<string, unknown> = { live: Boolean(options.live) };
  if (options.sourceMessageId) data.source_message_id = options.sourceMessageId;
  if (options.reasoningOmitted) data.reasoning_omitted = true;
  return {
    id,
    session_id: options.sessionId || "",
    message_type: "assistant_response",
    display_content: text,
    display_style: "thinking",
    data,
  };
}

export function thinkingIdFor(assistantId: string): string {
  return `${assistantId}-think`;
}

/** Completed thinking rows taken from assistant metadata, in message order. */
export function persistedThinkingTraces(messages: readonly DisplayMessage[]): DisplayMessage[] {
  const traces: DisplayMessage[] = [];
  for (const msg of messages) {
    if (isSubagentStreamRow(msg)) continue;
    const row = thinkingRowForMessage(msg);
    if (row) traces.push(row);
  }
  return traces;
}

/** Insert a thinking card in front of each assistant that stored reasoning. */
export function interleavePersistedThinking(
  messages: readonly DisplayMessage[],
): DisplayMessage[] {
  const out: DisplayMessage[] = [];
  for (const msg of messages) {
    const think = thinkingRowForMessage(msg);
    if (think) out.push(think);
    out.push(msg);
  }
  return out;
}

/**
 * Live thinking that is not already represented by a persisted assistant row.
 * Matches by canonical `streamingItemId` first (exact O(n) check, immune to text
 * formatting differences), falling back to text equality for legacy callers.
 */
export function liveThinkingTrace(
  messages: readonly DisplayMessage[],
  streamText: string,
  streamDone: boolean,
  streamingItemId?: string | null,
): DisplayMessage | null {
  const text = streamText.trim();
  if (!text) return null;
  if (
    streamingItemId &&
    messages.some(
      (msg) =>
        msg.id === streamingItemId &&
        (Boolean(reasoningTextOf(msg)) || Boolean(msg.data?.reasoning_omitted)),
    )
  ) {
    return null;
  }
  if (persistedThinkingTraces(messages).some((row) => row.display_content === text)) {
    return null;
  }
  return makeThinkingMessage(LIVE_THINKING_ID, text, {
    live: !streamDone,
    sessionId: messages[0]?.session_id || "",
  });
}

/**
 * Index of the assistant that the current live thinking belongs in front of.
 * After the latest tool boundary, thinking sits before the next assistant;
 * if that assistant is not here yet, the caller appends the row at the end.
 */
export function liveThinkingHostIndex(
  messages: readonly DisplayMessage[],
  isToolBoundary: (msg: DisplayMessage) => boolean,
): number {
  let lastBoundary = -1;
  messages.forEach((msg, index) => {
    if (isSubagentStreamRow(msg)) return;
    if (isToolBoundary(msg) || Boolean(msg.data?.subagent_wait)) {
      lastBoundary = index;
    }
  });
  for (let i = lastBoundary + 1; i < messages.length; i += 1) {
    const msg = messages[i];
    if (isSubagentStreamRow(msg)) continue;
    if (msg.message_type === "assistant_response") return i;
  }
  return -1;
}
