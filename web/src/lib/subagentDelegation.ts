/** Parse call_agent / call_subagent tool_result rows into per-run card payloads. */

import type { DisplayMessage } from "@/types/message";

export type SubagentDelegationStatus = "running" | "succeeded" | "failed" | "cancelled";

export type SubagentDelegationResult = {
  runId: string;
  agentId: string;
  agentName?: string;
  sessionId?: string;
  output: string;
  status: SubagentDelegationStatus;
  progressMessage?: DisplayMessage | null;
};

function asNonEmptyString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function parseExplicitStatus(rawStatus: unknown): SubagentDelegationStatus | undefined {
  const raw = asNonEmptyString(rawStatus).toLowerCase();
  if (!raw) return undefined;
  if (raw === "running" || raw === "pending" || raw === "queued" || raw === "start") {
    return "running";
  }
  if (raw === "cancelled" || raw === "canceled" || raw === "interrupted") return "cancelled";
  if (raw === "failed" || raw === "error" || raw === "timed_out" || raw === "timeout") {
    return "failed";
  }
  if (raw === "succeeded" || raw === "completed" || raw === "done") return "succeeded";
  return undefined;
}

/** Single canonical status mapper shared by delegation parsing, cards, and WS handlers. */
export function normalizeCanonicalSubagentStatus(
  rawStatus: unknown,
  fallback: SubagentDelegationStatus = "running",
): SubagentDelegationStatus {
  return parseExplicitStatus(rawStatus) ?? fallback;
}

export function isTerminalSubagentDelegationStatus(rawStatus: unknown): boolean {
  const parsed = parseExplicitStatus(rawStatus);
  return parsed === "succeeded" || parsed === "failed" || parsed === "cancelled";
}

function resolveStatus(
  isError: boolean,
  details: string,
  explicit?: unknown,
): SubagentDelegationStatus {
  const parsed = parseExplicitStatus(explicit);
  if (parsed) return parsed;
  if (isError && /cancel/i.test(details)) return "cancelled";
  return isError ? "failed" : "succeeded";
}

type ParsedDelegationRow = SubagentDelegationResult & {
  explicitStatus?: SubagentDelegationStatus;
};

/**
 * delegate / call_subagent persists a tool_result whose details is either a
 * single JSON object ({run_id, agent_id, output, status}) or a legacy JSON
 * array ([{run_id, agent_id, output}, ...]). Expand that into per-run entries
 * so the UI never renders a raw JSON blob card.
 */
function parseCallSubagentDetailsInternal(details: string): ParsedDelegationRow[] | null {
  const text = details.trim();
  if (!text.startsWith("[") && !text.startsWith("{")) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  const rows = Array.isArray(parsed)
    ? parsed
    : parsed && typeof parsed === "object"
      ? [parsed]
      : null;
  if (!rows || rows.length === 0) return null;

  const results: ParsedDelegationRow[] = [];
  for (const item of rows) {
    if (!item || typeof item !== "object") return null;
    const row = item as Record<string, unknown>;
    const runId = asNonEmptyString(row.run_id);
    if (!runId) return null;
    const output = asNonEmptyString(row.output) || asNonEmptyString(row.summary);
    const sessionId = asNonEmptyString(row.session_id) || undefined;
    const explicitStatus = parseExplicitStatus(row.status);
    results.push({
      runId,
      agentId: asNonEmptyString(row.agent_id),
      ...(sessionId ? { sessionId } : {}),
      output,
      status: resolveStatus(false, output, explicitStatus),
      explicitStatus,
    });
  }
  return results;
}

export function parseCallSubagentDetails(details: string): SubagentDelegationResult[] | null {
  const rows = parseCallSubagentDetailsInternal(details);
  if (!rows) return null;
  return rows.map(({ explicitStatus: _unused, ...rest }) => rest);
}

/**
 * When call_subagent is cancelled before per-run results are written, expand
 * cards from the original tool_params.tasks so they stay on the correct turn
 * (instead of EventLog replay pinning them onto the latest message).
 */
export function parseCallSubagentTasks(
  toolParams: unknown,
  opts: { fallbackId: string; details: string; isError: boolean },
): SubagentDelegationResult[] | null {
  if (!toolParams || typeof toolParams !== "object") return null;
  const params = toolParams as Record<string, unknown>;
  const tasks = Array.isArray(params.tasks) ? params.tasks : null;
  const rows: Record<string, unknown>[] = [];
  if (tasks && tasks.length > 0) {
    for (const item of tasks) {
      if (item && typeof item === "object") rows.push(item as Record<string, unknown>);
    }
  } else if (asNonEmptyString(params.agent_id) || asNonEmptyString(params.task)) {
    rows.push({
      ...params,
      agent_id: asNonEmptyString(params.agent_id) || "general",
    });
  }
  if (!rows.length) return null;

  const status = resolveStatus(opts.isError, opts.details, opts.isError ? "cancelled" : undefined);
  return rows.map((row, index) => {
    const agentId = asNonEmptyString(row.agent_id);
    const runId = asNonEmptyString(row.run_id) || `${opts.fallbackId}:${agentId || index}`;
    return {
      runId,
      agentId,
      output: opts.details.trim(),
      status,
    };
  });
}

/**
 * Persist-backed cards come from tool_result only.
 * A live `call_agent` / `call_subagent` tool_call has no run_id / agent_id /
 * output, and would render an empty「子代理 · 已完成」placeholder that
 * vanishes after refresh (tool_call rows are not in history).
 * Incomplete tool_results are also skipped (parse returns []) so a failed
 * call that never started a worker does not open an empty dialog.
 */
export function isSubagentDelegationResult(msg: {
  message_type?: string;
  display_style?: string;
  tool_name?: string | null;
  data?: Record<string, unknown>;
}): boolean {
  if (msg.data?.code === "awaiting_user_input") return false;
  const isResult =
    msg.message_type === "tool_result" || msg.display_style === "tool_result";
  return (
    isResult &&
    (msg.tool_name === "delegate" ||
      msg.tool_name === "call_agent" ||
      msg.tool_name === "call_subagent")
  );
}

function parseSubagentRunRefsInternal(raw: unknown): ParsedDelegationRow[] {
  if (!Array.isArray(raw)) return [];
  const results: ParsedDelegationRow[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const runId = asNonEmptyString(row.run_id);
    if (!runId) continue;
    const output = asNonEmptyString(row.output) || asNonEmptyString(row.summary);
    const sessionId = asNonEmptyString(row.session_id) || undefined;
    const agentName = asNonEmptyString(row.agent_name) || undefined;
    const rawProgress = row.progress_message;
    const progressMessage =
      rawProgress && typeof rawProgress === "object"
        ? (rawProgress as DisplayMessage)
        : undefined;
    const explicitStatus = parseExplicitStatus(row.status);
    results.push({
      runId,
      agentId: asNonEmptyString(row.agent_id),
      ...(agentName ? { agentName } : {}),
      ...(sessionId ? { sessionId } : {}),
      output,
      status: resolveStatus(false, output, explicitStatus),
      explicitStatus,
      ...(progressMessage ? { progressMessage } : {}),
    });
  }
  return results;
}

export function parseSubagentRunRefs(raw: unknown): SubagentDelegationResult[] {
  return parseSubagentRunRefsInternal(raw).map(({ explicitStatus: _unused, ...rest }) => rest);
}

export function parseSubagentDelegationResults(input: {
  toolName: string;
  isError?: boolean;
  runId?: unknown;
  agentId?: unknown;
  agentName?: unknown;
  sessionId?: unknown;
  status?: unknown;
  details: string;
  fallbackId: string;
  toolParams?: unknown;
  subagentRuns?: unknown;
}): SubagentDelegationResult[] {
  const failed = Boolean(input.isError);
  const slim = parseSubagentRunRefsInternal(input.subagentRuns);
  const topLevelExplicit = parseExplicitStatus(input.status);
  const fallbackSessionId = asNonEmptyString(input.sessionId) || undefined;
  const fallbackAgentName = asNonEmptyString(input.agentName) || undefined;

  if (input.toolName === "call_subagent" || input.toolName === "delegate") {
    const multi = parseCallSubagentDetailsInternal(input.details);
    if (multi) {
      const slimByRun = new Map(slim.map((item) => [item.runId, item]));
      return multi.map(({ explicitStatus: itemExplicit, ...item }) => {
        const projected = slimByRun.get(item.runId);
        const sessionId =
          projected?.sessionId ||
          item.sessionId ||
          (multi.length === 1 ? fallbackSessionId : undefined);
        const agentName =
          projected?.agentName ||
          item.agentName ||
          (multi.length === 1 ? fallbackAgentName : undefined);
        // Server-projected `data.subagent_runs` / top-level `data.status` carry
        // authoritative `agent_runs` state and supersede frozen launch JSON in `details`,
        // while empty/missing status strings never mask `isError` or `data.status`.
        const explicitStatus =
          projected?.explicitStatus ??
          (multi.length === 1 ? topLevelExplicit : undefined) ??
          itemExplicit;
        return {
          ...item,
          ...(agentName ? { agentName } : {}),
          ...(sessionId ? { sessionId } : {}),
          ...(projected?.progressMessage ? { progressMessage: projected.progressMessage } : {}),
          status: resolveStatus(failed, item.output || input.details, explicitStatus),
        };
      });
    }
    if (slim.length) {
      return slim.map(({ explicitStatus: itemExplicit, ...item }) => {
        const sessionId = item.sessionId || (slim.length === 1 ? fallbackSessionId : undefined);
        const agentName = item.agentName || (slim.length === 1 ? fallbackAgentName : undefined);
        return {
          ...item,
          ...(agentName ? { agentName } : {}),
          ...(sessionId ? { sessionId } : {}),
          status: resolveStatus(
            failed,
            item.output || input.details,
            itemExplicit ?? (slim.length === 1 ? topLevelExplicit : undefined),
          ),
        };
      });
    }
    const fromTasks = parseCallSubagentTasks(input.toolParams, {
      fallbackId: input.fallbackId,
      details: input.details,
      isError: failed,
    });
    if (fromTasks) return fromTasks;
  }

  const runId = asNonEmptyString(input.runId) || slim[0]?.runId || "";
  const agentId = asNonEmptyString(input.agentId) || slim[0]?.agentId || "";
  const agentName = fallbackAgentName || slim[0]?.agentName;
  const sessionId = fallbackSessionId || slim[0]?.sessionId;
  const progressMessage = slim[0]?.progressMessage;
  // Incomplete / never-executed call: no worker run exists. Emitting a card
  // keyed by the tool_result id renders「子代理 · 失败」and opens empty.
  if (!runId) {
    return [];
  }

  return [
    {
      runId,
      agentId,
      ...(agentName ? { agentName } : {}),
      ...(sessionId ? { sessionId } : {}),
      ...(progressMessage ? { progressMessage } : {}),
      output: input.details.trim(),
      status: resolveStatus(failed, input.details, slim[0]?.explicitStatus ?? topLevelExplicit),
    },
  ];
}

/** Parent-timeline copies of worker rows overwrite style to `subagent`; restore it for the detail dialog. */
export function nativeSubagentTranscriptRow(msg: DisplayMessage): DisplayMessage {
  if (msg.display_style !== "subagent") return msg;
  if (msg.message_type === "tool_result") return { ...msg, display_style: "tool_result" };
  if (msg.message_type === "tool_call") return { ...msg, display_style: "tool_call" };
  if (msg.message_type === "system" && msg.is_error) return { ...msg, display_style: "error" };
  return { ...msg, display_style: "default" };
}

/** Append live parent-stream rows that the REST transcript has not caught up with yet. */
export function mergeSubagentDetailTranscript(
  fetched: DisplayMessage[],
  liveParentRows: DisplayMessage[],
): DisplayMessage[] {
  const seen = new Set(fetched.map((row) => row.id));
  const seenToolCallIds = new Set(
    fetched
      .filter((row) => (row.message_type === "tool_call" || row.display_style === "tool_call") && row.tool_call_id)
      .map((row) => String(row.tool_call_id)),
  );
  const extras: DisplayMessage[] = [];
  for (const row of liveParentRows) {
    // Skip synthetic container lifecycle markers, but preserve canonical persisted error rows.
    if (row.message_type === "system" && !row.is_error) continue;
    if (seen.has(row.id)) continue;
    const restored = nativeSubagentTranscriptRow(row);
    const isPendingCall =
      restored.message_type === "tool_call" || restored.display_style === "tool_call";
    if (isPendingCall && restored.tool_call_id) {
      const callId = String(restored.tool_call_id);
      if (seenToolCallIds.has(callId)) continue;
      seenToolCallIds.add(callId);
    }
    seen.add(row.id);
    extras.push(restored);
  }
  return extras.length ? [...fetched, ...extras] : fetched;
}

export type SubagentTurnSlice = {
  /** Index in `msgs` where the latest turn begins (0 if no user_input boundary exists on page). */
  latestTurnStart: number;
  /** Messages belonging to the latest (current) subagent turn. */
  latestTurn: DisplayMessage[];
};

/**
 * Split a (potentially multi-turn, resumed) subagent transcript at its last
 * `user_input` boundary so the detail dialog's answer/error footer reflects
 * only the latest turn while superseded earlier interruptions stay in-place
 * inside the collapsible process history.
 */
export function splitSubagentLatestTurn(msgs: readonly DisplayMessage[]): SubagentTurnSlice {
  for (let i = msgs.length - 1; i >= 0; i -= 1) {
    const msg = msgs[i];
    if (msg.message_type === "user_input" && msg.data?.skill_restore !== true) {
      return { latestTurnStart: i + 1, latestTurn: msgs.slice(i + 1) };
    }
  }
  return { latestTurnStart: 0, latestTurn: [...msgs] };
}
