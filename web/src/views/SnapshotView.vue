<template>
  <main v-if="loading || failure || !snapshot" class="snapshot-state">
    <p v-if="loading" class="snapshot-muted">{{ t("common.loading") }}</p>
    <section v-else class="snapshot-empty">
      <h2>{{ failureTitle }}</h2>
      <p>{{ failureBody }}</p>
      <RouterLink v-if="guest || failure === 'auth'" class="ws-btn" :to="guest?.login ?? loginFallback">
        {{ t("snapshots.guest.login") }}
      </RouterLink>
    </section>
  </main>

  <ChatWorkspaceLayout
    v-else
    :open="workspaceOpen"
    :expanded="previewExpanded"
    :preview-empty="!tabs.length"
    @update:expanded="previewExpanded = $event"
    @close="closeDrawer"
    @after-leave="onWorkspaceAfterLeave"
  >
    <template #bar>
      <h1 class="snapshot-title" :title="snapshotTitle">{{ snapshotTitle }}</h1>
      <span class="snapshot-meta">
        {{
          t("snapshots.sharedBy", {
            name: publicName(snapshot.creator.nickname),
            date: formatDateTime(snapshot.created_at),
          })
        }}
      </span>
      <span class="snapshot-badge">
        <AtlasIcon name="i-lock" size="sm" /> {{ t("snapshots.readOnlyBadge") }}
      </span>
      <div class="spacer" />
      <template v-if="guest">
        <RouterLink class="ws-btn ws-btn-solid" :to="guest.login">
          {{ t("snapshots.guest.login") }}
        </RouterLink>
        <RouterLink class="ws-btn" :to="guest.register">
          {{ t("snapshots.guest.register") }}
        </RouterLink>
      </template>
      <button
        v-if="filePaths.length"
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
      <ChatPanel
        class="assistant-chat"
        readonly
        hide-head
        message-nav-variant="rail"
        model-value=""
        :messages="displayMessages"
        :pending-permission="null"
        :attachment-url="attachmentUrl"
        @open-file="openLinkedFile"
        @open-artifact="openLinkedFile"
      />
    </template>

    <template #head>
      <AtlasPillSwitch class="ws-mode-switch" :count="1" :index="0" :label="t('chat.assistant.workspaceTabs')">
        <button type="button" class="active" role="tab" aria-selected="true">
          {{ t("snapshots.filesHeading", { count: filePaths.length }) }}
        </button>
      </AtlasPillSwitch>
    </template>

    <template #tree="{ inMenu, closeMenu }">
      <FilePanel
        hide-upload
        :static-files="filePaths"
        :preview-path="activePath"
        :reveal-path="activePath"
        @select-file="(path: string) => pickFile(path, inMenu ? closeMenu : null)"
        @download-file="download"
      />
    </template>

    <template #preview="{ treeCompact, fileMenuOpen, toggleFileMenu, expandTree }">
      <div class="ws-file-stage">
        <p v-if="notice" class="snapshot-notice">{{ notice }}</p>
        <FilePreviewStage
          :tabs="tabs"
          :active-path="activePath"
          :source="fileSource"
          @activate="activePath = $event"
          @close="closeTab"
          @close-all="closeAllTabs"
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
            <PreviewTextCopyButton
              :path="tab.path"
              :content="tab.content"
              button-class="icon-btn sm ghost"
            />
            <button
              type="button"
              class="icon-btn sm ghost"
              :title="t('common.download')"
              @click="download(tab.path)"
            >
              <AtlasIcon name="i-download" size="sm" />
            </button>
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
  </ChatWorkspaceLayout>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { apiFetch } from "@/api/client";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import FilePanel from "@/components/FilePanel.vue";
import ChatWorkspaceLayout from "@/components/layout/ChatWorkspaceLayout.vue";
import FilePreviewStage from "@/components/preview/FilePreviewStage.vue";
import PreviewTextCopyButton from "@/components/preview/PreviewTextCopyButton.vue";
import {
  SnapshotApiError,
  snapshotDisplayMessages,
  useSnapshots,
} from "@/composables/useSnapshots";
import { useWorkspaceDrawer } from "@/composables/useWorkspaceDrawer";
import { normalizeWorkspacePath, WORKSPACE_ROOT } from "@/composables/workspacePath";
import { t } from "@/i18n";
import { formatDateTime } from "@/lib/formatTime";
import { publicName } from "@/lib/publicName";
import { previewKindFromPath, usesTextPreview } from "@/lib/previewKind";
import {
  fileBasename,
  type PreviewFileSource,
  type WorkspacePreviewTab,
} from "@/lib/previewTabs";
import ChatPanel from "@/panels/ChatPanel.vue";
import { useAuthStore } from "@/stores/auth";
import type { SnapshotDetail, SnapshotGuestLinks, SnapshotRef } from "@/types/snapshot";
import type { DisplayMessage } from "@/types/message";

/** 视口够宽时打开快照就展开工作空间，窄屏由用户手动打开。 */
const AUTO_OPEN_MIN_WIDTH = 1100;

defineProps<{ guest?: SnapshotGuestLinks | null }>();

const route = useRoute();
const auth = useAuthStore();
const { loadSnapshot, resourceCache } = useSnapshots();
const {
  open: workspaceOpen,
  openDrawer: openWorkspace,
  closeDrawer,
  afterLeave,
} = useWorkspaceDrawer();

const loading = ref(true);
const failure = ref<"" | "revoked" | "missing" | "auth">("");
const snapshot = ref<SnapshotDetail | null>(null);
const previewExpanded = ref(false);
const tabs = ref<WorkspacePreviewTab[]>([]);
const activePath = ref<string | null>(null);
const notice = ref("");
let cache: ReturnType<typeof resourceCache> | null = null;
let loadSeq = 0;
let robotsMeta: HTMLMetaElement | null = null;

const loginFallback = computed(() => ({ path: "/login", query: { next: route.fullPath } }));
const failureTitle = computed(() => {
  if (failure.value === "revoked") return t("snapshots.revokedTitle");
  if (failure.value === "auth") return t("snapshots.authRequiredTitle");
  return t("snapshots.notFoundTitle");
});
const failureBody = computed(() => {
  if (failure.value === "revoked") return t("snapshots.revokedBody");
  if (failure.value === "auth") return t("snapshots.authRequiredBody");
  return t("snapshots.notFoundBody");
});

const snapshotRef = computed<SnapshotRef | null>(() => {
  const token = route.params.token;
  if (typeof token === "string" && token) return { kind: "token", token };
  const id = route.params.id;
  return typeof id === "string" && id ? { kind: "id", id } : null;
});

const snapshotTitle = computed(() => snapshot.value?.title || t("snapshots.untitled"));

/** 快照产物名是 /workspace 下的相对路径；树与预览统一用 /workspace 虚拟路径。 */
const filePaths = computed(() =>
  (snapshot.value?.files ?? []).map((file) => normalizeWorkspacePath(file.name)),
);

const displayMessages = computed<DisplayMessage[]>(() => {
  const current = snapshot.value;
  return current ? snapshotDisplayMessages(current.messages, `snapshot:${current.id}`) : [];
});

function fileIdFor(path: string): string | null {
  const normalized = normalizeWorkspacePath(path);
  if (!normalized.startsWith(`${WORKSPACE_ROOT}/`)) return null;
  const name = normalized.slice(WORKSPACE_ROOT.length + 1);
  return snapshot.value?.files.find((item) => item.name === name)?.id ?? null;
}

const fileSource: PreviewFileSource = {
  url: async (path) => {
    const id = fileIdFor(path);
    if (!cache || !id) throw new Error(t("snapshots.resourceFailed"));
    return cache.url("files", id);
  },
  text: async (path) => {
    const res = await apiFetch(await fileSource.url(path), { auth: false });
    return res.text();
  },
};

function attachmentUrl(assetId: string): Promise<string> {
  if (!cache) return Promise.reject(new Error(t("snapshots.resourceFailed")));
  return cache.url("attachments", assetId);
}

function patchTab(path: string, patch: Partial<WorkspacePreviewTab>) {
  tabs.value = tabs.value.map((tab) => (tab.path === path ? { ...tab, ...patch } : tab));
}

async function loadTabText(path: string) {
  if (!usesTextPreview(previewKindFromPath(path))) return;
  const seq = loadSeq;
  patchTab(path, { loading: true, error: "" });
  try {
    const content = await fileSource.text(path);
    if (seq !== loadSeq) return;
    patchTab(path, { content, loading: false });
  } catch {
    if (seq !== loadSeq) return;
    patchTab(path, { loading: false, error: t("snapshots.resourceFailed") });
  }
}

function openFile(path: string) {
  notice.value = "";
  openWorkspace();
  activePath.value = path;
  if (tabs.value.some((tab) => tab.path === path)) return;
  tabs.value = [...tabs.value, { path, content: "", loading: false, error: "" }];
  void loadTabText(path);
}

function pickFile(path: string, closeMenu: (() => void) | null) {
  openFile(path);
  closeMenu?.();
}

/** 对话里的文件链接只能打开随快照分享的产物。 */
function openLinkedFile(path: string) {
  const target = normalizeWorkspacePath(path);
  if (filePaths.value.includes(target)) {
    openFile(target);
    return;
  }
  if (filePaths.value.length) openWorkspace();
  notice.value = t("snapshots.fileNotShared", { name: fileBasename(target) });
}

function closeTab(path: string) {
  const index = tabs.value.findIndex((tab) => tab.path === path);
  tabs.value = tabs.value.filter((tab) => tab.path !== path);
  if (activePath.value === path) {
    activePath.value = tabs.value[Math.max(0, index - 1)]?.path ?? null;
  }
}

function closeAllTabs() {
  tabs.value = [];
  activePath.value = null;
}

function toggleWorkspace() {
  if (workspaceOpen.value) {
    closeDrawer();
    return;
  }
  const first = filePaths.value[0];
  if (!tabs.value.length && first) openFile(first);
  else openWorkspace();
}

function onWorkspaceAfterLeave() {
  afterLeave();
  previewExpanded.value = false;
  notice.value = "";
}

async function download(path: string) {
  const id = fileIdFor(path);
  if (!id) return;
  try {
    await cache?.download(id, path);
  } catch {
    // 快照已撤销时重新加载页面状态。
    await load();
  }
}

function reset() {
  cache?.release();
  cache = null;
  snapshot.value = null;
  tabs.value = [];
  activePath.value = null;
  previewExpanded.value = false;
  notice.value = "";
  closeDrawer();
}

async function load() {
  const seq = ++loadSeq;
  const target = snapshotRef.value;
  reset();
  failure.value = "";
  if (!target) {
    failure.value = "missing";
    loading.value = false;
    return;
  }
  loading.value = true;
  try {
    const detail = await loadSnapshot(target);
    if (seq !== loadSeq) return;
    cache = resourceCache(target);
    snapshot.value = detail;
    const first = filePaths.value[0];
    if (first && window.innerWidth >= AUTO_OPEN_MIN_WIDTH) openFile(first);
  } catch (exc) {
    if (seq !== loadSeq) return;
    if (exc instanceof SnapshotApiError && exc.status === 410) {
      failure.value = "revoked";
    } else if (exc instanceof SnapshotApiError && exc.status === 401) {
      if (target.kind === "token" && auth.authSessionId) {
        auth.clear();
      }
      failure.value = "auth";
    } else {
      failure.value = "missing";
    }
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

onMounted(() => {
  if (typeof document === "undefined") return;
  if (!document.head.querySelector('meta[name="robots"]')) {
    const meta = document.createElement("meta");
    meta.name = "robots";
    meta.content = "noindex, nofollow";
    document.head.appendChild(meta);
    robotsMeta = meta;
  }
});

watch(snapshotRef, () => void load(), { immediate: true });
onUnmounted(() => {
  loadSeq += 1;
  reset();
  robotsMeta?.remove();
  robotsMeta = null;
});
</script>

<style scoped>
.snapshot-title {
  margin: 0;
  min-width: 0;
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}

.snapshot-meta {
  flex: none;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}

.snapshot-badge {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--surface-2);
  color: var(--ink-2);
  font-size: 11.5px;
  font-weight: 560;
}

.ws-btn {
  flex: none;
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
  text-decoration: none;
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

.ws-btn-solid,
.ws-btn-solid:hover {
  border-color: var(--ink);
  background: var(--ink);
  color: var(--bg);
}

.ws-btn-solid:hover {
  opacity: 0.88;
}

.icon-btn {
  width: 34px;
  height: 34px;
  padding: 0;
  border-radius: 999px;
  display: grid;
  place-items: center;
  border: 1px solid var(--line-2);
  background: var(--bg);
  color: var(--ink-2);
  cursor: pointer;
}

.icon-btn:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.icon-btn.sm {
  width: 28px;
  height: 28px;
}

.icon-btn.ghost {
  border: 0;
  background: transparent;
}

.icon-btn.ghost:hover {
  background: var(--surface-2);
}

.snapshot-notice {
  flex: none;
  margin: 0;
  padding: 8px 14px;
  font-size: 12px;
  color: var(--muted);
  border-bottom: 1px solid var(--line);
}

.snapshot-state {
  display: flex;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--bg);
}

.snapshot-muted {
  margin: auto;
  color: var(--muted);
}

.snapshot-empty {
  margin: auto;
  padding: 3rem 1rem;
  display: grid;
  gap: 0.6rem;
  justify-items: center;
  text-align: center;
}

.snapshot-empty h2 {
  margin: 0;
  font-size: 16px;
}

.snapshot-empty p {
  margin: 0;
  color: var(--muted);
}

@container assistant-bar (max-width: 640px) {
  .snapshot-meta,
  .snapshot-badge {
    display: none;
  }
}
</style>
