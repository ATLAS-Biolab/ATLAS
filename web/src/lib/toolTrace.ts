import type { DisplayMessage } from "@/types/message";

export function isToolResult(msg: DisplayMessage): boolean {
  return msg.message_type === "tool_result" || msg.display_style === "tool_result";
}

export function isPendingToolCall(msg: DisplayMessage): boolean {
  return msg.message_type === "tool_call" || msg.display_style === "tool_call";
}

/** Bare persist wrappers (generic mode) duplicate assistant text and have no tool id. */
export function isToolCallWrapper(msg: DisplayMessage): boolean {
  return isPendingToolCall(msg) && !msg.tool_name && !msg.tool_call_id;
}

export function resolvedToolCallIds(messages: readonly DisplayMessage[]): Set<string> {
  const ids = new Set<string>();
  for (const msg of messages) {
    if (isToolResult(msg) && msg.tool_call_id) {
      ids.add(msg.tool_call_id);
    }
  }
  return ids;
}

export function isUnresolvedToolCall(
  msg: DisplayMessage,
  resolvedIds: ReadonlySet<string>,
): boolean {
  if (isToolCallWrapper(msg) || !isPendingToolCall(msg)) return false;
  if (msg.tool_call_id) return !resolvedIds.has(msg.tool_call_id);
  return Boolean(msg.tool_name);
}

export function jobIsRunning(msg: DisplayMessage): boolean {
  const jobState = String((msg.data?.job as { state?: string } | undefined)?.state || "");
  return jobState === "running" || jobState === "pending";
}

/**
 * Default expand /「进行中」: only the step that is still running.
 * A finished tool_result must not stay open just because it is still the last
 * persisted row while thinking streams as a synthetic message.
 */
export function isTraceStepRunning(
  msg: DisplayMessage,
  opts: {
    querying: boolean;
    lastMessageId?: string | null;
    resolvedCallIds: ReadonlySet<string>;
  },
): boolean {
  if (msg.display_style === "thinking") return Boolean(msg.data?.live);
  if (jobIsRunning(msg)) return true;
  if (opts.querying && isUnresolvedToolCall(msg, opts.resolvedCallIds)) return true;
  if (isToolResult(msg)) return false;
  return Boolean(opts.querying && msg.id === opts.lastMessageId);
}

/** Live turn still has a tool in flight — hide the generic「正在思考」cue. */
export function liveHasInProgressTool(messages: readonly DisplayMessage[]): boolean {
  const resolved = resolvedToolCallIds(messages);
  return messages.some((msg) => isUnresolvedToolCall(msg, resolved) || jobIsRunning(msg));
}

export function isStreamingAssistant(msg: DisplayMessage | undefined): boolean {
  if (!msg) return false;
  return (
    msg.message_type === "assistant_response" &&
    Boolean(msg.display_content?.trim()) &&
    (msg.data?._streaming === true || String(msg.id).startsWith("stream_"))
  );
}

export function isImageGenTrace(msg: DisplayMessage): boolean {
  return (msg.tool_name || "").trim() === "generate_image";
}

/** Workspace path of a finished generate_image result. */
export function imageGenWorkspacePath(msg: DisplayMessage): string {
  if (!isImageGenTrace(msg)) return "";
  const data = msg.data || {};
  if (typeof data.path === "string" && data.path.trim()) return data.path.trim();
  const artifacts = data.artifacts;
  if (!Array.isArray(artifacts)) return "";
  for (const item of artifacts) {
    if (typeof item === "string" && item.trim()) return item.trim();
  }
  return "";
}

/** Pixel size when the tool result recorded it, else parsed from the details line. */
export function imageGenPixelSize(msg: DisplayMessage): { width: number; height: number } | null {
  if (!isImageGenTrace(msg)) return null;
  const data = msg.data || {};
  const width = Number(data.width);
  const height = Number(data.height);
  if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
    return { width, height };
  }
  const details = typeof data.details === "string" ? data.details : "";
  const match = details.match(/\((\d+)x(\d+)\)/);
  if (!match) return null;
  return { width: Number(match[1]), height: Number(match[2]) };
}

/**
 * Text under a tool fold. Running cards auto-open; without this guard the
 * header remark (``data.summary`` / ``display_content``) is painted again as
 * the body because in-flight bash/python cards have no stdout yet.
 */
export function foldTraceBody(msg: DisplayMessage, summary = ""): string {
  const header = summary.trim();
  // The image card owns this tool. The drawing prompt stays off the fold.
  if (isImageGenTrace(msg)) return "";
  // Opening a preview is the action. The header already names the file.
  if ((msg.tool_name || "").trim() === "emit_artifact" && !msg.is_error) return "";
  const details = msg.data?.details;
  if (typeof details === "string" && details.trim() && details.trim() !== header) {
    return details.trim();
  }
  const command = pendingCommandPreview(msg.data?.tool_params);
  if (command && command !== header) return command;
  const text = (msg.display_content || "").trim();
  if (text && text !== header) return text;
  return "";
}

function pendingCommandPreview(params: unknown): string {
  if (!params || typeof params !== "object") return "";
  const rec = params as Record<string, unknown>;
  for (const key of ["command", "code"] as const) {
    const raw = rec[key];
    if (typeof raw === "string" && raw.trim()) return raw.trim();
  }
  return "";
}
