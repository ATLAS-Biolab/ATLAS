import { defineStore } from "pinia";
import { computed, ref } from "vue";

/**
 * Cross-session agent run state.
 *
 * Deliberately separate from the `chat` store: that one is scoped to the session
 * on screen and `switchToSession` clears it, which is exactly the wrong lifetime
 * for "some other session is still running".
 *
 * Filled from `GET /api/runtime/active` on connect/reconnect and kept current by
 * WS `runtime_state` events fanned out on the user topic.
 */
export interface RuntimeRun {
  run_id: string;
  session_id: string;
  session_title: string;
  project_id: string | null;
  phase: string;
  iteration: number;
  started_at: string;
  elapsed_seconds: number;
  instance_id?: string;
}

export interface RuntimeStatePayload {
  session_id: string;
  state: "accepted" | "running" | "done" | "failed" | "cancelled" | "interrupted";
  run_id?: string;
  project_id?: string | null;
  phase?: string;
  iteration?: number;
  started_at?: string;
  ended_at?: string | null;
}

/** How the latest run ended. Active states (accepted/running) live in `runs`. */
export type RuntimeTerminalState = Exclude<RuntimeStatePayload["state"], "accepted" | "running">;

function elapsedFrom(startedAt: string): number {
  const started = Date.parse(startedAt);
  if (Number.isNaN(started)) return 0;
  return Math.max(0, (Date.now() - started) / 1000);
}

export const useRuntimeStore = defineStore("runtime", () => {
  const runs = ref<Map<string, RuntimeRun>>(new Map());
  /** Latest terminal outcome per session. A new running event clears it. */
  const settled = ref<Record<string, RuntimeTerminalState>>({});
  /** Run id of that outcome, so the list can tell a seen result from a new one. */
  const settledRunId = ref<Record<string, string>>({});
  /** True when the server could not aggregate across instances. */
  const degraded = ref(false);

  // ISO 时间戳按字节序即时间序，不需要 locale 敏感比较。
  const activeRuns = computed<RuntimeRun[]>(() =>
    [...runs.value.values()].sort((a, b) => (a.started_at < b.started_at ? -1 : 1)),
  );
  const activeCount = computed(() => runs.value.size);

  function isRunning(sessionId: string | null | undefined): boolean {
    return !!sessionId && runs.value.has(sessionId);
  }

  function countForProject(projectId: string | null): number {
    let total = 0;
    for (const run of runs.value.values()) {
      if ((run.project_id ?? null) === projectId) total += 1;
    }
    return total;
  }

  /** Replace everything with a server snapshot (login, reconnect). */
  function applySnapshot(items: RuntimeRun[], isDegraded = false) {
    const next = new Map<string, RuntimeRun>();
    for (const item of items) {
      if (item.session_id) next.set(item.session_id, item);
    }
    runs.value = next;
    degraded.value = isDegraded;
    if (items.length === 0) return;
    const still = { ...settled.value };
    let changed = false;
    for (const item of items) {
      if (item.session_id && still[item.session_id]) {
        delete still[item.session_id];
        changed = true;
      }
    }
    if (changed) settled.value = still;
  }

  /** Merge one stream event. Terminal states remove the entry and remember how it ended. */
  function applyEvent(payload: RuntimeStatePayload) {
    if (!payload?.session_id) return;
    const next = new Map(runs.value);
    const isActive = payload.state === "accepted" || payload.state === "running";
    if (!isActive) {
      next.delete(payload.session_id);
      runs.value = next;
      if (payload.run_id) {
        settledRunId.value = { ...settledRunId.value, [payload.session_id]: payload.run_id };
      }
      settled.value = {
        ...settled.value,
        [payload.session_id]: payload.state as RuntimeTerminalState,
      };
      return;
    }
    if (settled.value[payload.session_id]) {
      const rest = { ...settled.value };
      delete rest[payload.session_id];
      settled.value = rest;
    }
    const existing = next.get(payload.session_id);
    const startedAt = payload.started_at || existing?.started_at || new Date().toISOString();
    next.set(payload.session_id, {
      run_id: payload.run_id || existing?.run_id || "",
      session_id: payload.session_id,
      // The event carries no title; keep whatever the snapshot knew. Callers
      // that have a fresher title use `setTitle`.
      session_title: existing?.session_title ?? "",
      project_id: payload.project_id ?? existing?.project_id ?? null,
      phase:
        payload.phase ||
        (payload.state === "accepted"
          ? "accepted"
          : existing?.phase === "accepted"
            ? "running"
            : existing?.phase || "running"),
      iteration: payload.iteration ?? existing?.iteration ?? 0,
      started_at: startedAt,
      elapsed_seconds: elapsedFrom(startedAt),
    });
    runs.value = next;
  }

  function setTitle(sessionId: string, title: string) {
    const existing = runs.value.get(sessionId);
    if (!existing || !title || existing.session_title === title) return;
    const next = new Map(runs.value);
    next.set(sessionId, { ...existing, session_title: title });
    runs.value = next;
  }

  /** Recompute elapsed times so the drawer's durations tick without a refetch. */
  function refreshElapsed() {
    if (runs.value.size === 0) return;
    const next = new Map<string, RuntimeRun>();
    for (const [sessionId, run] of runs.value) {
      next.set(sessionId, { ...run, elapsed_seconds: elapsedFrom(run.started_at) });
    }
    runs.value = next;
  }

  function clear() {
    runs.value = new Map();
    settled.value = {};
    settledRunId.value = {};
    degraded.value = false;
  }

  return {
    runs,
    settled,
    settledRunId,
    degraded,
    activeRuns,
    activeCount,
    isRunning,
    countForProject,
    applySnapshot,
    applyEvent,
    setTitle,
    refreshElapsed,
    clear,
  };
});
