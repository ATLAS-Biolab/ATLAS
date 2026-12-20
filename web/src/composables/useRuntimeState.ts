import { onScopeDispose, ref } from "vue";
import { apiFetch } from "@/api/client";
import { useAuthStore } from "@/stores/auth";
import { useRuntimeStore, type RuntimeRun } from "@/stores/runtime";

const REFRESH_ELAPSED_MS = 1000;

/**
 * Keeps the cross-session runtime store fed.
 *
 * REST provides the snapshot (on connect and reconnect, where WS events sent
 * while we were away are lost); WS `runtime_state` provides the increments.
 * Pinia holds state only, per web/ conventions.
 */
export function useRuntimeState() {
  const auth = useAuthStore();
  const runtime = useRuntimeStore();
  const loading = ref(false);
  let ticker: number | null = null;

  async function refresh() {
    if (!auth.authSessionId) return;
    loading.value = true;
    try {
      const res = await apiFetch("/api/runtime/active");
      if (!res.ok) return;
      const data = (await res.json()) as { items?: RuntimeRun[]; degraded?: boolean };
      runtime.applySnapshot(Array.isArray(data.items) ? data.items : [], !!data.degraded);
    } catch {
      // Observability must never break the app; keep the last known snapshot.
    } finally {
      loading.value = false;
    }
  }

  function startElapsedTicker() {
    if (ticker !== null) return;
    ticker = window.setInterval(() => runtime.refreshElapsed(), REFRESH_ELAPSED_MS);
  }

  function stopElapsedTicker() {
    if (ticker === null) return;
    window.clearInterval(ticker);
    ticker = null;
  }

  onScopeDispose(stopElapsedTicker);

  return { loading, refresh, startElapsedTicker, stopElapsedTicker };
}
