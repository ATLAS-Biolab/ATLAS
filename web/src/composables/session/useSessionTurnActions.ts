import { onUnmounted, ref, watch, type ComputedRef, type Ref } from "vue";
import { apiFetch } from "@/api/client";
import { locale, t } from "@/i18n";
import { compareText } from "@/lib/formatNumber";
import { isCommandOnlyTurn } from "@/lib/composerSlash";
import {
  deleteSessionQueuedMessage,
  enqueueSessionMessage,
  previewReplaceSessionTurn,
  replaceSessionTurn,
  respondSessionPermission,
  sendSessionQueuedMessageNow,
  submitSessionTurn,
  updateSessionQueuedMessage,
  type ReplaceTurnPreviewData,
  type SubmitTurnInput,
} from "@/lib/sessionCommands";
import { fetchSessionMessage, fetchSessionMessagesPage } from "@/lib/sessionMessages";
import { streamErrorText } from "@/composables/useSessionStream";
import type { TurnSeedPreferences } from "@/composables/useModelSelection";
import type { ResolvedTheme, ThemeMode } from "@/composables/useThemePreferences";
import type { WorkspaceAttachmentRef } from "@/composables/useComposerWorkspaceFiles";
import type { ComposerContext, ComposerMention } from "@/composables/useComposerContext";
import type { SlashCommand } from "@/components/ComposerSlashMenu.vue";
import type { useAuthStore } from "@/stores/auth";
import type { useChatStore } from "@/stores/chat";
import type {
  DisplayMessage,
  PermissionRemember,
  PermissionRequestPayload,
} from "@/types/message";
import { shortId } from "@/utils/id";

export interface SessionTurnActionsOptions {
  auth: ReturnType<typeof useAuthStore>;
  chat: ReturnType<typeof useChatStore>;
  getSelectedProjectId: () => string | null;
  input: Ref<string>;
  historyLoading: ComputedRef<boolean>;
  canPromptCurrent: ComputedRef<boolean>;
  getHistoryEpoch: () => number;
  pendingSave: () => Promise<boolean> | null;
  selectModel: (modelId: string) => Promise<boolean>;
  getTurnSeedPreferences?: () => TurnSeedPreferences;
  onTurnAccepted?: (sessionId: string, seededSelection?: string) => void;
  setThemeMode: (mode: ThemeMode) => void;
  resolvedTheme: () => ResolvedTheme;
  pendingPermission: Ref<PermissionRequestPayload | null>;
  pendingPermissions: Ref<PermissionRequestPayload[]>;
  notePermissionAnswered: (requestId: string) => void;
  unmarkPermissionAnswered: (requestId: string) => void;
  dismissPermission: (requestId: string) => void;
  clearPermissions: () => void;
  sendCancel: () => Promise<boolean>;
  touchCurrentSession: () => void;
}

/**
 * Turn submission, optimistic message management, slash commands, permission
 * responses/timeouts, history pagination, and message detail hydration.
 */
export function useSessionTurnActions(options: SessionTurnActionsOptions) {
  const { auth, chat, input } = options;

  function newMsgId() {
    return shortId("msg");
  }

  function appendSystemError(message: string) {
    chat.appendMessage({
      id: newMsgId(),
      session_id: chat.chatId || "",
      message_type: "system",
      display_content: message,
      is_error: true,
    });
  }

  function appendSystemMessage(message: string) {
    chat.appendMessage({
      id: newMsgId(),
      session_id: chat.chatId || "",
      message_type: "system",
      display_content: message,
    });
  }

  const permissionClearTimers = new Map<string, ReturnType<typeof setTimeout>>();

  function clearAllPermissionTimers() {
    for (const timer of permissionClearTimers.values()) {
      clearTimeout(timer);
    }
    permissionClearTimers.clear();
  }

  onUnmounted(clearAllPermissionTimers);

  function schedulePermissionDismiss(requestId: string, { reset = false } = {}) {
    const prev = permissionClearTimers.get(requestId);
    if (prev) {
      if (!reset) return;
      clearTimeout(prev);
    }
    const delayMs = options.pendingPermissions.value.length > 1 ? 350 : 1200;
    const timer = setTimeout(() => {
      permissionClearTimers.delete(requestId);
      options.dismissPermission(requestId);
    }, delayMs);
    permissionClearTimers.set(requestId, timer);
  }

  function slashCommandUsage(command: SlashCommand): string {
    const required = Array.isArray(command.args_schema?.required)
      ? (command.args_schema.required as string[])
      : [];
    const args = required.map((name) => `<${name}>`).join(" ");
    return args ? `/${command.name} ${args}` : `/${command.name}`;
  }

  async function loadSlashHelp(): Promise<string> {
    const res = await apiFetch("/api/composer/slash-commands");
    if (!res.ok) {
      throw new Error(
        t("common.error.withStatus", {
          message: t("chat.session.commandsFailed"),
          status: res.status,
        }),
      );
    }
    const data = (await res.json()) as { items?: SlashCommand[] };
    const commands = [...(data.items || [])].sort((a, b) => compareText(a.name, b.name));
    if (!commands.length) return t("chat.session.noSlashCommands");
    const lines = commands.map((command) =>
      t("chat.session.slashCommandLine", {
        usage: slashCommandUsage(command),
        description: command.description,
      }),
    );
    return `${t("chat.session.availableCommands")}\n${lines.join("\n")}`;
  }

  async function loadOlderHistory() {
    const sessionId = chat.chatId;
    if (!sessionId || chat.historyLoadingOlder || !chat.historyHasMore) return;
    const epoch = options.getHistoryEpoch();
    chat.setHistoryLoadingOlder(true);
    try {
      const page = await fetchSessionMessagesPage(sessionId, {
        beforeIndex: chat.historyOldestIndex,
      });
      if (chat.chatId !== sessionId || epoch !== options.getHistoryEpoch()) return;
      if (page.ok === false) return;
      chat.prependMessages(page.items);
      chat.setHistoryPage({
        hasMore: page.has_more,
        oldestIndex: page.oldest_index ?? chat.historyOldestIndex,
      });
    } catch {
      // Transient network errors keep historyHasMore intact so the user can retry.
    } finally {
      if (chat.chatId === sessionId && epoch === options.getHistoryEpoch()) {
        chat.setHistoryLoadingOlder(false);
      }
    }
  }

  const hydratingMessageKeys = new Set<string>();

  async function hydrateMessageDetails(msg: DisplayMessage) {
    if (!auth.authSessionId) return;
    const sessionId = chat.chatId || msg.session_id;
    const messageId = String(msg.data?.source_message_id || msg.id || "");
    if (!sessionId || !messageId) return;
    const needs =
      Boolean(msg.data?.details_omitted) || Boolean(msg.data?.reasoning_omitted);
    if (!needs) return;
    const key = `${sessionId}:${messageId}`;
    if (hydratingMessageKeys.has(key)) return;
    hydratingMessageKeys.add(key);
    const epoch = options.getHistoryEpoch();
    try {
      const full = await fetchSessionMessage(sessionId, messageId);
      if (!full || chat.chatId !== sessionId || epoch !== options.getHistoryEpoch()) return;
      chat.upsertMessage(full);
    } finally {
      hydratingMessageKeys.delete(key);
    }
  }

  let waitingModelSaveForTurn = false;

  async function waitForLatestModelSave(): Promise<boolean> {
    let lastOk = true;
    while (true) {
      const inflight = options.pendingSave();
      if (!inflight) return lastOk;
      lastOk = await inflight;
      const next = options.pendingSave();
      if (!next || next === inflight) return lastOk;
    }
  }

  function withSavedModel(action: () => void, onCancel?: () => void) {
    if (!options.pendingSave()) {
      action();
      return;
    }
    if (waitingModelSaveForTurn) {
      onCancel?.();
      return;
    }
    waitingModelSaveForTurn = true;
    const expectedChatId = chat.chatId;
    void waitForLatestModelSave()
      .then((ok) => {
        if (!ok || chat.chatId !== expectedChatId || !options.canPromptCurrent.value) {
          onCancel?.();
          return;
        }
        action();
      })
      .finally(() => {
        waitingModelSaveForTurn = false;
      });
  }

  /** Optimistic bubble payload; matches the server-side DisplayMessage projection. */
  function optimisticData(
    mentions: ComposerMention[],
    attachments: WorkspaceAttachmentRef[],
  ): Record<string, unknown> {
    const data: Record<string, unknown> = {};
    if (mentions.length) {
      data.composer_mentions = mentions.map((mention) => {
        const row: Record<string, unknown> = {
          kind: mention.kind,
          id: mention.id,
          label: mention.label,
        };
        if (mention.slug) row.slug = mention.slug;
        if (mention.resource_kind) row.resource_kind = mention.resource_kind;
        if (mention.icon_url) row.icon_url = mention.icon_url;
        return row;
      });
    }
    if (attachments.length) {
      data.attachments = attachments.map((item) => ({ ...item }));
    }
    return data;
  }

  const queuedBusyIds = ref<string[]>([]);
  const sendingQueuedNow = ref(false);
  watch(
    () => chat.chatId,
    () => {
      queuedBusyIds.value = [];
      sendingQueuedNow.value = false;
    },
  );

  function setQueuedItemBusy(itemId: string, busy: boolean) {
    const next = new Set(queuedBusyIds.value);
    if (busy) next.add(itemId);
    else next.delete(itemId);
    queuedBusyIds.value = [...next];
  }

  function removeQueuedLocally(itemId: string) {
    if (!chat.queuedMessages.some((item) => item.id === itemId)) return;
    chat.setQueuedMessages(chat.queuedMessages.filter((item) => item.id !== itemId));
  }

  function upsertQueuedLocally(item: (typeof chat.queuedMessages)[number]) {
    const exists = chat.queuedMessages.some((row) => row.id === item.id);
    chat.setQueuedMessages(
      exists
        ? chat.queuedMessages.map((row) => (row.id === item.id ? item : row))
        : [...chat.queuedMessages, item],
    );
  }

  async function dispatchQuery(
    text: string,
    context?: ComposerContext,
    attachments?: WorkspaceAttachmentRef[],
    clearInput = false,
  ) {
    const sid = chat.chatId;
    if (!sid) {
      appendSystemError(t("chat.session.sendFailed"));
      return;
    }
    const mentions = context?.mentions ?? [];
    const attached = attachments ?? [];
    const hasContext = Boolean(context && (mentions.length > 0 || context.slash_command));
    const messageId = newMsgId();
    const isCommandOnly = isCommandOnlyTurn(context?.slash_command?.raw, text);
    const isModelSlash = context?.slash_command?.raw?.trim().startsWith("/model");
    const seed = !isModelSlash ? (options.getTurnSeedPreferences?.() ?? {}) : {};
    const turnInput: SubmitTurnInput = {
      content: text,
      message_id: messageId,
      project_id: options.getSelectedProjectId(),
      language: locale.value,
      input_origin: "composer",
      ...seed,
      composer_context: hasContext && context ? context : undefined,
      attachments: attached.length
        ? attached.map((item) => ({
            path: item.path,
            name: item.name,
            mime_type: item.mime_type,
            size: item.size,
          }))
        : undefined,
    };

    if (chat.querying) {
      if (clearInput) input.value = "";
      const revBefore = chat.queueRevision;
      const terminalBefore = chat.terminalRunSeq;
      const res = await enqueueSessionMessage(sid, turnInput);
      if (chat.chatId !== sid) return;
      if (res.ok) {
        if (res.data.status === "dispatched") {
          const targetId = res.data.message_id || messageId;
          const alreadySeen = chat.messages.some((msg) => msg.id === targetId);
          // Avoid re-arming querying after Turn 1 + fast Turn 2 terminal SSE events.
          if (
            !alreadySeen &&
            !chat.querying &&
            chat.terminalRunSeq - terminalBefore < 2
          ) {
            chat.setQuerying(true);
          }
          if (!isCommandOnly) {
            if (!alreadySeen) {
              chat.upsertMessage({
                id: targetId,
                session_id: sid,
                message_type: "user_input",
                display_content: text,
                created_at: new Date().toISOString(),
                data: { ...optimisticData(mentions, attached), input_origin: "composer" },
              });
            }
            options.touchCurrentSession();
            options.onTurnAccepted?.(sid, seed.selection);
          }
        } else {
          const queuedItem = res.data.item;
          if (
            chat.queueRevision === revBefore &&
            !chat.messages.some((msg) => msg.id === queuedItem.id)
          ) {
            upsertQueuedLocally(queuedItem);
          }
        }
        return;
      }
      if (!input.value.trim() && text) input.value = text;
      const errText = res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res);
      chat.appendDedupedError(
        {
          id: newMsgId(),
          session_id: sid,
          message_type: "system",
          display_content: errText,
          is_error: true,
          data: { error_code: res.code },
        },
        res.code,
      );
      return;
    }

    // Optimistic: show stop/running and user bubble immediately while POST /turns is in flight.
    chat.setQuerying(true);
    if (!isCommandOnly) {
      chat.appendMessage({
        id: messageId,
        session_id: sid,
        message_type: "user_input",
        display_content: text,
        created_at: new Date().toISOString(),
        data: { ...optimisticData(mentions, attached), input_origin: "composer" },
      });
      options.touchCurrentSession();
    }
    if (clearInput) input.value = "";

    const res = await submitSessionTurn(sid, turnInput);
    if (res.ok) {
      if (!isCommandOnly) options.onTurnAccepted?.(sid, seed.selection);
      return;
    }
    if (chat.chatId !== sid) return;

    // Withdraw optimistic user bubble on command rejection and restore draft if untouched.
    if (!isCommandOnly) {
      const rejected = chat.messages.find((item) => item.id === messageId);
      if (rejected) {
        chat.removeMessages([messageId]);
        if (!input.value.trim()) input.value = String(rejected.display_content || "");
      }
    }
    if (res.code === "session_busy") {
      chat.setCancelling(false);
      chat.appendDedupedError(
        {
          id: newMsgId(),
          session_id: sid,
          message_type: "system",
          display_content: streamErrorText(res),
          is_error: true,
          data: { error_code: "session_busy" },
        },
        "session_busy",
      );
      return;
    }
    options.clearPermissions();
    chat.setQuerying(false);
    appendSystemError(res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res));
  }

  async function editQueuedMessage(itemId: string, content: string): Promise<boolean> {
    if (!options.canPromptCurrent.value) return false;
    const sid = chat.chatId;
    const trimmed = content.trim();
    if (!sid || !itemId || !trimmed || queuedBusyIds.value.includes(itemId)) return false;
    const revBefore = chat.queueRevision;
    setQueuedItemBusy(itemId, true);
    try {
      const res = await updateSessionQueuedMessage(
        sid,
        itemId,
        trimmed,
        options.getSelectedProjectId(),
      );
      if (chat.chatId !== sid) return false;
      if (res.ok) {
        const updated = res.data.item;
        if (
          chat.queueRevision === revBefore &&
          !chat.messages.some((msg) => msg.id === updated.id) &&
          chat.queuedMessages.some((row) => row.id === updated.id)
        ) {
          upsertQueuedLocally(updated);
        }
        return true;
      }
      if (res.code === "queue_item_not_found") {
        removeQueuedLocally(itemId);
        appendSystemMessage(t("chat.composer.queue.alreadySent"));
        if (!input.value.trim()) input.value = trimmed;
        return false;
      }
      if (!input.value.trim()) input.value = trimmed;
      appendSystemError(res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res));
      return false;
    } finally {
      if (chat.chatId === sid) setQueuedItemBusy(itemId, false);
    }
  }

  async function removeQueuedMessage(itemId: string): Promise<void> {
    if (!options.canPromptCurrent.value) return;
    const sid = chat.chatId;
    if (!sid || !itemId || queuedBusyIds.value.includes(itemId)) return;
    setQueuedItemBusy(itemId, true);
    try {
      const res = await deleteSessionQueuedMessage(sid, itemId, options.getSelectedProjectId());
      if (chat.chatId !== sid) return;
      if (res.ok || res.code === "queue_item_not_found") {
        removeQueuedLocally(itemId);
        return;
      }
      appendSystemError(res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res));
    } finally {
      if (chat.chatId === sid) setQueuedItemBusy(itemId, false);
    }
  }

  async function sendQueuedMessageNow(itemId: string): Promise<void> {
    if (!options.canPromptCurrent.value) return;
    const sid = chat.chatId;
    if (!sid || !itemId || sendingQueuedNow.value || queuedBusyIds.value.includes(itemId)) return;
    const wasQuerying = chat.querying;
    const terminalBefore = chat.terminalRunSeq;
    sendingQueuedNow.value = true;
    setQueuedItemBusy(itemId, true);
    try {
      const res = await sendSessionQueuedMessageNow(sid, itemId, options.getSelectedProjectId());
      if (chat.chatId !== sid) return;
      if (res.ok) {
        removeQueuedLocally(itemId);
        // Only clear Turn 1's permissions if SSE has not yet delivered its terminal event
        // (avoids wiping Turn 2's fresh prompt or Turn 1's prompt on a failed request).
        if (wasQuerying && chat.terminalRunSeq === terminalBefore) {
          options.clearPermissions();
        }
        const expectedTerminals = wasQuerying ? 2 : 1;
        if (
          !chat.querying &&
          chat.terminalRunSeq - terminalBefore < expectedTerminals &&
          !chat.messages.some((msg) => msg.id === itemId)
        ) {
          chat.setQuerying(true);
        }
        options.touchCurrentSession();
        return;
      }
      if (res.code === "queue_item_not_found") {
        removeQueuedLocally(itemId);
        appendSystemMessage(t("chat.composer.queue.alreadySent"));
        return;
      }
      appendSystemError(res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res));
    } finally {
      if (chat.chatId === sid) {
        sendingQueuedNow.value = false;
        setQueuedItemBusy(itemId, false);
      }
    }
  }

  function sendQuery(
    context?: ComposerContext,
    attachments?: WorkspaceAttachmentRef[],
    textOverride?: string,
  ) {
    if (options.historyLoading.value) return;
    if (!options.canPromptCurrent.value) return;
    const text = (textOverride ?? input.value).trim();
    const mentions = context?.mentions ?? [];
    const attached = attachments ?? [];
    const hasContext = Boolean(context && (mentions.length > 0 || context.slash_command));
    if (!text && !hasContext && attached.length === 0) return;
    withSavedModel(() => {
      void dispatchQuery(text, context, attachments, textOverride === undefined);
    });
  }

  async function previewReplaceTurn(messageId: string): Promise<ReplaceTurnPreviewData | null> {
    const sid = chat.chatId;
    if (!sid || !messageId) return null;
    const epoch = options.getHistoryEpoch();
    const res = await previewReplaceSessionTurn(sid, messageId);
    if (chat.chatId !== sid || epoch !== options.getHistoryEpoch()) return null;
    return res.ok ? res.data : null;
  }

  function replaceTurn(
    messageId: string,
    content: string,
    preview?: ReplaceTurnPreviewData | null,
  ) {
    withSavedModel(
      () => {
        const sid = chat.chatId;
        if (!sid) {
          chat.failReplaceTurn("missing_session", { force: true });
          appendSystemError(t("chat.session.sendFailed"));
          return;
        }
        const wasQuerying = chat.querying;
        const targetId = preview?.target_message_id || messageId;
        const pinOptions = preview
          ? {
              expected_history_revision: preview.history_revision,
              expected_turn_generation: preview.turn_generation,
            }
          : undefined;
        chat.beginReplaceTurn();
        chat.setQuerying(true);
        options.touchCurrentSession();
        void replaceSessionTurn(sid, targetId, content, pinOptions).then((res) => {
          if (res.ok || chat.chatId !== sid) return;
          const terminalSeen = chat.replaceTerminalSeen;
          chat.failReplaceTurn(res.code, { force: true });
          if (!wasQuerying || terminalSeen) chat.setQuerying(false);
          if (res.code !== "source_changed") {
            appendSystemError(
              res.status === 0 ? t("chat.session.sendFailed") : streamErrorText(res),
            );
          }
        });
      },
      () => {
        chat.failReplaceTurn("cancelled", { force: true });
      },
    );
  }

  async function handleSlashCommand(command: SlashCommand) {
    if (!options.canPromptCurrent.value) return;
    const args = command.invocationArgs ?? [];
    if (command.name === "clear") {
      input.value = "";
    } else if (command.name === "help") {
      input.value = "";
      try {
        appendSystemMessage(await loadSlashHelp());
      } catch (exc) {
        appendSystemError(exc instanceof Error ? exc.message : t("chat.session.commandsFailed"));
      }
    } else if (command.name === "theme") {
      input.value = "";
      options.setThemeMode(options.resolvedTheme() === "dark" ? "light" : "dark");
    } else if (command.name === "model" && args[0]) {
      input.value = "";
      const ok = await options.selectModel(args[0]);
      if (ok) appendSystemMessage(t("chat.session.modelSwitched", { model: args[0] }));
    }
  }

  function stopQuery() {
    options.clearPermissions();
    void options.sendCancel().then((ok) => {
      if (!ok) appendSystemError(t("chat.session.cancelFailed"));
    });
  }

  function sendFeedback(value: string) {
    withSavedModel(() => {
      const sid = chat.chatId;
      if (!sid) {
        appendSystemError(t("chat.session.feedbackFailed"));
        return;
      }
      const messageId = newMsgId();
      chat.setQuerying(true);
      chat.appendMessage({
        id: messageId,
        session_id: sid,
        message_type: "user_input",
        display_content: value,
        created_at: new Date().toISOString(),
        data: { input_origin: "ui" },
      });
      options.touchCurrentSession();
      const seed = options.getTurnSeedPreferences?.() ?? {};
      void submitSessionTurn(sid, {
        content: value,
        message_id: messageId,
        project_id: options.getSelectedProjectId(),
        language: locale.value,
        input_origin: "ui",
        ...seed,
      }).then((res) => {
        if (res.ok) {
          options.onTurnAccepted?.(sid, seed.selection);
          return;
        }
        if (chat.chatId !== sid) return;
        chat.removeMessages([messageId]);
        if (res.code === "session_busy") {
          chat.setCancelling(false);
          chat.appendDedupedError(
            {
              id: newMsgId(),
              session_id: sid,
              message_type: "system",
              display_content: streamErrorText(res),
              is_error: true,
              data: { error_code: "session_busy" },
            },
            "session_busy",
          );
          return;
        }
        chat.setQuerying(false);
        appendSystemError(
          res.status === 0 ? t("chat.session.feedbackFailed") : streamErrorText(res),
        );
      });
    });
  }

  function respondPermission(decision: boolean, remember: PermissionRemember = null) {
    const sid = chat.chatId;
    if (!options.pendingPermission.value || !sid) return;
    const req = options.pendingPermission.value;
    const requestId = req.request_id;
    const explicitChoice = req.timeout_seconds === null;
    const allowRemember = req.allow_remember !== false;
    const isSubagent = Boolean(req.agent_id?.trim() || req.agent_name?.trim());
    const effectiveRemember: PermissionRemember =
      !explicitChoice && decision && remember && allowRemember && !(isSubagent && remember === "global")
        ? remember
        : null;
    if (!explicitChoice) {
      options.notePermissionAnswered(requestId);
    }
    const handleFailure = () => {
      if (chat.chatId !== sid) return;
      const timer = permissionClearTimers.get(requestId);
      if (timer) {
        clearTimeout(timer);
        permissionClearTimers.delete(requestId);
      }
      options.unmarkPermissionAnswered(requestId);
      appendSystemError(t("chat.session.permissionFailed"));
    };
    void respondSessionPermission(
      sid,
      requestId,
      decision,
      effectiveRemember,
      options.getSelectedProjectId(),
    )
      .then((res) => {
        if (chat.chatId !== sid) return;
        if (!res.ok) {
          handleFailure();
          return;
        }
        if (!explicitChoice) {
          schedulePermissionDismiss(requestId, { reset: true });
        } else if (res.data?.resolved === false) {
          options.dismissPermission(requestId);
        }
      })
      .catch(() => {
        handleFailure();
      });
  }

  function handlePermissionTimeout() {
    if (!options.pendingPermission.value) return;
    // 客户端本地倒计时到期只推进卡片展示并延迟收起，不回发 decision: false，
    // 由服务端 permission_timeout 决定真实结果，避免被误判为 user_declined。
    schedulePermissionDismiss(options.pendingPermission.value.request_id);
  }

  return {
    newMsgId,
    appendSystemError,
    appendSystemMessage,
    clearAllPermissionTimers,
    schedulePermissionDismiss,
    loadOlderHistory,
    hydrateMessageDetails,
    sendQuery,
    queuedBusyIds,
    editQueuedMessage,
    removeQueuedMessage,
    sendQueuedMessageNow,
    previewReplaceTurn,
    replaceTurn,
    stopQuery,
    sendFeedback,
    respondPermission,
    handlePermissionTimeout,
    handleSlashCommand,
  };
}
