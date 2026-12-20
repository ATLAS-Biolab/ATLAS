import { getCurrentInstance, onUnmounted, ref } from "vue";
import { useAuthStore } from "@/stores/auth";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";

export type HpcJobState =
  | "pending"
  | "running"
  | "completed"
  | "failed"
  | "cancelled"
  | "timeout"
  | "unknown";

export interface HpcJobQueueInfo {
  position?: number;
}

export interface HpcJobFileEntry {
  name: string;
  path: string;
  rel_path: string;
  size: number;
  updated_at: string;
  ext: string;
}

export interface HpcJobFilesResponse {
  job_id: string;
  output_dir: string;
  exists: boolean;
  files: HpcJobFileEntry[];
  truncated: boolean;
  remote?: boolean;
  remote_host?: string;
}

export interface HpcJobLogResponse {
  job_id: string;
  log: string;
  log_path: string;
  source: "live" | "disk" | "empty";
  truncated: boolean;
}

export interface HpcJobItem {
  job_id: string;
  service: string;
  job_name: string;
  state: HpcJobState;
  submitted_at: string;
  updated_at: string;
  message?: string;
  kind?: string;
  session_id?: string;
  log_path?: string;
  app?: string;
  output_dir?: string;
  input?: Record<string, unknown>;
  scope_kind?: string;
  scope_id?: string;
  scope_label?: string;
  queue?: HpcJobQueueInfo | null;
  started_at?: string;
  finished_at?: string;
  exit_code?: number | null;
}

/** Match server follow interval so the tab spinner tracks pending → running. */
export const HPC_JOB_POLL_MS = 10_000;

export function isSandboxJob(job: HpcJobItem): boolean {
  return job.kind === "sandbox" || job.service === "sandbox";
}

export function isActiveHpcJob(job: HpcJobItem): boolean {
  return job.state === "pending" || job.state === "running";
}

function buildQuery(params: Record<string, string | number | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === null || val === "") continue;
    sp.set(key, String(val));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

export async function fetchHpcJobDetail(
  sessionId: string,
  jobId: string,
): Promise<HpcJobItem | null> {
  if (!sessionId || !jobId) return null;
  const qs = buildQuery({ session_id: sessionId });
  const res = await apiFetch(`/api/hpc/jobs/${encodeURIComponent(jobId)}${qs}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(String(body.detail || t("common.error.loadHpcJobs")));
  }
  const data = (await res.json()) as { item?: HpcJobItem };
  return data.item ?? null;
}

export async function fetchHpcJobLog(
  sessionId: string,
  jobId: string,
  opts?: { projectId?: string | null; tailKb?: number },
): Promise<HpcJobLogResponse> {
  const qs = buildQuery({
    session_id: sessionId,
    project_id: opts?.projectId,
    tail_kb: opts?.tailKb ?? 64,
  });
  const res = await apiFetch(`/api/hpc/jobs/${encodeURIComponent(jobId)}/log${qs}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(String(body.detail || t("common.error.loadHpcJobs")));
  }
  const data = (await res.json()) as Partial<HpcJobLogResponse>;
  return {
    job_id: data.job_id || jobId,
    log: typeof data.log === "string" ? data.log : "",
    log_path: typeof data.log_path === "string" ? data.log_path : "",
    source: data.source === "live" || data.source === "disk" ? data.source : "empty",
    truncated: Boolean(data.truncated),
  };
}

export async function fetchHpcJobFiles(
  sessionId: string,
  jobId: string,
  opts?: { projectId?: string | null },
): Promise<HpcJobFilesResponse> {
  const qs = buildQuery({
    session_id: sessionId,
    project_id: opts?.projectId,
  });
  const res = await apiFetch(`/api/hpc/jobs/${encodeURIComponent(jobId)}/files${qs}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(String(body.detail || t("common.error.loadHpcJobs")));
  }
  const data = (await res.json()) as Partial<HpcJobFilesResponse>;
  return {
    job_id: data.job_id || jobId,
    output_dir: typeof data.output_dir === "string" ? data.output_dir : "",
    exists: Boolean(data.exists),
    files: Array.isArray(data.files) ? data.files : [],
    truncated: Boolean(data.truncated),
    remote: Boolean(data.remote),
    remote_host: typeof data.remote_host === "string" ? data.remote_host : undefined,
  };
}

export async function cancelHpcJob(
  sessionId: string,
  jobId: string,
): Promise<{ item: HpcJobItem | null; cancelled: boolean }> {
  const qs = buildQuery({ session_id: sessionId });
  const res = await apiFetch(`/api/hpc/jobs/${encodeURIComponent(jobId)}/cancel${qs}`, {
    method: "POST",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(String(body.detail || t("common.error.loadHpcJobs")));
  }
  const data = (await res.json()) as { item?: HpcJobItem; cancelled?: boolean };
  return {
    item: data.item ?? null,
    cancelled: Boolean(data.cancelled),
  };
}

export function useHpcJobs() {
  const auth = useAuthStore();
  const items = ref<HpcJobItem[]>([]);
  const loading = ref(false);
  const error = ref("");
  const SILENT_DEBOUNCE_MS = 250;
  let currentSessionId: string | null | undefined;
  let requestSeq = 0;
  let inFlight = false;
  let queuedSilent = false;
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let debounceTimer: ReturnType<typeof setTimeout> | null = null;

  function scopedUrl(sessionId?: string | null): string | null {
    if (!sessionId) return null;
    return `/api/hpc/jobs?session_id=${encodeURIComponent(sessionId)}`;
  }

  function clearDebounce() {
    if (debounceTimer == null) return;
    clearTimeout(debounceTimer);
    debounceTimer = null;
  }

  function stopPoll() {
    if (pollTimer == null) return;
    clearInterval(pollTimer);
    pollTimer = null;
  }

  function syncPoll() {
    const active = items.value.some(isActiveHpcJob);
    if (!active || !currentSessionId) {
      stopPoll();
      return;
    }
    if (pollTimer != null) return;
    pollTimer = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      if (inFlight) return;
      void executeRefresh({ silent: true });
    }, HPC_JOB_POLL_MS);
  }

  function onVisibilityChange() {
    if (typeof document === "undefined" || document.hidden) return;
    if (!currentSessionId || !items.value.some(isActiveHpcJob)) return;
    void refresh(undefined, { silent: true });
  }

  async function executeRefresh(opts?: { silent?: boolean }) {
    if (!auth.authSessionId) return;
    const silent = Boolean(opts?.silent);
    const url = scopedUrl(currentSessionId);
    if (!url) {
      items.value = [];
      error.value = "";
      loading.value = false;
      stopPoll();
      return;
    }
    const seq = ++requestSeq;
    inFlight = true;
    queuedSilent = false;
    if (!silent) {
      loading.value = true;
      error.value = "";
    }
    try {
      const res = await apiFetch(url);
      if (seq !== requestSeq) return;
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(String(body.detail || t("common.error.loadHpcJobs")));
      }
      const data = (await res.json()) as { items?: HpcJobItem[] };
      if (seq !== requestSeq) return;
      items.value = Array.isArray(data.items) ? data.items : [];
      error.value = "";
    } catch (exc) {
      if (seq !== requestSeq) return;
      error.value = exc instanceof Error ? exc.message : t("common.error.loadHpcJobs");
      if (!silent) items.value = [];
    } finally {
      if (seq === requestSeq) {
        inFlight = false;
        loading.value = false;
        syncPoll();
        if (queuedSilent && currentSessionId && debounceTimer == null) {
          queuedSilent = false;
          debounceTimer = setTimeout(() => {
            debounceTimer = null;
            void executeRefresh({ silent: true });
          }, SILENT_DEBOUNCE_MS);
        }
      }
    }
  }

  async function refresh(
    sessionId?: string | null,
    opts?: { silent?: boolean; debounceMs?: number },
  ) {
    const sessionChanged = sessionId !== undefined && sessionId !== currentSessionId;
    if (sessionId !== undefined) currentSessionId = sessionId;
    if (!auth.authSessionId) return;
    const silent = Boolean(opts?.silent);
    const debounceMs = Math.max(0, Number(opts?.debounceMs ?? 0));
    if (!scopedUrl(currentSessionId)) {
      clearDebounce();
      queuedSilent = false;
      items.value = [];
      error.value = "";
      loading.value = false;
      stopPoll();
      return;
    }
    if (silent && !sessionChanged && inFlight) {
      queuedSilent = true;
      return;
    }
    if (silent && !sessionChanged && debounceMs > 0) {
      clearDebounce();
      debounceTimer = setTimeout(() => {
        debounceTimer = null;
        void executeRefresh({ silent: true });
      }, debounceMs);
      return;
    }
    clearDebounce();
    await executeRefresh({ silent });
  }

  function clear() {
    clearDebounce();
    queuedSilent = false;
    items.value = [];
    error.value = "";
    currentSessionId = undefined;
    stopPoll();
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibilityChange);
  }

  if (getCurrentInstance()) {
    onUnmounted(() => {
      clearDebounce();
      stopPoll();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    });
  }

  return { items, loading, error, refresh, clear };
}
