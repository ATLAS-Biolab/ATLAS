<template>
  <div class="bench">
    <!-- ============ panes ============ -->
    <div
      ref="panesRef"
      class="panes"
      :class="{ narrow: isNarrow, 'center-animating': centerAnimating }"
      :style="panesStyle"
    >
      <!-- ============ configbar ============ -->
      <header class="configbar">
        <RouterLink class="cb-back" to="/projects" :title="t('chat.bench.backToProjects')">
          <AtlasIcon name="i-chevron-r" class="flip" />
        </RouterLink>

        <!-- session selector -->
        <button
          ref="sessionTriggerRef"
          type="button"
          class="selpill"
          :class="{ open: sessionMenuOpen }"
          :title="currentSessionLabel"
          :disabled="sessionsLoading && !sessions.length"
          @pointerdown.stop
          @click.stop="toggleSessionMenu"
        >
          <span class="sess-label">{{ currentSessionLabel }}</span>
          <AtlasIcon name="i-chevron" class="ico" size="sm" />
        </button>
        <button
          v-if="canCreateSession"
          type="button"
          class="new-sess-btn"
          :title="t('chat.bench.newSession')"
          :disabled="sessionsCreating"
          @click="$emit('create-session')"
        >
          <AtlasIcon name="i-chat-plus" size="sm" />
          <span>{{ t("chat.bench.newSession") }}</span>
        </button>
        <ForkSourceButton
          :origin="forkOrigin"
          :unavailable="forkSourceUnavailable"
          @open="$emit('open-fork-source')"
        />
      </header>

      <nav v-if="isNarrow" class="mobile-seg">
        <AtlasPillSwitch class="atlas-pill-switch--fill" :count="mobilePaneCount" :index="mobilePaneIndex">
          <button type="button" :class="{ active: mobilePane === 'left' }" @click="mobilePane = 'left'">
            {{ t("chat.bench.paneWorkspace") }}
          </button>
          <button
            v-if="centerVisible"
            type="button"
            :class="{ active: mobilePane === 'center' }"
            @click="mobilePane = 'center'"
          >
            {{ t("chat.bench.panePreview") }}
          </button>
          <button type="button" :class="{ active: mobilePane === 'chat' }" @click="mobilePane = 'chat'">
            {{ t("chat.title") }}
          </button>
        </AtlasPillSwitch>
      </nav>

      <!-- LEFT -->
      <section
        v-show="!isNarrow || mobilePane === 'left'"
        ref="leftPaneRef"
        class="pane left"
        :style="leftPaneStyle"
      >
        <button
          v-if="!isNarrow"
          type="button"
          class="split-resize split-resize--col split-resize--right"
          :class="{ 'is-active': activeResize === 'left' }"
          role="separator"
          aria-orientation="vertical"
          :aria-label="t('chat.shell.resizeLeftRail')"
          @pointerdown="startResize('left', $event)"
        />
        <div class="left-top">
          <div class="pane-head">
            <div class="pane-title">
              <AtlasIcon name="i-drive" size="sm" />
              <span>{{ t("chat.bench.workspace") }}</span>
              <button
                type="button"
                class="pane-help"
                :aria-label="t('chat.bench.workspaceHelpLabel')"
                aria-describedby="workspace-module-help"
              >
                <AtlasIcon name="i-help" size="sm" />
              </button>
              <div id="workspace-module-help" class="pane-help-pop" role="tooltip">
                <p>
                  <strong>{{ t("files.projectWorkspace") }}</strong>
                  {{ t("chat.bench.workspaceHelpMine") }}
                </p>
                <p>
                  <strong>{{ t("files.sharedArea") }}</strong>
                  {{ t("chat.bench.workspaceHelpShared") }}
                </p>
                <p>
                  <strong>{{ t("files.personalData") }}</strong>
                  {{ t("chat.bench.workspaceHelpData") }}
                </p>
              </div>
            </div>
            <span class="pane-head-spacer" />
            <WorkspaceUploadSplitButton
              v-if="!workspaceReadOnly && filePanelRef?.canUploadFiles"
              :disabled="Boolean(filePanelRef?.uploading)"
              @upload="filePanelRef?.openUploadPicker()"
              @create-folder="filePanelRef?.createFolder()"
            />
          </div>
          <div class="wstree">
            <div class="wstree-scroll">
              <FilePanel
                ref="filePanelRef"
                :reveal-path="revealPath"
                :browse-path="browsePath"
                :browse-key="browseKey"
                :refresh-key="fileTreeRefreshKey"
                :preview-path="previewPath"
                :project-id="selectedProjectId"
                :session-id="selectedProjectId || sessionBootstrapping ? null : chatId"
                :scope-key="fileScopeKey"
                :hide-upload="workspaceReadOnly"
                @select-file="onSelectFile"
                @moved="(from, to) => emit('moved', from, to)"
              />
            </div>
          </div>
        </div>

        <button
          v-if="!isNarrow"
          type="button"
          class="split-resize split-resize--row"
          :class="{ 'is-active': activeResize === 'left-split' }"
          role="separator"
          aria-orientation="horizontal"
          :aria-label="
            t('chat.shell.resizePanels', {
              first: t('chat.bench.workspace'),
              second: t('panels.compute.title'),
            })
          "
          @pointerdown="startLeftSplitResize($event)"
        />

        <div class="left-bot">
          <div class="pane-head">
            <div class="pane-title">
              <AtlasIcon name="i-cpu" size="sm" />
              <span>{{ t("panels.compute.title") }}</span>
              <button
                type="button"
                class="pane-help"
                :aria-label="t('panels.compute.helpLabel')"
                aria-describedby="compute-module-help"
              >
                <AtlasIcon name="i-help" size="sm" />
              </button>
              <div id="compute-module-help" class="pane-help-pop" role="tooltip">
                <p>
                  <strong>{{ t("panels.compute.tabHpc") }}</strong>
                  {{ t("panels.compute.helpHpc") }}
                </p>
                <p>
                  <strong>{{ t("panels.compute.tabBackground") }}</strong>
                  {{ t("panels.compute.helpBackground") }}
                </p>
              </div>
            </div>
          </div>
          <div class="hpc-body">
            <HpcStatusPanel
              :items="hpcJobs"
              :loading="hpcJobsLoading"
              :error="hpcJobsError"
              :session-id="chatId"
              :project-id="selectedProjectId"
              @open-file="(path) => $emit('open-artifact', path)"
              @refresh="$emit('refresh-hpc-jobs')"
            />
          </div>
        </div>
      </section>

      <!-- CENTER -->
      <section
        v-show="!isNarrow || (centerVisible && mobilePane === 'center')"
        class="pane center"
        :inert="!isNarrow && !gridCenterOpen"
        :aria-hidden="!isNarrow && !gridCenterOpen"
      >
        <slot name="center">
          <PreviewPane
            :preview-path="previewPath"
            :preview-content="previewContent"
            :loading="previewLoading"
            :error="previewError"
            :project-id="selectedProjectId"
            :session-id="selectedProjectId || sessionBootstrapping ? null : chatId"
            @open-artifact="(path) => $emit('open-artifact', path)"
            @close="$emit('close-preview')"
          />
        </slot>
      </section>

      <!-- 宽屏和窄屏共用这一列，避免跨过 960px 时拆掉聊天、把滚动打回顶部。 -->
      <div
        v-show="chatColumnShown"
        ref="chatColRef"
        class="chat-col"
        :class="{
          'chat-col--constrained': !isNarrow && !gridCenterOpen,
          'chat-col--flying': !isNarrow && (collapsingChat || expandingChat),
        }"
        :style="isNarrow ? undefined : chatFlyStyle"
      >
        <button
          v-if="!isNarrow && gridCenterOpen"
          type="button"
          class="split-resize split-resize--col split-resize--left"
          :class="{ 'is-active': activeResize === 'right' }"
          role="separator"
          aria-orientation="vertical"
          :aria-label="t('chat.bench.resizeChatRail')"
          @pointerdown="startResize('right', $event)"
        />
        <button
          v-if="!isNarrow && gridCenterOpen"
          type="button"
          class="chat-collapse-btn"
          :title="t('chat.bench.collapseChat')"
          @click="collapseChat"
        >
          <span class="chat-collapse-handle">
            <AtlasIcon name="i-chevron-r" size="sm" />
          </span>
        </button>
        <section class="pane right">
          <div class="pane-body pane-body--chat">
            <slot name="chat" />
          </div>
        </section>
        <div
          v-if="!isNarrow && (collapsingChat || expandingChat)"
          class="chat-collapse-veil"
          :class="{ 'is-expanding': expandingChat }"
          aria-hidden="true"
        >
          <AtlasIcon name="i-chat-dots" />
        </div>
      </div>
    </div>

    <Teleport to="body">
      <Transition name="chat-bubble" :css="!chatBubbleSkipEnter">
        <button
          v-if="showChatBubble"
          type="button"
          class="chat-bubble-btn"
          :class="{ 'is-hinting': chatBubbleHint }"
          :aria-label="t('chat.bench.expandChat')"
          @click="expandChat"
        >
          <span class="chat-bubble-btn__inner">
            <AtlasIcon name="i-chat-dots" size="lg" class="chat-bubble-ic" />
          </span>
          <span class="chat-bubble-tip">{{ t("chat.bench.expandChatHint") }}</span>
        </button>
      </Transition>
    </Teleport>

    <!-- ============ floating: session menu ============ -->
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
          @update:modelValue="$emit('search-sessions', $event)"
        />
        <p v-if="sessionsError" class="menu-error">{{ sessionsError }}</p>
        <p v-else-if="sessionsLoading" class="menu-muted">{{ t("common.loading") }}</p>
        <div v-else ref="sessionMenuScrollRef" class="menu-scroll" @scroll="onSessionScroll">
          <p v-if="!sessions.length" class="menu-muted">{{ t("chat.bench.noSessions") }}</p>
          <SessionRecencyList v-else :sessions="sessions" v-slot="{ session }">
            <button
              type="button"
              class="sess-item"
              :class="{ active: session.id === chatId }"
              @click="chooseSession(session.id)"
            >
              <SessionStatusMark
                :session-id="session.id"
                :running="runtime.isRunning(session.id)"
                :current="session.id === chatId"
                :activity="session.activity"
                :run-id="session.activity_run_id"
                :unseen="session.activity_unseen"
                :settled="runtime.settled[session.id]"
                :settled-run-id="runtime.settledRunId[session.id]"
              />
              <span class="si-main">
                <span class="si-copy">
                  <span class="si-label" :title="labelFor(session)">{{ labelFor(session) }}</span>
                  <span v-if="session.updated_at" class="si-time">{{ formatSessionUpdated(session.updated_at) }}</span>
                </span>
                <SessionRowMenu
                  :session="session"
                  :label="labelFor(session)"
                  trigger-class="si-del"
                  @share="shareListedSession(session)"
                  @delete="openDeleteSession(session)"
                />
              </span>
            </button>
          </SessionRecencyList>
          <button
            v-if="sessionsHasMore"
            type="button"
            class="menu-more"
            :disabled="sessionsLoadingMore"
            @click="$emit('load-more-sessions', sessionSearch)"
          >
            {{ sessionsLoadingMore ? t("common.loading") : t("chat.shell.loadMore") }}
          </button>
        </div>
      </div>
    </Teleport>

    <AtlasAlertDialog
      :open="deleteSessionOpen"
      :title="t('chat.shell.deleteSession')"
      status="danger"
      confirm-variant="danger"
      :confirm-label="t('chat.shell.deleteSessionDialog.confirm')"
      :cancel-label="t('common.cancel')"
      :busy="deletingSession"
      dismissible
      @cancel="cancelDeleteSession"
      @confirm="confirmDeleteSession"
    >
      <p>{{ t("chat.shell.deleteSessionDialog.description", { label: deleteSessionLabel }) }}</p>
      <p>{{ t("chat.shell.deleteSessionDialog.warning") }}</p>
    </AtlasAlertDialog>
  </div>
</template>


<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch, type CSSProperties } from "vue";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import ForkSourceButton from "@/components/ForkSourceButton.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import FilePanel from "@/components/FilePanel.vue";
import WorkspaceUploadSplitButton from "@/components/WorkspaceUploadSplitButton.vue";
import PreviewPane from "@/panels/PreviewPane.vue";
import type { HpcJobItem } from "@/composables/useHpcJobs";
import HpcStatusPanel from "@/panels/HpcStatusPanel.vue";
import { formatSessionUpdated } from "@/lib/formatTime";
import { scrollActiveSessionIntoView } from "@/lib/scrollActiveSessionIntoView";
import { isNearListBottom, maybeFillSessionList } from "@/lib/sessionListScroll";
import SessionStatusMark from "@/components/SessionStatusMark.vue";
import SessionRecencyList from "@/components/SessionRecencyList.vue";
import SessionRowMenu from "@/components/SessionRowMenu.vue";
import type { ProjectItem } from "@/types/project";
import type { ChatSessionItem, SessionForkOrigin } from "@/types/session";
import { useRuntimeStore } from "@/stores/runtime";
import { useBenchLayout } from "./useBenchLayout";

const runtime = useRuntimeStore();

const props = defineProps<{
  username?: string;
  chatId: string | null;
  previewPath: string | null;
  previewContent: string;
  revealPath: string | null;
  browsePath?: string | null;
  browseKey?: number;
  fileTreeRefreshKey?: number;
  previewLoading: boolean;
  previewError: string;
  /** When false, hide the center preview pane so chat fills that column. */
  centerOpen?: boolean;
  sessions: ChatSessionItem[];
  sessionsLoading: boolean;
  sessionsLoadingMore: boolean;
  sessionsHasMore: boolean;
  sessionsCreating: boolean;
  sessionsError: string;
  labelFor: (session: ChatSessionItem) => string;
  projects: ProjectItem[];
  selectedProjectId: string | null;
  sessionBootstrapping?: boolean;
  projectsLoading: boolean;
  projectsLoadingMore: boolean;
  projectsHasMore: boolean;
  projectsError: string;
  creatingProject?: boolean;
  hpcJobs: HpcJobItem[];
  hpcJobsLoading: boolean;
  hpcJobsError: string;
  workspaceReadOnly?: boolean;
  canCreateSession?: boolean;
  forkOrigin?: SessionForkOrigin | null;
  forkSourceUnavailable?: boolean;
}>();

const emit = defineEmits<{
  logout: [];
  "select-session": [sessionId: string];
  "delete-session": [sessionId: string];
  "create-session": [];
  "open-fork-source": [];
  "search-sessions": [query: string];
  "sync-sessions": [];
  "load-more-sessions": [query: string];
  "select-file": [path: string];
  moved: [from: string, to: string];
  "open-artifact": [path: string];
  "refresh-hpc-jobs": [];
  "close-preview": [];
  "share-session": [payload: { id: string; title: string; projectId: string | null }];
}>();

interface FloatingPosition {
  top: number;
  left: number;
  width: number;
  maxHeight: number;
}

const sessionSearch = ref("");
const sessionMenuOpen = ref(false);
const deleteSessionOpen = ref(false);
const deletingSession = ref(false);
const pendingDeleteSession = ref<ChatSessionItem | null>(null);

const sessionTriggerRef = ref<HTMLElement | null>(null);
const filePanelRef = ref<InstanceType<typeof FilePanel> | null>(null);
const panesRef = ref<HTMLElement | null>(null);
const leftPaneRef = ref<HTMLElement | null>(null);
const chatColRef = ref<HTMLElement | null>(null);
const sessionMenuScrollRef = ref<HTMLElement | null>(null);
const sessionMenuPosition = ref<FloatingPosition>({ top: 0, left: 0, width: 320, maxHeight: 420 });

const centerVisible = computed(() =>
  props.centerOpen !== undefined ? Boolean(props.centerOpen) : Boolean(props.previewPath),
);

const {
  isNarrow,
  mobilePane,
  mobilePaneCount,
  mobilePaneIndex,
  gridCenterOpen,
  centerAnimating,
  activeResize,
  leftPaneStyle,
  panesStyle,
  collapsingChat,
  expandingChat,
  chatFlyStyle,
  chatBubbleSkipEnter,
  chatBubbleHint,
  showChatBubble,
  chatColumnShown,
  collapseChat,
  expandChat,
  startResize,
  startLeftSplitResize,
  showCenterPane,
  showChatPane,
} = useBenchLayout({
  centerVisible,
  selectedProjectId: computed(() => props.selectedProjectId),
  panesRef,
  leftPaneRef,
  chatColRef,
});

const deleteSessionLabel = computed(() =>
  pendingDeleteSession.value ? props.labelFor(pendingDeleteSession.value) : "",
);

const currentSessionLabel = computed(() => {
  if (props.sessionsLoading && !props.sessions.length) return t("common.loading");
  const current = props.sessions.find((s) => s.id === props.chatId);
  if (current) return props.labelFor(current);
  return props.chatId ? t("chat.bench.currentSession") : t("chat.bench.newSession");
});

const fileScopeKey = computed(() =>
  props.selectedProjectId ? `project:${props.selectedProjectId}` : `session:${props.chatId || ""}`,
);

function menuStyle(pos: FloatingPosition): CSSProperties {
  return {
    top: `${pos.top}px`,
    left: `${pos.left}px`,
    width: `${pos.width}px`,
    maxHeight: `${pos.maxHeight}px`,
  };
}

const sessionMenuStyle = computed<CSSProperties>(() => menuStyle(sessionMenuPosition.value));

function floatingPosition(
  rect: DOMRect,
  options: { width: number; desiredHeight: number; align?: "left" | "right" },
): FloatingPosition {
  const margin = 8;
  const gap = 6;
  const width = Math.min(options.width, window.innerWidth - margin * 2);
  const rawLeft = options.align === "right" ? rect.right - width : rect.left;
  const left = Math.min(Math.max(margin, rawLeft), window.innerWidth - width - margin);
  const spaceBelow = Math.max(0, window.innerHeight - rect.bottom - gap - margin);
  const maxHeight = Math.max(160, Math.min(options.desiredHeight, spaceBelow));
  return { top: rect.bottom + gap, left, width, maxHeight };
}

// —— session menu ——
async function revealActiveSessionInMenu() {
  await nextTick();
  scrollActiveSessionIntoView(sessionMenuScrollRef.value);
}

async function toggleSessionMenu() {
  sessionMenuOpen.value = !sessionMenuOpen.value;
  if (sessionMenuOpen.value) {
    await nextTick();
    updateSessionMenuPosition();
    addFloatingMenuListeners();
    emit("sync-sessions");
    void revealActiveSessionInMenu();
    void fillSessionListIfNeeded();
  } else {
    removeFloatingMenuListeners();
  }
}

watch(
  () => props.chatId,
  () => {
    if (sessionMenuOpen.value) void revealActiveSessionInMenu();
  },
);

watch(
  () => [props.sessions.length, props.sessionsHasMore, props.sessionsLoadingMore],
  () => {
    if (sessionMenuOpen.value) void fillSessionListIfNeeded();
  },
);

function updateSessionMenuPosition() {
  const trigger = sessionTriggerRef.value;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  sessionMenuPosition.value = floatingPosition(rect, {
    width: 320,
    desiredHeight: 460,
    align: "left",
  });
}

function chooseSession(sessionId: string) {
  emit("select-session", sessionId);
  sessionMenuOpen.value = false;
  removeFloatingMenuListeners();
}

function onSelectFile(path: string) {
  emit("select-file", path);
  if (isNarrow.value) mobilePane.value = "center";
}

function showFilesTab() {
  const exposed = filePanelRef.value as { $el?: HTMLElement } | null;
  exposed?.$el?.scrollIntoView?.({ block: "nearest" });
}

defineExpose({ showFilesTab, showCenterPane, showChatPane });

// —— delete session ——
function shareListedSession(session: ChatSessionItem) {
  closeFloatingMenus();
  emit("share-session", {
    id: session.id,
    title: props.labelFor(session),
    projectId: session.project_id,
  });
}

function openDeleteSession(session: ChatSessionItem) {
  closeFloatingMenus();
  pendingDeleteSession.value = session;
  deleteSessionOpen.value = true;
}

function cancelDeleteSession() {
  deleteSessionOpen.value = false;
  pendingDeleteSession.value = null;
  deletingSession.value = false;
}

function confirmDeleteSession() {
  const target = pendingDeleteSession.value;
  if (!target || deletingSession.value) return;
  emit("delete-session", target.id);
  deleteSessionOpen.value = false;
  pendingDeleteSession.value = null;
}

// —— floating menu lifecycle ——
function updateFloatingMenus() {
  if (sessionMenuOpen.value) updateSessionMenuPosition();
}

function closeFloatingMenus() {
  sessionMenuOpen.value = false;
  removeFloatingMenuListeners();
}

function addFloatingMenuListeners() {
  window.addEventListener("resize", updateFloatingMenus);
  window.addEventListener("scroll", updateFloatingMenus, true);
  window.addEventListener("pointerdown", closeFloatingMenus);
}

function removeFloatingMenuListeners() {
  window.removeEventListener("resize", updateFloatingMenus);
  window.removeEventListener("scroll", updateFloatingMenus, true);
  window.removeEventListener("pointerdown", closeFloatingMenus);
}

function onSessionScroll(event: Event) {
  if (isNearListBottom(event.target)) emit("load-more-sessions", sessionSearch.value);
}

async function fillSessionListIfNeeded() {
  await nextTick();
  maybeFillSessionList(sessionMenuScrollRef.value, {
    hasMore: props.sessionsHasMore,
    loadingMore: props.sessionsLoadingMore,
    loadMore: () => emit("load-more-sessions", sessionSearch.value),
  });
}

onUnmounted(() => {
  removeFloatingMenuListeners();
});
</script>

<style scoped src="./projectWorkspaceShell.css"></style>
