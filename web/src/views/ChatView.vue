<template>
  <!-- Agent 工作台（bench）；项目/文件等在 AppShell 门户内 -->
  <ProjectWorkspaceShell
    ref="projectShellRef"
    :username="agent.auth.displayName"
    :chat-id="agent.chat.chatId"
    :preview-path="agent.previewPath.value"
    :preview-content="agent.previewContent.value"
    :reveal-path="agent.revealPath.value"
    :file-tree-refresh-key="agent.fileTreeRefreshKey.value"
    :preview-loading="agent.previewLoading.value"
    :preview-error="agent.previewError.value"
    :sessions="listedSessions"
    :sessions-loading="agent.sessions.loading.value"
    :sessions-loading-more="agent.sessions.loadingMore.value"
    :sessions-has-more="agent.sessions.hasMore.value"
    :sessions-creating="agent.sessionActionsLocked.value"
    :sessions-error="agent.sessions.error.value"
    :label-for="agent.sessions.labelFor"
    :projects="agent.projects.projects.value"
    :hpc-jobs="agent.hpcJobItems.value"
    :hpc-jobs-loading="agent.hpcJobsLoading.value"
    :hpc-jobs-error="agent.hpcJobsError.value"
    :selected-project-id="agent.projects.selectedProjectId.value"
    :session-bootstrapping="agent.sessionBootstrapping.value"
    :projects-loading="agent.projects.loading.value"
    :projects-loading-more="agent.projects.loadingMore.value"
    :projects-has-more="agent.projects.hasMore.value"
    :projects-error="agent.projects.error.value"
    :center-open="agent.hasCenterContent.value"
    :workspace-read-only="agent.workspaceReadOnly.value"
    :can-create-session="agent.canCreateSession.value"
    :fork-origin="agent.forkOrigin.value"
    :fork-source-unavailable="agent.forkSourceUnavailable.value"
    @close-preview="agent.closeCenterPreview"
    @logout="requestLogout"
    @select-session="agent.selectSession"
    @delete-session="agent.deleteSession"
    @create-session="agent.createSession"
    @search-sessions="agent.searchSessions"
    @sync-sessions="agent.syncSessionList"
    @load-more-sessions="agent.loadMoreSessions"
    @select-file="agent.handleWorkspaceFileSelect"
    @refresh-hpc-jobs="agent.refreshHpcJobs(agent.chat.chatId, { silent: true })"
    @moved="agent.relocatePreview"
    @open-artifact="agent.handleWorkspaceFileSelect"
    @open-fork-source="agent.openForkSource"
    @share-session="openSessionShare"
  >
    <template #center>
      <FilePreviewStage
        :tabs="agent.previewTabs.value"
        :active-path="agent.previewPath.value"
        :project-id="agent.fileScope.value.projectId"
        :session-id="agent.fileScope.value.sessionId"
        enable-workbench-tabs
        :readonly="agent.workspaceReadOnly.value"
        @activate="agent.activatePreviewTab"
        @close="agent.closePreviewTab"
        @close-all="agent.closeAllPreviewTabs"
        @open-artifact="agent.handleWorkspaceFileSelect"
      >
        <template #tools="{ tab }">
          <PreviewToolbarActions
            :path="tab.path"
            :content="tab.content"
            :project-id="agent.fileScope.value.projectId"
            :session-id="agent.fileScope.value.sessionId"
            button-class="preview-tool"
            :downloading="downloading"
            @download="downloadPreviewTab"
          />
        </template>
      </FilePreviewStage>
    </template>
    <template #chat>
      <SessionChatHost
        :session="agent"
        hide-head
        :overlay-open="snapshotOpen"
        @open-file="onOpenFromChat"
        @open-artifact="onOpenFromChat"
      >
        <template #overlay>
          <SnapshotSelectPanel
            v-if="snapshotOpen && shareTarget"
            :key="shareTarget.id"
            :session-id="shareTarget.id"
            :project-id="shareTarget.projectId"
            :session-title="shareTarget.title"
            @close="closeSessionShare"
          />
        </template>
      </SessionChatHost>
    </template>
  </ProjectWorkspaceShell>

  <LogoutConfirmDialog
    :open="logoutConfirmOpen"
    :busy="logoutBusy"
    @close="logoutConfirmOpen = false"
    @confirm="confirmLogout"
  />
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import LogoutConfirmDialog from "@/components/LogoutConfirmDialog.vue";
import SessionChatHost from "@/components/SessionChatHost.vue";
import SnapshotSelectPanel from "@/components/SnapshotSelectPanel.vue";
import FilePreviewStage from "@/components/preview/FilePreviewStage.vue";
import PreviewToolbarActions from "@/components/preview/PreviewToolbarActions.vue";
import ProjectWorkspaceShell from "@/shells/ProjectWorkspaceShell.vue";
import { useAgentSession } from "@/composables/useAgentSession";
import { useWorkspaceDownload } from "@/composables/useWorkspaceDownload";
import { getActiveWorkbenchTab, getWorkbenchTabFocusSum } from "@/extensions/registry";
import { fileBasename } from "@/lib/previewTabs";

const projectShellRef = ref<{
  showFilesTab?: () => void;
  showCenterPane?: () => void;
  showChatPane?: () => void;
} | null>(null);
const logoutConfirmOpen = ref(false);
const logoutBusy = ref(false);

const agent = useAgentSession({
  onFocusChat: () => projectShellRef.value?.showChatPane?.(),
  onFocusCenter: () => projectShellRef.value?.showCenterPane?.(),
});

function requestLogout() {
  logoutConfirmOpen.value = true;
}

async function confirmLogout() {
  if (logoutBusy.value) return;
  logoutBusy.value = true;
  try {
    await agent.logout();
    logoutConfirmOpen.value = false;
  } finally {
    logoutBusy.value = false;
  }
}

const listedSessions = computed(() =>
  agent.isArchivedLegacy.value
    ? agent.sessions.primarySessions.value
    : agent.sessions.visibleSessions.value,
);

const { downloading, downloadWorkspaceFile } = useWorkspaceDownload();

const snapshotOpen = ref(false);
const shareTarget = ref<{ id: string; title: string; projectId: string | null } | null>(null);

function openSessionShare(payload: { id: string; title: string; projectId: string | null }) {
  shareTarget.value = payload;
  snapshotOpen.value = true;
}

function closeSessionShare() {
  snapshotOpen.value = false;
  shareTarget.value = null;
}

function downloadPreviewTab(path: string) {
  void downloadWorkspaceFile(
    path,
    {
      projectId: agent.fileScope.value.projectId,
      sessionId: agent.fileScope.value.sessionId,
    },
    fileBasename(path),
  );
}

watch(
  () => getWorkbenchTabFocusSum(),
  (sum, prev) => {
    if (prev !== undefined && sum !== prev && getActiveWorkbenchTab()) {
      projectShellRef.value?.showCenterPane?.();
    }
  },
);

function onOpenFromChat(path: string | undefined) {
  const resolved = String(path || "").trim();
  if (!resolved) return;
  agent.handleWorkspaceFileSelect(resolved);
  projectShellRef.value?.showFilesTab?.();
}
</script>

<style scoped>
:global(html:has(.bench)),
:global(body:has(.bench)),
:global(#app:has(.bench)) {
  height: 100%;
  overflow: hidden;
}
</style>
