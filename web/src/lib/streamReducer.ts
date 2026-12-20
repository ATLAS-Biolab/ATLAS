import type { Ref } from "vue";
import type {
  ItemStartedPayload,
  StreamingItemSnapshot,
} from "@/types/stream";
import type { DisplayMessage } from "@/types/message";

export interface QueryStatusState {
  phase: string;
  iteration: number;
  toolName: string;
}

export interface StreamItemState {
  messages: Ref<DisplayMessage[]>;
  inFlightStreamId: Ref<string | null>;
  streamingReasoning: Ref<string>;
  streamingReasoningDone: Ref<boolean>;
  streamingReasoningItemId: Ref<string | null>;
  queryStatus: Ref<QueryStatusState | null>;
}

/** True when a run.state / ActiveRunSnapshot state means the turn is still live. */
export function isActiveRunState(state: string | null | undefined): boolean {
  return state === "accepted" || state === "running" || state === "waiting_subagents";
}

export function upsertTranscriptMessage(
  messages: Ref<DisplayMessage[]>,
  item: DisplayMessage,
): void {
  const index = messages.value.findIndex((entry) => entry.id === item.id);
  if (index >= 0) {
    const next = [...messages.value];
    next[index] = item;
    messages.value = next;
    return;
  }
  messages.value = [...messages.value, item];
}

export function resetReasoningState(state: StreamItemState): void {
  state.streamingReasoning.value = "";
  state.streamingReasoningDone.value = false;
  state.streamingReasoningItemId.value = null;
}

export function finishReasoningState(state: StreamItemState): void {
  if (state.streamingReasoning.value) {
    state.streamingReasoningDone.value = true;
  }
}

export function applyQueryStatus(
  state: StreamItemState,
  phase: string,
  iteration: number,
  toolName?: string,
): void {
  const keep = phase === "tools" ? state.queryStatus.value?.toolName || "" : "";
  state.queryStatus.value = {
    phase,
    iteration,
    toolName: phase === "tools" ? toolName || keep : "",
  };
}

/** Shared `item.started` reducer for both main chat and review streams. */
export function reduceStartItem(
  state: StreamItemState,
  payload: ItemStartedPayload,
  sessionId: string,
): void {
  if (!payload?.item_id) return;
  if (payload.message_type === "assistant_response") {
    // Wait for first non-empty text delta before inserting bubble so liveStatusHint
    // and thinking trace render cleanly without an empty assistant bubble.
    if (payload.display_content) {
      upsertTranscriptMessage(state.messages, {
        id: payload.item_id,
        session_id: sessionId,
        message_type: "assistant_response",
        display_content: payload.display_content,
        display_style: payload.display_style || "default",
        created_at: payload.created_at,
        data: { ...(payload.data || {}), _streaming: true },
      });
      state.inFlightStreamId.value = payload.item_id;
    }
    return;
  }
  upsertTranscriptMessage(state.messages, {
    id: payload.item_id,
    session_id: sessionId,
    message_type: payload.message_type,
    display_content: payload.display_content || "",
    display_style: payload.display_style,
    tool_name: payload.tool_name,
    tool_call_id: payload.tool_call_id,
    created_at: payload.created_at,
    data: payload.data,
  });
}

/** Shared `item.delta` reducer with late-delta guard across main chat and review streams. */
export function reduceItemDelta(
  state: StreamItemState,
  itemId: string,
  channel: "text" | "reasoning",
  delta: string,
  done = false,
  sessionId = "",
): void {
  if (!itemId) return;
  if (channel === "reasoning") {
    if (
      delta &&
      (state.streamingReasoningItemId.value !== itemId || state.streamingReasoningDone.value)
    ) {
      state.streamingReasoning.value = delta;
      state.streamingReasoningDone.value = false;
      state.streamingReasoningItemId.value = itemId;
    } else if (delta) {
      state.streamingReasoning.value += delta;
      state.streamingReasoningItemId.value = itemId;
    }
    if (done) {
      state.streamingReasoningDone.value = true;
      if (!state.streamingReasoningItemId.value) {
        state.streamingReasoningItemId.value = itemId;
      }
    }
    return;
  }

  if (delta) finishReasoningState(state);
  const index = state.messages.value.findIndex((entry) => entry.id === itemId);
  if (index >= 0) {
    const existing = state.messages.value[index];
    // Never regress an already-completed canonical persisted message if a late delta arrives.
    if (existing.data?._streaming !== true && typeof existing.message_index === "number") {
      if (done && state.inFlightStreamId.value === itemId) {
        state.inFlightStreamId.value = null;
      }
      return;
    }
    const next = [...state.messages.value];
    next[index] = {
      ...existing,
      display_content: `${existing.display_content || ""}${delta}`,
      data: { ...(existing.data || {}), _streaming: !done },
    };
    state.messages.value = next;
    if (next[index].display_content) {
      state.inFlightStreamId.value = done ? null : itemId;
    }
  } else if (delta) {
    state.messages.value = [
      ...state.messages.value,
      {
        id: itemId,
        session_id: sessionId,
        message_type: "assistant_response",
        display_content: delta,
        data: { _streaming: !done },
      },
    ];
    state.inFlightStreamId.value = done ? null : itemId;
  }
  if (done && state.inFlightStreamId.value === itemId) {
    state.inFlightStreamId.value = null;
  }
}

/** Shared idempotent `item.completed` reducer with tool→llm status handoff. */
export function reduceCompleteItem(state: StreamItemState, item: DisplayMessage): void {
  if (!item?.id) return;
  upsertTranscriptMessage(state.messages, item);
  if (state.inFlightStreamId.value === item.id) {
    state.inFlightStreamId.value = null;
  }
  if (state.streamingReasoningItemId.value === item.id) {
    resetReasoningState(state);
  }
  if (
    item.message_type === "tool_result" &&
    state.queryStatus.value?.phase === "tools" &&
    state.queryStatus.value.toolName &&
    item.tool_name === state.queryStatus.value.toolName
  ) {
    const resolvedIds = new Set<string>();
    for (const entry of state.messages.value) {
      if (
        (entry.message_type === "tool_result" || entry.display_style === "tool_result") &&
        entry.tool_call_id
      ) {
        resolvedIds.add(entry.tool_call_id);
      }
    }
    const hasRemaining = state.messages.value.some(
      (entry) =>
        (entry.message_type === "tool_call" || entry.display_style === "tool_call") &&
        entry.tool_name === item.tool_name &&
        (!entry.tool_call_id || !resolvedIds.has(entry.tool_call_id)),
    );
    if (!hasRemaining) {
      state.queryStatus.value = {
        phase: "llm",
        iteration: state.queryStatus.value.iteration,
        toolName: "",
      };
    }
  }
}

/** Shared `stream.snapshot.streaming_items` hydration for both main chat and review. */
export function hydrateStreamingItems(
  state: StreamItemState,
  streamingItems: StreamingItemSnapshot[],
  sessionId: string,
): void {
  for (const item of streamingItems) {
    if (!item?.item_id) continue;
    if (item.message_type === "assistant_response") {
      if (item.reasoning) {
        state.streamingReasoning.value = item.reasoning;
        state.streamingReasoningDone.value = Boolean(item.reasoning_done);
        state.streamingReasoningItemId.value = item.item_id;
      }
      if (item.text) {
        const textDone = Boolean(item.text_done);
        upsertTranscriptMessage(state.messages, {
          id: item.item_id,
          session_id: sessionId,
          message_type: "assistant_response",
          display_content: item.text,
          data: { _streaming: !textDone },
        });
        state.inFlightStreamId.value = textDone ? null : item.item_id;
      }
    } else {
      upsertTranscriptMessage(state.messages, {
        id: item.item_id,
        session_id: sessionId,
        message_type: item.message_type,
        display_content: item.display_content || "",
        display_style: item.display_style,
        tool_name: item.tool_name,
        tool_call_id: item.tool_call_id,
        data: item.data,
      });
    }
  }
}
