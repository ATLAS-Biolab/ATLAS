import { computed, onUnmounted, ref, watch, type Ref } from "vue";
import { apiFetch } from "@/api/client";
import { authHeaders } from "@/composables/useAuth";
import { hasMessage, locale, t } from "@/i18n";
import { handleAuthInvalid } from "@/lib/sessionAuth";
import { cancelSessionTurn, submitSessionTurn } from "@/lib/sessionCommands";
import { fetchAllSessionMessages } from "@/lib/sessionMessages";
import { createSseClient, type SseClientHandle } from "@/lib/sseClient";
import {
  applyQueryStatus,
  hydrateStreamingItems,
  isActiveRunState,
  reduceCompleteItem,
  reduceItemDelta,
  reduceStartItem,
  resetReasoningState,
} from "@/lib/streamReducer";
import { isSilentStatusTool, toolNowLabel } from "@/lib/toolDisplay";
import type { ChatSessionItem } from "@/types/session";
import type {
  AuthRevokedPayload,
  ItemCompletedPayload,
  ItemDeltaPayload,
  ItemStartedPayload,
  NoticePayload,
  RunStatePayload,
  StreamEvent,
  StreamSnapshotPayload,
} from "@/types/stream";
import type { DisplayMessage } from "@/types/message";
import { shortId } from "@/utils/id";

/**
 * Message pasted into the source composer. The closing rule keeps the fix narrow so
 * it does not seed the next round's findings (line numbers, counts, side rewrites).
 */
export function formatReviewForward(texts: string[]): string {
  const lines = texts
    .map((text) => text.trim())
    .filter(Boolean)
    .map((text, index) => `${index + 1}. ${text}`);
  if (!lines.length) return "";
  return [t("chat.review.forwardPreamble"), ...lines, t("chat.review.forwardRules")].join("\n");
}

export interface ReviewSuggestion {
  id: string;
  text: string;
  evidence: string;
  messageId: string;
  sent?: boolean;
}

export interface ReviewRecord {
  session_id: string;
  anchor_message_id: string;
  status: string;
  body: string;
  error_code?: string | null;
  error_message?: string | null;
  suggestions: { id: string; text: string; evidence: string }[];
}

export interface ReviewMessageView {
  querying: boolean;
  cancelling?: boolean;
  hint: string;
  error: string;
  body: string;
  suggestions: { id: string; text: string; evidence: string; sent: boolean }[];
}

export interface ReviewQueryStatus {
  phase: string;
  iteration: number;
  toolName: string;
}

interface OpenReviewResponse {
  session: ChatSessionItem;
  created: boolean;
}

function normalizeSuggestionText(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** User messages in the source chat. A suggestion counts as sent once its text is inside one. */
function forwardedBodies(source: DisplayMessage[]): string[] {
  const bodies: string[] = [];
  for (const msg of source) {
    if (msg.message_type !== "user_input") continue;
    const normalized = normalizeSuggestionText(String(msg.display_content || ""));
    if (normalized) bodies.push(normalized);
  }
  return bodies;
}

function textWasForwarded(text: string, bodies: string[]): boolean {
  const needle = normalizeSuggestionText(text);
  if (needle.length < 12) return false;
  return bodies.some((body) => body.includes(needle));
}

function sentStorageKey(sessionId: string): string {
  return `atlas.review.sent.${sessionId}`;
}

function readStoredSentIds(sessionId: string): string[] {
  try {
    const raw = localStorage.getItem(sentStorageKey(sessionId));
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === "string" && item.length > 0);
  } catch {
    return [];
  }
}

function writeStoredSentIds(sessionId: string, ids: Set<string>) {
  try {
    localStorage.setItem(sentStorageKey(sessionId), JSON.stringify([...ids]));
  } catch {
    /* private mode / quota */
  }
}

function latestSuggestId(list: DisplayMessage[]): string {
  for (let index = list.length - 1; index >= 0; index -= 1) {
    const msg = list[index];
    if (msg?.message_type === "tool_result" && msg.tool_name === "review_suggest") {
      return msg.id;
    }
  }
  return "";
}

/**
 * Reconnect snapshots are the latest history page. A fuller transcript already
 * on screen (REST paged the whole companion) must survive an empty or tail-only sync.
 */
export function mergeReviewHistory(
  current: DisplayMessage[],
  incoming: DisplayMessage[],
  hasMore: boolean,
): DisplayMessage[] {
  if (incoming.length === 0 && current.length > 0) return current;
  if (hasMore && current.length > incoming.length) return current;
  return incoming;
}

function suggestionFromMessage(msg: DisplayMessage): ReviewSuggestion[] {
  if (msg.message_type !== "tool_result" || msg.tool_name !== "review_suggest") return [];
  const raw = msg.data?.suggestions;
  if (!Array.isArray(raw)) return [];
  const out: ReviewSuggestion[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const id = String((item as { id?: string }).id || "").trim();
    const text = String((item as { text?: string }).text || "").trim();
    const evidence = String((item as { evidence?: string }).evidence || "").trim();
    if (!id || !text) continue;
    out.push({ id, text, evidence, messageId: msg.id });
  }
  return out;
}

/**
 * Opens the review companion for a source chat and drives a dedicated SSE stream
 * + HTTP commands (sharing the exact same StreamEvent contract as main chat).
 */
export function useReviewSession(
  sourceSessionId: Ref<string | null>,
  sourceMessages?: Ref<DisplayMessage[] | undefined>,
) {
  const open = ref(false);
  const loading = ref(false);
  const historySynced = ref(false);
  const error = ref("");
  const reviewSession = ref<ChatSessionItem | null>(null);
  const messages = ref<DisplayMessage[]>([]);
  const connected = ref(false);
  const querying = ref(false);
  const cancelling = ref(false);
  /** True between POST /turns and its `run.state(running)`, so initial snapshot does not flicker. */
  let awaitingInitialStart = false;
  let cancelReconcileTimer: ReturnType<typeof setTimeout> | undefined;
  let cancelEpoch = 0;
  const queryStatus = ref<ReviewQueryStatus | null>(null);
  const streamingReasoning = ref("");
  const streamingReasoningDone = ref(false);
  const streamingReasoningItemId = ref<string | null>(null);
  const inFlightStreamId = ref<string | null>(null);
  const draft = ref("");
  const selectedIds = ref<string[]>([]);
  const sentIds = ref<Set<string>>(new Set());
  const anchorId = ref<string | null>(null);
  const savedReviews = ref<ReviewRecord[]>([]);

  let sseHandle: SseClientHandle | null = null;
  const settledReviewIds = new Set<string>();
  let pendingTask: string | null = null;
  let historySeq = 0;

  const historyLoading = computed(
    () => open.value && !historySynced.value && messages.value.length === 0,
  );

  const suggestions = computed(() => {
    const bodies = forwardedBodies(sourceMessages?.value ?? []);
    const items: ReviewSuggestion[] = [];
    const seen = new Set<string>();
    for (const msg of messages.value) {
      for (const sug of suggestionFromMessage(msg)) {
        if (seen.has(sug.id)) continue;
        seen.add(sug.id);
        const sent = sentIds.value.has(sug.id) || textWasForwarded(sug.text, bodies);
        items.push({ ...sug, sent });
      }
    }
    return items;
  });

  const latestSuggestMessageId = computed(() => latestSuggestId(messages.value));

  /** Latest review_suggest batch only, minus items already forwarded. */
  const pendingSuggestions = computed(() => {
    const latestMessageId = latestSuggestMessageId.value;
    if (!latestMessageId) return [];
    return suggestions.value.filter(
      (item) => item.messageId === latestMessageId && !item.sent,
    );
  });

  /** Earlier batches, plus anything already forwarded from the latest batch. */
  const archiveSuggestions = computed(() => {
    const latestMessageId = latestSuggestMessageId.value;
    return suggestions.value.filter(
      (item) => item.sent || item.messageId !== latestMessageId,
    );
  });

  const streamState = {
    messages,
    inFlightStreamId,
    streamingReasoning,
    streamingReasoningDone,
    streamingReasoningItemId,
    queryStatus,
  };

  function resetStreamState() {
    inFlightStreamId.value = null;
    resetReasoningState(streamState);
    queryStatus.value = null;
  }

  function discardInFlightStream() {
    inFlightStreamId.value = null;
    const next = messages.value.filter(
      (item) => item.data?._streaming !== true && !String(item.id).startsWith("stream_"),
    );
    if (next.length !== messages.value.length) messages.value = next;
  }

  function clearCancelReconcileTimer() {
    cancelEpoch += 1;
    if (cancelReconcileTimer !== undefined) {
      clearTimeout(cancelReconcileTimer);
      cancelReconcileTimer = undefined;
    }
  }

  function closeStream(options?: { preserveQuerying?: boolean }) {
    clearCancelReconcileTimer();
    sseHandle?.close();
    sseHandle = null;
    connected.value = false;
    if (!options?.preserveQuerying) {
      querying.value = false;
      cancelling.value = false;
      awaitingInitialStart = false;
    }
    resetStreamState();
  }

  function handleEvent(event: StreamEvent) {
    switch (event.type) {
      case "stream.snapshot": {
        const p = event.payload as unknown as StreamSnapshotPayload;
        const incoming = Array.isArray(p.messages) ? p.messages : [];
        const sid = reviewSession.value?.id || event.session_id;
        discardInFlightStream();
        resetStreamState();
        if (p.querying === true) {
          querying.value = true;
        } else if (!awaitingInitialStart) {
          clearCancelReconcileTimer();
          querying.value = false;
          cancelling.value = false;
        }
        messages.value = mergeReviewHistory(messages.value, incoming, Boolean(p.has_more));
        for (const run of p.active_runs || []) {
          if (run.session_id === sid && isActiveRunState(run.state)) {
            querying.value = true;
            const phase = run.state === "waiting_subagents" ? "waiting_subagents" : run.phase;
            if (phase) {
              applyQueryStatus(streamState, phase, Number(run.iteration ?? 0), run.tool_name || undefined);
            }
          }
        }
        hydrateStreamingItems(streamState, p.streaming_items || [], sid);
        historySynced.value = true;
        break;
      }
      case "item.started": {
        const p = event.payload as unknown as ItemStartedPayload;
        reduceStartItem(streamState, p, reviewSession.value?.id || event.session_id);
        break;
      }
      case "item.delta": {
        const p = event.payload as unknown as ItemDeltaPayload;
        reduceItemDelta(
          streamState,
          p.item_id,
          p.channel,
          p.delta,
          Boolean(p.done),
          reviewSession.value?.id || event.session_id,
        );
        break;
      }
      case "item.completed": {
        const p = event.payload as unknown as ItemCompletedPayload;
        if (!p?.item?.id) break;
        reduceCompleteItem(streamState, p.item);
        if (p.item.message_type === "system" && p.item.is_error) {
          error.value = reviewErrorText(p.item.data?.error_code, p.item.display_content);
        }
        break;
      }
      case "run.state": {
        const p = event.payload as unknown as RunStatePayload;
        if (isActiveRunState(p.state)) {
          const starting = !querying.value || awaitingInitialStart;
          if (starting) {
            clearCancelReconcileTimer();
            awaitingInitialStart = false;
            querying.value = true;
            cancelling.value = false;
            selectedIds.value = [];
            resetStreamState();
          }
          const phase = p.state === "waiting_subagents" ? "waiting_subagents" : p.phase;
          if (phase) {
            applyQueryStatus(streamState, phase, Number(p.iteration ?? 0), p.tool_name || undefined);
          }
          break;
        }
        // Terminal run state
        clearCancelReconcileTimer();
        awaitingInitialStart = false;
        querying.value = false;
        cancelling.value = false;
        inFlightStreamId.value = null;
        queryStatus.value = null;
        if (reviewSession.value?.id) settledReviewIds.add(reviewSession.value.id);
        if (streamingReasoning.value) streamingReasoningDone.value = true;
        if (p.error && (p.error.code || p.error.message)) {
          error.value = reviewErrorText(p.error.code, p.error.message);
        }
        void refreshReviews();
        break;
      }
      case "notice": {
        if (!event.session_id) break;
        const p = event.payload as unknown as NoticePayload;
        if (p.level === "error" && (p.code || p.message)) {
          error.value = reviewErrorText(p.code, p.message);
        }
        break;
      }
      case "auth.revoked": {
        const p = event.payload as unknown as AuthRevokedPayload;
        closeStream();
        handleAuthInvalid(p.reason || "auth_revoked");
        break;
      }
      default:
        break;
    }
  }

  function connectReviewStream(sessionId: string, options?: { preserveQuerying?: boolean }) {
    closeStream(options);
    sseHandle = createSseClient({
      url: `/api/sessions/${encodeURIComponent(sessionId)}/events`,
      headers: () => authHeaders("GET"),
      onOpen: () => {
        if (reviewSession.value?.id !== sessionId) return;
        connected.value = true;
        if (pendingTask !== null) {
          const content = pendingTask;
          pendingTask = null;
          void sendReviewTask(sessionId, content);
        }
      },
      onEvent: (ev) => {
        if (ev.type === "auth.revoked") {
          handleEvent(ev);
          return;
        }
        if (reviewSession.value?.id !== sessionId) return;
        handleEvent(ev);
      },
      onStatusError: (status) => status === 401 || status === 403 || status === 404,
      onClose: () => {
        connected.value = false;
      },
    });
  }

  async function openReview() {
    const sourceId = sourceSessionId.value;
    if (!sourceId) return;
    open.value = true;
    error.value = "";
    if (
      reviewSession.value &&
      reviewSession.value.parent_session_id === sourceId &&
      connected.value
    ) {
      historySynced.value = true;
      return;
    }
    const seq = ++historySeq;
    const keepTranscript =
      reviewSession.value?.parent_session_id === sourceId && messages.value.length > 0;
    if (!keepTranscript) historySynced.value = false;
    loading.value = true;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sourceId)}/review`, {
        method: "POST",
      });
      if (seq !== historySeq) return;
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        const code = body?.detail?.code || body?.detail || res.statusText;
        throw new Error(typeof code === "string" ? code : t("chat.review.openFailed"));
      }
      const data = (await res.json()) as OpenReviewResponse;
      const sessionId = data.session.id;
      const switched = reviewSession.value?.id !== sessionId;
      reviewSession.value = data.session;
      if (switched) {
        messages.value = [];
        selectedIds.value = [];
      }
      resetStreamState();
      restoreSent(sessionId);
      const history = await fetchAllSessionMessages(sessionId);
      if (seq !== historySeq || reviewSession.value?.id !== sessionId) return;
      messages.value = mergeReviewHistory(messages.value, history, false);
      historySynced.value = true;
      connectReviewStream(sessionId);
    } catch (exc) {
      if (seq !== historySeq) return;
      historySynced.value = true;
      error.value = exc instanceof Error ? exc.message : t("chat.review.openFailed");
    } finally {
      if (seq === historySeq) loading.value = false;
    }
  }

  function closeReview() {
    open.value = false;
    closeStream();
  }

  async function sendReviewQuery(text?: string) {
    const content = (text ?? draft.value).trim();
    const sessionId = reviewSession.value?.id;
    if (!content || !sessionId || !connected.value) return;
    const messageId = shortId("msg");
    discardInFlightStream();
    resetStreamState();
    selectedIds.value = [];
    messages.value = [
      ...messages.value,
      {
        id: messageId,
        session_id: sessionId,
        message_type: "user_input",
        display_content: content,
        created_at: new Date().toISOString(),
        data: {},
      },
    ];
    draft.value = "";
    awaitingInitialStart = true;
    querying.value = true;
    const res = await submitSessionTurn(sessionId, {
      content,
      message_id: messageId,
      language: locale.value,
      input_origin: "composer",
    });
    if (!res.ok && reviewSession.value?.id === sessionId) {
      awaitingInitialStart = false;
      querying.value = false;
      messages.value = messages.value.filter((item) => item.id !== messageId);
      error.value = reviewErrorText(res.code, res.message);
    }
  }

  async function reconcileStalledReviewCancel(sessionId: string, epoch: number) {
    if (epoch !== cancelEpoch || !cancelling.value || reviewSession.value?.id !== sessionId) return;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/runtime`);
      if (epoch !== cancelEpoch || !cancelling.value || reviewSession.value?.id !== sessionId) {
        return;
      }
      if (res.ok) {
        const data = (await res.json()) as { activity?: unknown };
        if (epoch !== cancelEpoch || !cancelling.value || reviewSession.value?.id !== sessionId) {
          return;
        }
        if (data.activity !== "running") {
          querying.value = false;
          cancelling.value = false;
          resetStreamState();
          void refreshReviews();
          return;
        }
      }
    } catch {
      /* Restore stop button on transient error without falsely unlocking. */
    }
    if (epoch === cancelEpoch && cancelling.value && reviewSession.value?.id === sessionId) {
      cancelling.value = false;
    }
  }

  async function cancelReviewQuery(): Promise<boolean> {
    const sessionId = reviewSession.value?.id;
    if (!sessionId) return false;
    if (cancelling.value) return true;
    cancelling.value = true;
    const res = await cancelSessionTurn(sessionId);
    if (!res.ok) {
      if (reviewSession.value?.id === sessionId) cancelling.value = false;
      return false;
    }
    if (reviewSession.value?.id !== sessionId) return true;
    if (!res.data.cancelled) {
      querying.value = false;
      cancelling.value = false;
      resetStreamState();
      void refreshReviews();
      return true;
    }
    clearCancelReconcileTimer();
    const epoch = cancelEpoch;
    cancelReconcileTimer = setTimeout(() => {
      cancelReconcileTimer = undefined;
      void reconcileStalledReviewCancel(sessionId, epoch);
    }, 5_000);
    return true;
  }

  function toggleSuggestion(id: string) {
    const item = suggestions.value.find((entry) => entry.id === id);
    if (!item || item.sent) return;
    const set = new Set(selectedIds.value);
    if (set.has(id)) set.delete(id);
    else set.add(id);
    selectedIds.value = [...set];
  }

  function buildForwardText(): string {
    const picked = suggestions.value.filter(
      (item) => !item.sent && selectedIds.value.includes(item.id),
    );
    return formatReviewForward(picked.map((item) => item.text));
  }

  function rememberSent(ids: Iterable<string>) {
    const next = new Set(sentIds.value);
    let changed = false;
    for (const id of ids) {
      if (!id || next.has(id)) continue;
      next.add(id);
      changed = true;
    }
    if (!changed) return;
    sentIds.value = next;
    const sessionId = reviewSession.value?.id;
    if (sessionId) writeStoredSentIds(sessionId, next);
  }

  function restoreSent(sessionId: string) {
    rememberSent(readStoredSentIds(sessionId));
  }

  function markSelectedSent() {
    rememberSent(selectedIds.value);
    selectedIds.value = [];
  }

  function reviewErrorText(code: unknown, fallback?: string | null): string {
    if (typeof code === "string" && code.trim()) {
      const normalized = code.trim();
      if (hasMessage(`chat.review.errors.${normalized}`)) {
        return t(`chat.review.errors.${normalized}`);
      }
      if (hasMessage(`common.error.ws.${normalized}`)) {
        return t(`common.error.ws.${normalized}`);
      }
    }
    const cleanFallback = String(fallback || "").trim();
    return cleanFallback || t("chat.review.openFailed");
  }

  async function refreshReviews() {
    const sourceId = sourceSessionId.value;
    if (!sourceId || !/^web_[0-9a-f]{12}$/.test(sourceId)) return;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sourceId)}/reviews`);
      if (!res.ok) return;
      const data = (await res.json()) as { items?: ReviewRecord[] };
      savedReviews.value = Array.isArray(data.items) ? data.items : [];
      void resumeRunningReview();
    } catch {
      /* List is backfill only; live review renders from current messages. */
    }
  }

  async function resumeRunningReview() {
    const running = [...savedReviews.value].reverse().find((item) => item.status === "running");
    if (!running || settledReviewIds.has(running.session_id)) return;
    if (reviewSession.value?.id === running.session_id && sseHandle) return;
    const sourceId = sourceSessionId.value;
    anchorId.value = running.anchor_message_id;
    querying.value = true;
    reviewSession.value = {
      id: running.session_id,
      user_id: reviewSession.value?.user_id ?? "",
      project_id: reviewSession.value?.project_id ?? null,
      parent_session_id: sourceId,
      title: reviewSession.value?.title ?? "",
      is_active: true,
      created_at: reviewSession.value?.created_at ?? "",
      updated_at: reviewSession.value?.updated_at ?? "",
    };
    try {
      const history = await fetchAllSessionMessages(running.session_id);
      if (reviewSession.value?.id !== running.session_id) return;
      messages.value = mergeReviewHistory(messages.value, history, false);
      historySynced.value = true;
    } catch {
      /* Connect live stream even if initial history fetch fails. */
    }
    if (reviewSession.value?.id === running.session_id) {
      connectReviewStream(running.session_id, { preserveQuerying: true });
    }
  }

  function liveBody(): string {
    for (let index = messages.value.length - 1; index >= 0; index -= 1) {
      const msg = messages.value[index];
      if (msg?.message_type !== "assistant_response") continue;
      const text = String(msg.display_content || "").trim();
      if (text) return text;
    }
    return "";
  }

  function liveError(): string {
    for (let index = messages.value.length - 1; index >= 0; index -= 1) {
      const msg = messages.value[index];
      if (!msg) continue;
      if (msg.message_type === "user_input") break;
      if (msg.message_type === "system" && msg.is_error) {
        return reviewErrorText(msg.data?.error_code, msg.display_content);
      }
    }
    return "";
  }

  function storedFor(messageId: string): ReviewRecord | null {
    for (let index = savedReviews.value.length - 1; index >= 0; index -= 1) {
      const item = savedReviews.value[index];
      if (item?.anchor_message_id === messageId) return item;
    }
    return null;
  }

  function viewFor(messageId: string): ReviewMessageView | null {
    const stored = storedFor(messageId);
    const live = anchorId.value === messageId;
    if (!live && !stored) return null;
    const bodies = forwardedBodies(sourceMessages?.value ?? []);
    const liveItems = suggestions.value.filter(
      (item) => item.messageId === latestSuggestMessageId.value,
    );
    const items = live ? liveItems : (stored?.suggestions ?? []);
    const body = live ? liveBody() : stored?.body || "";
    const storedError =
      stored && (stored.error_code || stored.error_message)
        ? reviewErrorText(stored.error_code, stored.error_message)
        : "";
    const effectiveError = live ? error.value || liveError() || storedError : storedError;
    const hasResult = Boolean(body.trim()) || items.length > 0;
    const finishedLocally = live && !querying.value && (hasResult || Boolean(effectiveError));
    const running = (live && querying.value) || (stored?.status === "running" && !finishedLocally);
    if (!running && !hasResult && !effectiveError) return null;
    const activeTool = queryStatus.value?.toolName?.trim() || "";
    const toolHint =
      activeTool && !isSilentStatusTool(activeTool) ? toolNowLabel(activeTool) : "";
    return {
      querying: running,
      cancelling: live && cancelling.value,
      hint: running ? toolHint || t("chat.review.running") : "",
      error: effectiveError,
      body,
      suggestions: items.map((item) => ({
        id: item.id,
        text: item.text,
        evidence: item.evidence || "",
        sent: sentIds.value.has(item.id) || textWasForwarded(item.text, bodies),
      })),
    };
  }

  async function sendReviewTask(sessionId: string, content: string) {
    awaitingInitialStart = true;
    querying.value = true;
    const res = await submitSessionTurn(sessionId, {
      content,
      message_id: shortId("msg"),
      language: locale.value,
      input_origin: "composer",
    });
    if (!res.ok && reviewSession.value?.id === sessionId) {
      awaitingInitialStart = false;
      querying.value = false;
      error.value = reviewErrorText(res.code, res.message);
    }
  }

  async function startReview(messageId: string, focus: string) {
    const sourceId = sourceSessionId.value;
    if (!sourceId || querying.value) return;
    error.value = "";
    anchorId.value = messageId;
    querying.value = true;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sourceId)}/review`, {
        method: "POST",
        body: JSON.stringify({ message_id: messageId }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        const code = (body as { detail?: { code?: string } })?.detail?.code;
        throw new Error(reviewErrorText(code));
      }
      const data = (await res.json()) as OpenReviewResponse;
      reviewSession.value = data.session;
      messages.value = [];
      resetStreamState();
      pendingTask = focus.trim();
      connectReviewStream(data.session.id, { preserveQuerying: true });
    } catch (exc) {
      querying.value = false;
      pendingTask = null;
      error.value = exc instanceof Error ? exc.message : t("chat.review.openFailed");
    }
  }

  watch(
    sourceSessionId,
    (id) => {
      historySeq += 1;
      // Always close any active Review SSE (including inline reviews when `open.value === false`).
      closeReview();
      messages.value = [];
      reviewSession.value = null;
      historySynced.value = false;
      selectedIds.value = [];
      anchorId.value = null;
      savedReviews.value = [];
      pendingTask = null;
      resetStreamState();
      if (id && /^web_[0-9a-f]{12}$/.test(id)) void refreshReviews();
    },
    { immediate: true },
  );

  watch(
    () => reviewSession.value?.id,
    (sessionId) => {
      if (sessionId) restoreSent(sessionId);
    },
  );

  watch(suggestions, (items) => {
    rememberSent(items.filter((item) => item.sent).map((item) => item.id));
  });

  onUnmounted(() => closeReview());

  return {
    open,
    loading,
    historyLoading,
    historySynced,
    error,
    reviewSession,
    messages,
    connected,
    querying,
    cancelling,
    queryStatus,
    streamingReasoning,
    streamingReasoningDone,
    streamingReasoningItemId,
    inFlightStreamId,
    draft,
    suggestions,
    pendingSuggestions,
    archiveSuggestions,
    selectedIds,
    openReview,
    closeReview,
    startReview,
    viewFor,
    noteForwarded: rememberSent,
    sendReviewQuery,
    cancelReviewQuery,
    toggleSuggestion,
    buildForwardText,
    markSelectedSent,
    /** Exposed for unit tests — canonical StreamEvent reducer. */
    handleEvent,
  };
}
