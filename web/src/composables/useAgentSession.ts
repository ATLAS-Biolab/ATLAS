import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { t } from "@/i18n";
import { useToast } from "@/composables/useToast";
import { useTodos, type TodoItem } from "@/composables/useTodos";
import { useHpcJobs } from "@/composables/useHpcJobs";
import { useAuth } from "@/composables/useAuth";
import { resolveChatIndexId, resolveFileScope, type FileScope } from "@/composables/useFilePreview";
import { useModelSelection } from "@/composables/useModelSelection";
import { useProjects } from "@/composables/useProjects";
import { useSessions } from "@/composables/useSessions";
import { bindImageCanvas } from "@/composables/useImageCanvas";
import { useThemePreferences } from "@/composables/useThemePreferences";
import { emitWorkspaceSessionChanged } from "@/extensions/workspaceBus";
import { takeHomeHandoff } from "@/lib/homeDraft";
import { useChatEvents, useSessionStream } from "@/composables/useSessionStream";
import { useRuntimeState } from "@/composables/useRuntimeState";
import { useWorkspacePreviewTabs } from "@/composables/session/useWorkspacePreviewTabs";
import { useSessionNavigation } from "@/composables/session/useSessionNavigation";
import { useSessionTurnActions } from "@/composables/session/useSessionTurnActions";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import { useLlmStore } from "@/stores/llm";
import { useRuntimeStore } from "@/stores/runtime";
import { handleAuthInvalid } from "@/lib/sessionAuth";
import type { SessionUpdatedPayload } from "@/types/stream";
import type { DisplayMessage } from "@/types/message";

export interface AgentSessionOptions {
  /** 是否从 URL `?project=` 深链选中项目。助手关闭。 */
  enableProjectDeepLink?: boolean;
  /** 个人助手：每用户一条永久线程，不列会话、不新建、不读写共享 chat_id。 */
  assistantThread?: boolean;
  /** Optional host callbacks invoked by workbench extensions (e.g. narrow-viewport pane switches). */
  onFocusChat?: () => void;
  onFocusCenter?: () => void;
}

/**
 * Agent 会话装配协调器：组合 SSE 流、会话/项目生命周期、预览标签、Todo/HPC 与 Composer 交互。
 * ChatView（项目工作台）与 AssistantView（助手）共用，保证两处行为一致。
 */
export function useAgentSession(options: AgentSessionOptions = {}) {
  const enableProjectDeepLink = options.enableProjectDeepLink ?? true;
  const assistantThread = options.assistantThread ?? false;

  const router = useRouter();
  const route = useRoute();
  const auth = useAuthStore();
  const chatStore = useChatStore();
  chatStore.setChatIdPersistence(!assistantThread);
  if (assistantThread) {
    // 切进助手前先清内存里的项目会话态（持久化已关，不改 localStorage chat_id），
    // 防止首屏 watcher 用旧 chatId 拉资源或 /api/assistant/session 失败时串显旧消息。
    chatStore.clearChatId();
    chatStore.setMessages([]);
  }

  const llm = useLlmStore();
  const runtimeStore = useRuntimeStore();
  const runtimeState = useRuntimeState();
  const { logout: doLogout } = useAuth();
  const { setMode, resolved } = useThemePreferences();
  const toast = useToast();
  const sessions = useSessions();
  const projects = useProjects();
  const input = ref("");

  // Apply /agent?project= before first render so FilePanel lists the project disk
  // instead of a leftover daily session workspace.
  if (enableProjectDeepLink && typeof route.query.project === "string") {
    projects.selectedProjectId.value = route.query.project;
  }

  const {
    items: todoItems,
    loading: todosLoading,
    error: todosError,
    refresh: refreshTodos,
    setTodos,
    clear: clearTodos,
  } = useTodos();

  const {
    items: hpcJobItems,
    loading: hpcJobsLoading,
    error: hpcJobsError,
    refresh: refreshHpcJobs,
    clear: clearHpcJobs,
  } = useHpcJobs();

  const {
    loadSettings,
    selectModel,
    applyLlmChoice,
    bindSession,
    hydrateSessionPreferences,
    applySessionPreferenceEvent,
    turnSeedPreferences,
    markSessionPinned,
    pendingSave,
    handleStateUpdate,
  } = useModelSelection({
    onSaveError: () => toast.danger(t("chat.model.saveFailed")),
    getSessionId: () => chatStore.chatId,
    getProjectId: () => projects.selectedProjectId.value,
    isSessionPersisted: () => {
      const sid = chatStore.chatId;
      if (!sid) return false;
      if (assistantThread) return true;
      if (sessions.sessions.value.some((session) => session.id === sid)) return true;
      return llm.sessionHydrated && chatStore.messages.length > 0 && !chatStore.querying;
    },
  });

  watch(
    () => chatStore.chatId,
    (sessionId) => {
      bindSession(sessionId || "");
    },
    { immediate: true, flush: "sync" },
  );

  const composerHint = computed(() =>
    !llm.loaded || llm.hasCredentials ? "" : t("chat.session.missingCredentialsPortal"),
  );

  function currentFileScope(): FileScope {
    return resolveFileScope({
      projectId: projects.selectedProjectId.value,
      sessionId: chat.chatId,
      bootstrapping: navigation.sessionBootstrapping.value,
    });
  }

  function currentIndexSessionId(): string | null {
    return resolveChatIndexId({
      sessionId: chat.chatId,
      bootstrapping: navigation.sessionBootstrapping.value,
    });
  }

  function applyJobUpdate(args: Record<string, unknown>) {
    const jobId = String(args.job_id || "");
    if (jobId) {
      chatStore.patchJobState(jobId, {
        state: args.state != null ? String(args.state) : undefined,
        message: args.message != null ? String(args.message) : undefined,
        log_path: args.log_path != null ? String(args.log_path) : undefined,
      });
    }
    if (!assistantThread) {
      void refreshHpcJobs(currentIndexSessionId(), { silent: true, debounceMs: 250 });
    }
  }

  /**
   * Project in-turn UI side effects directly from canonical `item.completed` (`tool_result`),
   * keeping one single transport-agnostic event contract without imperative `ui.action` RPC.
   */
  function projectCompletedItem(item: DisplayMessage) {
    if (item.message_type !== "tool_result") return;
    const data = item.data && typeof item.data === "object" ? item.data : {};
    const job = data.job;
    if (job && typeof job === "object" && !Array.isArray(job)) {
      applyJobUpdate(job as Record<string, unknown>);
    }
    if (item.is_error) return;
    const toolName = String(item.tool_name || "");
    if (toolName === "todo_write" && Array.isArray(data.todos)) {
      setTodos(data.todos as TodoItem[]);
      return;
    }
    if (toolName === "emit_artifact") {
      const artifacts = Array.isArray(data.artifacts) ? data.artifacts : [];
      const path =
        (typeof data.path === "string" && data.path ? data.path : "") ||
        (artifacts[0] ? String(artifacts[0]) : "");
      if (path) preview.openAgentPreviewPath(path);
      return;
    }
    if (toolName === "generate_image") {
      const path =
        (typeof data.path === "string" ? data.path : "") ||
        (Array.isArray(data.workspace_paths) && data.workspace_paths[0]
          ? String(data.workspace_paths[0])
          : "");
      if (path) {
        preview.revealWorkspacePaths([path]);
        preview.openGeneratedImageCanvas(path);
      }
      return;
    }
    if (Array.isArray(data.workspace_paths) && data.workspace_paths.length) {
      preview.revealWorkspacePaths(data.workspace_paths.map(String));
    } else if (Array.isArray(data.workspace_files) && data.workspace_files.length) {
      preview.revealWorkspacePaths(data.workspace_files.map(String));
    }
  }

  /** Project out-of-turn background updates (job watcher, log ticks) from `session.updated`. */
  function projectSessionUpdated(payload: SessionUpdatedPayload, sessionId: string) {
    if (
      payload.route_reason === "session_selection" ||
      payload.route_reason === "slash_command:/model"
    ) {
      applySessionPreferenceEvent(payload, sessionId);
    }
    if (payload.job && typeof payload.job === "object") {
      applyJobUpdate(payload.job);
    }
    if (Array.isArray(payload.workspace_paths) && payload.workspace_paths.length) {
      preview.revealWorkspacePaths(payload.workspace_paths);
    }
  }

  const {
    handleEvent: handleChatEvent,
    pendingPermission,
    pendingPermissions,
    notePermissionAnswered,
    unmarkPermissionAnswered,
    dismissPermission,
    clearPermissions,
    chat,
  } = useChatEvents({
    onStateUpdate: (payload, source) => {
      handleStateUpdate(payload, source);
    },
    onItemCompleted: projectCompletedItem,
    onSnapshot: (payload, sessionId) => {
      hydrateSessionPreferences(payload.preferences, sessionId);
    },
    onSessionUpdated: projectSessionUpdated,
    onQueryDone: () => {
      preview.refreshWorkspaceAfterQuery();
      navigation.syncSessionList();
    },
    onPermissionTimeout: (requestId) => {
      turnActions.schedulePermissionDismiss(requestId);
    },
    onPermissionsCleared: () => {
      turnActions.clearAllPermissionTimers();
    },
    onAuthInvalid: (reason) => {
      handleAuthInvalid(reason || "unauthorized");
    },
    onSessionTitleUpdated: (payload) => {
      const sessionId = String(payload.session_id || "");
      const title = String(payload.title || "");
      if (!sessionId || !title) return;
      const known = sessions.sessions.value.some((session) => session.id === sessionId);
      sessions.updateSessionTitle(sessionId, title);
      runtimeStore.setTitle(sessionId, title);
      if (!known) void sessions.refresh(projects.selectedProjectId.value);
    },
  });

  const { connect, cancelQuery: sendCancel, switchToSession, disconnect } = useSessionStream({
    onEvent: handleChatEvent,
    getProjectId: () => projects.selectedProjectId.value,
    onSessionInvalid: () => {
      void navigation.recoverInvalidSession();
    },
    onAuthInvalid: (reason) => {
      handleAuthInvalid(reason);
      chat.clearChatId();
      chat.setMessages([]);
    },
    onAuthRevoked: (payload) => {
      handleAuthInvalid(payload.reason || "auth_revoked");
      chat.clearChatId();
      chat.setMessages([]);
    },
  });

  const preview = useWorkspacePreviewTabs({
    currentFileScope,
    getAuthToken: () => auth.authSessionId || "",
    getChatId: () => chat.chatId || "",
    onFocusChat: options.onFocusChat,
    onFocusCenter: options.onFocusCenter,
  });

  let historyEpoch = 0;
  watch(
    () => [chat.chatId, chat.historySynced] as const,
    () => {
      historyEpoch += 1;
    },
    { flush: "sync" },
  );

  const navigation = useSessionNavigation({
    enableProjectDeepLink,
    assistantThread,
    chat,
    sessions,
    projects,
    runtimeStore,
    input,
    connect,
    disconnect,
    switchToSession,
    onClearWorkspace: () => {
      preview.clearPreview();
      preview.closeAllCloseableTabs();
    },
    onBumpFileTree: preview.bumpFileTreeRefresh,
    onSystemError: (message) => turnActions.appendSystemError(message),
  });

  const turnActions = useSessionTurnActions({
    auth,
    chat,
    getSelectedProjectId: () => projects.selectedProjectId.value,
    input,
    historyLoading: navigation.historyLoading,
    canPromptCurrent: navigation.canPromptCurrent,
    getHistoryEpoch: () => historyEpoch,
    pendingSave,
    selectModel: (modelId: string) => selectModel(modelId, { updateLastUsed: false }),
    getTurnSeedPreferences: turnSeedPreferences,
    onTurnAccepted: (sessionId: string, seededSelection?: string) => {
      if (seededSelection) markSessionPinned(sessionId, seededSelection);
    },
    setThemeMode: setMode,
    resolvedTheme: resolved,
    pendingPermission,
    pendingPermissions,
    notePermissionAnswered,
    unmarkPermissionAnswered,
    dismissPermission,
    clearPermissions,
    sendCancel,
    touchCurrentSession: navigation.touchCurrentSession,
  });

  const fileScope = computed(() => currentFileScope());

  watch(
    () => chat.chatId,
    (sessionId) => {
      const id = sessionId || "";
      bindImageCanvas(id);
      emitWorkspaceSessionChanged(id);
    },
    { immediate: true },
  );

  // Cross-session runtime state: stream events only cover the time we are
  // connected, so every (re)connect needs a fresh snapshot to recover badges for
  // runs that started or ended while this client was away.
  watch(
    () => chat.connected,
    (connected) => {
      if (connected) void runtimeState.refresh();
    },
    { immediate: true },
  );

  watch(
    () => runtimeStore.activeCount,
    (count) => {
      if (count) runtimeState.startElapsedTicker();
      else runtimeState.stopElapsedTicker();
    },
    { immediate: true },
  );

  watch(
    () => `project:${projects.selectedProjectId.value || ""}|session:${chat.chatId || ""}`,
    () => {
      clearTodos();
      clearHpcJobs();
      void refreshTodos(currentIndexSessionId());
      if (!assistantThread) void refreshHpcJobs(currentIndexSessionId());
    },
    { immediate: true },
  );

  onMounted(async () => {
    if (!auth.authSessionId) {
      router.push("/login");
      return;
    }
    // Model/provider settings only populate the picker; never block chat restore.
    void loadSettings();
    const hadSelectedProject = Boolean(projects.selectedProjectId.value);
    if (!(await navigation.ensureProjectScope())) return;
    const selectedProjectPromise = projects.selectedProjectId.value
      ? projects.loadSelectedProject(projects.selectedProjectId.value)
      : null;
    if (projects.selectedProjectId.value) {
      // ensureProjectScope() already refreshed projects when no ?project= was set.
      if (hadSelectedProject) void projects.refreshProjects();
      else void projects.refreshTasks();
    }
    // /agent?project=…&session=… 钉住会话；助手只有一条线程，旧的 /assistant?session= 一律回到它。
    const querySession =
      !assistantThread && typeof route.query.session === "string" ? route.query.session : null;
    if (assistantThread && route.query.session !== undefined) {
      const query = { ...route.query };
      delete query.session;
      void router.replace({ query });
    }
    // 从首页进入助手：把首页输入预填到输入框（不自动发送）
    const draft = assistantThread ? takeHomeHandoff() : "";
    await navigation.bootstrapSessions(
      projects.selectedProjectId.value,
      querySession,
      selectedProjectPromise,
    );
    if (!draft) return;
    // 切换会话后 ChatPanel 会在下一轮渲染清空输入框，须等它清完再预填
    await nextTick();
    input.value = draft;
  });

  async function logout() {
    await doLogout();
    router.push("/");
  }

  return {
    // stores / instances
    auth,
    llm,
    chat,
    sessions,
    projects,
    // preview
    previewPath: preview.previewPath,
    previewContent: preview.previewContent,
    revealPath: preview.revealPath,
    previewLoading: preview.previewLoading,
    previewError: preview.previewError,
    loadPreview: preview.loadPreview,
    clearPreview: preview.clearPreview,
    closeCenterPreview: preview.closeCenterPreview,
    fileTreeRefreshKey: preview.fileTreeRefreshKey,
    // todos
    todoItems,
    todosLoading,
    todosError,
    // hpc
    hpcJobItems,
    hpcJobsLoading,
    hpcJobsError,
    refreshHpcJobs,
    // composer / chat
    input,
    pendingPermission,
    pendingPermissions,
    composerHint,
    creatingSession: navigation.creatingSession,
    creatingProject: navigation.creatingProject,
    sessionBootstrapping: navigation.sessionBootstrapping,
    historyLoading: navigation.historyLoading,
    historyHasMore: computed(() => chat.historyHasMore),
    historyLoadingOlder: computed(() => chat.historyLoadingOlder),
    loadOlderHistory: turnActions.loadOlderHistory,
    hydrateMessageDetails: turnActions.hydrateMessageDetails,
    sessionActionsLocked: navigation.sessionActionsLocked,
    // tabs / extensions
    hasCenterContent: preview.hasCenterContent,
    previewTabs: preview.previewTabs,
    relocatePreview: preview.relocatePreview,
    // handlers
    logout,
    selectSession: navigation.selectSession,
    forkSession: navigation.forkSession,
    forking: navigation.forking,
    forkOrigin: computed(() => navigation.currentSession.value?.fork_origin ?? null),
    forkSourceUnavailable: navigation.forkSourceUnavailable,
    openForkSource: navigation.openForkSource,
    deleteSession: navigation.deleteSession,
    createSession: navigation.createSession,
    selectProject: navigation.selectProject,
    handleCreateProject: navigation.handleCreateProject,
    refreshProjectsForPicker: navigation.refreshProjectsForPicker,
    searchProjects: navigation.searchProjects,
    loadMoreProjects: navigation.loadMoreProjects,
    searchSessions: navigation.searchSessions,
    syncSessionList: navigation.syncSessionList,
    loadMoreSessions: navigation.loadMoreSessions,
    handleWorkspaceFileSelect: preview.handleWorkspaceFileSelect,
    handleSelectArtifact: preview.handleSelectArtifact,
    openPathPreferArtifact: preview.openPathPreferArtifact,
    closePreviewTab: preview.closePreviewTab,
    activatePreviewTab: preview.activatePreviewTab,
    openPreviewTab: preview.openPreviewTab,
    closeAllPreviewTabs: preview.closeAllPreviewTabs,
    sendQuery: turnActions.sendQuery,
    queuedBusyIds: turnActions.queuedBusyIds,
    editQueuedMessage: turnActions.editQueuedMessage,
    removeQueuedMessage: turnActions.removeQueuedMessage,
    sendQueuedMessageNow: turnActions.sendQueuedMessageNow,
    previewReplaceTurn: turnActions.previewReplaceTurn,
    replaceTurn: turnActions.replaceTurn,
    stopQuery: turnActions.stopQuery,
    sendFeedback: turnActions.sendFeedback,
    respondPermission: turnActions.respondPermission,
    handlePermissionTimeout: turnActions.handlePermissionTimeout,
    handleSlashCommand: turnActions.handleSlashCommand,
    selectModel,
    applyLlmChoice,
    newMsgId: turnActions.newMsgId,
    currentFileScope,
    fileScope,
    assistantSession: navigation.assistantSession,
    bumpFileTreeRefresh: preview.bumpFileTreeRefresh,
    currentSession: navigation.currentSession,
    canPromptCurrent: navigation.canPromptCurrent,
    canCreateSession: navigation.canCreateSession,
    isArchivedLegacy: navigation.isArchivedLegacy,
    workspaceReadOnly: navigation.workspaceReadOnly,
  };
}
