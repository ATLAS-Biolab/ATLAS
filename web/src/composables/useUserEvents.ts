import { onUnmounted, watch } from "vue";
import { authHeaders } from "@/composables/useAuth";
import { useRuntimeState } from "@/composables/useRuntimeState";
import { rememberSessionRunSeen } from "@/lib/sessionActivitySeen";
import { handleAuthInvalid } from "@/lib/sessionAuth";
import { createSseClient, type SseClientHandle } from "@/lib/sseClient";
import { useAuthStore } from "@/stores/auth";
import { useRuntimeStore, type RuntimeStatePayload } from "@/stores/runtime";
import type {
  ActivitySeenPayload,
  AuthRevokedPayload,
  RunStatePayload,
  StreamEvent,
} from "@/types/stream";

type ActivitySeenListener = (payload: { session_id: string; run_id: string }) => void;

const activitySeenListeners = new Set<ActivitySeenListener>();

/** Subscribe to user-wide `activity.seen` events delivered over `/api/events`. */
export function onUserActivitySeen(listener: ActivitySeenListener): () => void {
  activitySeenListeners.add(listener);
  return () => {
    activitySeenListeners.delete(listener);
  };
}

function normalizeRuntimeState(
  state: RunStatePayload["state"],
): RuntimeStatePayload["state"] {
  return state === "waiting_subagents" || state === "accepted" ? "running" : state;
}

/**
 * App-level user SSE stream (`GET /api/events`).
 *
 * Receives cross-session `run.state`, `activity.seen`,
 * and `auth.revoked` even when the user is not inside a specific chat session.
 */
export function useUserEvents() {
  const auth = useAuthStore();
  const runtime = useRuntimeStore();
  const runtimeState = useRuntimeState();
  let handle: SseClientHandle | null = null;

  function disconnect() {
    handle?.close();
    handle = null;
  }

  function handleEvent(event: StreamEvent) {
    switch (event.type) {
      case "run.state": {
        if (!event.session_id) break;
        const p = event.payload as unknown as RunStatePayload;
        runtime.applyEvent({
          session_id: event.session_id,
          state: normalizeRuntimeState(p.state),
          run_id: event.run_id ?? undefined,
          project_id: p.project_id ?? undefined,
          phase: p.phase ?? (p.state === "accepted" ? "accepted" : undefined),
          iteration: p.iteration ?? undefined,
          started_at: p.started_at ?? undefined,
          ended_at: p.ended_at ?? undefined,
        });
        break;
      }
      case "activity.seen": {
        const p = event.payload as unknown as ActivitySeenPayload;
        const sessionId = String(p.session_id || event.session_id || "");
        const runId = String(p.run_id || event.run_id || "");
        if (!sessionId || !runId) break;
        rememberSessionRunSeen(sessionId, runId);
        for (const listener of activitySeenListeners) {
          listener({ session_id: sessionId, run_id: runId });
        }
        break;
      }
      case "auth.revoked": {
        const p = event.payload as unknown as AuthRevokedPayload;
        disconnect();
        handleAuthInvalid(p.reason || "auth_revoked");
        break;
      }
      default:
        break;
    }
  }

  function connect() {
    disconnect();
    if (!auth.authSessionId) return;
    handle = createSseClient({
      url: "/api/events",
      headers: () => authHeaders("GET"),
      onOpen: () => {
        void runtimeState.refresh();
      },
      onEvent: handleEvent,
      onStatusError: (status, body) => {
        if (status === 401) {
          const detail = (body as { detail?: { code?: string; reason?: string } } | null)?.detail;
          handleAuthInvalid(detail?.code || detail?.reason || "invalid_session");
          return true;
        }
        return status === 403;
      },
    });
  }

  watch(
    () => auth.authSessionId,
    (id) => {
      if (id) connect();
      else disconnect();
    },
    { immediate: true },
  );

  onUnmounted(disconnect);

  return { disconnect };
}
