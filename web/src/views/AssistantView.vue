<template>
  <ChatWorkspaceLayout
    :open="workspaceOpen"
    :expanded="previewExpanded"
    :preview-empty="!hasCenterContent"
    @update:expanded="previewExpanded = $event"
    @close="closeWorkspace"
    @after-leave="onWorkspaceDrawerAfterLeave"
  >
    <template #bar>
      <button
        v-if="hasLegacySessions || isArchivedLegacy"
        ref="sessionTriggerRef"
        type="button"
        class="legacy-trigger"
        :class="{ open: sessionMenuOpen, active: isArchivedLegacy }"
        :disabled="sessionBootstrapping"
        :aria-label="t('chat.assistant.legacy.triggerTooltip')"
        :aria-expanded="sessionMenuOpen"
        :data-tip="sessionMenuOpen ? undefined : t('chat.assistant.legacy.triggerTooltip')"
        @pointerdown.stop
        @click.stop="sessionMenuOpen = !sessionMenuOpen"
      >
        <AtlasIcon name="i-chat-lines" size="sm" class="legacy-trigger-ico" />
      </button>

      <button
        v-if="isArchivedLegacy"
        type="button"
        class="legacy-back-btn"
        :title="t('chat.assistant.legacy.backToAssistant')"
        :aria-label="t('chat.assistant.legacy.backToAssistant')"
        @click="chooseAssistantThread"
      >
        {{ t("chat.assistant.threadTitle") }}
      </button>

      <div class="spacer" />

      <button
        type="button"
        class="ws-btn"
        :class="{ active: workspaceOpen }"
        :title="t('chat.bench.workspace')"
        @click="toggleWorkspace"
      >
        <AtlasIcon name="i-panel-right" size="sm" /> {{ t("chat.bench.workspace") }}
      </button>
    </template>

    <template #chat>
      <SessionChatHost
        :session="agent"
        :chat-class="['assistant-chat', { 'assistant-thread-chat': !isArchivedLegacy }]"
        :welcome-message="isArchivedLegacy ? '' : t('chat.assistant.welcomeMessage')"
        :link-workspace-paths="false"
        :fork-enabled="false"
        :hide-process="!isArchivedLegacy"
        @open-file="onOpenWorktree"
        @open-artifact="onOpenArtifact"
      />
    </template>

    <template #head>
      <span class="ws-head-title">{{ t("chat.bench.tabFiles") }}</span>
      <WorkspaceUploadSplitButton
        v-if="canPromptCurrent && filePanelRef?.canUploadFiles"
        :disabled="Boolean(filePanelRef?.uploading)"
        @upload="filePanelRef?.openUploadPicker()"
        @create-folder="filePanelRef?.createFolder()"
      />
    </template>

    <template #tree="{ inMenu, closeMenu }">
      <FilePanel
        :ref="(el) => bindFilePanel(el, inMenu)"
        :reveal-path="revealPath"
        :refresh-key="fileTreeRefreshKey"
        :preview-path="previewPath"
        :project-id="fileScope.projectId"
        :session-id="fileScope.sessionId"
        :scope-key="fileScopeKey"
        :hide-upload="workspaceReadOnly"
        @select-file="(path: string) => pickFile(path, inMenu ? closeMenu : null)"
        @moved="relocatePreview"
      />
    </template>

    <template #preview="{ treeCompact, fileMenuOpen, toggleFileMenu, expandTree }">
      <div class="ws-file-stage">
        <FilePreviewStage
          :tabs="previewTabs"
          :active-path="previewPath"
          :project-id="fileScope.projectId"
          :session-id="fileScope.sessionId"
          enable-workbench-tabs
          :readonly="workspaceReadOnly"
          @activate="activatePreviewTab"
          @close="closePreviewTab"
          @close-all="closeAllPreviewTabs"
          @open-artifact="onOpenArtifact"
        >
          <template #leading>
            <button
              v-if="treeCompact"
              type="button"
              class="file-tab-leading-btn"
              data-file-menu
              :title="t('chat.assistant.expandTree')"
              :aria-label="t('chat.assistant.expandTree')"
              @click="expandTree"
            >
              <AtlasIcon name="i-expand-tree" size="sm" />
            </button>
          </template>
          <template #tools="{ tab }">
            <button
              v-if="treeCompact"
              type="button"
              class="icon-btn sm ghost"
              data-file-menu
              :aria-expanded="fileMenuOpen"
              :title="t('chat.assistant.fileList')"
              @click="toggleFileMenu"
            >
              <AtlasIcon name="i-chevron" size="sm" :class="{ open: fileMenuOpen }" />
            </button>
            <PreviewToolbarActions
              :path="tab.path"
              :content="tab.content"
              :session-id="fileScope.sessionId"
              button-class="icon-btn sm ghost"
              :downloading="downloading"
              @download="downloadPreviewTab"
            />
            <button
              type="button"
              class="icon-btn sm ghost"
              :title="previewExpanded ? t('chat.assistant.shrink') : t('chat.assistant.enlarge')"
              @click="previewExpanded = !previewExpanded"
            >
              <AtlasIcon :name="previewExpanded ? 'i-collapse' : 'i-expand'" size="sm" />
            </button>
          </template>
        </FilePreviewStage>
      </div>
    </template>

    <!-- archived legacy daily sessions menu (read-only, never lists personal assistant) -->
    <Teleport to="body">
      <div
        v-if="sessionMenuOpen"
        class="floating-menu sess-menu"
        :style="sessionMenuStyle"
        @pointerdown.stop
        @click.stop
      >
        <AtlasSearch
          v-model="sessionSearch"
          :placeholder="t('chat.shell.searchSessions')"
          @update:modelValue="searchSessions"
        />
        <div class="sess-group-label">{{ t("chat.assistant.legacy.groupLabel") }}</div>
        <div ref="sessionMenuScrollRef" class="menu-scroll" @scroll="onSessionScroll">
          <p v-if="sessions.error.value" class="menu-error">{{ sessions.error.value }}</p>
          <p v-else-if="sessions.loading.value && !sessions.visibleSessions.value.length" class="menu-muted">
            {{ t("common.loading") }}
          </p>
          <SessionRecencyList
            v-else-if="sessions.visibleSessions.value.length"
            :sessions="sessions.visibleSessions.value"
            v-slot="{ session }"
          >
            <button
              type="button"
              class="sess-item"
              :class="{ active: session.id === chat.chatId }"
              @click="chooseSession(session.id)"
            >
              <span class="si-main">
                <span class="si-copy">
                  <span class="si-label" :title="sessions.labelFor(session)">
                    {{ sessions.labelFor(session) }}
                  </span>
                  <span v-if="session.updated_at" class="si-time">
                    {{ formatSessionUpdated(session.updated_at) }}
                  </span>
                </span>
                <span
                  class="si-del"
                  role="button"
                  tabindex="0"
                  :title="t('chat.shell.deleteSession')"
                  :aria-label="t('chat.shell.deleteSession')"
                  @click.stop="askDeleteSession(session)"
                  @keydown.enter.stop.prevent="askDeleteSession(session)"
                  @keydown.space.stop.prevent="askDeleteSession(session)"
                >
                  <AtlasIcon name="i-trash" size="sm" />
                </span>
              </span>
            </button>
          </SessionRecencyList>
          <p v-else class="menu-muted">{{ t("chat.bench.noSessions") }}</p>

          <button
            v-if="sessions.hasMore.value"
            type="button"
            class="menu-more"
            :disabled="sessions.loadingMore.value"
            @click="loadMoreSessions(sessionSearch)"
          >
            {{ sessions.loadingMore.value ? t("common.loading") : t("chat.shell.loadMore") }}
          </button>
        </div>
      </div>
    </Teleport>

    <AtlasAlertDialog
      :open="pendingDelete != null"
      :title="t('chat.shell.deleteSession')"
      status="danger"
      confirm-variant="danger"
      :confirm-label="t('chat.shell.deleteSessionDialog.confirm')"
      :cancel-label="t('common.cancel')"
      dismissible
      @cancel="pendingDelete = null"
      @confirm="confirmDeleteSession"
    >
      <p>{{ t("chat.shell.deleteSessionDialog.description", { label: pendingDelete?.label ?? "" }) }}</p>
      <p>{{ t("chat.shell.deleteSessionDialog.warning") }}</p>
    </AtlasAlertDialog>
  </ChatWorkspaceLayout>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import WorkspaceUploadSplitButton from "@/components/WorkspaceUploadSplitButton.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import ChatWorkspaceLayout from "@/components/layout/ChatWorkspaceLayout.vue";
import FilePanel from "@/components/FilePanel.vue";
import FilePreviewStage from "@/components/preview/FilePreviewStage.vue";
import PreviewToolbarActions from "@/components/preview/PreviewToolbarActions.vue";
import SessionChatHost from "@/components/SessionChatHost.vue";
import SessionRecencyList from "@/components/SessionRecencyList.vue";
import { useAgentSession } from "@/composables/useAgentSession";
import { useWorkspaceDownload } from "@/composables/useWorkspaceDownload";
import { useWorkspaceDrawer } from "@/composables/useWorkspaceDrawer";
import { useAssistantInsight } from "@/composables/useAssistantInsight";
import { getActiveWorkbenchTab, getWorkbenchTabFocusSum } from "@/extensions/registry";
import { formatSessionUpdated } from "@/lib/formatTime";
import { fileBasename } from "@/lib/previewTabs";
import { scrollActiveSessionIntoView } from "@/lib/scrollActiveSessionIntoView";
import { isNearListBottom, maybeFillSessionList } from "@/lib/sessionListScroll";
import type { ChatSessionItem } from "@/types/session";

const { downloading, downloadWorkspaceFile } = useWorkspaceDownload();
const { markSeen: markAssistantNoteSeen } = useAssistantInsight();

onMounted(() => {
  void markAssistantNoteSeen();
});

const agent = useAgentSession({
  enableProjectDeepLink: false,
  assistantThread: true,
  onFocusCenter: () => openWorkspace(),
});

const {
  chat,
  sessions,
  assistantSession,
  previewPath,
  revealPath,
  closeCenterPreview,
  fileTreeRefreshKey,
  sessionBootstrapping,
  fileScope,
  selectSession,
  deleteSession,
  searchSessions,
  syncSessionList,
  loadMoreSessions,
  handleWorkspaceFileSelect,
  hasCenterContent,
  previewTabs,
  relocatePreview,
  activatePreviewTab,
  closePreviewTab,
  closeAllPreviewTabs,
  canPromptCurrent,
  isArchivedLegacy,
  workspaceReadOnly,
} = agent;

const {
  open: workspaceOpen,
  openDrawer: openWorkspace,
  closeDrawer,
  afterLeave: finishWorkspaceDrawerLeave,
} = useWorkspaceDrawer();
const previewExpanded = ref(false);
const filePanelRef = ref<InstanceType<typeof FilePanel> | null>(null);

/** 文件树在侧栏和折叠菜单里各渲染一份；上传入口只绑侧栏那份。 */
function bindFilePanel(el: unknown, inMenu: boolean) {
  if (!inMenu) filePanelRef.value = el as InstanceType<typeof FilePanel> | null;
}

function downloadPreviewTab(path: string) {
  void downloadWorkspaceFile(
    path,
    { sessionId: fileScope.value.sessionId },
    fileBasename(path),
  );
}

const fileScopeKey = computed(() => `session:${chat.chatId || ""}`);

// 预览路径或文件树定位时自动打开右侧工作空间
watch(
  () => previewPath.value,
  (path) => {
    if (path) openWorkspace();
  },
);
watch(
  () => revealPath.value,
  (path) => {
    if (!path) return;
    openWorkspace();
  },
);
watch(
  () => getWorkbenchTabFocusSum(),
  (sum, prev) => {
    if (prev !== undefined && sum !== prev && getActiveWorkbenchTab()) openWorkspace();
  },
);

function toggleWorkspace() {
  if (workspaceOpen.value) {
    closeWorkspace();
    return;
  }
  openWorkspace();
}

function clearWorkspacePreview() {
  previewExpanded.value = false;
  closeCenterPreview();
}

function closeWorkspace() {
  if (closeDrawer() === "closed") clearWorkspacePreview();
}

function onWorkspaceDrawerAfterLeave() {
  finishWorkspaceDrawerLeave();
  clearWorkspacePreview();
}

function pickFile(path: string, closeMenu: (() => void) | null = null) {
  handleWorkspaceFileSelect(path);
  closeMenu?.();
}

function onOpenFromChat(path: string | undefined) {
  const resolved = String(path || "").trim();
  if (!resolved) return;
  openWorkspace();
  handleWorkspaceFileSelect(resolved);
}

function onOpenArtifact(path: string) {
  onOpenFromChat(path);
}

function onOpenWorktree(path: string) {
  onOpenFromChat(path);
}

// ---- session selector menu ----
const sessionMenuOpen = ref(false);
const pendingDelete = ref<{ id: string; label: string } | null>(null);
const sessionSearch = ref("");
const hasLegacySessions = ref(false);
const sessionTriggerRef = ref<HTMLElement | null>(null);
const sessionMenuScrollRef = ref<HTMLElement | null>(null);
const sessionMenuStyle = ref<Record<string, string>>({});

watch(
  () => [sessions.visibleSessions.value.length, sessionSearch.value] as const,
  ([count, query]) => {
    if (!query.trim()) {
      hasLegacySessions.value = count > 0;
    }
  },
  { immediate: true },
);

function askDeleteSession(session: ChatSessionItem) {
  closeSessionMenu();
  pendingDelete.value = { id: session.id, label: sessions.labelFor(session) };
}

function confirmDeleteSession() {
  const target = pendingDelete.value;
  if (!target) return;
  pendingDelete.value = null;
  void deleteSession(target.id);
}

async function revealActiveSessionInMenu() {
  await nextTick();
  scrollActiveSessionIntoView(sessionMenuScrollRef.value);
}

watch(sessionMenuOpen, (open) => {
  if (!open) return;
  const rect = sessionTriggerRef.value?.getBoundingClientRect();
  if (rect) {
    sessionMenuStyle.value = {
      top: `${rect.bottom + 6}px`,
      left: `${rect.left}px`,
      width: "320px",
    };
  }
  window.addEventListener("pointerdown", closeSessionMenu);
  void syncSessionList();
  void revealActiveSessionInMenu();
  void fillSessionListIfNeeded();
});

watch(
  () => chat.chatId,
  () => {
    if (sessionMenuOpen.value) void revealActiveSessionInMenu();
  },
);

watch(
  () => [sessions.visibleSessions.value.length, sessions.hasMore.value, sessions.loadingMore.value],
  () => {
    if (sessionMenuOpen.value) void fillSessionListIfNeeded();
  },
);

function onSessionScroll(event: Event) {
  if (isNearListBottom(event.target)) void loadMoreSessions(sessionSearch.value);
}

async function fillSessionListIfNeeded() {
  await nextTick();
  maybeFillSessionList(sessionMenuScrollRef.value, {
    hasMore: sessions.hasMore.value,
    loadingMore: sessions.loadingMore.value,
    loadMore: () => loadMoreSessions(sessionSearch.value),
  });
}

function closeSessionMenu() {
  sessionMenuOpen.value = false;
  window.removeEventListener("pointerdown", closeSessionMenu);
}

function chooseSession(sessionId: string) {
  void selectSession(sessionId);
  closeSessionMenu();
}

function chooseAssistantThread() {
  if (assistantSession.value) {
    void selectSession(assistantSession.value.id);
  }
  closeSessionMenu();
}

onBeforeUnmount(() => {
  window.removeEventListener("pointerdown", closeSessionMenu);
});
</script>

<style scoped>
.legacy-trigger {
  position: relative;
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--ink-2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition:
    background var(--dur-2) var(--ease),
    color var(--dur-2) var(--ease);
}
.legacy-trigger:hover:not(:disabled),
.legacy-trigger.open,
.legacy-trigger.active {
  background: var(--surface-2);
  color: var(--ink);
}
.legacy-trigger:disabled {
  opacity: 0.55;
  cursor: wait;
}
.legacy-trigger-ico {
  width: 17px;
  height: 17px;
  display: block;
}
.legacy-trigger[data-tip]::after {
  content: attr(data-tip);
  position: absolute;
  left: 0;
  top: calc(100% + 6px);
  padding: 5px 10px;
  border-radius: var(--r-sm);
  background: var(--ink);
  color: var(--bg);
  font-size: 12px;
  font-weight: 550;
  white-space: nowrap;
  line-height: 1.3;
  box-shadow: var(--shadow-md);
  opacity: 0;
  pointer-events: none;
  transition: opacity var(--dur-1) var(--ease);
  z-index: 40;
}
.legacy-trigger[data-tip]:hover::after,
.legacy-trigger[data-tip]:focus-visible::after {
  opacity: 1;
}
.legacy-back-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 13px;
  border: 0;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink);
  font: inherit;
  font-size: 12.5px;
  font-weight: 560;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background var(--dur-2) var(--ease),
    transform 0.14s ease;
}
.legacy-back-btn:hover {
  background: var(--surface-3);
}
.legacy-back-btn:active {
  transform: scale(0.97);
}
.new-sess-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  box-sizing: border-box;
  height: 28px;
  padding: 0 11px 0 9px;
  border-radius: 999px;
  border: 1px solid var(--blue);
  background: var(--blue);
  color: #fff;
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
  box-shadow: 0 1px 2px rgba(47, 91, 234, 0.16);
  cursor: pointer;
  white-space: nowrap;
  flex: none;
}
.new-sess-btn:hover:not(:disabled) {
  background: var(--blue-press);
  border-color: var(--blue-press);
}
.new-sess-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
  box-shadow: none;
}
.new-sess-btn .ico {
  color: #fff;
  width: 14px;
  height: 14px;
}
.ws-btn {
  flex: none;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  box-sizing: border-box;
  height: 28px;
  padding: 0 10px;
  border-radius: var(--r-sm);
  border: 1px solid var(--line-2);
  font-size: 12px;
  font-weight: 560;
  color: var(--ink-2);
  background: var(--bg);
  cursor: pointer;
  white-space: nowrap;
  transition:
    background var(--dur-2) var(--ease),
    border-color var(--dur-2) var(--ease),
    color var(--dur-2) var(--ease);
}
.ws-btn:hover {
  background: var(--surface-2);
  color: var(--ink);
}
.ws-btn.active {
  background: var(--surface-2);
  border-color: transparent;
  color: var(--ink);
}
.ws-head-title {
  margin-right: auto;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

/* ---- floating session menu ---- */
.floating-menu {
  position: fixed;
  z-index: 90;
  box-sizing: border-box;
  min-width: 0;
  background: var(--menu-bg, var(--bg));
  border: 1px solid var(--menu-line, var(--line-2));
  border-radius: 16px;
  box-shadow: var(--atlas-shadow-md, 0 8px 24px rgba(15, 23, 42, 0.12));
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.sess-menu {
  overflow: hidden;
  border: 1px solid var(--menu-line, transparent);
  border-radius: 24px;
  box-shadow:
    0 2px 8px rgba(0, 0, 0, 0.06),
    0 14px 28px rgba(0, 0, 0, 0.08);
  transform-origin: top left;
  animation: sess-menu-in 150ms cubic-bezier(0.25, 0.46, 0.45, 0.94);
}
@keyframes sess-menu-in {
  from { opacity: 0; transform: translateY(-4px) scale(0.9); }
  to { opacity: 1; transform: none; }
}
@media (prefers-reduced-motion: reduce) {
  .sess-menu { animation: none; }
}
.menu-scroll {
  max-height: 340px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.sess-group-label {
  padding: 2px 10px 0;
  font-size: 11px;
  font-weight: 550;
  color: var(--muted);
}
.menu-muted,
.menu-error {
  font-size: 12.5px;
  color: var(--muted);
  padding: 6px 8px;
  margin: 0;
}
.menu-error {
  color: var(--err, #d33);
}
.sess-item {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  padding: 6px 10px;
  border-radius: 16px;
  border: 0;
  background: transparent;
  color: var(--ink);
  font-size: 13px;
  line-height: 1.25;
  text-align: left;
  cursor: pointer;
  box-shadow: none;
  outline: none;
}
.sess-item:hover {
  background: var(--menu-hover, var(--surface-2));
}
.sess-item:active {
  transform: scale(0.98);
}
.sess-item:focus,
.sess-item:focus-visible,
.sess-item.active {
  outline: none;
  box-shadow: none;
}
.sess-item.active {
  background: var(--menu-active, var(--surface-3));
  color: var(--ink);
  font-weight: 550;
}
.si-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
}
.si-copy {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.si-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.si-time {
  font-size: 12px;
  line-height: 1.3;
  color: var(--muted);
}
.menu-more {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 32px;
  margin-top: 4px;
  border: 0;
  border-radius: 16px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
}
.menu-more:hover {
  background: var(--surface-3);
}
.si-del {
  flex: none;
  width: 22px;
  height: 22px;
  padding: 0;
  display: grid;
  place-items: center;
  border-radius: 999px;
  color: var(--muted-2);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.12s ease, color 0.12s ease, background 0.12s ease;
}
.sess-item:hover .si-del,
.sess-item:focus-within .si-del,
.sess-item.active .si-del {
  opacity: 1;
  pointer-events: auto;
}
@media (hover: none) {
  .si-del {
    opacity: 1;
    pointer-events: auto;
  }
}
.si-del:hover {
  background: var(--surface-3);
  color: var(--danger, #dc2626);
}

/* 仅个人助手线程：Agent 最终回答用中性灰气泡（#f1f3f5 / #2a2a2a），用户气泡双主题统一 #1d74d5 蓝底白字。 */
:deep(.assistant-thread-chat .atext--final-follow) {
  margin-top: 0;
}
:deep(.assistant-thread-chat .agent-final > .msg-block--agent > .atext),
:deep(.assistant-thread-chat .turn.agent > .msg-block--agent > .atext) {
  display: block;
  align-self: flex-start;
  width: fit-content;
  max-width: 100%;
  box-sizing: border-box;
  padding: 11px 18px;
  border-radius: 22px;
  border: 0;
  background: #f1f3f5;
  font-weight: 500;
  box-shadow: none;
}
:deep(.assistant-thread-chat .msg-block--user .ububble) {
  background: #1d74d5;
  color: #ffffff;
  box-shadow: none;
}
:deep(.assistant-thread-chat .msg-block--user .ububble::selection),
:deep(.assistant-thread-chat .msg-block--user .ububble *::selection) {
  background: rgba(255, 255, 255, 0.28);
  color: #ffffff;
}
:deep(.assistant-thread-chat .msg-block--user .ububble .inline-ref) {
  background: rgba(255, 255, 255, 0.16);
  border-color: rgba(255, 255, 255, 0.28);
  color: #ffffff;
}
:deep(.assistant-thread-chat .agent-final > .msg-block--agent > .atext strong),
:deep(.assistant-thread-chat .turn.agent > .msg-block--agent > .atext strong) {
  font-weight: 700;
}
:deep(.assistant-thread-chat .agent-final > .msg-block--agent > .atext > :first-child),
:deep(.assistant-thread-chat .turn.agent > .msg-block--agent > .atext > :first-child) {
  margin-top: 0;
}
:deep(.assistant-thread-chat .agent-final > .msg-block--agent > .atext > :last-child),
:deep(.assistant-thread-chat .turn.agent > .msg-block--agent > .atext > :last-child) {
  margin-bottom: 0;
}
:global([data-theme="dark"] .assistant-thread-chat .agent-final > .msg-block--agent > .atext),
:global([data-theme="dark"] .assistant-thread-chat .turn.agent > .msg-block--agent > .atext) {
  background: #2a2a2a;
  box-shadow: none;
}
:global([data-theme="dark"] .assistant-thread-chat .msg-block--user .ububble) {
  background: #1d74d5;
  color: #ffffff;
  box-shadow: none;
}
</style>
