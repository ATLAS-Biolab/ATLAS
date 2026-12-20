import { onScopeDispose, ref } from "vue";
import { fetchAdminRuntimeEndpoint } from "@/api/admin";
import { t } from "@/i18n";

const POLL_MS = 5000;

export interface RuntimeInstanceRow {
  instance_id: string;
  last_heartbeat: string;
  active_queries: number;
  active_users: number;
  ws_connections: number;
}

export interface RuntimeOverview {
  totals: { active_queries: number; active_users: number; ws_connections: number };
  instances: RuntimeInstanceRow[];
  degraded: boolean;
}

export interface RuntimePreflight {
  active_queries: number;
  affected_users: number;
  longest_running_seconds: number;
  recent_start_rate_15m: number;
  window_minutes: number;
  instances: RuntimeInstanceRow[];
  degraded: boolean;
}

export interface RuntimeActiveRow {
  run_id: string;
  session_id: string;
  session_title: string;
  user_id: string;
  username?: string;
  nickname?: string;
  project_id: string | null;
  phase: string;
  iteration: number;
  started_at: string;
  elapsed_seconds: number;
  instance_id: string;
}

/**
 * Admin runtime observability. Polling rather than SSE: this is an ops
 * page an operator has open for a minute before a deploy, and the numbers are
 * already sampled on a server-side heartbeat.
 */
export function useAdminRuntime() {
  const overview = ref<RuntimeOverview | null>(null);
  const preflight = ref<RuntimePreflight | null>(null);
  const active = ref<RuntimeActiveRow[]>([]);
  const loading = ref(false);
  const error = ref("");
  let timer: number | null = null;
  let overviewInFlight = false;
  let preflightInFlight = false;

  async function get<T>(path: string): Promise<T | null> {
    const res = await fetchAdminRuntimeEndpoint(path);
    if (!res.ok) {
      error.value =
        res.status === 403 ? t("common.error.adminRequired") : t("admin.runtime.loadFailed");
      return null;
    }
    return (await res.json()) as T;
  }

  async function loadOverview() {
    if (overviewInFlight) return;
    overviewInFlight = true;
    const initial = !overview.value;
    if (initial) loading.value = true;
    error.value = "";
    try {
      const data = await get<RuntimeOverview>("/api/auth/admin/runtime/overview");
      if (data) overview.value = data;
    } catch {
      error.value = t("admin.runtime.loadFailed");
    } finally {
      if (initial) loading.value = false;
      overviewInFlight = false;
    }
  }

  async function loadPreflight() {
    if (preflightInFlight) return;
    preflightInFlight = true;
    const initial = !preflight.value;
    if (initial) loading.value = true;
    error.value = "";
    try {
      const [flight, detail] = await Promise.all([
        get<RuntimePreflight>("/api/auth/admin/runtime/preflight"),
        get<{ items: RuntimeActiveRow[] }>("/api/auth/admin/runtime/active?limit=50"),
      ]);
      if (flight) preflight.value = flight;
      if (detail) active.value = Array.isArray(detail.items) ? detail.items : [];
    } catch {
      error.value = t("admin.runtime.loadFailed");
    } finally {
      if (initial) loading.value = false;
      preflightInFlight = false;
    }
  }

  function startPolling(load: () => Promise<void>) {
    void load();
    if (timer !== null) return;
    timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      void load();
    }, POLL_MS);
  }

  function stopPolling() {
    if (timer === null) return;
    window.clearInterval(timer);
    timer = null;
  }

  onScopeDispose(stopPolling);

  return {
    overview,
    preflight,
    active,
    loading,
    error,
    loadOverview,
    loadPreflight,
    startPolling,
    stopPolling,
  };
}
