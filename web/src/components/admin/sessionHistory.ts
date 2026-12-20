import type { AdminMessageRow, AdminRunRow } from "@/composables/useAdminMonitoring";
import { hasMessage, t } from "@/i18n";
import { formatCount, formatTokens } from "@/lib/formatNumber";
import {
  formatDateTime,
  formatElapsed,
  formatRunDuration,
  formatTimeOfDay,
} from "@/lib/formatTime";
import { listOutcome, type SessionActivity } from "@/lib/sessionActivity";
import {
  normalizeCanonicalSubagentStatus,
  parseSubagentRunRefs,
} from "@/lib/subagentDelegation";
import { isDelegationToolName, resolveDisplayToolName } from "@/lib/toolDisplay";

/** 助手消息细分 + 角色归类，用于 chip 展示 */
export type DrawerMessageKind =
  | "user"
  | "assistant"
  | "wait"
  | "tool"
  | "final"
  | "compaction"
  | "internal"
  | "system";

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function isSubagentWait(msg: AdminMessageRow): boolean {
  return msg.message_type === "assistant_response" && msg.metadata?.["subagent_wait"] === true;
}

export function isInternalMessage(msg: AdminMessageRow): boolean {
  return Boolean(msg.internal_kind);
}

export function messageKind(msg: AdminMessageRow): DrawerMessageKind {
  if (isInternalMessage(msg)) return "internal";
  switch (msg.message_type) {
    case "user_input":
      return "user";
    case "assistant_response":
      if (isSubagentWait(msg)) return "wait";
      if (msg.has_tool_calls || msg.tool_calls?.length) return "assistant";
      return "final";
    case "tool_call":
    case "tool_result":
      return "tool";
    case "compaction_summary":
      return "compaction";
    default:
      return "system";
  }
}

export function internalKindLabel(kind: string | null | undefined): string {
  if (!kind) return t("admin.drawer.kindInternal");
  const key = `admin.drawer.internal.${kind}`;
  return hasMessage(key) ? t(key) : kind;
}

export function isSubagentCall(msg: AdminMessageRow): boolean {
  return isDelegationToolName(msg.tool_name);
}

export function isSubagentReply(msg: AdminMessageRow): boolean {
  if (msg.message_type !== "assistant_response") return false;
  const m = asRecord(msg.metadata);
  return Boolean(m && (m["subagent"] === true || m["is_subagent"] === true));
}

export function resolvedToolName(msg: AdminMessageRow): string {
  return resolveDisplayToolName({
    tool_name: msg.tool_name,
    tool_params: msg.tool_params,
    data: asRecord(msg.metadata?.["data"]),
  });
}

/** 延迟/MCP 代理工具（tool_name="tool_call"）还原真实工具名。 */
export function deferredToolName(msg: AdminMessageRow): string | null {
  if (msg.tool_name !== "tool_call") return null;
  const resolved = resolvedToolName(msg);
  return resolved && resolved !== "tool_call" ? resolved : null;
}

/** 列表行 / 详情头部的角色描述文案（含工具名 / 内部消息类型）。 */
export function rowLabel(msg: AdminMessageRow): string {
  if (msg.internal_kind) return internalKindLabel(msg.internal_kind);
  switch (msg.message_type) {
    case "user_input":
      return t("common.user");
    case "assistant_response":
      if (isSubagentReply(msg)) return t("admin.drawer.roleSubagent");
      return messageKind(msg) === "final"
        ? t("admin.drawer.finalReply")
        : t("admin.drawer.roleAssistant");
    case "tool_call":
      return isSubagentCall(msg)
        ? t("admin.drawer.subagentCall")
        : resolvedToolName(msg) || t("admin.drawer.toolCall");
    case "tool_result":
      return resolvedToolName(msg) || t("admin.drawer.toolResult");
    case "system":
      return t("admin.drawer.roleSystem");
    case "compaction_summary":
      return t("admin.drawer.compactionSummary");
    default:
      return msg.message_type;
  }
}

export interface SubagentLink {
  run_id: string;
  agent_id: string;
  session_id: string;
  status?: string;
}

export interface EnrichedSubagentLink extends SubagentLink {
  state: string;
  meta: string;
}

function toLinks(raw: unknown): SubagentLink[] {
  const parsed = parseSubagentRunRefs(raw);
  const rawArr = Array.isArray(raw) ? raw : [];
  const rawById = new Map<string, Record<string, unknown>>();
  for (const item of rawArr) {
    const rec = asRecord(item);
    const id = typeof rec?.["run_id"] === "string" ? rec["run_id"].trim() : "";
    if (id && !rawById.has(id)) rawById.set(id, rec!);
  }
  const seen = new Set<string>();
  const links: SubagentLink[] = [];
  for (const ref of parsed) {
    if (!ref.runId || seen.has(ref.runId)) continue;
    seen.add(ref.runId);
    const hasExplicitStatus = Boolean(
      typeof rawById.get(ref.runId)?.["status"] === "string" &&
        String(rawById.get(ref.runId)?.["status"]).trim(),
    );
    links.push({
      run_id: ref.runId,
      agent_id: ref.agentId || ref.runId,
      session_id: ref.sessionId || `web_sub_${ref.runId}`,
      ...(hasExplicitStatus ? { status: ref.status } : {}),
    });
  }
  return links;
}

function linksFromResultPayload(raw: string | null | undefined): SubagentLink[] {
  if (!raw) return [];
  const trimmed = raw.trim();
  if (!trimmed.startsWith("[") && !trimmed.startsWith("{")) return [];
  try {
    const parsed = JSON.parse(trimmed);
    return toLinks(Array.isArray(parsed) ? parsed : [parsed]);
  } catch {
    return [];
  }
}

export function subagentLinks(msg: AdminMessageRow): SubagentLink[] {
  const meta = asRecord(msg.metadata);
  // 异步子代理完成回传写在 model-only user_input（metadata.subagent_result + metadata.subagent_runs）
  if (meta?.["subagent_result"] === true) {
    return toLinks(meta["subagent_runs"]);
  }
  if (!isSubagentCall(msg) || msg.message_type !== "tool_result") return [];
  const data = asRecord(meta?.["data"]);
  if (data) {
    const single = typeof data["run_id"] === "string" ? toLinks([data]) : [];
    if (single.length) return single;
    const fromRuns = toLinks(data["subagent_runs"]);
    if (fromRuns.length) return fromRuns;
  }
  // 历史数据兜底：call_subagent 早期只在 tool_result 正文里落了 JSON
  return linksFromResultPayload(msg.tool_result || msg.content);
}

export function formatRunDurationText(run: AdminRunRow | null | undefined): string {
  if (!run) return "";
  if (run.duration_ms !== null && run.duration_ms !== undefined) {
    return formatLatencyMs(run.duration_ms);
  }
  if (run.state === "running" || run.state === "accepted") {
    return formatElapsed(run.elapsed_seconds);
  }
  return "";
}

export function formatRunMeta(run: AdminRunRow, options?: { includeReason?: boolean }): string {
  const parts: string[] = [activityLabel(run.state)];
  const dur = formatRunDurationText(run);
  if (dur) parts.push(dur);
  const reason = (run.outcome_reason || "").trim();
  const stateNorm = normalizeStatus(run.state);
  if (
    options?.includeReason &&
    reason &&
    reason.toLowerCase() !== String(run.state || "").trim().toLowerCase() &&
    normalizeStatus(reason) !== stateNorm
  ) {
    parts.push(reason);
  }
  return parts.filter(Boolean).join(" · ");
}

export function enrichSubagentLinks(
  msg: AdminMessageRow,
  subagentRunMap: Map<string, AdminRunRow>,
  options?: { includeReason?: boolean },
): EnrichedSubagentLink[] {
  return subagentLinks(msg).map((link) => {
    const run = subagentRunMap.get(link.run_id);
    const state = run?.state || link.status || "done";
    const meta = run
      ? formatRunMeta(run, options)
      : link.status
        ? activityLabel(link.status)
        : "";
    return {
      ...link,
      agent_id: run?.agent_id || link.agent_id,
      session_id: run?.session_id || link.session_id,
      state,
      meta,
    };
  });
}

export interface StepUsage {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  reasoning_tokens?: number;
}

export function stepUsage(msg: AdminMessageRow): StepUsage | null {
  const rec = asRecord(msg.metadata?.["usage"]);
  if (!rec) return null;
  const prompt = Number(rec["prompt_tokens"] || 0);
  const completion = Number(rec["completion_tokens"] || 0);
  const cached = Number(rec["cached_tokens"] || 0);
  const reasoning = Number(rec["reasoning_tokens"] || 0);
  if (!prompt && !completion && !cached && !reasoning) return null;
  return {
    prompt_tokens: prompt,
    completion_tokens: completion,
    cached_tokens: cached,
    reasoning_tokens: reasoning,
  };
}

export function formatUsageBreakdown(usage: StepUsage | null | undefined): string {
  if (!usage) return "";
  const parts = [
    t("admin.drawer.usageDetail", {
      prompt: formatCount(usage.prompt_tokens),
      completion: formatCount(usage.completion_tokens),
    }),
  ];
  if (usage.cached_tokens) {
    parts.push(t("admin.drawer.usageCached", { cached: formatCount(usage.cached_tokens) }));
  }
  if (usage.reasoning_tokens) {
    parts.push(
      t("admin.drawer.usageReasoning", { reasoning: formatCount(usage.reasoning_tokens) }),
    );
  }
  return parts.join(" · ");
}

export function stepDurationMs(msg: AdminMessageRow): number | null {
  const raw = msg.metadata?.["duration_ms"];
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) return null;
  return Math.round(raw);
}

export function formatLatencyMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (Math.round(ms / 100) < 100) return `${(ms / 1000).toFixed(1)}s`;
  return formatRunDuration(ms) || `${Math.round(ms / 1000)}s`;
}

const KNOWN_SUBAGENT_STATUSES = new Set([
  "running",
  "pending",
  "queued",
  "start",
  "cancelled",
  "canceled",
  "interrupted",
  "failed",
  "error",
  "timed_out",
  "timeout",
  "succeeded",
  "completed",
  "done",
]);

function normalizeStatus(raw: SessionActivity | string | undefined): SessionActivity {
  const val = String(raw || "").trim().toLowerCase();
  if (!val || val === "idle") return "idle";
  if (val === "needs_auth" || val === "needs_answer") return val;
  if (val === "interrupted" || val === "cancelled" || val === "failed" || val === "done") {
    return val;
  }
  if (val === "running" || val === "accepted") return "running";
  if (KNOWN_SUBAGENT_STATUSES.has(val)) {
    const canonical = normalizeCanonicalSubagentStatus(val, "running");
    return canonical === "succeeded" ? "done" : canonical;
  }
  return "idle";
}

export function activityLabel(activity: SessionActivity | string | undefined): string {
  const normalized = normalizeStatus(activity);
  if (normalized === "running") return t("runtime.outcome.running");
  const outcome = listOutcome(normalized);
  if (outcome) return t(`runtime.outcome.${outcome.key}`);
  return t("admin.monitoring.activityIdle");
}

export function activityTone(
  activity: SessionActivity | string | undefined,
): "ok" | "warn" | "err" | "run" | "idle" {
  const normalized = normalizeStatus(activity);
  if (normalized === "running") return "run";
  const outcome = listOutcome(normalized);
  if (!outcome) return "idle";
  if (outcome.tone === "done") return "ok";
  if (outcome.tone === "wait") return "warn";
  return "err";
}

/** 匹配某轮次对应的 AgentRun：优先 user_message_id，其次兼容无该字段的历史/wake 运行。 */
export function matchRunForRound(input: {
  turnStartId: string;
  startIndex: number;
  endIndex: number;
  startTimeMs: number;
  isLastRound: boolean;
  runs: AdminRunRow[];
  assignedRunIds: Set<string>;
  runByUserMsg: Map<string, AdminRunRow>;
}): AdminRunRow | null {
  const exact = input.runByUserMsg.get(input.turnStartId);
  if (exact && !input.assignedRunIds.has(exact.run_id)) {
    input.assignedRunIds.add(exact.run_id);
    return exact;
  }
  for (let i = input.runs.length - 1; i >= 0; i -= 1) {
    const run = input.runs[i]!;
    if (run.user_message_id || input.assignedRunIds.has(run.run_id)) continue;
    const isActive = run.state === "running" || run.state === "accepted";
    if (isActive) {
      if (input.isLastRound) {
        input.assignedRunIds.add(run.run_id);
        return run;
      }
      continue;
    }
    if (run.last_message_index >= input.startIndex && run.last_message_index <= input.endIndex) {
      if (run.last_message_index === 0 && input.startIndex === 0 && Number.isFinite(input.startTimeMs)) {
        const runTs = Date.parse(run.started_at);
        if (Number.isFinite(runTs) && Math.abs(runTs - input.startTimeMs) > 60_000) continue;
      }
      input.assignedRunIds.add(run.run_id);
      return run;
    }
  }
  return null;
}

export function isBinaryLike(text: string): boolean {
  if (!text) return false;
  const sigs = ["\u001f\u008b", "PK\u0003\u0004", "\u0089PNG", "GIF8"];
  for (const sig of sigs) {
    if (text.startsWith(sig)) return true;
  }
  const sample = text.slice(0, 512);
  let nonPrintable = 0;
  for (const ch of sample) {
    const code = ch.charCodeAt(0);
    if (code < 32 && code !== 9 && code !== 10 && code !== 13) nonPrintable++;
    if (code === 0xfffd) nonPrintable++;
  }
  return sample.length > 0 && nonPrintable / sample.length > 0.1;
}

export function sanitizeText(text: string): string {
  if (!text) return "";
  if (isBinaryLike(text)) {
    return t("admin.sessionHistory.binaryCollapsed", { chars: formatCount(text.length) });
  }
  return text;
}

/** 粗判是否更像 Markdown（而非 JSON / 纯日志） */
export function looksLikeMarkdown(text: string | null | undefined): boolean {
  if (!text) return false;
  const sample = text.trim();
  if (!sample || sample.startsWith("{") || sample.startsWith("[")) return false;
  return (
    /^#{1,6}\s/m.test(sample) ||
    /^\s*[-*+]\s/m.test(sample) ||
    /```/.test(sample) ||
    /\*\*[^*]+\*\*/.test(sample) ||
    /^\s*\d+\.\s/m.test(sample)
  );
}

export interface MessageTelemetryItem {
  key: string;
  label: string;
  isError?: boolean;
}

export function messageTelemetry(msg: AdminMessageRow): MessageTelemetryItem[] {
  const items: MessageTelemetryItem[] = [];
  if (msg.is_error) items.push({ key: "err", label: t("admin.drawer.execError"), isError: true });
  if (msg.created_at) {
    items.push({ key: "time", label: formatDateTime(msg.created_at) || msg.created_at });
  }
  const meta = asRecord(msg.metadata);
  const mid = meta?.["model_id"] ?? meta?.["vision_model_id"];
  if (typeof mid === "string" && mid) items.push({ key: "model", label: mid });
  if (deferredToolName(msg)) {
    items.push({ key: "proxy", label: t("admin.drawer.wrappedTool", { proxy: msg.tool_name }) });
  }
  const dur = formatLatencyMs(stepDurationMs(msg));
  if (dur) items.push({ key: "duration", label: dur });
  const usage = formatUsageBreakdown(stepUsage(msg));
  if (usage) items.push({ key: "usage", label: usage });
  const fr = meta?.["finish_reason"];
  if (typeof fr === "string" && fr) items.push({ key: "finish", label: fr });
  if (msg.is_superseded) items.push({ key: "sup", label: t("admin.drawer.supersededBadge") });
  return items;
}

export interface StepViewModel {
  msg: AdminMessageRow;
  kind: DrawerMessageKind;
  label: string;
  summary: string;
  timeText: string;
  metricText: string;
  links: EnrichedSubagentLink[];
}

export interface TurnViewModel {
  key: string;
  turnStartId: string;
  turnNumber: number;
  startIndex: number;
  endIndex: number;
  startTimeMs: number;
  userMsg: AdminMessageRow | null;
  finalReply: AdminMessageRow | null;
  steps: StepViewModel[];
  superseded: StepViewModel[];
  subagentCount: number;
  run: AdminRunRow | null;
  durationText: string;
  tocLabel: string;
  tocTitle: string;
}

function buildStepSummary(msg: AdminMessageRow, links: EnrichedSubagentLink[]): string {
  if (links.length > 0) return "";
  const raw = msg.preview || msg.display_content || msg.content || "";
  const text = sanitizeText(String(raw)).replace(/\s+/g, " ").trim();
  const toolName = resolvedToolName(msg);
  if (text && text !== toolName && text !== msg.tool_name) {
    return text.length > 96 ? `${text.slice(0, 96)}…` : text;
  }
  if (msg.message_type === "assistant_response") {
    if (msg.has_reasoning) return t("admin.drawer.thinkingProcess");
    if (msg.has_tool_calls || msg.tool_calls?.length) return t("admin.drawer.toolCall");
  }
  return "";
}

function buildStepMetric(msg: AdminMessageRow): string {
  const dur = stepDurationMs(msg);
  if (dur !== null) return formatLatencyMs(dur);
  const usage = stepUsage(msg);
  if (usage) return formatTokens(usage.prompt_tokens + usage.completion_tokens);
  return "";
}

function toStepVm(msg: AdminMessageRow, subMap: Map<string, AdminRunRow>): StepViewModel {
  const links = msg.is_superseded ? [] : enrichSubagentLinks(msg, subMap);
  return {
    msg,
    kind: messageKind(msg),
    label: rowLabel(msg),
    summary: buildStepSummary(msg, links),
    timeText: msg.created_at ? formatTimeOfDay(msg.created_at) || "" : "",
    metricText: buildStepMetric(msg),
    links,
  };
}

function isFinalCandidate(msg: AdminMessageRow): boolean {
  if (msg.message_type !== "assistant_response") return false;
  if (isSubagentWait(msg)) return false;
  if (msg.has_tool_calls || msg.tool_calls?.length) return false;
  return Boolean((msg.content || msg.display_content || msg.preview || "").trim());
}

/** 按轮次组装对话视图：隐藏内部行、折叠已替换历史、分离最终回复与执行过程。 */
export function buildSessionThread(input: {
  messages: AdminMessageRow[];
  runs: AdminRunRow[];
  subagentRuns: AdminRunRow[];
}): { turns: TurnViewModel[]; unlinkedSubagents: AdminRunRow[] } {
  const subMap = new Map<string, AdminRunRow>();
  for (const run of input.subagentRuns) subMap.set(run.run_id, run);
  const runByUserMsg = new Map<string, AdminRunRow>();
  for (const run of input.runs) {
    if (run.user_message_id) runByUserMsg.set(run.user_message_id, run);
  }

  const rawTurns: Array<{
    key: string;
    turnStartId: string;
    turnNumber: number;
    userMsg: AdminMessageRow | null;
    bodyMsgs: AdminMessageRow[];
    superseded: StepViewModel[];
    startIndex: number;
    endIndex: number;
    startTimeMs: number;
  }> = [];
  let pendingSuperseded: StepViewModel[] = [];
  let turnCounter = 0;

  const ensureTurn = (startMsg?: AdminMessageRow) => {
    if (startMsg) {
      turnCounter += 1;
      const turn = {
        key: startMsg.id,
        turnStartId: startMsg.id,
        turnNumber: turnCounter,
        userMsg: startMsg,
        bodyMsgs: [] as AdminMessageRow[],
        superseded: [...pendingSuperseded],
        startIndex: startMsg.message_index,
        endIndex: startMsg.message_index,
        startTimeMs: Date.parse(startMsg.created_at),
      };
      pendingSuperseded = [];
      rawTurns.push(turn);
      return turn;
    }
    if (rawTurns.length === 0) {
      rawTurns.push({
        key: "preamble",
        turnStartId: "",
        turnNumber: 0,
        userMsg: null,
        bodyMsgs: [],
        superseded: [...pendingSuperseded],
        startIndex: Number.POSITIVE_INFINITY,
        endIndex: -1,
        startTimeMs: Number.NaN,
      });
      pendingSuperseded = [];
    } else if (pendingSuperseded.length) {
      rawTurns[rawTurns.length - 1]!.superseded.push(...pendingSuperseded);
      pendingSuperseded = [];
    }
    return rawTurns[rawTurns.length - 1]!;
  };

  for (const msg of input.messages) {
    if (isInternalMessage(msg)) continue;
    if (msg.is_superseded) {
      pendingSuperseded.push(toStepVm(msg, subMap));
      continue;
    }
    const isStart =
      typeof msg.is_turn_start === "boolean"
        ? msg.is_turn_start
        : msg.message_type === "user_input";
    if (isStart) {
      ensureTurn(msg);
      continue;
    }
    const turn = ensureTurn();
    turn.bodyMsgs.push(msg);
    turn.startIndex = Math.min(turn.startIndex, msg.message_index);
    turn.endIndex = Math.max(turn.endIndex, msg.message_index);
  }
  if (pendingSuperseded.length) ensureTurn();

  const linkedRunIds = new Set<string>();
  const turns: TurnViewModel[] = [];
  for (const raw of rawTurns) {
    if (!raw.userMsg && !raw.bodyMsgs.length && !raw.superseded.length) continue;
    let finalIdx = -1;
    for (let i = raw.bodyMsgs.length - 1; i >= 0; i -= 1) {
      if (isFinalCandidate(raw.bodyMsgs[i]!)) {
        finalIdx = i;
        break;
      }
    }
    const finalReply = finalIdx >= 0 ? raw.bodyMsgs[finalIdx]! : null;
    const steps: StepViewModel[] = [];
    const turnSubIds = new Set<string>();
    for (let i = 0; i < raw.bodyMsgs.length; i += 1) {
      if (i === finalIdx) continue;
      const vm = toStepVm(raw.bodyMsgs[i]!, subMap);
      for (const link of vm.links) {
        linkedRunIds.add(link.run_id);
        turnSubIds.add(link.run_id);
      }
      steps.push(vm);
    }
    const rawUser = raw.userMsg
      ? sanitizeText(
          String(raw.userMsg.preview || raw.userMsg.content || raw.userMsg.display_content || ""),
        )
          .replace(/\s+/g, " ")
          .trim()
      : "";
    const tocTitle = rawUser || t("admin.drawer.preamble");
    const tocLabel = tocTitle.length > 36 ? `${tocTitle.slice(0, 36)}…` : tocTitle;
    turns.push({
      key: raw.key,
      turnStartId: raw.turnStartId,
      turnNumber: raw.turnNumber,
      startIndex: raw.startIndex,
      endIndex: raw.endIndex,
      startTimeMs: raw.startTimeMs,
      userMsg: raw.userMsg,
      finalReply,
      steps,
      superseded: raw.superseded,
      subagentCount: turnSubIds.size,
      run: null,
      durationText: "",
      tocLabel,
      tocTitle,
    });
  }

  const assignedRunIds = new Set<string>();
  const lastTurnIdx = turns.reduce((acc, item, idx) => (item.turnStartId ? idx : acc), -1);
  for (let i = 0; i < turns.length; i += 1) {
    const turn = turns[i]!;
    if (!turn.turnStartId) continue;
    const run = matchRunForRound({
      turnStartId: turn.turnStartId,
      startIndex: turn.startIndex,
      endIndex: turn.endIndex,
      startTimeMs: turn.startTimeMs,
      isLastRound: i === lastTurnIdx,
      runs: input.runs,
      assignedRunIds,
      runByUserMsg,
    });
    turn.run = run;
    turn.durationText = formatRunDurationText(run);
  }

  return {
    turns,
    unlinkedSubagents: input.subagentRuns.filter((run) => !linkedRunIds.has(run.run_id)),
  };
}
