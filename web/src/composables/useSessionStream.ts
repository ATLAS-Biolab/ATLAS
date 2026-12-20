import { computed, onUnmounted, ref, watch } from "vue";
import { apiFetch } from "@/api/client";
import { authHeaders } from "@/composables/useAuth";
import { useToast } from "@/composables/useToast";
import { hasMessage, locale, t } from "@/i18n";
import {
  cancelSessionTurn,
  updateSessionPreferences,
} from "@/lib/sessionCommands";
import { createSseClient, type SseClientHandle } from "@/lib/sseClient";
import { isActiveRunState } from "@/lib/streamReducer";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import type {
  AuthRevokedPayload,
  ItemCompletedPayload,
  ItemDeltaPayload,
  ItemStartedPayload,
  NoticePayload,
  PermissionUpdatedPayload,
  RunStatePayload,
  SessionUpdatedPayload,
  StreamEvent,
  StreamSnapshotPayload,
  TurnReplacedPayload,
} from "@/types/stream";
import type { DisplayMessage, PermissionRequestPayload } from "@/types/message";
import { shortId } from "@/utils/id";

const CANCEL_RECONCILE_MS = 5_000;

function newMsgId() {
  return shortId("msg");
}

/** Error message localized by stable machine `code`, falling back to server `message`. */
export function streamErrorText(payload: { message?: string; code?: string }): string {
  const code = String(payload.code || "").trim();
  const key = `common.error.ws.${code}`;
  if (code && hasMessage(key)) return t(key);
  return String(payload.message || t("common.error.generic"));
}

/** Alias kept for template components importing error text helper. */
export const wsErrorText = streamErrorText;

const QUERY_STATUS_KEYS: Record<string, string> = {
  llm: "enums.queryStatus.llm",
  tools: "enums.queryStatus.tools",
  vision: "enums.queryStatus.vision",
};

export function queryStatusLabel(phase: string): string {
  const key = QUERY_STATUS_KEYS[phase];
  return key ? t(key) : phase;
}

export function finalizeDanglingSubagentRuns(chat: ReturnType<typeof useChatStore>): void {
  chat.finalizeDanglingSubagentRuns();
}

export function useSessionStream(handlers: {
  onEvent: (event: StreamEvent) => void;
  getProjectId?: () => string | null;
  onSessionInvalid?: () => void;
  onAuthInvalid?: (reason?: string) => void;
  onAuthRevoked?: (payload: { reason?: string; message?: string }) => void;
}) {
  const auth = useAuthStore();
  const chat = useChatStore();
  let sseHandle: SseClientHandle | null = null;
  let cancelReconcileTimer: ReturnType<typeof setTimeout> | undefined;
  let cancelEpoch = 0;
  let sessionInvalidHandled = false;

  function clearCancelReconcileTimer() {
    cancelEpoch += 1;
    if (cancelReconcileTimer !== undefined) {
      clearTimeout(cancelReconcileTimer);
      cancelReconcileTimer = undefined;
    }
  }

  function closeHandle() {
    sseHandle?.close();
    sseHandle = null;
  }

  function stopConnection() {
    clearCancelReconcileTimer();
    closeHandle();
    chat.setConnected(false);
    chat.setReconnecting(false);
    chat.failReplaceTurn();
    chat.setQuerying(false);
  }

  function markSessionInvalid() {
    if (sessionInvalidHandled) return;
    sessionInvalidHandled = true;
    stopConnection();
    handlers.onSessionInvalid?.();
  }

  function markAuthInvalid(reason?: string) {
    if (sessionInvalidHandled) return;
    sessionInvalidHandled = true;
    stopConnection();
    handlers.onAuthInvalid?.(reason);
  }

  function markAuthRevoked(payload: { reason?: string; message?: string }) {
    if (sessionInvalidHandled) return;
    sessionInvalidHandled = true;
    stopConnection();
    handlers.onAuthRevoked?.(payload);
  }

  async function reconcileStalledCancel(sessionId: string, epoch: number) {
    if (epoch !== cancelEpoch || !chat.cancelling || chat.chatId !== sessionId) return;
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/runtime`);
      if (epoch !== cancelEpoch || !chat.cancelling || chat.chatId !== sessionId) return;
      if (res.ok) {
        const data = (await res.json()) as { activity?: unknown };
        if (epoch !== cancelEpoch || !chat.cancelling || chat.chatId !== sessionId) return;
        if (data.activity !== "running") {
          chat.setQuerying(false);
          chat.finalizeDanglingSubagentRuns();
          return;
        }
      }
    } catch {
      // Never falsely unlock composer on transient network failure; restore stop button for retry.
    }
    if (epoch === cancelEpoch && chat.cancelling && chat.chatId === sessionId) {
      chat.setCancelling(false);
    }
  }

  function scheduleCancelReconcile() {
    clearCancelReconcileTimer();
    const sessionId = chat.chatId;
    if (!sessionId) return;
    const epoch = cancelEpoch;
    cancelReconcileTimer = setTimeout(() => {
      cancelReconcileTimer = undefined;
      void reconcileStalledCancel(sessionId, epoch);
    }, CANCEL_RECONCILE_MS);
  }

  watch(
    () => chat.cancelling,
    (value) => {
      if (!value) clearCancelReconcileTimer();
    },
  );

  function syncLanguage() {
    const sid = chat.chatId;
    if (!sid || !chat.connected || !auth.authSessionId) return;
    void updateSessionPreferences(sid, {
      project_id: handlers.getProjectId?.() ?? null,
      language: locale.value,
    });
  }

  watch(locale, () => syncLanguage());

  function buildEventsUrl(sessionId: string): string {
    const pid = handlers.getProjectId?.();
    const query = pid ? `?project_id=${encodeURIComponent(pid)}` : "";
    return `/api/sessions/${encodeURIComponent(sessionId)}/events${query}`;
  }

  function openStream() {
    if (!auth.authSessionId) return;
    closeHandle();
    sessionInvalidHandled = false;

    if (!chat.chatId) {
      chat.setChatId(shortId("web"));
    }
    const targetSessionId = chat.chatId!;

    sseHandle = createSseClient({
      url: () => buildEventsUrl(targetSessionId),
      headers: () => authHeaders("GET"),
      onOpen: () => {
        if (chat.chatId !== targetSessionId) return;
        chat.setReconnecting(false);
        chat.setConnected(true);
        syncLanguage();
      },
      onEvent: (event) => {
        if (chat.chatId !== targetSessionId) return;
        if (event.type === "auth.revoked") {
          markAuthRevoked(event.payload as unknown as AuthRevokedPayload);
          return;
        }
        handlers.onEvent(event);
      },
      onStatusError: (status, body) => {
        if (chat.chatId !== targetSessionId) return true;
        const detail = (body as { detail?: { code?: string; reason?: string } } | null)?.detail;
        if (status === 401) {
          markAuthInvalid(detail?.code || detail?.reason || "invalid_session");
          return true;
        }
        if (status === 404 || status === 403 || status === 400) {
          markSessionInvalid();
          return true;
        }
        return false;
      },
      onReconnecting: () => {
        if (chat.chatId !== targetSessionId) return;
        chat.setConnected(false);
        chat.setReconnecting(true);
      },
      onClose: () => {
        if (chat.chatId !== targetSessionId) return;
        chat.setConnected(false);
      },
    });
  }

  function connect() {
    chat.setReconnecting(false);
    chat.setHistorySynced(false);
    chat.resetHistoryPage();
    openStream();
  }

  function switchToSession(nextChatId: string) {
    if (chat.chatId === nextChatId && sseHandle?.isConnected()) {
      return;
    }
    clearCancelReconcileTimer();
    closeHandle();
    chat.setChatId(nextChatId);
    chat.setHistorySynced(false);
    chat.resetHistoryPage();
    chat.clearSubagentRuns();
    chat.setMessages([]);
    chat.failReplaceTurn();
    chat.setQuerying(false);
    chat.setConnected(false);
    chat.setReconnecting(false);
    openStream();
  }

  async function cancelQuery(): Promise<boolean> {
    const sid = chat.chatId;
    if (!sid) return false;
    if (chat.cancelling) return true;
    chat.setCancelling(true);
    const res = await cancelSessionTurn(sid, handlers.getProjectId?.() ?? null);
    if (!res.ok) {
      if (chat.chatId === sid) chat.setCancelling(false);
      return false;
    }
    if (chat.chatId !== sid) return true;
    if (!res.data.cancelled) {
      chat.setQuerying(false);
      chat.finalizeDanglingSubagentRuns();
      return true;
    }
    scheduleCancelReconcile();
    return true;
  }

  function disconnect(options?: { clearQuerying?: boolean }) {
    clearCancelReconcileTimer();
    closeHandle();
    chat.setConnected(false);
    chat.setReconnecting(false);
    if (options?.clearQuerying !== false) {
      chat.setQuerying(false);
    }
  }

  watch(
    () => auth.authSessionId,
    (id, previous) => {
      if (previous && !id) {
        stopConnection();
      }
    },
  );

  // Page leave must not cancel the server run; close SSE without clearing querying.
  onUnmounted(() => disconnect({ clearQuerying: false }));

  return {
    connect,
    cancelQuery,
    disconnect,
    switchToSession,
    reconnecting: computed(() => chat.reconnecting),
  };
}

export function useChatEvents(options?: {
  onStateUpdate?: (
    payload: Record<string, unknown>,
    source: "query_started" | "state_update",
  ) => void;
  onItemCompleted?: (item: DisplayMessage) => void;
  onSnapshot?: (payload: StreamSnapshotPayload, sessionId: string) => void;
  onSessionUpdated?: (payload: SessionUpdatedPayload, sessionId: string) => void;
  onQueryDone?: (payload: Record<string, unknown>) => void;
  onSessionTitleUpdated?: (payload: { session_id?: string; title?: string }) => void;
  onPermissionTimeout?: (requestId: string) => void;
  onPermissionsCleared?: () => void;
  onAuthInvalid?: (reason?: string) => void;
}) {
  const chat = useChatStore();
  const permissionQueue: PermissionRequestPayload[] = [];
  const pendingPermission = ref<PermissionRequestPayload | null>(null);
  const pendingPermissions = ref<PermissionRequestPayload[]>([]);
  const answeredPermissionIds = new Set<string>();

  function syncPendingPermission() {
    pendingPermissions.value = [...permissionQueue];
    pendingPermission.value = permissionQueue[0] ?? null;
  }

  function clearPermissions() {
    permissionQueue.length = 0;
    answeredPermissionIds.clear();
    syncPendingPermission();
    options?.onPermissionsCleared?.();
  }

  function enqueuePermission(req: PermissionRequestPayload) {
    const now = Date.now();
    const existingIdx = permissionQueue.findIndex((item) => item.request_id === req.request_id);
    if (existingIdx >= 0) {
      const existing = permissionQueue[existingIdx];
      const existingReceivedAt = existing.received_at_ms ?? now;
      let mergedTimeout = req.timeout_seconds;
      let mergedReceivedAt = existingReceivedAt;
      if (
        typeof existing.timeout_seconds === "number" &&
        existing.timeout_seconds > 0 &&
        typeof req.timeout_seconds === "number" &&
        req.timeout_seconds > 0
      ) {
        const existingDeadline = existingReceivedAt + existing.timeout_seconds * 1000;
        const incomingReceivedAt = req.received_at_ms ?? now;
        const incomingDeadline = incomingReceivedAt + req.timeout_seconds * 1000;
        if (incomingDeadline > existingDeadline) {
          mergedTimeout = existing.timeout_seconds;
          mergedReceivedAt = existingReceivedAt;
        } else {
          mergedTimeout = req.timeout_seconds;
          mergedReceivedAt = incomingReceivedAt;
        }
      }
      permissionQueue[existingIdx] = {
        ...existing,
        ...req,
        timeout_seconds: mergedTimeout,
        received_at_ms: mergedReceivedAt,
        timed_out: existing.timed_out || req.timed_out,
      };
    } else {
      permissionQueue.push({
        ...req,
        received_at_ms: req.received_at_ms ?? now,
      });
    }
    syncPendingPermission();
  }

  function dismissPermission(requestId: string) {
    const idx = permissionQueue.findIndex((item) => item.request_id === requestId);
    if (idx >= 0) permissionQueue.splice(idx, 1);
    syncPendingPermission();
  }

  function notePermissionAnswered(requestId: string) {
    answeredPermissionIds.add(requestId);
  }

  function unmarkPermissionAnswered(requestId: string) {
    answeredPermissionIds.delete(requestId);
    const idx = permissionQueue.findIndex((item) => item.request_id === requestId);
    if (idx >= 0) {
      const current = permissionQueue[idx];
      permissionQueue[idx] = {
        ...current,
        retry_nonce: (current.retry_nonce ?? 0) + 1,
      };
      syncPendingPermission();
    }
  }

  watch(
    () => chat.chatId,
    () => {
      clearPermissions();
    },
  );

  function handleSubagentEvent(event: StreamEvent) {
    const runId = String(event.run_id || "").trim();
    if (!runId) return;
    if (event.type === "run.state") {
      const p = event.payload as unknown as RunStatePayload;
      if (isActiveRunState(p.state) && !chat.querying) {
        chat.setQuerying(true);
      }
      chat.upsertSubagentRun({
        runId,
        sessionId: event.session_id || `web_sub_${runId}`,
        agentId: p.agent_id || undefined,
        agentName: p.agent_name || undefined,
        parentRunId: p.parent_run_id || undefined,
        parentToolCallId: event.parent_tool_call_id || undefined,
        status: p.state,
        output: p.output || undefined,
        createdAt: event.timestamp || undefined,
      });
      return;
    }
    if (event.type === "item.completed") {
      const p = event.payload as unknown as ItemCompletedPayload;
      if (!p?.item) return;
      chat.appendSubagentStep(runId, p.item, {
        agentId: p.item.agent_id,
        sessionId: event.session_id || p.item.session_id,
        parentToolCallId: event.parent_tool_call_id || undefined,
      });
    }
  }

  function handleEvent(event: StreamEvent) {
    // Hard isolation boundary: sub-agent events NEVER enter main `chat.messages[]`.
    const isSubagent =
      Boolean(event.session_id) &&
      Boolean(event.root_session_id) &&
      event.session_id !== event.root_session_id;
    if (isSubagent) {
      handleSubagentEvent(event);
      return;
    }

    switch (event.type) {
      case "stream.snapshot": {
        const p = event.payload as unknown as StreamSnapshotPayload;
        clearPermissions();
        chat.applySnapshot(p, event.session_id);
        for (const req of p.pending_permissions || []) {
          if (req?.request_id) enqueuePermission(req);
        }
        options?.onSnapshot?.(p, event.session_id || chat.chatId || "");
        break;
      }
      case "item.started": {
        const p = event.payload as unknown as ItemStartedPayload;
        chat.startItem(p, event.session_id);
        break;
      }
      case "item.delta": {
        const p = event.payload as unknown as ItemDeltaPayload;
        chat.applyItemDelta(p.item_id, p.channel, p.delta, Boolean(p.done), event.session_id);
        break;
      }
      case "item.completed": {
        const p = event.payload as unknown as ItemCompletedPayload;
        if (!p?.item?.id) break;
        chat.completeItem(p.item);
        options?.onItemCompleted?.(p.item);
        break;
      }
      case "run.state": {
        const p = event.payload as unknown as RunStatePayload;
        if (isActiveRunState(p.state)) {
          const wasQuerying = chat.querying;
          const isTurnStart = !wasQuerying || p.phase === "running";
          if (!wasQuerying) {
            chat.setQuerying(true);
          }
          if (isTurnStart) {
            chat.resetStreamingReasoning();
          }
          if (isTurnStart || p.resolved_model) {
            options?.onStateUpdate?.(p as unknown as Record<string, unknown>, "query_started");
          }
          const effectivePhase =
            p.state === "waiting_subagents"
              ? "waiting_subagents"
              : p.phase || (p.state === "accepted" ? "accepted" : undefined);
          if (effectivePhase) {
            chat.setQueryStatus(
              effectivePhase,
              Number(p.iteration ?? 0),
              effectivePhase === "tools" ? p.tool_name || undefined : undefined,
            );
          }
          break;
        }
        // Terminal run state: done | failed | cancelled | interrupted
        chat.noteTerminalRun();
        clearPermissions();
        if (chat.replacePending) {
          chat.markReplaceTerminalSeen();
        } else {
          chat.setQuerying(false);
        }
        chat.finalizeDanglingSubagentRuns();
        if (p.error && (p.error.code || p.error.message)) {
          chat.appendMessage({
            id: event.event_id || newMsgId(),
            session_id: chat.chatId || event.session_id || "",
            message_type: "system",
            display_content: streamErrorText(p.error),
            is_error: true,
            data: p.error.code ? { error_code: p.error.code } : undefined,
          });
          if (p.error.code === "account_disabled" || p.error.code === "unauthorized") {
            options?.onAuthInvalid?.(p.error.code);
          }
        }
        options?.onQueryDone?.(p as unknown as Record<string, unknown>);
        break;
      }
      case "turn.replaced": {
        const p = event.payload as unknown as TurnReplacedPayload;
        clearPermissions();
        chat.resetStreamingReasoning();
        chat.pruneReplacedTurn(p.replaces_message_id, p.removed_message_ids || []);
        if (p.user_message) {
          chat.upsertMessage(p.user_message);
        }
        chat.completeReplaceTurn();
        chat.setQuerying(true);
        const cancelled = (p.cancelled_jobs || []).filter((item) => Boolean(item?.job_id));
        if (cancelled.length) {
          useToast().info(t("chat.replaceTurn.cancelledJobs", { count: cancelled.length }));
        }
        const failed = p.cancel_failures || [];
        if (failed.length) {
          const ids = failed.map((item) => item.job_id).filter(Boolean).join(", ");
          chat.appendMessage({
            id: newMsgId(),
            session_id: chat.chatId || "",
            message_type: "system",
            display_content: t("chat.replaceTurn.cancelFailed", { ids }),
            is_error: true,
          });
        }
        break;
      }
      case "session.updated": {
        const p = event.payload as unknown as SessionUpdatedPayload;
        if (p.title) {
          options?.onSessionTitleUpdated?.({
            session_id: event.session_id || chat.chatId || "",
            title: p.title,
          });
        }
        if (Array.isArray(p.mounted_mcp)) {
          chat.setMountedMcp(p.mounted_mcp);
        }
        if (Array.isArray(p.queued_messages)) {
          chat.setQueuedMessages(p.queued_messages);
        }
        options?.onStateUpdate?.(p as unknown as Record<string, unknown>, "state_update");
        options?.onSessionUpdated?.(p, event.session_id || chat.chatId || "");
        break;
      }
      case "notice": {
        const p = event.payload as unknown as NoticePayload;
        // Global notifications (session_id === "") are handled by useUserEvents.
        if (!event.session_id) break;
        // Non-fatal session notice: NEVER clears `chat.querying` or pending permissions.
        chat.appendMessage({
          id: event.event_id || newMsgId(),
          session_id: chat.chatId || event.session_id,
          message_type: "system",
          display_content: streamErrorText({ code: p.code, message: p.message }),
          is_error: p.level === "error",
          data: p.code ? { error_code: p.code } : undefined,
        });
        break;
      }
      case "permission.updated": {
        const p = event.payload as unknown as PermissionUpdatedPayload;
        const requestId = String(p.request_id || "");
        if (!requestId) break;
        if (p.status === "pending" && p.request) {
          const eventTs = event.timestamp ? Date.parse(event.timestamp) : Number.NaN;
          enqueuePermission({
            ...p.request,
            received_at_ms:
              p.request.received_at_ms ?? (Number.isFinite(eventTs) ? eventTs : Date.now()),
          });
        } else if (p.status === "resolved") {
          if (answeredPermissionIds.delete(requestId)) break;
          dismissPermission(requestId);
        } else if (p.status === "timed_out") {
          answeredPermissionIds.delete(requestId);
          if (pendingPermission.value?.request_id !== requestId) {
            dismissPermission(requestId);
          } else if (permissionQueue[0]?.request_id === requestId) {
            permissionQueue[0] = { ...permissionQueue[0], timed_out: true };
            syncPendingPermission();
            options?.onPermissionTimeout?.(requestId);
          }
        }
        break;
      }
      default:
        break;
    }
  }

  return {
    handleEvent,
    pendingPermission,
    pendingPermissions,
    notePermissionAnswered,
    unmarkPermissionAnswered,
    dismissPermission,
    clearPermissions,
    chat,
  };
}
