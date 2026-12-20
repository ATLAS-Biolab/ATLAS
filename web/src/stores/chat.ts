import { defineStore } from "pinia";
import { ref } from "vue";
import {
  applyQueryStatus,
  finishReasoningState,
  hydrateStreamingItems,
  isActiveRunState,
  reduceCompleteItem,
  reduceItemDelta,
  reduceStartItem,
  resetReasoningState,
  upsertTranscriptMessage,
} from "@/lib/streamReducer";
import { isTerminalSubagentDelegationStatus } from "@/lib/subagentDelegation";
import { formatSubagentStepProgress } from "@/lib/toolDisplay";
import type {
  ActiveRunSnapshot,
  ItemStartedPayload,
  QueuedMessageItem,
  StreamSnapshotPayload,
  SubagentRunState,
} from "@/types/stream";
import type { DisplayMessage, MountedMcp } from "@/types/message";
import { randomUuid } from "@/utils/id";

function loadOrCreateClientId(): string {
  const existing = localStorage.getItem("client_id");
  if (existing) return existing;
  const created = randomUuid();
  localStorage.setItem("client_id", created);
  return created;
}

function normalizeRunStatus(state: string): string {
  const s = String(state || "").toLowerCase();
  if (s === "done" || s === "completed" || s === "succeeded") return "succeeded";
  if (s === "error" || s === "failed" || s === "timed_out" || s === "timeout") return "failed";
  if (s === "cancelled" || s === "canceled" || s === "interrupted") return "cancelled";
  return "running";
}

export const useChatStore = defineStore("chat", () => {
  const chatId = ref<string | null>(localStorage.getItem("chat_id"));
  const clientId = ref<string>(loadOrCreateClientId());
  /** Main-session transcript ONLY. Sub-agent state lives strictly in `subagentRuns`. */
  const messages = ref<DisplayMessage[]>([]);
  /** Isolated reactive map of sub-agent runs keyed by `runId`. */
  const subagentRuns = ref<Record<string, SubagentRunState>>({});
  /** False until SSE `stream.snapshot` or REST message hydrate finishes (or there is no session). */
  const historySynced = ref(!localStorage.getItem("chat_id"));
  const historyHasMore = ref(false);
  const historyOldestIndex = ref<number | null>(null);
  const historyLoadingOlder = ref(false);
  const connected = ref(false);
  const reconnecting = ref(false);
  const querying = ref(false);
  /** True after Stop is clicked and before backend confirms terminal `run.state`. */
  const cancelling = ref(false);
  const queryStatus = ref<{ phase: string; iteration: number; toolName: string } | null>(null);
  /** Real canonical `item_id` (`msg_...`) of the actively streaming main-session text message. */
  const inFlightStreamId = ref<string | null>(null);
  /** True after replace turn is sent and before `turn.replaced` or error. */
  const replacePending = ref(false);
  /** True when a terminal `run.state` (or idle snapshot) arrived while a replace was in flight. */
  const replaceTerminalSeen = ref(false);
  /** Increments when a pending replace fails so the editor can unlock without closing. */
  const replaceFailTick = ref(0);
  /** Machine error code of the most recent failed replace (e.g. `source_changed`). */
  const replaceFailCode = ref<string | null>(null);
  const streamingReasoning = ref("");
  const streamingReasoningDone = ref(false);
  /** Real canonical `item_id` (`msg_...`) owning `streamingReasoning`. */
  const streamingReasoningItemId = ref<string | null>(null);
  /**
   * MCP servers mounted sticky on the live session via `@`.
   * Resets whenever history is re-synced (new session / switch).
   */
  const mountedMcp = ref<MountedMcp[]>([]);
  /** Server-persisted follow-up messages waiting to run FIFO (max 3 per session). */
  const queuedMessages = ref<QueuedMessageItem[]>([]);
  const queueRevision = ref(0);
  const terminalRunSeq = ref(0);

  function setMountedMcp(next: MountedMcp[]) {
    mountedMcp.value = next;
  }

  function setQueuedMessages(next: QueuedMessageItem[]) {
    queuedMessages.value = next;
    queueRevision.value += 1;
  }

  function noteTerminalRun() {
    terminalRunSeq.value += 1;
  }

  function setConnected(value: boolean) {
    connected.value = value;
  }

  function setReconnecting(value: boolean) {
    reconnecting.value = value;
  }

  function setQuerying(value: boolean) {
    querying.value = value;
    cancelling.value = false;
    if (!value) {
      queryStatus.value = null;
      inFlightStreamId.value = null;
      resetStreamingReasoning();
    }
  }

  function setCancelling(value: boolean) {
    cancelling.value = value;
  }

  const streamState = {
    messages,
    inFlightStreamId,
    streamingReasoning,
    streamingReasoningDone,
    streamingReasoningItemId,
    queryStatus,
  };

  function resetStreamingReasoning() {
    resetReasoningState(streamState);
  }

  function finishStreamingReasoning() {
    finishReasoningState(streamState);
  }

  function setQueryStatus(phase: string, iteration: number, toolName?: string) {
    applyQueryStatus(streamState, phase, iteration, toolName);
  }

  function endStreaming() {
    inFlightStreamId.value = null;
  }

  function discardInFlightStream() {
    inFlightStreamId.value = null;
    const next = messages.value.filter(
      (item) => item.data?._streaming !== true && !String(item.id).startsWith("stream_"),
    );
    if (next.length !== messages.value.length) messages.value = next;
  }

  function beginReplaceTurn() {
    replacePending.value = true;
    replaceFailCode.value = null;
    replaceTerminalSeen.value = false;
  }

  function markReplaceTerminalSeen() {
    if (replacePending.value) replaceTerminalSeen.value = true;
  }

  function completeReplaceTurn() {
    replacePending.value = false;
    replaceTerminalSeen.value = false;
    replaceFailCode.value = null;
  }

  function failReplaceTurn(code?: string, options?: { force?: boolean }) {
    if (!replacePending.value && !options?.force) return;
    replacePending.value = false;
    replaceFailCode.value = code ?? null;
    replaceFailTick.value += 1;
  }

  function removeMessages(ids: string[]) {
    const drop = new Set(ids);
    if (!drop.size) return;
    messages.value = messages.value.filter((item) => !drop.has(item.id));
    if (inFlightStreamId.value && drop.has(inFlightStreamId.value)) {
      inFlightStreamId.value = null;
    }
  }

  /**
   * Drop the replaced latest user turn and every trailing row after it
   * (persisted rows plus ephemeral pending `tool_call` / streaming / client system rows).
   */
  function pruneReplacedTurn(replacesMessageId: string | undefined, removedIds: string[]) {
    const drop = new Set(removedIds);
    if (replacesMessageId) drop.add(replacesMessageId);
    const cutIndex = drop.size
      ? messages.value.findIndex((item) => drop.has(item.id))
      : -1;
    const base = cutIndex >= 0 ? messages.value.slice(0, cutIndex) : messages.value;
    const next = base.filter(
      (item) =>
        !drop.has(item.id) &&
        item.data?._streaming !== true &&
        !String(item.id).startsWith("stream_"),
    );
    inFlightStreamId.value = null;
    if (next.length !== messages.value.length) {
      messages.value = next;
    }
  }

  // The assistant thread comes from GET /api/assistant/session and must not
  // overwrite the last project session remembered in localStorage.
  let persistChatId = true;

  function setChatIdPersistence(enabled: boolean) {
    if (persistChatId === enabled) return;
    persistChatId = enabled;
    if (enabled) chatId.value = localStorage.getItem("chat_id");
  }

  function setChatId(id: string) {
    chatId.value = id;
    if (persistChatId) localStorage.setItem("chat_id", id);
  }

  /** `forgetStored` also drops the remembered session (logout, account switch). */
  function clearChatId(options: { forgetStored?: boolean } = {}) {
    chatId.value = null;
    if (persistChatId || options.forgetStored) localStorage.removeItem("chat_id");
    historySynced.value = true;
    replacePending.value = false;
    replaceTerminalSeen.value = false;
    queuedMessages.value = [];
    queueRevision.value += 1;
    clearSubagentRuns();
    resetHistoryPage();
  }

  function setHistorySynced(value: boolean) {
    historySynced.value = value;
  }

  function resetHistoryPage() {
    historyHasMore.value = false;
    historyOldestIndex.value = null;
    historyLoadingOlder.value = false;
  }

  function setHistoryPage(meta: { hasMore?: boolean; oldestIndex?: number | null }) {
    if (meta.hasMore !== undefined) historyHasMore.value = meta.hasMore;
    if (meta.oldestIndex !== undefined) historyOldestIndex.value = meta.oldestIndex;
  }

  function setHistoryLoadingOlder(value: boolean) {
    historyLoadingOlder.value = value;
  }

  function clearSubagentRuns() {
    subagentRuns.value = {};
  }

  function setMessages(next: DisplayMessage[]) {
    messages.value = next.filter((item) => item.display_style !== "subagent");
    mountedMcp.value = [];
    queuedMessages.value = [];
    queueRevision.value += 1;
    if (!next.length) clearSubagentRuns();
  }

  function prependMessages(older: DisplayMessage[]) {
    if (!older.length) return;
    const seen = new Set(messages.value.map((item) => item.id));
    const incoming = older.filter(
      (item) => item.display_style !== "subagent" && !seen.has(item.id),
    );
    if (!incoming.length) return;
    messages.value = [...incoming, ...messages.value];
  }

  function patchJobState(
    jobId: string,
    patch: { state?: string; message?: string; log_path?: string },
  ) {
    messages.value = messages.value.map((msg) => {
      const job = msg.data?.job as Record<string, unknown> | undefined;
      if (!job || String(job.job_id || "") !== jobId) return msg;
      return {
        ...msg,
        data: {
          ...msg.data,
          job: { ...job, ...patch },
        },
      };
    });
  }

  function appendMessage(item: DisplayMessage) {
    messages.value = [...messages.value, item];
  }

  /** Replace a trailing transient error of the same code (e.g. `session_busy`) instead of stacking. */
  function appendDedupedError(item: DisplayMessage, errorCode: string) {
    const last = messages.value[messages.value.length - 1];
    if (
      last &&
      last.message_type === "system" &&
      last.is_error &&
      String(last.data?.error_code || "") === errorCode
    ) {
      messages.value = [...messages.value.slice(0, -1), item];
      return;
    }
    appendMessage(item);
  }

  function upsertMessage(item: DisplayMessage) {
    upsertTranscriptMessage(messages, item);
  }

  // ── Canonical StreamEvent item lifecycle (real `item_id`, shared reducer) ──

  function startItem(payload: ItemStartedPayload, sessionId?: string) {
    reduceStartItem(streamState, payload, sessionId || chatId.value || "");
  }

  function applyItemDelta(
    itemId: string,
    channel: "text" | "reasoning",
    delta: string,
    done = false,
    sessionId?: string,
  ) {
    reduceItemDelta(streamState, itemId, channel, delta, done, sessionId || chatId.value || "");
  }

  /** Idempotent completion: updates the exact canonical `item.id` in place (zero duplicates). */
  function completeItem(item: DisplayMessage) {
    reduceCompleteItem(streamState, item);
  }

  // ── Isolated sub-agent run state (NEVER mutates `messages[]`) ────────────────────

  function upsertSubagentRun(
    patch: Partial<SubagentRunState> & { runId: string },
  ) {
    if (!patch.runId) return;
    const prev = subagentRuns.value[patch.runId];
    const nextStatus = patch.status ? normalizeRunStatus(patch.status) : (prev?.status ?? "running");
    const nextRun: SubagentRunState = {
      runId: patch.runId,
      sessionId: patch.sessionId || prev?.sessionId || `web_sub_${patch.runId}`,
      agentId: patch.agentId || prev?.agentId || "subagent",
      agentName: patch.agentName || prev?.agentName,
      parentRunId: patch.parentRunId || prev?.parentRunId,
      parentToolCallId: patch.parentToolCallId || prev?.parentToolCallId,
      status: nextStatus,
      progress:
        nextStatus === "succeeded"
          ? ""
          : patch.progress !== undefined
            ? patch.progress
            : (prev?.progress ?? ""),
      output: patch.output ? patch.output : (prev?.output ?? ""),
      createdAt: patch.createdAt || prev?.createdAt,
      messages: patch.messages ?? prev?.messages ?? [],
    };
    subagentRuns.value = {
      ...subagentRuns.value,
      [patch.runId]: nextRun,
    };
  }

  function appendSubagentStep(
    runId: string,
    msg: DisplayMessage,
    meta?: { agentId?: string; agentName?: string; sessionId?: string; parentToolCallId?: string },
  ) {
    if (!runId || !msg?.id) return;
    const style = String(msg.display_style || "");
    const mtype = String(msg.message_type || "");
    if (style === "thinking" || mtype === "thinking") return;
    const isTool =
      mtype === "tool_result" ||
      mtype === "tool_call" ||
      style === "tool_result" ||
      style === "tool_call";
    if (!isTool && !String(msg.display_content || "").trim()) return;

    const prev = subagentRuns.value[runId];
    const existingList = prev?.messages ?? [];
    const idx = existingList.findIndex((item) => item.id === msg.id);
    const nextMessages =
      idx >= 0
        ? existingList.map((item, i) => (i === idx ? msg : item))
        : [...existingList, msg];
    const progress = formatSubagentStepProgress(msg);
    const nextOutput =
      mtype === "assistant_response" && String(msg.display_content || "").trim()
        ? String(msg.display_content).trim()
        : prev?.output ?? "";

    upsertSubagentRun({
      runId,
      sessionId: meta?.sessionId || msg.session_id || prev?.sessionId,
      agentId: meta?.agentId || msg.agent_id || prev?.agentId || "subagent",
      agentName: meta?.agentName || prev?.agentName,
      parentToolCallId: meta?.parentToolCallId || prev?.parentToolCallId,
      progress: progress || prev?.progress || "",
      output: nextOutput,
      messages: nextMessages,
    });
  }

  function finalizeDanglingSubagentRuns() {
    let changed = false;
    const next: Record<string, SubagentRunState> = { ...subagentRuns.value };
    for (const [runId, run] of Object.entries(next)) {
      if (!isTerminalSubagentDelegationStatus(run.status)) {
        next[runId] = { ...run, status: "cancelled" };
        changed = true;
      }
    }
    if (changed) subagentRuns.value = next;
  }

  /** Atomic hydration from SSE `stream.snapshot`. */
  function applySnapshot(payload: StreamSnapshotPayload, sessionId?: string) {
    const sid = sessionId || chatId.value || "";
    const incoming = (payload.messages || []).filter((m) => m.display_style !== "subagent");
    inFlightStreamId.value = null;
    resetStreamingReasoning();
    messages.value = [...incoming];
    mountedMcp.value = Array.isArray(payload.mounted_mcp) ? [...payload.mounted_mcp] : [];
    queuedMessages.value = Array.isArray(payload.queued_messages) ? [...payload.queued_messages] : [];
    queueRevision.value += 1;
    historyHasMore.value = Boolean(payload.has_more);
    historyOldestIndex.value = payload.oldest_index ?? null;
    historySynced.value = true;
    const wasReplacePending = replacePending.value;
    failReplaceTurn();
    const isQuerying = Boolean(payload.querying);
    querying.value = isQuerying;
    cancelling.value = false;
    queryStatus.value = null;

    // Hydrate active runs (main status + isolated subagent runs)
    const nextSubagents: Record<string, SubagentRunState> = {};
    for (const run of (payload.active_runs || []) as ActiveRunSnapshot[]) {
      if (!run?.run_id) continue;
      if (run.session_id === sid) {
        if (isActiveRunState(run.state)) {
          querying.value = true;
          const phase = run.state === "waiting_subagents" ? "waiting_subagents" : run.phase;
          if (phase) {
            queryStatus.value = {
              phase,
              iteration: Number(run.iteration ?? 0),
              toolName: phase === "tools" ? run.tool_name || "" : "",
            };
          }
        }
      } else {
        const norm = normalizeRunStatus(run.state);
        nextSubagents[run.run_id] = {
          runId: run.run_id,
          sessionId: run.session_id || `web_sub_${run.run_id}`,
          agentId: run.agent_id || "subagent",
          agentName: run.agent_name || undefined,
          parentRunId: run.parent_run_id || undefined,
          parentToolCallId: run.parent_tool_call_id || undefined,
          status: norm,
          progress: norm === "succeeded" ? "" : formatSubagentStepProgress(run.progress_message),
          output: run.output || "",
          createdAt: run.created_at || undefined,
          messages: run.progress_message ? [run.progress_message] : [],
        };
      }
    }
    subagentRuns.value = nextSubagents;
    if (wasReplacePending) {
      replaceTerminalSeen.value = !querying.value;
    }

    // Hydrate in-flight streaming items with real canonical item IDs
    hydrateStreamingItems(streamState, payload.streaming_items || [], sid);
  }

  if (!localStorage.getItem("client_id")) {
    localStorage.setItem("client_id", clientId.value);
  }

  return {
    chatId,
    clientId,
    messages,
    subagentRuns,
    historySynced,
    historyHasMore,
    historyOldestIndex,
    historyLoadingOlder,
    connected,
    reconnecting,
    querying,
    cancelling,
    queryStatus,
    inFlightStreamId,
    streamingReasoning,
    streamingReasoningDone,
    streamingReasoningItemId,
    replacePending,
    replaceTerminalSeen,
    replaceFailTick,
    replaceFailCode,
    mountedMcp,
    queuedMessages,
    queueRevision,
    terminalRunSeq,
    setChatId,
    clearChatId,
    setChatIdPersistence,
    setHistorySynced,
    resetHistoryPage,
    setHistoryPage,
    setHistoryLoadingOlder,
    setMessages,
    prependMessages,
    patchJobState,
    appendMessage,
    appendDedupedError,
    upsertMessage,
    startItem,
    applyItemDelta,
    completeItem,
    upsertSubagentRun,
    appendSubagentStep,
    finalizeDanglingSubagentRuns,
    clearSubagentRuns,
    applySnapshot,
    finishStreamingReasoning,
    resetStreamingReasoning,
    endStreaming,
    discardInFlightStream,
    beginReplaceTurn,
    markReplaceTerminalSeen,
    completeReplaceTurn,
    failReplaceTurn,
    removeMessages,
    pruneReplacedTurn,
    setConnected,
    setReconnecting,
    setQuerying,
    setCancelling,
    setQueryStatus,
    setMountedMcp,
    setQueuedMessages,
    noteTerminalRun,
  };
});
