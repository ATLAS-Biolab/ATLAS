import { computed, nextTick, onUnmounted, provide, ref, watch, type Ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import { useToast } from "@/composables/useToast";
import {
  acknowledgeSessionSeen,
  forgetSessionRunSeen,
  unpinSessionUnread,
  useSeenRuns,
} from "@/lib/sessionActivitySeen";
import { sessionListActionsKey } from "@/lib/sessionListActions";
import { pickBootstrapSessionId } from "@/lib/pickBootstrapSession";
import { isUserFacingChatSessionId } from "@/lib/sessionId";
import { onUserActivitySeen } from "@/composables/useUserEvents";
import { projectCanWrite, type useProjects } from "@/composables/useProjects";
import type { useSessions } from "@/composables/useSessions";
import type { useChatStore } from "@/stores/chat";
import type { useRuntimeStore } from "@/stores/runtime";
import type { DisplayMessage } from "@/types/message";
import {
  type ChatSessionItem,
  isArchivedLegacySession,
  workspaceComposerEnabled,
} from "@/types/session";

export interface SessionNavigationOptions {
  enableProjectDeepLink: boolean;
  assistantThread: boolean;
  chat: ReturnType<typeof useChatStore>;
  sessions: ReturnType<typeof useSessions>;
  projects: ReturnType<typeof useProjects>;
  runtimeStore: ReturnType<typeof useRuntimeStore>;
  input: Ref<string>;
  connect: () => void;
  disconnect: () => void;
  switchToSession: (sessionId: string) => void;
  onClearWorkspace: () => void;
  onBumpFileTree: () => void;
  onSystemError: (message: string) => void;
}

/**
 * Owns session/project lifecycle, bootstrap/recovery, archived read-only replay,
 * session CRUD/fork/unread sync, and project deep-link switching.
 */
export function useSessionNavigation(options: SessionNavigationOptions) {
  const {
    enableProjectDeepLink,
    assistantThread,
    chat,
    sessions,
    projects,
    runtimeStore,
    input,
  } = options;

  const router = useRouter();
  const route = useRoute();
  const toast = useToast();

  const assistantSession = ref<ChatSessionItem | null>(null);
  const sessionTextDrafts = new Map<string, string>();
  const forking = ref(false);
  const forkSourceUnavailable = ref(false);
  const creatingSession = ref(false);
  const creatingProject = ref(false);
  /** True while session list bootstrap / project switch has not finished selecting a chat. */
  const sessionBootstrapping = ref(true);
  const currentProjectQuery = ref("");
  const currentSessionQuery = ref("");

  let recoveringSession = false;
  let readonlyHydrateSeq = 0;
  let bootstrapSeq = 0;

  const canCreateSession = computed(() => {
    if (assistantThread) return false;
    const projectId = projects.selectedProjectId.value;
    const loaded = projects.selectedProject.value;
    if (!projectId || loaded?.id !== projectId) return false;
    return projectCanWrite(loaded);
  });

  const currentSession = computed(
    () =>
      (assistantSession.value?.id === chat.chatId ? assistantSession.value : null) ??
      sessions.sessions.value.find((item) => item.id === chat.chatId) ??
      null,
  );

  const canPromptCurrent = computed(() => {
    const projectId = projects.selectedProjectId.value;
    const loaded = projects.selectedProject.value;
    // Selected but not loaded (or stale previous project): lock the box until verified.
    const projectWritable = !projectId
      ? null
      : loaded && loaded.id === projectId
        ? projectCanWrite(loaded)
        : false;
    return workspaceComposerEnabled(currentSession.value, projectWritable);
  });

  const isArchivedLegacy = computed(
    () =>
      !projects.selectedProjectId.value &&
      Boolean(chat.chatId) &&
      chat.chatId !== assistantSession.value?.id &&
      (!currentSession.value || isArchivedLegacySession(currentSession.value)),
  );

  const workspaceReadOnly = computed(() => !canPromptCurrent.value);

  const historyLoading = computed(
    () => sessionBootstrapping.value || (!!chat.chatId && !chat.historySynced),
  );
  const sessionActionsLocked = computed(
    () => sessionBootstrapping.value || creatingSession.value,
  );

  const stopActivitySeenSub = onUserActivitySeen(({ session_id: sessionId, run_id: runId }) => {
    const listed = sessions.sessions.value.find((item) => item.id === sessionId);
    if (listed && (!listed.activity_run_id || listed.activity_run_id === runId)) {
      sessions.patchSession(sessionId, { activity_unseen: false, seen_run_id: runId });
    }
  });
  onUnmounted(stopActivitySeenSub);

  // Opening a session asks the server to remember the latest finished run.
  watch(
    () => {
      const id = chat.chatId;
      if (!id) return "";
      const listed = sessions.sessions.value.find((item) => item.id === id);
      const runId = runtimeStore.settledRunId[id] || listed?.activity_run_id || "";
      return runId ? `${id}\n${runId}` : "";
    },
    (token) => {
      if (!token) return;
      const sessionId = token.slice(0, token.indexOf("\n"));
      void acknowledgeSessionSeen(sessionId).then((runId) => {
        if (!runId || useSeenRuns().value[sessionId] !== runId) return;
        const listed = sessions.sessions.value.find((item) => item.id === sessionId);
        if (listed && (!listed.activity_run_id || listed.activity_run_id === runId)) {
          sessions.patchSession(sessionId, { activity_unseen: false, seen_run_id: runId });
        }
      });
    },
    { immediate: true },
  );

  // ask_user ends the run as done. Pull the card check before painting that blue.
  const activityPulls = new Set<string>();
  async function pullFinishedActivity(sessionId: string, runId: string) {
    const key = `${sessionId}\n${runId}`;
    if (activityPulls.has(key)) return;
    activityPulls.add(key);
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/runtime`);
      if (!res.ok) {
        activityPulls.delete(key);
        return;
      }
      const data = (await res.json()) as { activity?: unknown };
      const activity = typeof data.activity === "string" ? data.activity : "";
      if (!activity || activity === "idle" || activity === "running") return;
      sessions.patchSession(sessionId, {
        activity,
        activity_run_id: runId,
        activity_unseen: true,
      });
    } catch {
      activityPulls.delete(key);
    }
  }

  watch(
    () =>
      sessions.sessions.value
        .flatMap((session) => {
          const runId = runtimeStore.settledRunId[session.id];
          if (runtimeStore.settled[session.id] !== "done" || !runId) return [];
          if (session.activity_run_id === runId) return [];
          return [`${session.id}\n${runId}`];
        })
        .join("|"),
    (token) => {
      if (!token) return;
      for (const item of token.split("|")) {
        const split = item.indexOf("\n");
        void pullFinishedActivity(item.slice(0, split), item.slice(split + 1));
      }
    },
    { immediate: true },
  );

  async function openReadonlySession(sessionId: string) {
    const seq = ++readonlyHydrateSeq;
    options.disconnect();
    chat.setChatId(sessionId);
    chat.setMessages([]);
    chat.setHistorySynced(false);
    chat.setQuerying(false);
    chat.setConnected(false);
    chat.setReconnecting(true);
    try {
      const res = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/messages`);
      if (seq !== readonlyHydrateSeq || chat.chatId !== sessionId) return;
      if (!res.ok) {
        chat.setHistorySynced(true);
        chat.setReconnecting(false);
        if (res.status === 404) {
          void recoverInvalidSession();
          return;
        }
        options.onSystemError(t("chat.session.historyFailed"));
        return;
      }
      const data = (await res.json()) as {
        items?: DisplayMessage[];
        has_more?: boolean;
        oldest_index?: number | null;
      };
      if (seq !== readonlyHydrateSeq || chat.chatId !== sessionId) return;
      chat.setMessages(Array.isArray(data.items) ? data.items : []);
      chat.setHistoryPage({
        hasMore: Boolean(data.has_more),
        oldestIndex: data.oldest_index ?? null,
      });
      chat.setHistorySynced(true);
      chat.setReconnecting(false);
      chat.setConnected(true);
    } catch {
      if (seq !== readonlyHydrateSeq || chat.chatId !== sessionId) return;
      chat.setHistorySynced(true);
      chat.setReconnecting(false);
      options.onSystemError(t("chat.session.historyFailed"));
    }
  }

  function noteSessionOpened(sessionId: string) {
    if (!sessionId) return;
    unpinSessionUnread(sessionId);
    sessions.patchSession(sessionId, { activity_unseen: false });
    void acknowledgeSessionSeen(sessionId).then((runId) => {
      if (!runId || useSeenRuns().value[sessionId] !== runId) return;
      const listed = sessions.sessions.value.find((item) => item.id === sessionId);
      if (listed && (!listed.activity_run_id || listed.activity_run_id === runId)) {
        sessions.patchSession(sessionId, { activity_unseen: false, seen_run_id: runId });
      }
    });
  }

  async function enterSession(
    sessionId: string,
    _action: "new_session" | "reconnect" = "reconnect",
  ) {
    readonlyHydrateSeq += 1;
    if (chat.chatId && chat.chatId !== sessionId) sessionTextDrafts.set(chat.chatId, input.value);
    noteSessionOpened(sessionId);
    // 旧的无项目日常会话已归档，只走 HTTP 只读回放，不建立实时 WS 写通道。
    if (
      !projects.selectedProjectId.value &&
      (!assistantThread || sessionId !== assistantSession.value?.id)
    ) {
      forkSourceUnavailable.value = false;
      input.value = "";
      await openReadonlySession(sessionId);
      return;
    }
    options.switchToSession(sessionId);
    forkSourceUnavailable.value = false;
    await nextTick();
    input.value = sessionTextDrafts.get(sessionId) ?? "";
  }

  async function enterAssistantThread() {
    const res = await apiFetch("/api/assistant/session");
    if (!res.ok) {
      options.onSystemError(t("chat.assistant.threadFailed"));
      return;
    }
    const thread = (await res.json()) as ChatSessionItem;
    assistantSession.value = thread;
    await enterSession(thread.id, "reconnect");
  }

  async function bootstrapSessions(
    projectId: string | null = projects.selectedProjectId.value,
    preferredSessionId: string | null = null,
    projectReady: Promise<unknown> | null = null,
  ) {
    const seq = ++bootstrapSeq;
    const isStale = () => seq !== bootstrapSeq;
    sessionBootstrapping.value = true;
    try {
      if (assistantThread) {
        await enterAssistantThread();
        if (!isStale()) void sessions.refresh(null);
        return;
      }
      // Share / ?session= deep links open that chat immediately without waiting
      // for the sidebar session list round-trip; refresh the sidebar in parallel.
      if (preferredSessionId && isUserFacingChatSessionId(preferredSessionId)) {
        await enterSession(preferredSessionId, "reconnect");
        if (!isStale()) void sessions.refresh(projectId);
        return;
      }
      await sessions.refresh(projectId);
      if (isStale()) return;
      // A failed list fetch looks like "no sessions" and used to POST a blank
      // placeholder, which then won `updated_at DESC` and hid real history.
      if (sessions.error.value) {
        return;
      }
      const primary = sessions.primarySessions.value;
      const picked = pickBootstrapSessionId(primary, {
        storedSessionId: chat.chatId,
      });
      if (picked) {
        await enterSession(picked, "reconnect");
        return;
      }

      if (projectReady) await projectReady.catch(() => null);
      if (isStale()) return;
      if (!canCreateSession.value) {
        options.disconnect();
        chat.clearChatId();
        chat.setMessages([]);
        chat.setHistorySynced(true);
        chat.setConnected(false);
        chat.setReconnecting(false);
        return;
      }

      const created = await sessions.createSession("", projectId);
      if (isStale()) return;
      if (created) {
        await enterSession(created.id, "new_session");
        return;
      }

      options.connect();
    } finally {
      if (!isStale()) sessionBootstrapping.value = false;
    }
  }

  async function recoverInvalidSession() {
    if (recoveringSession) return;
    recoveringSession = true;
    try {
      options.disconnect();
      chat.clearChatId();
      chat.setMessages([]);
      await bootstrapSessions();
    } finally {
      recoveringSession = false;
    }
  }

  /** /agent 没带项目：打开最近的项目，一个都没有就去助手；旧的 ?session= 深链照常打开。 */
  async function ensureProjectScope(): Promise<boolean> {
    if (assistantThread || projects.selectedProjectId.value) return true;
    if (typeof route.query.session === "string") return true;
    await projects.refreshProjects();
    const recent = projects.accessibleProjects.value[0];
    if (!recent) {
      void router.replace("/assistant");
      return false;
    }
    projects.selectedProjectId.value = recent.id;
    return true;
  }

  async function refreshProjectsForPicker() {
    await projects.refreshProjects(currentProjectQuery.value);
  }

  async function searchProjects(query: string) {
    currentProjectQuery.value = query;
    await projects.refreshProjects(query);
  }

  async function loadMoreProjects(query: string) {
    currentProjectQuery.value = query;
    await projects.loadMoreProjects(query);
  }

  function touchCurrentSession() {
    const sessionId = chat.chatId;
    if (sessionId) sessions.touchSession(sessionId);
  }

  function syncSessionList() {
    void sessions.syncListed(projects.selectedProjectId.value, currentSessionQuery.value);
  }

  async function searchSessions(query: string) {
    currentSessionQuery.value = query;
    await sessions.refresh(projects.selectedProjectId.value, query);
  }

  async function loadMoreSessions(query: string) {
    currentSessionQuery.value = query;
    await sessions.loadMore(projects.selectedProjectId.value, query);
  }

  async function handleCreateProject(name: string) {
    creatingProject.value = true;
    try {
      const project = await projects.createProject(name);
      if (project) {
        options.disconnect();
        chat.clearChatId();
        chat.setMessages([]);
        options.onClearWorkspace();
        await projects.selectProject(project.id);
        await bootstrapSessions(project.id);
      }
    } finally {
      creatingProject.value = false;
    }
  }

  async function selectSession(sessionId: string) {
    if (!isUserFacingChatSessionId(sessionId)) return;
    noteSessionOpened(sessionId);
    if (sessionId === chat.chatId) return;
    // 与选项目对齐：清掉旧会话预览/中栏 tab，避免工作空间开着时内容残留。
    options.onClearWorkspace();
    options.onBumpFileTree();
    await enterSession(sessionId, "reconnect");
  }

  async function forkSession(messageId: string) {
    const sourceId = chat.chatId;
    if (forking.value || !sourceId || !canPromptCurrent.value || chat.querying) return;
    forking.value = true;
    try {
      const child = await sessions.forkSession(sourceId, messageId);
      if (chat.chatId === sourceId) {
        sessions.upsertSession(child);
        await selectSession(child.id);
        sessions.finishFork(sourceId, messageId);
      }
    } catch (error) {
      toast.danger(t("chat.fork.failed"), error instanceof Error ? error.message : String(error));
    } finally {
      forking.value = false;
    }
  }

  async function openForkSource() {
    const origin = currentSession.value?.fork_origin;
    if (!origin) return;
    try {
      const source = await sessions.findSession(
        origin.source_session_id,
        currentSession.value?.project_id ?? null,
      );
      if (!source) {
        forkSourceUnavailable.value = true;
        return;
      }
      await selectSession(source.id);
    } catch {
      toast.danger(t("chat.fork.sourceFailed"));
    }
  }

  async function renameSession(sessionId: string, title: string): Promise<boolean> {
    const next = await sessions.renameSession(sessionId, title);
    if (!next) {
      toast.danger(t("chat.shell.renameFailed"));
      return false;
    }
    if (sessionId === chat.chatId) runtimeStore.setTitle(sessionId, next);
    return true;
  }

  async function markSessionUnread(sessionId: string): Promise<boolean> {
    const ok = await sessions.markSessionUnread(sessionId);
    if (!ok) {
      toast.danger(t("chat.shell.markUnreadFailed"));
      return false;
    }
    forgetSessionRunSeen(sessionId);
    return true;
  }

  provide(sessionListActionsKey, { renameSession, markSessionUnread });

  async function deleteSession(sessionId: string) {
    const wasCurrent = sessionId === chat.chatId;
    const ok = await sessions.deleteSession(sessionId);
    if (!ok) {
      options.onSystemError(t("chat.session.deleteSessionFailed"));
      void sessions.refresh(projects.selectedProjectId.value);
      return;
    }
    if (wasCurrent) {
      options.disconnect();
      chat.clearChatId();
      chat.setMessages([]);
      chat.setHistorySynced(true);
      options.onClearWorkspace();
      if (assistantThread && assistantSession.value) {
        await enterSession(assistantSession.value.id, "reconnect");
        return;
      }
      const next = sessions.primarySessions.value[0];
      if (next) {
        await enterSession(next.id, "reconnect");
      }
    }
  }

  async function createSession() {
    if (!canCreateSession.value) return;
    if (sessionActionsLocked.value) return;
    creatingSession.value = true;
    try {
      const created = await sessions.createSession("", projects.selectedProjectId.value);
      if (created) {
        options.onClearWorkspace();
        options.onBumpFileTree();
        await enterSession(created.id, "new_session");
      }
    } finally {
      creatingSession.value = false;
    }
  }

  async function selectProject(projectId: string | null) {
    // 不再新建无项目会话：“日常对话”就是个人助手线程。
    if (projectId === null && !assistantThread) {
      void router.push("/assistant");
      return;
    }
    if (projectId === projects.selectedProjectId.value) return;
    currentSessionQuery.value = "";
    sessionBootstrapping.value = true;
    options.disconnect();
    chat.clearChatId();
    chat.setMessages([]);
    chat.setHistorySynced(false);
    options.onClearWorkspace();
    const projectReady = projects.selectProject(projectId);
    await bootstrapSessions(projectId, null, projectReady);
  }

  watch(
    () =>
      enableProjectDeepLink && typeof route.query.project === "string"
        ? route.query.project
        : null,
    (projectId) => {
      if (projectId) void selectProject(projectId);
    },
  );

  return {
    assistantSession,
    forking,
    forkSourceUnavailable,
    creatingSession,
    creatingProject,
    sessionBootstrapping,
    canCreateSession,
    currentSession,
    canPromptCurrent,
    isArchivedLegacy,
    workspaceReadOnly,
    historyLoading,
    sessionActionsLocked,
    bootstrapSessions,
    recoverInvalidSession,
    ensureProjectScope,
    refreshProjectsForPicker,
    searchProjects,
    loadMoreProjects,
    touchCurrentSession,
    syncSessionList,
    searchSessions,
    loadMoreSessions,
    handleCreateProject,
    selectSession,
    forkSession,
    openForkSource,
    deleteSession,
    createSession,
    selectProject,
  };
}
