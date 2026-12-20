import { computed, ref } from "vue";
import {
  DEFAULT_SESSIONS_PAGE_SIZE,
  deleteSessionRequest,
  fetchSessionsList,
  patchSessionTitle,
  postCreateSession,
  postForkSession,
} from "@/api/sessions";
import { isUserFacingChatSessionId } from "@/lib/sessionId";
import { requestSessionUnseen } from "@/lib/sessionActivitySeen";
import type { ChatSessionItem } from "@/types/session";
import { locale, t } from "@/i18n";
import { shortId } from "@/utils/id";

export function useSessions() {
  const PAGE_SIZE = DEFAULT_SESSIONS_PAGE_SIZE;
  const sessions = ref<ChatSessionItem[]>([]);
  const loading = ref(false);
  const loadingMore = ref(false);
  const hasMore = ref(true);
  const error = ref("");
  /** Items returned by the last scoped list fetch; used as loadMore offset. */
  let listedCount = 0;
  /** Drops a quiet list sync that started before a newer touch or sync. */
  let listEpoch = 0;
  const forkOperations = new Map<string, { target: string; result?: ChatSessionItem }>();

  // Primary chats only (backend also filters; keep a client guard).
  const primarySessions = computed(() =>
    sessions.value.filter((session) => isUserFacingChatSessionId(session.id)),
  );

  // Only show sessions that have actually been started (i.e. carry a real
  // title generated after the first user message). Untitled placeholder
  // sessions remain in the underlying array for ownership/bootstrap checks
  // but are hidden from the sidebar list until titled.
  // Backend lists by updated_at DESC; re-sort locally so title/touch updates stay ordered.
  const visibleSessions = computed(() =>
    primarySessions.value
      .filter((session) => session.title.trim().length > 0)
      .slice()
      .sort((a, b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0)),
  );

  function resolveHasMore(loaded: number, total: unknown, lastPageSize: number): boolean {
    const counted = Number(total);
    if (Number.isFinite(counted)) return loaded < counted;
    return lastPageSize >= PAGE_SIZE;
  }

  function mergeUniqueSessions(
    primary: ChatSessionItem[],
    extra: ChatSessionItem[],
  ): ChatSessionItem[] {
    const seen = new Set(primary.map((item) => item.id));
    const merged = primary.slice();
    for (const item of extra) {
      if (seen.has(item.id)) continue;
      seen.add(item.id);
      merged.push(item);
    }
    return merged;
  }

  function withNewerUpdatedAt(
    existing: ChatSessionItem[],
    incoming: ChatSessionItem[],
  ): ChatSessionItem[] {
    const previous = new Map(existing.map((item) => [item.id, item.updated_at]));
    return incoming.map((item) => {
      const prior = previous.get(item.id);
      if (!prior) return item;
      const priorAt = Date.parse(prior) || 0;
      const nextAt = Date.parse(item.updated_at) || 0;
      return priorAt > nextAt ? { ...item, updated_at: prior } : item;
    });
  }

  async function refresh(projectId?: string | null, query = "") {
    loading.value = true;
    error.value = "";
    try {
      const res = await fetchSessionsList(projectId, query, 0, PAGE_SIZE);
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.load"), status: res.status });
        return;
      }
      const data = await res.json();
      const items = (data.items || []) as ChatSessionItem[];
      listedCount = items.length;
      hasMore.value = resolveHasMore(listedCount, data.total, items.length);
      sessions.value = withNewerUpdatedAt(sessions.value, items);
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.load");
    } finally {
      loading.value = false;
    }
  }

  async function loadMore(projectId?: string | null, query = "") {
    if (loadingMore.value || !hasMore.value) return;
    loadingMore.value = true;
    error.value = "";
    try {
      const res = await fetchSessionsList(projectId, query, listedCount, PAGE_SIZE);
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.load"), status: res.status });
        return;
      }
      const data = await res.json();
      const next = (data.items || []) as ChatSessionItem[];
      if (!next.length) {
        hasMore.value = false;
        return;
      }
      listedCount += next.length;
      sessions.value = mergeUniqueSessions(sessions.value, next);
      hasMore.value = resolveHasMore(listedCount, data.total, next.length);
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("common.error.load");
    } finally {
      loadingMore.value = false;
    }
  }

  async function createSession(
    title = "",
    projectId?: string | null,
  ): Promise<ChatSessionItem | null> {
    const res = await postCreateSession(title, projectId);
    if (!res.ok) return null;
    const session = (await res.json()) as ChatSessionItem;
    await refresh(projectId);
    return session;
  }

  async function forkSession(sourceId: string, messageId: string): Promise<ChatSessionItem> {
    const key = `${sourceId}:${messageId}`;
    const operation = forkOperations.get(key) ?? { target: shortId("web") };
    forkOperations.set(key, operation);
    if (operation.result) return operation.result;
    const res = await postForkSession(sourceId, messageId, operation.target, locale.value);
    if (!res.ok) {
      if (res.status >= 400 && res.status < 500) forkOperations.delete(key);
      const body = await res.json().catch(() => null);
      const code = body?.detail?.code;
      const known = ["source_busy", "source_changed", "invalid_fork_point", "message_not_found",
        "session_not_found", "attachment_unavailable", "target_session_conflict", "forbidden"];
      throw new Error(known.includes(code) ? t(`chat.fork.errors.${code}`) : t("chat.fork.failed"));
    }
    const body = await res.json() as { session: ChatSessionItem; created: boolean };
    operation.result = body.session;
    return body.session;
  }

  function finishFork(sourceId: string, messageId: string) {
    forkOperations.delete(`${sourceId}:${messageId}`);
  }

  async function findSession(id: string, projectId: string | null): Promise<ChatSessionItem | null> {
    const res = await fetchSessionsList(projectId, id, 0, PAGE_SIZE);
    if (!res.ok) return null;
    const data = await res.json() as { items: ChatSessionItem[] };
    const found = data.items.find((item) => item.id === id) ?? null;
    if (found) upsertSession(found);
    return found;
  }

  function labelFor(session: ChatSessionItem): string {
    if (session.title.trim()) return session.title.trim();
    return t("chat.session.untitled");
  }

  function updateSessionTitle(sessionId: string, title: string) {
    sessions.value = sessions.value.map((session) =>
      session.id === sessionId ? { ...session, title } : session,
    );
  }

  function upsertSession(session: ChatSessionItem) {
    const rest = sessions.value.filter((item) => item.id !== session.id);
    sessions.value = [session, ...rest];
  }

  function patchSession(sessionId: string, patch: Partial<ChatSessionItem>) {
    sessions.value = sessions.value.map((session) =>
      session.id === sessionId ? { ...session, ...patch } : session,
    );
  }

  /** A new turn should move this chat to the top of the recency list immediately. */
  function touchSession(sessionId: string, updatedAt = new Date().toISOString()) {
    if (!sessionId) return;
    listEpoch += 1;
    patchSession(sessionId, { updated_at: updatedAt });
  }

  function mergeListedPage(
    existing: ChatSessionItem[],
    incoming: ChatSessionItem[],
  ): ChatSessionItem[] {
    const seen = new Set<string>();
    const merged = withNewerUpdatedAt(existing, incoming).map((item) => {
      seen.add(item.id);
      return item;
    });
    for (const item of existing) {
      if (!seen.has(item.id)) merged.push(item);
    }
    return merged;
  }

  /**
   * Pull the latest page without the loading placeholder.
   * Keeps a newer local `updated_at` so an in-flight response cannot
   * put a chat the user just spoke in back under yesterday.
   */
  async function syncListed(projectId?: string | null, query = "") {
    const epoch = ++listEpoch;
    try {
      const res = await fetchSessionsList(projectId, query, 0, PAGE_SIZE);
      if (!res.ok || epoch !== listEpoch) return;
      const data = await res.json();
      if (epoch !== listEpoch) return;
      const items = (data.items || []) as ChatSessionItem[];
      if (query.trim()) {
        listedCount = items.length;
        hasMore.value = resolveHasMore(listedCount, data.total, items.length);
        sessions.value = withNewerUpdatedAt(sessions.value, items);
        return;
      }
      sessions.value = mergeListedPage(sessions.value, items);
    } catch {
      // Keep the list already on screen.
    }
  }

  async function renameSession(sessionId: string, title: string): Promise<string | null> {
    const trimmed = title.trim();
    if (!trimmed || trimmed.length > 120) return null;
    const res = await patchSessionTitle(sessionId, trimmed);
    if (!res.ok) return null;
    const data = (await res.json()) as { session?: { title?: unknown } };
    const next = typeof data.session?.title === "string" ? data.session.title : trimmed;
    updateSessionTitle(sessionId, next);
    return next;
  }

  async function markSessionUnread(sessionId: string): Promise<boolean> {
    const ok = await requestSessionUnseen(sessionId);
    if (!ok) return false;
    patchSession(sessionId, { activity_unseen: true, seen_run_id: null });
    return true;
  }

  async function deleteSession(sessionId: string): Promise<boolean> {
    const res = await deleteSessionRequest(sessionId);
    if (!res.ok) return false;
    sessions.value = sessions.value.filter((session) => session.id !== sessionId);
    return true;
  }

  return {
    sessions,
    primarySessions,
    visibleSessions,
    loading,
    loadingMore,
    hasMore,
    error,
    refresh,
    loadMore,
    createSession,
    forkSession,
    finishFork,
    findSession,
    renameSession,
    markSessionUnread,
    deleteSession,
    labelFor,
    updateSessionTitle,
    upsertSession,
    patchSession,
    touchSession,
    syncListed,
  };
}
