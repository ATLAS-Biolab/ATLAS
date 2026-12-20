import type { DisplayMessage } from "@/types/message";
import { stripContinueRail } from "@/lib/continueRail";

/**
 * Tools that never demote an assistant_response for final-answer selection.
 * A round counts as "has tools" only when it invokes something outside this set.
 */
export const SIDE_CHANNEL_TOOLS = new Set(["todo_write"]);

/** tool_result names that follow an assistant_response until the next user/assistant row. */
export function toolsFollowingAssistant(
  msgs: readonly DisplayMessage[],
  index: number,
): string[] {
  const tools: string[] = [];
  for (let j = index + 1; j < msgs.length; j += 1) {
    const msg = msgs[j];
    if (msg.message_type === "user_input" || msg.message_type === "assistant_response") {
      break;
    }
    if (msg.message_type === "tool_result" && msg.tool_name) {
      tools.push(msg.tool_name);
    }
  }
  return tools;
}

export function hasRealTools(tools: readonly string[]): boolean {
  return tools.some((name) => !SIDE_CHANNEL_TOOLS.has(name));
}

/** Last assistant_response that invoked at least one non-side-channel tool; -1 if none. */
export function lastRealToolAssistantIndex(msgs: readonly DisplayMessage[]): number {
  let boundary = -1;
  for (let i = 0; i < msgs.length; i += 1) {
    if (msgs[i].message_type !== "assistant_response") continue;
    if (hasRealTools(toolsFollowingAssistant(msgs, i))) {
      boundary = i;
    }
  }
  return boundary;
}

/**
 * Eligible for final-answer consideration: assistant text whose following tools
 * are empty or ⊆ SIDE_CHANNEL_TOOLS (todo_write-only rounds count as no-tool).
 */
export function isFinalEligibleAssistant(
  msgs: readonly DisplayMessage[],
  index: number,
): boolean {
  const msg = msgs[index];
  if (msg?.message_type !== "assistant_response") return false;
  if (!msg.display_content?.trim()) return false;
  if (msg.data?.subagent_wait) return false;
  return !hasRealTools(toolsFollowingAssistant(msgs, index));
}

/** Published answer body (figures, mermaid, long markdown) vs short todo chrome. */
const SUBSTANTIAL_MIN = 160;
const SUBSTANTIAL_MARK = /```|^\s*#{1,3}\s/m;

export function isSubstantialAssistantText(text: string): boolean {
  const trimmed = stripContinueRail(text).trim();
  if (!trimmed) return false;
  if (trimmed.length >= SUBSTANTIAL_MIN) return true;
  return SUBSTANTIAL_MARK.test(trimmed);
}

function hasAsyncDelegateLaunch(msgs: readonly DisplayMessage[]): boolean {
  return msgs.some((msg) => {
    if (
      msg.message_type !== "tool_result" ||
      (msg.tool_name !== "delegate" && msg.tool_name !== "call_subagent")
    ) {
      return false;
    }
    if (msg.data?.async_launch === true) return true;
    if (String(msg.data?.status || "").toLowerCase() === "running") return true;
    const runs = msg.data?.subagent_runs;
    return (
      Array.isArray(runs) &&
      runs.some(
        (item) =>
          Boolean(item) &&
          typeof item === "object" &&
          String((item as Record<string, unknown>).status || "").toLowerCase() === "running",
      )
    );
  });
}

/**
 * Final user-visible assistant texts for a completed agent turn, in order.
 *
 * The tail after the last real-tool assistant is always kept (body + coda).
 * Substantial no-real-tool messages *before* that boundary stay too — a later
 * python/emit_artifact must not hide earlier mermaid figures. Short todo-only
 * chrome before the boundary still stays out.
 */
export function findFinalResponses(msgs: readonly DisplayMessage[]): DisplayMessage[] {
  const boundary = lastRealToolAssistantIndex(msgs);
  let out: DisplayMessage[] = [];
  for (let i = 0; i < msgs.length; i += 1) {
    if (!isFinalEligibleAssistant(msgs, i)) continue;
    if (i <= boundary && !isSubstantialAssistantText(msgs[i].display_content || "")) {
      continue;
    }
    out.push(msgs[i]);
  }
  // Historical async-delegate turns written before `subagent_wait` existed may
  // have short waiting updates before the final synthesis; fold them into「已处理」.
  if (
    out.length > 1 &&
    hasAsyncDelegateLaunch(msgs) &&
    isSubstantialAssistantText(out[out.length - 1]!.display_content || "")
  ) {
    const lastIdx = out.length - 1;
    out = out.filter(
      (item, idx) => idx === lastIdx || isSubstantialAssistantText(item.display_content || ""),
    );
  }
  if (out.length) return out;

  // Fallback (live / incomplete): last non-empty assistant_response anywhere.
  for (let i = msgs.length - 1; i >= 0; i -= 1) {
    const msg = msgs[i];
    if (msg.message_type === "assistant_response" && msg.display_content?.trim()) {
      return [msg];
    }
  }
  return [];
}

/** Primary final message (last eligible in the tail); null when none. */
export function findFinalResponse(msgs: readonly DisplayMessage[]): DisplayMessage | null {
  const finals = findFinalResponses(msgs);
  return finals.length ? finals[finals.length - 1]! : null;
}

export function joinFinalResponseText(msgs: readonly DisplayMessage[]): string {
  return msgs
    .map((msg) => stripContinueRail(msg.display_content || "").trim())
    .filter(Boolean)
    .join("\n\n");
}

/**
 * Hide todo_write chrome and final-tail assistant texts from「已处理」.
 * Real-tool intermediate narration stays foldable.
 */
export function shouldOmitFromProcessFold(
  msgs: readonly DisplayMessage[],
  index: number,
  finalIds: ReadonlySet<string> | Iterable<string> | string | null | undefined,
): boolean {
  const msg = msgs[index];
  if (!msg) return true;

  const ids =
    finalIds instanceof Set
      ? finalIds
      : typeof finalIds === "string"
        ? new Set([finalIds])
        : finalIds == null
          ? new Set<string>()
          : new Set(finalIds);

  if (ids.has(msg.id)) return true;
  if (msg.message_type === "tool_result" && msg.tool_name === "todo_write") return true;
  if (msg.message_type !== "assistant_response") return false;

  const tools = toolsFollowingAssistant(msgs, index);
  // Pure side-channel rounds before the final tail: never surface in the fold.
  if (tools.length > 0 && !hasRealTools(tools)) return true;
  return false;
}
