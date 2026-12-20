import { ref } from "vue";
import {
  fetchAdminMonitoringSessionMessage,
  fetchAdminMonitoringSessionMessages,
  fetchAdminMonitoringSessions,
} from "@/api/admin";
import type { ModelUsage } from "@/composables/useUsageStats";
import { t } from "@/i18n";
import type { SessionActivity } from "@/lib/sessionActivity";

export type { SessionActivity };

export type MonitoringStateFilter =
  | ""
  | "running"
  | "done"
  | "failed"
  | "cancelled"
  | "interrupted"
  | "idle";

export type AdminUsageCounts = Omit<ModelUsage, "model">;

export interface AdminSessionUsage extends AdminUsageCounts {
  session_id: string;
  models?: ModelUsage[];
}

export interface AdminRunRow {
  run_id: string;
  session_id: string;
  kind: string;
  agent_id: string | null;
  parent_run_id: string | null;
  parent_session_id: string | null;
  state: string;
  trigger_source: string;
  started_at: string;
  ended_at: string | null;
  duration_ms: number | null;
  elapsed_seconds: number;
  outcome_reason: string;
  user_message_id: string | null;
  last_message_index: number;
}

export interface AdminReviewRow {
  id: string;
  title: string;
  activity: SessionActivity;
  created_at: string;
  updated_at: string;
}

export interface AdminRuntimeState {
  querying: boolean;
  correlation_id?: string;
  phase?: string;
  iteration?: number;
  tool_name?: string;
}

export interface AdminSessionRow {
  id: string;
  user_id: string;
  kind: "chat" | "assistant";
  username: string;
  nickname?: string;
  project_id: string | null;
  parent_session_id: string | null;
  title: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  message_count: number;
  error_count?: number;
  has_error: boolean;
  model_id: string | null;
  locked_model_id?: string | null;
  activity?: SessionActivity;
  run_count?: number;
  subagent_count?: number;
  latest_run?: AdminRunRow | null;
  usage?: AdminUsageCounts;
}

export interface AdminMessagePart {
  type: string;
  text?: string;
  display_name?: string | null;
  path?: string;
  sha256?: string;
  mime_type?: string;
  width?: number | null;
  height?: number | null;
  byte_size?: number | null;
  [key: string]: unknown;
}

export interface AdminMessageRow {
  id: string;
  session_id: string;
  message_type: string;
  content: string;
  display_content: string;
  preview?: string;
  content_omitted?: boolean;
  metadata_omitted?: boolean;
  content_truncated?: boolean;
  metadata_truncated?: boolean;
  tool_name: string | null;
  tool_params: string | null;
  tool_result: string | null;
  tool_call_id: string | null;
  tool_calls: Array<Record<string, unknown>> | null;
  reasoning_content?: string | null;
  content_parts?: AdminMessagePart[];
  display_style: string;
  is_error: boolean;
  llm_mode: string | null;
  original_role: string | null;
  metadata: Record<string, unknown>;
  message_index: number;
  llm_call_seq: number;
  created_at: string;
  has_tool_calls?: boolean;
  has_reasoning?: boolean;
  has_images?: boolean;
  image_count?: number;
  is_superseded?: boolean;
  internal_kind?: string | null;
  is_turn_start?: boolean;
  hydrated?: boolean;
}

export interface AdminMessageDetailState {
  msg: AdminMessageRow;
  loading: boolean;
  error: string;
}

export interface SessionInfo {
  id: string;
  user_id: string;
  kind?: "chat" | "assistant";
  username?: string;
  nickname?: string;
  title: string;
  project_id?: string | null;
  parent_session_id: string | null;
  model_id?: string | null;
  locked_model_id?: string | null;
  activity?: SessionActivity;
  runtime_state?: AdminRuntimeState;
  created_at: string;
  updated_at: string;
}

const DEFAULT_PAGE_SIZE = 20;
/** 会话消息分页大小（后端上限 HISTORY_PAGE_SIZE = 300） */
const MESSAGE_PAGE_SIZE = 200;

function isAlreadyComplete(msg: AdminMessageRow): boolean {
  if (msg.hydrated) return true;
  return (
    msg.content_omitted === false &&
    !msg.metadata_omitted &&
    !msg.has_tool_calls &&
    !msg.has_reasoning &&
    !msg.has_images &&
    msg.message_type !== "tool_result" &&
    msg.message_type !== "tool_call"
  );
}

export function useAdminMonitoring() {
  const sessions = ref<AdminSessionRow[]>([]);
  const total = ref(0);
  const loading = ref(false);
  const error = ref("");
  const searchQuery = ref("");
  /** 会话页签：普通会话 / 个人助手线程 */
  const sessionKind = ref<"chat" | "assistant">("chat");
  const stateFilter = ref<MonitoringStateFilter>("");
  /** 0-based */
  const currentPage = ref(0);
  const pageSize = ref(DEFAULT_PAGE_SIZE);

  const drawerVisible = ref(false);
  const drawerSessionId = ref("");
  const messages = ref<AdminMessageRow[]>([]);
  const sessionInfo = ref<SessionInfo | null>(null);
  const runs = ref<AdminRunRow[]>([]);
  const subagentRuns = ref<AdminRunRow[]>([]);
  const runCount = ref(0);
  const subagentCount = ref(0);
  const reviews = ref<AdminReviewRow[]>([]);
  const sessionUsage = ref<AdminSessionUsage | null>(null);
  const messagesLoading = ref(false);
  const refreshing = ref(false);
  const messagesError = ref("");
  const loadMoreError = ref("");
  const messagesTotal = ref(0);
  const hasMore = ref(false);
  const oldestIndex = ref<number | null>(null);
  const loadingMore = ref(false);

  const detailsById = ref<Record<string, AdminMessageDetailState>>({});
  const detailCache = new Map<string, AdminMessageRow>();
  const detailSeqById = new Map<string, number>();

  let fetchSeq = 0;
  let messageSeq = 0;
  let sessionSeq = 0;

  async function fetchSessions(page = 0, q = searchQuery.value, size = pageSize.value) {
    const seq = ++fetchSeq;
    const safeSize = Math.max(1, size);
    currentPage.value = page;
    pageSize.value = safeSize;
    searchQuery.value = q;
    loading.value = true;
    error.value = "";
    try {
      const params = new URLSearchParams({
        limit: String(safeSize),
        offset: String(page * safeSize),
      });
      if (q.trim()) params.set("q", q.trim());
      params.set("kind", sessionKind.value);
      if (stateFilter.value) params.set("state", stateFilter.value);
      const res = await fetchAdminMonitoringSessions(params);
      if (seq !== fetchSeq) return;
      if (!res.ok) {
        error.value =
          res.status === 403
            ? t("common.error.adminRequired")
            : t("common.error.withStatus", {
                message: t("common.error.load"),
                status: res.status,
              });
        return;
      }
      const data = await res.json();
      if (seq !== fetchSeq) return;
      sessions.value = (data.items || []) as AdminSessionRow[];
      total.value = Number(data.total || 0);
    } catch (exc) {
      if (seq === fetchSeq) {
        error.value = exc instanceof Error ? exc.message : t("common.error.load");
      }
    } finally {
      if (seq === fetchSeq) loading.value = false;
    }
  }

  /** 拉取一页 slim 消息：beforeIndex=null 为最新窗口，否则向更早方向前插。 */
  async function fetchMessagePage(
    sessionId: string,
    beforeIndex: number | null,
    prepend: boolean,
    options?: { soft?: boolean },
  ): Promise<boolean> {
    const seq = ++messageSeq;
    const soft = Boolean(options?.soft) && !prepend && messages.value.length > 0;
    if (prepend) {
      loadingMore.value = true;
      loadMoreError.value = "";
    } else if (soft) {
      refreshing.value = true;
      messagesError.value = "";
    } else {
      messagesLoading.value = true;
      messagesError.value = "";
      loadMoreError.value = "";
    }
    try {
      const params = new URLSearchParams({ limit: String(MESSAGE_PAGE_SIZE) });
      if (beforeIndex !== null) params.set("before_index", String(beforeIndex));
      const res = await fetchAdminMonitoringSessionMessages(sessionId, params);
      if (seq !== messageSeq) return false;
      if (!res.ok) {
        const msg =
          res.status === 404
            ? t("common.error.sessionNotFound")
            : t("common.error.withStatus", {
                message: t("common.error.load"),
                status: res.status,
              });
        if (prepend) loadMoreError.value = msg;
        else messagesError.value = msg;
        return false;
      }
      const data = await res.json();
      if (seq !== messageSeq) return false;
      if (data.session) sessionInfo.value = data.session as SessionInfo;
      if (!prepend) {
        const nextRuns = Array.isArray(data.runs) ? (data.runs as AdminRunRow[]) : [];
        const nextSubs = Array.isArray(data.subagent_runs)
          ? (data.subagent_runs as AdminRunRow[])
          : [];
        runs.value = nextRuns;
        subagentRuns.value = nextSubs;
        runCount.value = Number(data.run_count ?? nextRuns.length);
        subagentCount.value = Number(data.subagent_count ?? nextSubs.length);
        reviews.value = Array.isArray(data.reviews) ? (data.reviews as AdminReviewRow[]) : [];
        sessionUsage.value = (data.usage as AdminSessionUsage | null) ?? null;
        if (soft) {
          detailCache.clear();
          loadMoreError.value = "";
        }
      }
      const items = (data.items || []) as AdminMessageRow[];
      messagesTotal.value = Number(data.total ?? items.length);
      hasMore.value = Boolean(data.has_more);
      oldestIndex.value =
        typeof data.oldest_index === "number"
          ? data.oldest_index
          : (items[0]?.message_index ?? null);
      if (prepend) {
        const existing = new Set(messages.value.map((m) => m.id));
        const fresh = items.filter((m) => !existing.has(m.id));
        messages.value = [...fresh, ...messages.value];
      } else {
        messages.value = items;
      }
      return true;
    } catch (exc) {
      if (seq === messageSeq) {
        const msg = exc instanceof Error ? exc.message : t("common.error.load");
        if (prepend) loadMoreError.value = msg;
        else messagesError.value = msg;
      }
      return false;
    } finally {
      if (seq === messageSeq) {
        messagesLoading.value = false;
        refreshing.value = false;
        loadingMore.value = false;
      }
    }
  }

  function setDetailState(id: string, state: AdminMessageDetailState) {
    detailsById.value = { ...detailsById.value, [id]: state };
  }

  async function openSessionHistory(sessionId: string) {
    ++sessionSeq;
    drawerSessionId.value = sessionId;
    drawerVisible.value = true;
    messages.value = [];
    sessionInfo.value = null;
    runs.value = [];
    subagentRuns.value = [];
    runCount.value = 0;
    subagentCount.value = 0;
    reviews.value = [];
    sessionUsage.value = null;
    messagesTotal.value = 0;
    hasMore.value = false;
    oldestIndex.value = null;
    loadingMore.value = false;
    refreshing.value = false;
    loadMoreError.value = "";
    detailsById.value = {};
    detailCache.clear();
    detailSeqById.clear();
    await fetchMessagePage(sessionId, null, false);
  }

  async function refreshSessionHistory() {
    const sid = drawerSessionId.value;
    if (!sid || messagesLoading.value || refreshing.value) return;
    const prevHydratedIds = Object.values(detailsById.value)
      .filter((entry) => entry.msg.hydrated)
      .map((entry) => entry.msg.id);
    const ok = await fetchMessagePage(sid, null, false, { soft: true });
    if (!ok || drawerSessionId.value !== sid) return;
    detailsById.value = {};
    detailSeqById.clear();
    const byId = new Map(messages.value.map((m) => [m.id, m]));
    await Promise.all(
      prevHydratedIds.map((id) => {
        const updated = byId.get(id);
        return updated ? loadMessageDetail(updated, !isAlreadyComplete(updated)) : Promise.resolve();
      }),
    );
  }

  async function loadEarlierMessages() {
    if (!drawerSessionId.value || messagesLoading.value || refreshing.value || loadingMore.value) {
      return;
    }
    if (!hasMore.value || oldestIndex.value === null) return;
    await fetchMessagePage(drawerSessionId.value, oldestIndex.value, true);
  }

  async function loadMessageDetail(msg: AdminMessageRow | null, force = false) {
    if (!msg || !drawerSessionId.value) return;
    const sid = drawerSessionId.value;
    const currentSessionSeq = sessionSeq;
    const nextSeq = (detailSeqById.get(msg.id) ?? 0) + 1;
    detailSeqById.set(msg.id, nextSeq);
    const isCurrent = () =>
      currentSessionSeq === sessionSeq && detailSeqById.get(msg.id) === nextSeq;

    const cacheKey = `${sid}:${msg.id}`;
    if (!force && isAlreadyComplete(msg)) {
      setDetailState(msg.id, {
        msg: msg.hydrated ? msg : { ...msg, hydrated: true },
        loading: false,
        error: "",
      });
      return;
    }
    if (!force) {
      const cached = detailCache.get(cacheKey);
      if (cached) {
        setDetailState(msg.id, { msg: cached, loading: false, error: "" });
        return;
      }
    }
    setDetailState(msg.id, { msg, loading: true, error: "" });
    try {
      const res = await fetchAdminMonitoringSessionMessage(sid, msg.id);
      if (!isCurrent()) return;
      if (!res.ok) {
        setDetailState(msg.id, {
          msg,
          loading: false,
          error: t("common.error.withStatus", {
            message: t("common.error.load"),
            status: res.status,
          }),
        });
        return;
      }
      const full = (await res.json()) as AdminMessageRow;
      if (!isCurrent()) return;
      detailCache.set(cacheKey, full);
      setDetailState(msg.id, { msg: full, loading: false, error: "" });
    } catch (exc) {
      if (isCurrent()) {
        setDetailState(msg.id, {
          msg,
          loading: false,
          error: exc instanceof Error ? exc.message : t("common.error.load"),
        });
      }
    }
  }

  function closeDrawer() {
    drawerVisible.value = false;
    ++messageSeq;
    ++sessionSeq;
    messagesLoading.value = false;
    refreshing.value = false;
    loadingMore.value = false;
    messagesError.value = "";
    loadMoreError.value = "";
    detailsById.value = {};
    detailSeqById.clear();
  }

  return {
    sessions,
    total,
    loading,
    error,
    searchQuery,
    sessionKind,
    stateFilter,
    currentPage,
    pageSize,
    drawerVisible,
    drawerSessionId,
    messages,
    sessionInfo,
    runs,
    subagentRuns,
    runCount,
    subagentCount,
    reviews,
    sessionUsage,
    messagesLoading,
    refreshing,
    messagesError,
    loadMoreError,
    messagesTotal,
    hasMore,
    loadingMore,
    detailsById,
    fetchSessions,
    openSessionHistory,
    refreshSessionHistory,
    loadEarlierMessages,
    loadMessageDetail,
    closeDrawer,
  };
}
