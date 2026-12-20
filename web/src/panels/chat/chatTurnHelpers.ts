import { t } from "@/i18n";
import type { MessageAttachment } from "@/components/ChatAttachmentStrip.vue";
import type { ComposerMention } from "@/composables/useComposerContext";
import { streamErrorText as wsErrorText } from "@/composables/useSessionStream";
import { shouldRenderMarkdown } from "@/composables/useMarkdownRender";
import {
  isComposerInput,
  isInteractiveUiKind,
  isUiInput,
  looksLikeSubmittedForm,
  parseFeedbackReplyItems,
  type FeedbackReplyItem,
} from "@/lib/chatUiKind";
import {
  asContinueRail,
  parseContinueRail,
  stripContinueRail,
  type ContinueRail as ContinueRailData,
} from "@/lib/continueRail";
import { fileTypeIcon } from "@/lib/fileTypeIcon";
import {
  findFinalResponses,
  joinFinalResponseText,
  shouldOmitFromProcessFold,
} from "@/lib/finalResponse";
import { isJobCallbackNotice } from "@/lib/jobCallback";
import { resourceKindIcon } from "@/lib/resourceKindIcon";
import { subagentTranscriptSessionId } from "@/lib/sessionId";
import {
  isSubagentDelegationResult,
  parseSubagentDelegationResults,
} from "@/lib/subagentDelegation";
import {
  isThinkingTrace,
  liveThinkingHostIndex,
  liveThinkingTrace,
  makeThinkingMessage,
  thinkingCanExpand,
  thinkingIdFor,
  thinkingRowForMessage,
} from "@/lib/thinkingTrace";
import {
  isDelegationToolName,
  isSilentStatusTool,
  resolveDisplayToolName,
  toolMetaForMessage,
} from "@/lib/toolDisplay";
import {
  foldTraceBody,
  isImageGenTrace,
  isPendingToolCall,
  isToolCallWrapper,
  isToolResult,
  isUnresolvedToolCall,
} from "@/lib/toolTrace";
import {
  isSkillRestoreMessage,
  projectUserMessage,
  userMessageCopyText,
  type UserMessageMention,
  type UserMessageProjection,
} from "@/lib/userMessageDisplay";
import type { DisplayMessage, UiBlock } from "@/types/message";
import type { SubagentRunState } from "@/types/stream";

export interface TurnSelection {
  groupOf: (messageId: string) => string | null;
  enabled: (groupId: string) => boolean;
  checked: (groupId: string) => boolean;
  toggle: (groupId: string) => void;
}

export type UserChatTurn = {
  id: string;
  role: "user";
  msg: DisplayMessage;
  projection: UserMessageProjection;
  copyText: string;
  /** Structured ask_user / feedback reply for card rendering (wire text unchanged). */
  feedbackReply?: { kind: string; items: FeedbackReplyItem[] } | null;
};

export type AgentChatTurn = {
  id: string;
  role: "agent";
  messages: DisplayMessage[];
  isLive: boolean;
  /** Trailing final-eligible assistant texts (body + courtesy coda), in order. */
  finalMsgs: DisplayMessage[];
  /** Last final message; convenience for truthy checks / copy id. */
  finalMsg: DisplayMessage | null;
  /** Joined final text for a single copy action. */
  finalCopyText: string;
  /** Tool/thinking steps folded under "已处理". */
  processMsgs: DisplayMessage[];
  /** Explicit error rows surfaced directly when hideProcess hides the fold. */
  errorMsgs: DisplayMessage[];
  /** Current-round thinking that is not yet persisted on an assistant. */
  liveThinking: DisplayMessage | null;
  /** Successful display chat_ui (table/links/…) — below final answer, outside fold. */
  displayUiMsgs: DisplayMessage[];
  /** Unanswered feedback.* / workflow.node_editor — shown outside the fold. */
  interactiveUiMsgs: DisplayMessage[];
  /** Set when the next user turn is the feedback reply; UI block is hidden. */
  feedbackAnswer: string | null;
  /** Parsed from feedbackAnswer for process-fold summary. */
  feedbackItems: FeedbackReplyItem[];
  /** True when the user moved on via composer instead of submitting the form. */
  feedbackSkipped: boolean;
  /** Clickable next-step rail projected from the final reply (hidden when HITL). */
  continueRail: ContinueRailData | null;
  /** User message or job wake that opened this turn. */
  startedAt?: string;
  /** Last persisted row in the turn; the clock under the final reply. */
  finishedAt?: string;
};

export type ChatTurn = UserChatTurn | AgentChatTurn;

export type SubagentCard = {
  runId: string;
  agentId: string;
  /** Server-supplied display name (avoids flashing raw agent_id before /api/agents resolves). */
  agentName?: string;
  /** Underlying transcript session id (may differ from `web_sub_{runId}` on resumed runs). */
  sessionId?: string;
  status: string;
  /** Final sub-agent answer (fallback if transcript fetch misses it). */
  content: string;
  /** Latest short progress line (assistant / tool), replaced as new events arrive. */
  progress: string;
  /** Index in turn.messages where this run first appears (timeline anchor). */
  anchorIndex: number;
};

export type ProcessTimelineItem =
  | { key: string; kind: "msg"; msg: DisplayMessage }
  | { key: string; kind: "subagent"; card: SubagentCard };

export type LiveTimelineItem =
  | { key: string; kind: "trace"; msg: DisplayMessage }
  | { key: string; kind: "error"; msg: DisplayMessage }
  | { key: string; kind: "agent"; msg: DisplayMessage }
  | { key: string; kind: "notice"; text: string }
  | { key: string; kind: "subagent"; card: SubagentCard };

export type CompletedHideProcessItem =
  | { key: string; kind: "agent"; msg: DisplayMessage; finalIndex: number }
  | { key: string; kind: "notice"; text: string }
  | { key: string; kind: "error"; msg: DisplayMessage };

export interface RenderKindContext {
  querying?: boolean;
  resolvedCallIds: Set<string>;
}

export function userMentionIcon(mention: UserMessageMention): string {
  if (mention.kind === "agent_profile") return resourceKindIcon("agent_profile");
  if (mention.kind === "workspace_path") return fileTypeIcon(mention.label).name;
  return resourceKindIcon(mention.resource_kind);
}

export function mentionChipIcon(mention: ComposerMention): string {
  if (mention.kind === "agent_profile") return resourceKindIcon("agent_profile");
  if (mention.kind === "workspace_path") return resourceKindIcon("workspace_path");
  return resourceKindIcon(mention.resource_kind);
}

/** Unified workspace attachments projected onto the message by the BFF. */
export function messageAttachments(msg: DisplayMessage): MessageAttachment[] {
  const raw = msg.data?.attachments;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (item): item is MessageAttachment =>
      Boolean(item) &&
      typeof item === "object" &&
      (typeof (item as MessageAttachment).path === "string" ||
        typeof (item as MessageAttachment).resource_id === "string"),
  );
}

export function isInheritedMessage(msg: DisplayMessage): boolean {
  return Boolean(msg.data?.fork_source_message_id);
}

export function sourceUi(msg: DisplayMessage): UiBlock | null {
  const ui = msg.data?.ui;
  if (!ui || typeof ui !== "object") return null;
  const kind = (ui as UiBlock).kind;
  return typeof kind === "string" && kind ? (ui as UiBlock) : null;
}

export function uiBlock(msg: DisplayMessage): UiBlock | null {
  const ui = msg.data?.ui as UiBlock | undefined;
  if (ui && isInheritedMessage(msg) && isInteractiveUiKind(ui.kind)) {
    return {
      kind: "info",
      payload: { body: String(ui.payload.prompt || ui.payload.title || t("chat.fork.historyOnly")) },
    };
  }
  return ui || null;
}

export function useMarkdown(msg: DisplayMessage): boolean {
  return shouldRenderMarkdown(msg.message_type, msg.is_error);
}

export function isInteractiveUiMessage(msg: DisplayMessage): boolean {
  const kind = sourceUi(msg)?.kind;
  return Boolean(kind && isInteractiveUiKind(kind));
}

/** Successful non-interactive chat_ui (table/links/…) — surface outside the fold. */
export function isDisplayUiMessage(msg: DisplayMessage): boolean {
  if (msg.is_error || isInteractiveUiMessage(msg)) return false;
  const ui = uiBlock(msg);
  return ui != null && !isInteractiveUiKind(ui.kind);
}

export function isTool(msg: DisplayMessage): boolean {
  return isToolResult(msg);
}

export function isDedicatedToolRow(msg: DisplayMessage): boolean {
  return isTool(msg) || isPendingToolCall(msg);
}

export function isTodoWriteTrace(msg: DisplayMessage): boolean {
  if (!isDedicatedToolRow(msg)) return false;
  if (msg.tool_name === "todo_write") return true;
  // Never render pending ephemeral tool_call pills for UI-surface/hidden tools
  // (`ask_user`, `chat_ui`, `memory_remember`); their completed results render via `uiBlock`.
  return isPendingToolCall(msg) && isSilentStatusTool(msg.tool_name);
}

export function isSubagentDelegationTrace(msg: DisplayMessage): boolean {
  return !isInheritedMessage(msg) && isDedicatedToolRow(msg) && isDelegationToolName(msg.tool_name);
}

/** Short one-line label for fold headers (not the full stdout body). */
export function traceSummary(msg: DisplayMessage): string {
  if (isThinkingTrace(msg)) return "";
  const fromData = msg.data?.summary;
  if (typeof fromData === "string" && fromData.trim()) {
    return fromData.trim();
  }
  const text = (msg.display_content || "").trim();
  if (!text) return "";
  // If display_content is the full details dump, prefer first line only.
  const first = text.split("\n")[0]?.trim() || "";
  return first.length > 160 ? `${first.slice(0, 157)}...` : first;
}

export function traceBody(msg: DisplayMessage): string {
  return foldTraceBody(msg, traceSummary(msg));
}

export function traceHasBody(msg: DisplayMessage): boolean {
  if (thinkingCanExpand(msg)) return true;
  if (traceBody(msg)) return true;
  // History rows omit tool details/tool_params until clicked; keep the same
  // expand affordance as live mode so clicking hydrates the full body on demand.
  if (
    Boolean(msg.data?.details_omitted) &&
    !isImageGenTrace(msg) &&
    !((msg.tool_name || "").trim() === "emit_artifact" && !msg.is_error)
  ) {
    return true;
  }
  return false;
}

// Message classification for chat turns (trace / agent / error / skip)
// tool_result → folded tool card. unresolved tool_call → loading card.
// generic persist wrappers (no tool_name) still skip: they duplicate assistant text.
export function renderKind(
  msg: DisplayMessage,
  ctx: RenderKindContext,
): "user" | "trace" | "error" | "agent" | "skip" {
  // 辅助视觉的分析只给主模型看，不进对话气泡。
  if (msg.message_type === "vision_analysis") return "skip";
  // 作业完成指令只给模型看，不能进「已处理」。
  if (isJobCallbackNotice(msg)) return "skip";
  // HITL 暂停时为同轮后续未执行调用写入的协议配对占位，仅给模型看。
  if (msg.data?.code === "awaiting_user_input") return "skip";
  if (msg.message_type === "user_input") {
    return isSkillRestoreMessage(msg) ? "skip" : "user";
  }
  // Sub-agent stream/status → card UI only (never inline tools / intermediate text).
  if (msg.display_style === "subagent") return "skip";
  // interactive UI payloads (e.g. chat_ui tables/forms) render inline, never folded.
  if (uiBlock(msg)) return "agent";
  // tool results (incl. failures) fold into a trace card — but only if there
  // is something to show; empty tool rows would otherwise be blank boxes.
  if (isTool(msg)) return msg.tool_name || traceBody(msg) ? "trace" : "skip";
  if (isToolCallWrapper(msg)) return "skip";
  if (isPendingToolCall(msg)) {
    // Ephemeral loading rows: hide once the matching result arrives, or when
    // the query ends (they are not part of persisted history).
    if (!ctx.querying) return "skip";
    return isUnresolvedToolCall(msg, ctx.resolvedCallIds) ? "trace" : "skip";
  }
  if (msg.display_style === "thinking") return thinkingCanExpand(msg) ? "trace" : "skip";
  if (msg.display_style === "compaction" || msg.message_type === "compaction_summary") {
    return "trace";
  }
  if (msg.is_error) return "error";
  if (!msg.display_content?.trim()) return "skip";
  return "agent";
}

export function toolMeta(
  msg: DisplayMessage,
  resolvedCallIds: Set<string>,
  pendingOverride?: boolean,
): { label: string; icon: string } {
  const pending = pendingOverride ?? isUnresolvedToolCall(msg, resolvedCallIds);
  return toolMetaForMessage(msg, pending);
}

export function permissionOutcomeTitle(msg: DisplayMessage): string | null {
  const code = String(msg.data?.code || "");
  const name = resolveDisplayToolName(msg);
  if (code === "user_declined") {
    return name ? t("enums.tool.declinedNamed", { name }) : t("enums.tool.declined");
  }
  if (code === "permission_timeout") {
    return name ? t("enums.tool.timeoutNamed", { name }) : t("enums.tool.timeout");
  }
  if (code === "policy_denied" || code === "permission_denied") {
    return name ? t("enums.tool.deniedNamed", { name }) : t("enums.tool.denied");
  }
  return null;
}

// Shell commands frequently exit non-zero during normal exploration (e.g. ls/grep/test);
// the agent still receives `is_error=true`, while the chat trace avoids alarming red styling.
const NON_ALARM_ERROR_TOOLS = new Set(["bash", "shell"]);

export function isErrorTrace(msg: DisplayMessage): boolean {
  const code = String(msg.data?.code || "");
  if (
    code === "user_declined" ||
    code === "permission_timeout" ||
    code === "policy_denied" ||
    code === "permission_denied"
  ) {
    return true;
  }
  if (!msg.is_error) return false;
  if (NON_ALARM_ERROR_TOOLS.has(resolveDisplayToolName(msg).toLowerCase())) {
    return false;
  }
  return true;
}

export function traceTitle(msg: DisplayMessage, resolvedCallIds: Set<string>): string {
  if (msg.display_style === "thinking") return t("chat.trace.thinking");
  if (msg.display_style === "compaction" || msg.message_type === "compaction_summary") {
    return t("chat.trace.compaction");
  }
  if (msg.data?.code === "user_skipped") {
    if (msg.tool_name === "project_dispatch") return t("enums.tool.projectDispatchSkipped");
    if (msg.tool_name === "project_create") return t("enums.tool.projectCreateSkipped");
  }
  const outcomeTitle = permissionOutcomeTitle(msg);
  if (outcomeTitle) return outcomeTitle;
  return toolMeta(msg, resolvedCallIds).label;
}

export function traceIcon(msg: DisplayMessage, resolvedCallIds: Set<string>): string {
  if (msg.display_style === "thinking") return "i-brain";
  return toolMeta(msg, resolvedCallIds).icon;
}

/** `extra_data.degraded=true` — the tool answered with an explicit downgrade
 * (MCP client off / server unreachable, MCP-7), never a fake success. */
export function isDegradedTrace(msg: DisplayMessage): boolean {
  return msg.data?.degraded === true;
}

export function errorMessageText(msg: DisplayMessage): string {
  const rawCode = msg.data?.error_code;
  const code = typeof rawCode === "string" ? rawCode.trim() : "";
  if (code) {
    return wsErrorText({ code, message: msg.display_content });
  }
  return msg.display_content || t("common.error.generic");
}

export function assistantVisibleText(text: string | undefined): string {
  return stripContinueRail(text || "");
}

export function continueRailFromMessages(msgs: DisplayMessage[]): ContinueRailData | null {
  for (let i = msgs.length - 1; i >= 0; i -= 1) {
    const msg = msgs[i];
    if (isInheritedMessage(msg) || msg.message_type !== "assistant_response") continue;
    const fromData = asContinueRail(msg.data?.continue_rail);
    if (fromData) return fromData;
    const parsed = parseContinueRail(msg.display_content || "");
    if (parsed) return parsed;
  }
  return null;
}

export function isDreamProactiveMessage(msg: DisplayMessage): boolean {
  return String(msg.data?.source || "") === "assistant_dream";
}

export function parseMessageTime(iso?: string): number | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? null : ms;
}

export function earliestCreatedAt(messages: DisplayMessage[]): string | undefined {
  for (const msg of messages) {
    if (msg.created_at) return msg.created_at;
  }
  return undefined;
}

export function latestCreatedAt(messages: DisplayMessage[]): string | undefined {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const stamp = messages[i]?.created_at;
    if (stamp) return stamp;
  }
  return undefined;
}

export function subagentSessionId(runId: string, explicitSessionId?: string): string {
  const explicit = (explicitSessionId || "").trim();
  return explicit || subagentTranscriptSessionId(runId);
}

export function preferSubagentStatus(current: string, next: string): string {
  const rank = (status: string) => {
    const s = status.toLowerCase();
    if (s === "failed" || s === "error" || s === "timed_out" || s === "timeout") return 3;
    if (s === "cancelled" || s === "canceled" || s === "interrupted") return 3;
    if (s === "succeeded" || s === "done" || s === "completed") return 2;
    if (s === "running" || s === "start" || s === "pending" || s === "queued") return 1;
    return 0;
  };
  return rank(next) >= rank(current) ? next : current;
}

export function normalizeSubagentStatus(status: string): string {
  const s = status.toLowerCase();
  if (s === "start" || s === "pending" || s === "queued") return "running";
  if (s === "done" || s === "completed") return "succeeded";
  if (s === "error" || s === "timed_out" || s === "timeout") return "failed";
  if (s === "canceled" || s === "interrupted") return "cancelled";
  return s || "running";
}

export function subagentStateLabel(status: string): string {
  const s = normalizeSubagentStatus(status);
  if (s === "running") return t("enums.subagentState.running");
  if (s === "succeeded") return t("enums.subagentState.succeeded");
  if (s === "failed") return t("enums.subagentState.failed");
  if (s === "cancelled") return t("enums.subagentState.cancelled");
  return status || t("enums.subagentState.running");
}

const SUBAGENT_META_MAX = 56;

export function clampSubagentMeta(text: string): string {
  const line = text.replace(/\s+/g, " ").trim();
  if (!line) return "";
  return line.length > SUBAGENT_META_MAX ? `${line.slice(0, SUBAGENT_META_MAX - 1)}…` : line;
}

/** Live / interrupted card meta: latest progress or partial result, short. */
export function subagentLivePreview(card: SubagentCard): string {
  const s = normalizeSubagentStatus(card.status);
  if (s === "running" || s === "cancelled" || s === "failed") {
    return clampSubagentMeta(card.progress || card.content);
  }
  return "";
}

export function subagentToolLabel(msg: DisplayMessage, resolvedCallIds: Set<string>): string {
  if (msg.data?.code === "user_skipped") {
    if (msg.tool_name === "project_dispatch") return t("enums.tool.projectDispatchSkipped");
    if (msg.tool_name === "project_create") return t("enums.tool.projectCreateSkipped");
  }
  const outcomeTitle = permissionOutcomeTitle(msg);
  if (outcomeTitle) return outcomeTitle;
  const isCall = msg.message_type === "tool_call" || msg.display_style === "tool_call";
  return toolMeta(msg, resolvedCallIds, isCall).label;
}

/** Shared formatter for live stream rows AND server-projected progress_message snapshots. */
export function subagentProgressFromMessage(
  msg: DisplayMessage | null | undefined,
  resolvedCallIds: Set<string>,
): string {
  if (!msg) return "";
  const style = String(msg.display_style || "");
  const isToolCall = msg.message_type === "tool_call" || style === "tool_call";
  const isToolResultRow = msg.message_type === "tool_result" || style === "tool_result";
  if (isToolCall || isToolResultRow) {
    return subagentToolLabel(msg, resolvedCallIds);
  }
  if (msg.message_type === "system" && msg.is_error) {
    return clampSubagentMeta(errorMessageText(msg));
  }
  if (msg.message_type === "assistant_response" && msg.display_content?.trim()) {
    return clampSubagentMeta(msg.display_content.trim());
  }
  return "";
}

/** Failed call that never created a worker run — no session to open. */
export function isUnstartedFailedSubagentCard(card: SubagentCard): boolean {
  if (normalizeSubagentStatus(card.status) !== "failed") return false;
  return !card.agentId || !card.runId.startsWith("run_");
}

/** In-flight sub-agents keep the composer in stop/running state. */
export function isSubagentCardActive(card: SubagentCard): boolean {
  const s = normalizeSubagentStatus(card.status);
  return s === "running" || s === "pending" || s === "queued";
}

/** Prefer the matching tool_call index (or prior delegate/assistant) over late tool_result. */
export function findSubagentCallAnchor(messages: DisplayMessage[], toolResultIndex: number): number {
  const targetCallId = messages[toolResultIndex]?.tool_call_id;
  if (targetCallId) {
    for (let i = toolResultIndex - 1; i >= 0; i -= 1) {
      const msg = messages[i];
      if (
        (msg.message_type === "tool_call" || msg.display_style === "tool_call") &&
        msg.tool_call_id === targetCallId
      ) {
        return i;
      }
    }
  }
  for (let i = toolResultIndex - 1; i >= 0; i -= 1) {
    const msg = messages[i];
    if (
      (msg.message_type === "tool_call" || msg.display_style === "tool_call") &&
      (msg.tool_name === "delegate" ||
        msg.tool_name === "call_agent" ||
        msg.tool_name === "call_subagent")
    ) {
      return i;
    }
  }
  for (let i = toolResultIndex - 1; i >= 0; i -= 1) {
    if (messages[i].message_type === "assistant_response") return i + 1;
  }
  return toolResultIndex;
}

export function buildSubagentCardsByTurnId(
  chatTurns: ChatTurn[],
  liveSubagentRuns: Record<string, SubagentRunState>,
  resolvedCallIds: Set<string>,
): Map<string, SubagentCard[]> {
  const byTurn = new Map<string, SubagentCard[]>();
  const terminalAnchoredRunIds = new Set<string>();
  const anchoredTurnByRunId = new Map<string, string>();

  const upsert = (turnId: string, card: SubagentCard) => {
    const list = byTurn.get(turnId) ?? [];
    const idx = list.findIndex((item) => item.runId === card.runId);
    if (idx >= 0) {
      const prev = list[idx];
      const nextStatus = preferSubagentStatus(prev.status, card.status);
      const normNext = normalizeSubagentStatus(nextStatus);
      list[idx] = {
        runId: card.runId,
        agentId: card.agentId || prev.agentId,
        agentName: card.agentName || prev.agentName,
        sessionId: card.sessionId || prev.sessionId,
        status: nextStatus,
        content: card.content.trim() ? card.content.trim() : prev.content,
        progress:
          normNext === "succeeded"
            ? ""
            : card.progress.trim()
              ? card.progress.trim()
              : prev.progress,
        anchorIndex: Math.min(prev.anchorIndex, card.anchorIndex),
      };
    } else {
      list.push(card);
    }
    byTurn.set(turnId, list);
  };

  for (const turn of chatTurns) {
    if (turn.role !== "agent") continue;
    turn.messages.forEach((msg, index) => {
      if (isInheritedMessage(msg) || !isSubagentDelegationResult(msg)) return;
      const statusMatch = (msg.display_content || "").match(/agent run (\w+)/i);
      const fallbackStatus = normalizeSubagentStatus(
        statusMatch?.[1] || (msg.is_error ? "failed" : "succeeded"),
      );
      const anchorIndex = findSubagentCallAnchor(turn.messages, index);
      for (const item of parseSubagentDelegationResults({
        toolName: String(msg.tool_name || ""),
        isError: Boolean(msg.is_error),
        runId: msg.data?.run_id,
        agentId: msg.data?.agent_id,
        agentName: msg.data?.agent_name,
        sessionId: msg.data?.session_id,
        status: msg.data?.status,
        details: traceBody(msg) || "",
        fallbackId: msg.id,
        toolParams: msg.data?.tool_params,
        subagentRuns: msg.data?.subagent_runs,
      })) {
        const cardStatus = normalizeSubagentStatus(item.status || fallbackStatus);
        anchoredTurnByRunId.set(item.runId, turn.id);
        if (cardStatus !== "running") {
          terminalAnchoredRunIds.add(item.runId);
        }
        const projectedProgress = subagentProgressFromMessage(item.progressMessage, resolvedCallIds);
        const progress =
          cardStatus === "running"
            ? projectedProgress
            : cardStatus === "cancelled" || cardStatus === "failed"
              ? projectedProgress || clampSubagentMeta(item.output)
              : "";
        upsert(turn.id, {
          runId: item.runId,
          agentId: item.agentId,
          agentName: item.agentName,
          sessionId: item.sessionId,
          status: cardStatus,
          content: item.output,
          progress,
          anchorIndex,
        });
      }
    });
  }

  const agentTurns = chatTurns.filter((turn): turn is AgentChatTurn => turn.role === "agent");
  const pickTurnIdForOrphan = (createdAt?: string): string | null => {
    if (!agentTurns.length) return null;
    if (createdAt) {
      const targetTs = Date.parse(createdAt);
      if (!Number.isNaN(targetTs)) {
        for (let i = agentTurns.length - 1; i >= 0; i -= 1) {
          const tStart = Date.parse(
            agentTurns[i].startedAt || agentTurns[i].messages[0]?.created_at || "",
          );
          if (!Number.isNaN(tStart) && tStart <= targetTs) {
            return agentTurns[i].id;
          }
        }
      }
    }
    return agentTurns[agentTurns.length - 1].id;
  };

  const latestProgressFromSteps = (steps: DisplayMessage[] | undefined): string => {
    if (!steps?.length) return "";
    for (let i = steps.length - 1; i >= 0; i -= 1) {
      const label = subagentProgressFromMessage(steps[i], resolvedCallIds);
      if (label) return label;
    }
    return "";
  };

  for (const run of Object.values(liveSubagentRuns)) {
    if (!run?.runId || terminalAnchoredRunIds.has(run.runId)) continue;
    const targetTurnId =
      anchoredTurnByRunId.get(run.runId) ?? pickTurnIdForOrphan(run.createdAt);
    if (!targetTurnId) continue;
    const status = normalizeSubagentStatus(run.status || "running");
    const done = status === "succeeded" || status === "failed" || status === "cancelled";
    const stepProgress = latestProgressFromSteps(run.messages);
    upsert(targetTurnId, {
      runId: run.runId,
      agentId: run.agentId || "subagent",
      ...(run.agentName ? { agentName: run.agentName } : {}),
      ...(run.sessionId ? { sessionId: run.sessionId } : {}),
      status,
      content: done ? run.output : "",
      progress: status === "succeeded" ? "" : stepProgress || run.progress,
      anchorIndex: Number.MAX_SAFE_INTEGER,
    });
  }

  return byTurn;
}

export function userTurnText(turn: UserChatTurn): string {
  return (
    turn.projection.text.trim() ||
    turn.copyText.trim() ||
    turn.msg.display_content?.trim() ||
    ""
  );
}

export function interactiveFeedbackKind(turn: AgentChatTurn): string {
  for (let i = turn.interactiveUiMsgs.length - 1; i >= 0; i -= 1) {
    const kind = sourceUi(turn.interactiveUiMsgs[i])?.kind;
    if (kind) return kind;
  }
  return "feedback.form";
}

export function feedbackAnswerForTurn(turns: ChatTurn[], turnIndex: number): string | null {
  const turn = turns[turnIndex];
  if (turn?.role !== "agent" || !turn.interactiveUiMsgs.length) return null;
  const next = turns[turnIndex + 1];
  if (next?.role !== "user") return null;
  const text = userTurnText(next);
  if (!text) return null;
  if (isComposerInput(next.msg.data)) return null;
  const kind = interactiveFeedbackKind(turn);
  if (
    kind === "feedback.form" &&
    !isUiInput(next.msg.data) &&
    !looksLikeSubmittedForm(text)
  ) {
    return null;
  }
  return text;
}

export function enrichAgentTurns(turns: ChatTurn[]): ChatTurn[] {
  const out = turns.map((turn) =>
    turn.role === "agent"
      ? {
          ...turn,
          feedbackAnswer: null as string | null,
          feedbackItems: [] as FeedbackReplyItem[],
          feedbackSkipped: false,
        }
      : { ...turn, feedbackReply: null as UserChatTurn["feedbackReply"] },
  );
  for (let index = 0; index < out.length; index += 1) {
    const turn = out[index];
    if (turn.role !== "agent" || !turn.interactiveUiMsgs.length) continue;
    if (index >= out.length - 1) {
      const inherited = turn.interactiveUiMsgs.filter(isInheritedMessage);
      if (inherited.length) {
        out[index] = {
          ...turn,
          interactiveUiMsgs: turn.interactiveUiMsgs.filter((msg) => !isInheritedMessage(msg)),
          displayUiMsgs: [...turn.displayUiMsgs, ...inherited],
        };
      }
      continue;
    }
    const answer = feedbackAnswerForTurn(turns, index);
    if (!answer) {
      const skippedForm = turns[index + 1]?.role === "user";
      out[index] = {
        ...turn,
        interactiveUiMsgs: [],
        feedbackSkipped: skippedForm,
      };
      continue;
    }
    const kind = interactiveFeedbackKind(turn);
    const items = parseFeedbackReplyItems(kind, answer);
    out[index] = {
      ...turn,
      feedbackAnswer: answer,
      feedbackItems: items,
      interactiveUiMsgs: [],
    };
    const next = out[index + 1];
    if (next?.role === "user") {
      out[index + 1] = { ...next, feedbackReply: { kind, items } };
    }
  }
  return out;
}

export function assistantActionNotice(msg: DisplayMessage): string {
  if (msg.message_type !== "tool_result" || msg.is_error) return "";
  if (msg.data?.code === "awaiting_user_input") return "";
  const tool = msg.tool_name;
  if (tool !== "project_create" && tool !== "project_dispatch") return "";
  const data = (msg.data ?? {}) as Record<string, unknown>;
  const str = (key: string) =>
    typeof data[key] === "string" ? (data[key] as string).trim() : "";
  const summary = str("summary");
  const skipped = data.code === "user_skipped";

  if (tool === "project_create") {
    const name =
      str("name") ||
      (summary.startsWith("Created project ")
        ? summary.slice("Created project ".length).trim()
        : "");
    if (skipped) {
      return name
        ? t("chat.assistant.actionNotice.projectCreateSkipped", { name })
        : t("chat.assistant.actionNotice.projectCreateSkippedGeneric");
    }
    return name
      ? t("chat.assistant.actionNotice.projectCreated", { name })
      : t("chat.assistant.actionNotice.projectCreatedGeneric");
  }

  const project =
    str("project_name") ||
    (summary.startsWith("Sent to ") ? summary.slice("Sent to ".length).trim() : "");
  if (skipped) {
    return project
      ? t("chat.assistant.actionNotice.dispatchSkipped", { project })
      : t("chat.assistant.actionNotice.dispatchSkippedGeneric");
  }
  const createdSession = data.created_session === true;
  const title = str("session_title");
  if (createdSession) {
    if (title && project) {
      return t("chat.assistant.actionNotice.sessionCreatedAndDispatched", { title, project });
    }
    return project
      ? t("chat.assistant.actionNotice.newSessionDispatched", { project })
      : t("chat.assistant.actionNotice.newSessionDispatchedGeneric");
  }
  return project
    ? t("chat.assistant.actionNotice.dispatched", { project })
    : t("chat.assistant.actionNotice.dispatchedGeneric");
}

export function thinkingRowFor(turn: AgentChatTurn, assistantId: string): DisplayMessage | undefined {
  return turn.processMsgs.find((msg) => msg.id === thinkingIdFor(assistantId));
}

export function isThinkingToolBoundary(msg: DisplayMessage): boolean {
  return isTool(msg) || isPendingToolCall(msg) || isToolCallWrapper(msg);
}

export function buildProcessTimeline(
  turn: AgentChatTurn,
  foldedCards: SubagentCard[],
): ProcessTimelineItem[] {
  const processIds = new Set(turn.processMsgs.map((msg) => msg.id));
  const emitted = new Set<string>();
  const emittedThink = new Set<string>();
  const items: ProcessTimelineItem[] = [];

  turn.messages.forEach((msg, index) => {
    for (const card of foldedCards) {
      if (card.anchorIndex === index && !emitted.has(card.runId)) {
        emitted.add(card.runId);
        items.push({ key: `sub-${card.runId}`, kind: "subagent", card });
      }
    }
    const think = thinkingRowFor(turn, msg.id);
    if (think) {
      emittedThink.add(think.id);
      items.push({ key: think.id, kind: "msg", msg: think });
    }
    if (processIds.has(msg.id)) {
      items.push({ key: msg.id, kind: "msg", msg });
    }
  });

  for (const row of turn.processMsgs) {
    if (isThinkingTrace(row) && !emittedThink.has(row.id)) {
      items.push({ key: row.id, kind: "msg", msg: row });
    }
  }

  for (const card of foldedCards) {
    if (!emitted.has(card.runId)) {
      items.push({ key: `sub-${card.runId}`, kind: "subagent", card });
    }
  }
  return items;
}

export function buildCompletedHideProcessTimeline(
  turn: AgentChatTurn,
  renderCtx: RenderKindContext,
): CompletedHideProcessItem[] {
  const finalIndexById = new Map<string, number>();
  turn.finalMsgs.forEach((msg, index) => finalIndexById.set(msg.id, index));
  const items: CompletedHideProcessItem[] = [];
  for (const msg of turn.messages) {
    const notice = assistantActionNotice(msg);
    if (notice) {
      items.push({ key: `notice-${msg.id}`, kind: "notice", text: notice });
      continue;
    }
    const finalIndex = finalIndexById.get(msg.id);
    if (finalIndex !== undefined) {
      items.push({ key: msg.id, kind: "agent", msg, finalIndex });
      continue;
    }
    if (renderKind(msg, renderCtx) === "error") {
      items.push({ key: `err-${msg.id}`, kind: "error", msg });
    }
  }
  return items;
}

export function buildLiveTimeline(
  turn: AgentChatTurn,
  options: {
    hideProcess: boolean;
    cards: SubagentCard[];
    renderCtx: RenderKindContext;
  },
): LiveTimelineItem[] {
  if (options.hideProcess) {
    const items: LiveTimelineItem[] = [];
    for (const msg of turn.messages) {
      const notice = assistantActionNotice(msg);
      if (notice) {
        items.push({ key: `notice-${msg.id}`, kind: "notice", text: notice });
        continue;
      }
      if (
        isTodoWriteTrace(msg) ||
        isSubagentDelegationTrace(msg) ||
        isInteractiveUiMessage(msg)
      ) {
        continue;
      }
      const kind = renderKind(msg, options.renderCtx);
      if (kind === "error") {
        items.push({ key: msg.id, kind: "error", msg });
      } else if (kind === "agent") {
        const hasText = Boolean(assistantVisibleText(msg.display_content).trim());
        const hasDisplayUi = Boolean(uiBlock(msg) && !isInteractiveUiMessage(msg));
        if (hasText || hasDisplayUi) {
          items.push({ key: msg.id, kind: "agent", msg });
        }
      }
    }
    return items;
  }

  const emitted = new Set<string>();
  const items: LiveTimelineItem[] = [];
  const hostIndex = liveThinkingHostIndex(turn.messages, isThinkingToolBoundary);
  let liveEmitted = false;

  turn.messages.forEach((msg, index) => {
    for (const card of options.cards) {
      if (card.anchorIndex === index && !emitted.has(card.runId)) {
        emitted.add(card.runId);
        items.push({ key: `sub-${card.runId}`, kind: "subagent", card });
      }
    }
    const persistThink = thinkingRowFor(turn, msg.id);
    if (persistThink) {
      items.push({ key: persistThink.id, kind: "trace", msg: persistThink });
    }
    if (turn.liveThinking && index === hostIndex && !persistThink && !liveEmitted) {
      liveEmitted = true;
      items.push({ key: turn.liveThinking.id, kind: "trace", msg: turn.liveThinking });
    }
    if (
      isTodoWriteTrace(msg) ||
      isSubagentDelegationTrace(msg) ||
      isInteractiveUiMessage(msg)
    ) {
      return;
    }
    const kind = renderKind(msg, options.renderCtx);
    if (kind === "trace") items.push({ key: msg.id, kind: "trace", msg });
    else if (kind === "error") items.push({ key: msg.id, kind: "error", msg });
    else if (kind === "agent") items.push({ key: msg.id, kind: "agent", msg });
  });

  if (turn.liveThinking && !liveEmitted) {
    items.push({ key: turn.liveThinking.id, kind: "trace", msg: turn.liveThinking });
  }

  for (const card of options.cards) {
    if (!emitted.has(card.runId)) {
      items.push({ key: `sub-${card.runId}`, kind: "subagent", card });
    }
  }
  return items;
}

export interface BuildChatTurnsOptions {
  messages: DisplayMessage[];
  querying: boolean;
  hideProcess: boolean;
  resolvedCallIds: Set<string>;
  liveStreamingReasoning: string;
  liveStreamingReasoningDone: boolean;
  liveStreamingReasoningItemId: string | null;
  liveSubagentRuns: Record<string, SubagentRunState>;
}

function findVisibleAssistantMessages(
  messages: DisplayMessage[],
  renderCtx: RenderKindContext,
): DisplayMessage[] {
  return messages.filter((msg) => {
    if (msg.message_type === "tool_result") return false;
    if (renderKind(msg, renderCtx) !== "agent") return false;
    if (isInteractiveUiMessage(msg)) return false;
    return Boolean(assistantVisibleText(msg.display_content).trim());
  });
}

function buildAgentTurn(
  messages: DisplayMessage[],
  isLive: boolean,
  options: BuildChatTurnsOptions,
  startedAt?: string,
  isTail = false,
): AgentChatTurn | null {
  if (!messages.length) return null;
  const renderCtx: RenderKindContext = {
    querying: options.querying,
    resolvedCallIds: options.resolvedCallIds,
  };
  const mainMessages = messages.filter((msg) => msg.display_style !== "subagent");
  const finalMsgs = options.hideProcess
    ? findVisibleAssistantMessages(mainMessages, renderCtx)
    : findFinalResponses(mainMessages);
  const finalMsg = finalMsgs.length ? finalMsgs[finalMsgs.length - 1]! : null;
  const finalIds = new Set(finalMsgs.map((msg) => msg.id));
  const finalCopyText = joinFinalResponseText(finalMsgs);
  const allProcess = mainMessages.filter(
    (msg, index) =>
      renderKind(msg, renderCtx) !== "skip" && !shouldOmitFromProcessFold(mainMessages, index, finalIds),
  );
  const interactiveUiMsgs = allProcess.filter(isInteractiveUiMessage);
  const displayUiMsgs = allProcess.filter(isDisplayUiMessage);
  const errorMsgs = mainMessages.filter((msg) => renderKind(msg, renderCtx) === "error");
  const processMsgs: DisplayMessage[] = [];
  if (!options.hideProcess) {
    for (const [index, msg] of mainMessages.entries()) {
      const think = thinkingRowForMessage(msg);
      if (think && renderKind(think, renderCtx) !== "skip") processMsgs.push(think);
      const kind = renderKind(msg, renderCtx);
      if (kind === "skip" || kind === "error") continue;
      if (!isLive && isPendingToolCall(msg)) continue;
      if (shouldOmitFromProcessFold(mainMessages, index, finalIds)) continue;
      if (
        isInteractiveUiMessage(msg) ||
        isDisplayUiMessage(msg) ||
        isTodoWriteTrace(msg) ||
        isSubagentDelegationTrace(msg)
      ) {
        continue;
      }
      processMsgs.push(msg);
    }
    if (!isLive && isTail) {
      const orphan = liveThinkingTrace(
        messages,
        options.liveStreamingReasoning,
        true,
        options.liveStreamingReasoningItemId,
      );
      if (orphan) {
        processMsgs.push(
          makeThinkingMessage(orphan.id, orphan.display_content, { sessionId: orphan.session_id }),
        );
      }
    }
  }
  return {
    id: `agent-${messages[0].id}`,
    role: "agent",
    messages,
    isLive,
    finalMsgs,
    finalMsg,
    finalCopyText,
    processMsgs,
    errorMsgs,
    liveThinking:
      isLive && !options.hideProcess
        ? liveThinkingTrace(
            messages,
            options.liveStreamingReasoning,
            options.liveStreamingReasoningDone,
            options.liveStreamingReasoningItemId,
          )
        : null,
    displayUiMsgs,
    interactiveUiMsgs,
    feedbackAnswer: null,
    feedbackItems: [],
    feedbackSkipped: false,
    continueRail: interactiveUiMsgs.length
      ? null
      : continueRailFromMessages(finalMsgs.length ? finalMsgs : mainMessages),
    startedAt: startedAt || earliestCreatedAt(messages),
    finishedAt: latestCreatedAt(messages),
  };
}

export function buildChatTurns(options: BuildChatTurnsOptions): ChatTurn[] {
  const turns: ChatTurn[] = [];
  let agentBuf: DisplayMessage[] = [];

  const flushAgent = (isLive: boolean, startedAt?: string, isTail = false) => {
    const turn = buildAgentTurn(agentBuf, isLive, options, startedAt, isTail);
    if (turn) turns.push(turn);
    agentBuf = [];
  };

  let pendingStart: string | undefined;
  for (const msg of options.messages) {
    if (msg.message_type === "user_input") {
      if (isSkillRestoreMessage(msg)) continue;
      flushAgent(false, pendingStart);
      pendingStart = msg.created_at;
      const projection = projectUserMessage(msg);
      turns.push({
        id: msg.id,
        role: "user",
        msg,
        projection,
        copyText: userMessageCopyText(projection),
        feedbackReply: null,
      });
    } else if (isJobCallbackNotice(msg)) {
      flushAgent(false, pendingStart);
      pendingStart = msg.created_at;
    } else if (isDreamProactiveMessage(msg)) {
      flushAgent(false, pendingStart);
      agentBuf.push(msg);
      flushAgent(false, msg.created_at);
      pendingStart = undefined;
    } else {
      agentBuf.push(msg);
    }
  }
  flushAgent(options.querying, pendingStart, true);

  const tailTurn = turns[turns.length - 1];
  const liveRuns = Object.values(options.liveSubagentRuns);
  if (liveRuns.length > 0 && tailTurn?.role !== "agent") {
    const anchoredRunIds = new Set<string>();
    for (const turn of turns) {
      if (turn.role !== "agent") continue;
      for (const msg of turn.messages) {
        if (!isSubagentDelegationResult(msg)) continue;
        const singleId = typeof msg.data?.run_id === "string" ? msg.data.run_id : "";
        if (singleId) anchoredRunIds.add(singleId);
        const list = msg.data?.subagent_runs;
        if (Array.isArray(list)) {
          for (const entry of list) {
            const rid =
              typeof (entry as { run_id?: unknown })?.run_id === "string"
                ? (entry as { run_id: string }).run_id
                : "";
            if (rid) anchoredRunIds.add(rid);
          }
        }
      }
    }
    const hasOrphanRun = liveRuns.some((run) => run?.runId && !anchoredRunIds.has(run.runId));
    if (hasOrphanRun) {
      turns.push({
        id: "agent-subagent-live",
        role: "agent",
        messages: [],
        isLive: options.querying,
        finalMsgs: [],
        finalMsg: null,
        finalCopyText: "",
        processMsgs: [],
        errorMsgs: [],
        liveThinking:
          options.querying && !options.hideProcess
            ? liveThinkingTrace(
                [],
                options.liveStreamingReasoning,
                options.liveStreamingReasoningDone,
                options.liveStreamingReasoningItemId,
              )
            : null,
        displayUiMsgs: [],
        interactiveUiMsgs: [],
        feedbackAnswer: null,
        feedbackItems: [],
        feedbackSkipped: false,
        continueRail: null,
        startedAt: pendingStart,
        finishedAt: undefined,
      });
    }
  }

  return enrichAgentTurns(turns);
}

export function getUserMessagePreview(content: string, maxLen = 22): string {
  const raw = content?.trim() ?? "";
  if (!raw) return t("chat.emptyMessage");
  const line = raw.split("\n")[0]?.trim() ?? "";
  if (line.length <= maxLen) return line;
  return `${line.slice(0, maxLen)}...`;
}

export function getUserMessagePeek(content: string, maxLen = 140): string {
  const raw = content?.trim() ?? "";
  if (!raw) return t("chat.emptyMessage");
  const compact = raw.replace(/\n{3,}/g, "\n\n");
  if (compact.length <= maxLen) return compact;
  return `${compact.slice(0, maxLen).trimEnd()}…`;
}
