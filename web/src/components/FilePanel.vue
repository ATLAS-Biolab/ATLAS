<template>
  <aside class="panel file-panel">
    <header class="panel-head">
      <span class="panel-title">{{ t("chat.shell.panelFiles") }}</span>
      <div v-if="canUploadFiles" class="file-actions">
        <WorkspaceUploadSplitButton
          variant="compact"
          :label="t('common.upload')"
          :disabled="uploading"
          @upload="openUploadPicker"
          @create-folder="createFolder"
        />
      </div>
    </header>
    <input ref="fileInput" class="upload-input" type="file" multiple @change="onFilesSelected" />

    <AtlasPillSwitch
      v-if="rootOptions.length > 1"
      class="root-switch atlas-pill-switch--fill"
      :count="rootOptions.length"
      :index="rootOptions.findIndex((option) => option.root === activeRoot)"
    >
      <button
        v-for="option in rootOptions"
        :key="option.root"
        type="button"
        role="tab"
        :class="{ active: activeRoot === option.root }"
        :aria-selected="activeRoot === option.root"
        @click="switchRoot(option.root)"
      >
        {{ option.label }}
      </button>
    </AtlasPillSwitch>

    <nav v-if="showBreadcrumb" class="breadcrumb-bar" :aria-label="t('files.breadcrumb')">
      <template v-for="(crumb, index) in breadcrumbs" :key="crumb.path">
        <span v-if="index > 0" class="breadcrumb-sep" aria-hidden="true">/</span>
        <button
          type="button"
          class="breadcrumb-item"
          :class="{
            active: index === breadcrumbs.length - 1,
            'drop-target': dropTargetPath === crumb.path,
          }"
          :title="crumb.name"
          @click="navigateToDir(crumb.path)"
          @dragover="onCrumbDragOver($event, crumb.path)"
          @drop.stop="onCrumbDrop($event, crumb.path)"
        >
          <span class="breadcrumb-name">{{ crumb.name }}</span>
        </button>
      </template>
    </nav>

    <div
      class="list"
      :class="{ 'drag-over': isDragOver, 'is-loading': dirLoading }"
      :aria-busy="dirLoading"
      @dragenter.prevent="onDragEnter"
      @dragover.prevent="onDragOver"
      @dragleave.prevent="onDragLeave"
      @drop.prevent="onDrop"
      @scroll="menuPath = ''"
    >
      <div v-if="dirLoading" class="list-mask">
        <span class="list-spinner" aria-hidden="true" />
      </div>
      <div
        v-for="node in dirLoading ? [] : flatTree"
        :key="node.path"
        role="button"
        tabindex="0"
        class="tree-row"
        :draggable="canUpload"
        :class="[
          node.is_dir ? 'dir' : 'file',
          {
            active: !node.is_dir && node.path === selectedPath,
            revealed: Boolean(revealTarget) && node.path === revealTarget && node.path !== selectedPath,
            'is-dragging': draggingPath === node.path,
            'drop-target': dropTargetPath === node.path,
            'menu-open': menuPath === node.path,
          },
        ]"
        @click="onRowClick(node)"
        @keydown.enter="onRowClick(node)"
        @dragstart="onRowDragStart($event, node)"
        @dragend="onRowDragEnd"
        @dragover="onRowDragOver($event, node)"
        @dragleave="onRowDragLeave($event, node)"
        @drop.stop="onRowDrop($event, node)"
      >
        <!-- 详情挂在文件名上。操作菜单打开时整列都不再弹出，避免两层浮层叠住菜单。 -->
        <AtlasPopover
          trigger="hover"
          side="bottom"
          align="start"
          passive
          shrink
          :gap="6"
          :open-delay="220"
          :close-delay="0"
          :max-width="240"
          :disabled="menuPath !== '' || draggingPath === node.path || !rowHasMeta(node)"
        >
          <template #trigger>
            <span class="row-preview-hit">
              <span v-if="node.is_dir" class="item-ic ft-folder">
                <AtlasIcon name="i-folder" size="sm" />
              </span>
              <FileTypeGlyph v-else :filename="node.name" />
              <span class="item-label" :title="rowHasMeta(node) ? undefined : node.name">{{ node.name }}</span>
            </span>
          </template>
          <div class="row-meta">
            <p class="row-meta-name">{{ node.name }}</p>
            <p v-for="line in rowMetaLines(node)" :key="line.label" class="row-meta-line">
              <span>{{ line.label }}</span>
              <span :title="line.title">{{ line.value }}</span>
            </p>
          </div>
        </AtlasPopover>
        <span class="row-slot">
          <AtlasIcon v-if="node.is_dir" name="i-chevron-r" class="row-enter" size="sm" />
          <button
            v-if="rowMenuActions(node).length"
            type="button"
            class="row-menu-btn"
            :class="{ active: menuPath === node.path }"
            :disabled="deletingPath === node.path"
            :aria-label="t('files.rowMenu')"
            :title="deletingPath === node.path ? t('files.deleting') : t('files.rowMenu')"
            aria-haspopup="menu"
            :aria-expanded="menuPath === node.path"
            @click.stop="toggleRowMenu($event, node)"
            @keydown.enter.stop
            @keydown.esc.prevent="closeRowMenu"
          >
            <span v-if="deletingPath === node.path" class="row-spinner" aria-hidden="true" />
            <AtlasIcon v-else name="i-dots" size="sm" />
          </button>
        </span>
      </div>

      <PanelEmptyState
        v-if="!dirLoading && !flatTree.length && !uploading"
        icon="i-folder"
        :title="emptyTitle"
      />
      <p v-if="isDragOver && canUploadFiles" class="drop-hint">{{ t("files.dropHint") }}</p>
    </div>

    <Teleport to="body">
      <div
        v-if="menuNode"
        ref="menuEl"
        class="file-row-menu"
        :style="menuStyle"
        @pointerdown.stop
      >
        <AtlasMenu :items="menuItems" @select="onMenuSelect" />
      </div>
    </Teleport>

    <SharedFileDialog
      :open="sharedDialog.open"
      :mode="sharedDialog.mode"
      :project-id="projectId ?? null"
      :path="sharedDialog.path"
      :folder="sharedDialog.folder"
      @close="sharedDialog.open = false"
      @done="onSharedChanged"
    />

    <AtlasAlertDialog
      :open="deleteConfirm.open"
      :title="deleteConfirm.isDir ? t('files.deleteFolderTitle') : t('files.deleteTitle')"
      status="danger"
      confirm-variant="danger"
      :confirm-label="t('common.delete')"
      :cancel-label="t('common.cancel')"
      :busy="Boolean(deletingPath)"
      dismissible
      @cancel="deleteConfirm.open = false"
      @confirm="confirmDelete"
    >
      <p>
        {{
          deleteConfirm.isDir
            ? t("files.deleteFolderHint", { name: deleteConfirm.name })
            : t("files.deleteHint", { name: deleteConfirm.name })
        }}
      </p>
    </AtlasAlertDialog>

    <BaseDialog
      :open="promptOpen"
      :title="promptTitle"
      :description="promptDescription"
      size="sm"
      @close="closePrompt"
    >
      <div class="prompt-body">
        <input
          ref="promptInput"
          v-model="promptValue"
          class="atlas-input prompt-input"
          type="text"
          :disabled="promptBusy"
          :aria-invalid="Boolean(promptError)"
          :placeholder="t('files.folderPlaceholder')"
          @input="promptSubmitError = ''"
          @keydown.enter="confirmPrompt"
          @keydown.esc="closePrompt"
        />
        <p v-if="promptError" class="prompt-error" role="alert">{{ promptError }}</p>
      </div>
      <template #footer>
        <div class="prompt-actions">
          <button
            type="button"
            class="atlas-btn atlas-btn-ghost"
            :disabled="promptBusy"
            @click="closePrompt"
          >
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-btn atlas-btn-primary"
            :disabled="!canSubmitPrompt"
            @click="confirmPrompt"
          >
            {{ t("common.confirm") }}
          </button>
        </div>
      </template>
    </BaseDialog>
    <BaseDialog
      :open="moveOpen"
      :title="t('files.move')"
      size="sm"
      @close="moveOpen = false"
    >
      <nav class="breadcrumb-bar move-crumbs" :aria-label="t('files.breadcrumb')">
        <template v-for="(crumb, index) in moveCrumbs" :key="crumb.path">
          <span v-if="index > 0" class="breadcrumb-sep" aria-hidden="true">/</span>
          <button
            type="button"
            class="breadcrumb-item"
            :class="{ active: index === moveCrumbs.length - 1 }"
            :title="crumb.name"
            @click="loadMoveDir(crumb.path)"
          >
            <span class="breadcrumb-name">{{ crumb.name }}</span>
          </button>
        </template>
      </nav>
      <div class="move-list">
        <p v-if="moveLoading" class="move-empty">{{ t("common.loading") }}</p>
        <p v-else-if="!moveFolders.length" class="move-empty">{{ t("files.moveEmpty") }}</p>
        <button
          v-for="folder in moveFolders"
          :key="folder.path"
          type="button"
          class="move-folder"
          @click="loadMoveDir(moveChildPath(folder.name))"
        >
          <span class="item-ic ft-folder">
            <AtlasIcon name="i-folder" size="sm" />
          </span>
          <span class="item-label">{{ folder.name }}</span>
          <AtlasIcon name="i-chevron-r" class="row-enter" size="sm" />
        </button>
      </div>
      <template #footer>
        <div class="prompt-actions">
          <button type="button" class="atlas-btn atlas-btn-ghost" @click="moveOpen = false">
            {{ t("common.cancel") }}
          </button>
          <button
            type="button"
            class="atlas-btn atlas-btn-primary"
            :disabled="moving || !canMoveInto(moveDest, moveSource)"
            @click="confirmMove"
          >
            {{ t("files.move") }}
          </button>
        </div>
      </template>
    </BaseDialog>
    <AtlasUploadTray
      :open="uploadTrayOpen"
      :items="uploadItems"
      :uploading="uploading"
      :cancelling="uploadCancelling"
      @cancel="cancelUpload"
      @retry="resumeUpload"
      @close="closeUploadTray"
    />
  </aside>
</template>


<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { apiFetch } from "@/api/client";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPopover from "@/components/common/AtlasPopover.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import AtlasUploadTray from "@/components/feedback/AtlasUploadTray.vue";
import { useToast } from "@/composables/useToast";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import PanelEmptyState from "@/components/PanelEmptyState.vue";
import SharedFileDialog from "@/components/SharedFileDialog.vue";
import WorkspaceUploadSplitButton from "@/components/WorkspaceUploadSplitButton.vue";
import { useProjectMembers } from "@/composables/useProjectMembers";
import {
  DATA_ROOT,
  isVisibleWorkspaceName,
  normalizeWorkspacePath,
  SHARED_ROOT,
  shouldFetchDirForReveal,
  staticDirEntries,
  virtualRootOf,
  WORKSPACE_ROOT,
  workspaceParentDir,
} from "@/composables/workspacePath";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { formatBytes } from "@/lib/formatNumber";
import { timeAgo } from "@/lib/formatTime";
import { publicName } from "@/lib/publicName";
import { useWorkspaceDownload } from "@/composables/useWorkspaceDownload";
import { useAuthStore } from "@/stores/auth";
import {
  useFilePanelMutations,
  type FileEntry as Entry,
  type FileTreeNode as TreeNode,
} from "./files/useFilePanelMutations";
import { useFilePanelUpload } from "./files/useFilePanelUpload";

const props = defineProps<{
  revealPath?: string | null;
  browsePath?: string | null;
  browseKey?: number;
  previewPath?: string | null;
  refreshKey?: number;
  projectId?: string | null;
  sessionId?: string | null;
  scopeKey?: string;
  hideUpload?: boolean;
  /** 门户云盘：只列 /data，不绑定项目或会话。 */
  userDisk?: boolean;
  /** 只过滤当前目录的文件名。 */
  nameQuery?: string;
  /** 只读静态清单（如快照产物）：不访问文件系统 API，下载交给调用方。 */
  staticFiles?: readonly string[] | null;
}>();

const emit = defineEmits<{
  "select-file": [path: string];
  "download-file": [path: string];
  "dir-change": [path: string];
  moved: [from: string, to: string];
}>();

const auth = useAuthStore();
const toast = useToast();
const isStatic = computed(() => Array.isArray(props.staticFiles));
const { downloading, downloadWorkspaceFile, downloadWorkspaceFolder } = useWorkspaceDownload();

/** Project mode has two roots: the member's own disk and the read-only project shared area. */
const activeRoot = ref<string>(props.userDisk ? DATA_ROOT : WORKSPACE_ROOT);
const hasSharedRoot = computed(() => Boolean(props.projectId));
const isSharedView = computed(() => activeRoot.value === SHARED_ROOT);
const isDataView = computed(() => activeRoot.value === DATA_ROOT);
const { sharedFiles, projectOwnerId, loadSharedFiles } = useProjectMembers();
const sharedByPath = computed(() => new Map(sharedFiles.value.map((item) => [item.path, item])));

const canPublish = computed(
  () =>
    hasSharedRoot.value &&
    activeRoot.value === WORKSPACE_ROOT &&
    !props.hideUpload &&
    !isStatic.value &&
    Boolean(auth.authSessionId),
);
const canCopyToWorkspace = computed(
  () =>
    hasSharedRoot.value &&
    isSharedView.value &&
    !props.hideUpload &&
    !isStatic.value &&
    Boolean(auth.authSessionId),
);

const sharedDialog = ref<{
  open: boolean;
  mode: "publish" | "delete" | "copy";
  path: string;
  folder: boolean;
}>({
  open: false,
  mode: "publish",
  path: "",
  folder: false,
});

/** 共享文件的当前所有者；无记录的存量文件归项目所有者。 */
function sharedOwnerId(path: string): string | null {
  return sharedByPath.value.get(path)?.owner.user_id ?? projectOwnerId.value;
}

function ownsShared(path: string): boolean {
  return Boolean(auth.userId) && sharedOwnerId(path) === auth.userId;
}

/** 文件所有者或项目所有者均可删除共享区文件。 */
function canDeleteShared(path: string): boolean {
  return ownsShared(path) || (Boolean(auth.userId) && projectOwnerId.value === auth.userId);
}

function ownerName(path: string): string {
  const entry = sharedByPath.value.get(path);
  if (!entry) return "";
  if (entry.owner.user_id === auth.userId) return t("files.ownedByMe");
  return publicName(entry.owner.nickname);
}

function openSharedDialog(mode: "publish" | "delete" | "copy", path: string, folder = false) {
  sharedDialog.value = { open: true, mode, path, folder };
}

async function refreshSharedMeta() {
  if (!props.projectId || !auth.authSessionId) return;
  try {
    await loadSharedFiles(props.projectId);
  } catch {
    // 元数据失败不影响浏览；只是不显示所有者。
  }
}

function onSharedChanged(targetPath: string) {
  dirCache.value.clear();
  if (sharedDialog.value.mode === "copy") {
    if (activeRoot.value === WORKSPACE_ROOT) void loadCurrentDir();
    toast.success(t("files.copiedToWorkspace", { path: displayWorkspacePath(targetPath) }));
    return;
  }
  void refreshSharedMeta();
  if (isSharedView.value) void loadCurrentDir();
  if (sharedDialog.value.mode === "delete") {
    toast.success(t("common.deleted"));
  } else {
    toast.success(t("files.publishedToShared", { path: displayWorkspacePath(targetPath) }));
  }
}

const rootOptions = computed(() => {
  if (props.userDisk) return [{ root: DATA_ROOT, label: t("files.personalData") }];
  const options = [
    {
      root: WORKSPACE_ROOT,
      label: hasSharedRoot.value ? t("files.projectWorkspace") : t("files.myWorkspace"),
    },
  ];
  if (hasSharedRoot.value) options.push({ root: SHARED_ROOT, label: t("files.sharedArea") });
  if (!isStatic.value) options.push({ root: DATA_ROOT, label: t("files.personalData") });
  return options;
});

const fileInput = ref<HTMLInputElement | null>(null);
const promptInput = ref<HTMLInputElement | null>(null);
const currentDir = ref<string>(props.userDisk ? DATA_ROOT : WORKSPACE_ROOT);
const currentEntries = ref<Entry[]>([]);
const dirLoading = ref(false);
const dirCache = ref(new Map<string, Entry[]>());

const emptyTitle = computed(() => {
  const needle = (props.nameQuery || "").trim().toLowerCase();
  if (needle && currentEntries.value.some((entry) => isVisibleWorkspaceName(entry.name))) {
    const matched = currentEntries.value.some(
      (entry) =>
        isVisibleWorkspaceName(entry.name) && entry.name.toLowerCase().includes(needle),
    );
    if (!matched) return t("files.noMatch");
  }
  if (currentDir.value !== activeRoot.value) return t("files.emptyFolder");
  if (isSharedView.value) return t("files.emptyShared");
  if (isDataView.value) return t("files.emptyPersonal");
  return t("files.emptyWorkspace");
});

const revealTarget = computed(() =>
  props.revealPath ? normalizeWorkspacePath(props.revealPath) : null,
);
const selectedPath = computed(() =>
  props.previewPath ? normalizeWorkspacePath(props.previewPath) : null,
);
const canUpload = computed(
  () =>
    !props.hideUpload &&
    !isStatic.value &&
    !isSharedView.value &&
    Boolean(auth.authSessionId && (props.projectId || props.sessionId || props.userDisk)),
);
/** 上传文件只进工作区。云盘和共享区不显示按钮，拖放也不接收。 */
const canUploadFiles = computed(
  () => canUpload.value && activeRoot.value === WORKSPACE_ROOT,
);

function jsonHeaders(method = "GET"): Record<string, string> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (auth.authSessionId) headers.Authorization = `Bearer ${auth.authSessionId}`;
  if (auth.csrfToken && method !== "GET") headers["X-CSRF-Token"] = auth.csrfToken;
  return headers;
}

function multipartHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  if (auth.authSessionId) headers.Authorization = `Bearer ${auth.authSessionId}`;
  if (auth.csrfToken) headers["X-CSRF-Token"] = auth.csrfToken;
  return headers;
}

function folderMark(node: TreeNode): string {
  if (!node.is_dir) return "";
  const parts: string[] = [];
  if (node.size_exceeds_limit) parts.push(t("files.folderOverSize"));
  else if (node.size != null) parts.push(formatBytes(node.size));
  if (node.file_count_exceeds_limit) parts.push(t("files.folderOverCount"));
  return parts.join(" ");
}

function folderMarkTitle(node: TreeNode): string {
  if (node.size_exceeds_limit || node.file_count_exceeds_limit) return folderMark(node);
  return node.size != null ? `${node.size} B` : "";
}

function rowMark(node: TreeNode): string {
  if (node.is_dir) return folderMark(node);
  return node.size != null ? formatBytes(node.size) : "";
}

function rowMarkTitle(node: TreeNode): string {
  if (node.is_dir) return folderMarkTitle(node);
  return node.size != null ? `${node.size} B` : "";
}

function rowMetaLines(node: TreeNode): Array<{ label: string; value: string; title?: string }> {
  const lines: Array<{ label: string; value: string; title?: string }> = [];
  const size = rowMark(node);
  if (size) {
    lines.push({ label: t("files.rowMetaSize"), value: size, title: rowMarkTitle(node) || undefined });
  }
  if (node.updated_at) {
    lines.push({ label: t("files.rowMetaTime"), value: timeAgo(node.updated_at) });
  }
  const owner = isSharedView.value && !node.is_dir ? ownerName(node.path) : "";
  if (owner) lines.push({ label: t("files.rowMetaOwner"), value: owner });
  return lines;
}

function rowHasMeta(node: TreeNode): boolean {
  return rowMetaLines(node).length > 0;
}

function rootLabel(root: string): string {
  if (root === SHARED_ROOT) return t("files.pathShared");
  if (root === DATA_ROOT) return t("files.personalData");
  return t("files.myWorkspace");
}

const breadcrumbs = computed(() => {
  const root = activeRoot.value;
  const segments = currentDir.value.slice(root.length).split("/").filter(Boolean);
  const result: Array<{ name: string; path: string }> = [
    { name: rootLabel(root), path: root },
  ];
  let current = root;
  for (const seg of segments) {
    current = `${current}/${seg}`;
    result.push({ name: seg, path: current });
  }
  return result;
});

const showBreadcrumb = computed(() => breadcrumbs.value.length > 1);

const flatTree = computed<TreeNode[]>(() => {
  const needle = (props.nameQuery || "").trim().toLowerCase();
  // API already returns newest-updated-first.
  return currentEntries.value
    .filter((entry) => isVisibleWorkspaceName(entry.name))
    .filter((entry) => !needle || entry.name.toLowerCase().includes(needle))
    .map((entry) => ({ ...entry, depth: 0, expanded: false, loading: false }));
});

function scopedListUrl(path: string): string {
  const params = new URLSearchParams({ path });
  if (props.projectId) {
    params.set("project_id", props.projectId);
  } else if (props.sessionId) {
    params.set("session_id", props.sessionId);
  }
  return `/api/filesystem/list?${params.toString()}`;
}

function hasListScope(): boolean {
  return Boolean(props.projectId || props.sessionId || props.userDisk);
}

async function fetchDir(path: string): Promise<Entry[]> {
  if (!hasListScope()) return [];
  const res = await apiFetch(scopedListUrl(path), {
    auth: false,
    headers: { Authorization: `Bearer ${auth.authSessionId}` },
  });
  if (!res.ok) return [];
  const data = await res.json();
  return (data.items || []) as Entry[];
}

let listingInFlight = false;
let listSeq = 0;

async function loadCurrentDir() {
  if (props.staticFiles) {
    listSeq += 1;
    dirLoading.value = false;
    listingInFlight = false;
    currentEntries.value = staticDirEntries(props.staticFiles, currentDir.value);
    return;
  }
  if (!auth.authSessionId || !hasListScope()) {
    listSeq += 1;
    dirLoading.value = false;
    listingInFlight = false;
    currentEntries.value = [];
    return;
  }
  const seq = ++listSeq;
  dirLoading.value = true;
  listingInFlight = true;
  currentEntries.value = [];
  try {
    const entries = await fetchDir(currentDir.value);
    if (seq !== listSeq) return;
    currentEntries.value = entries;
  } finally {
    if (seq === listSeq) {
      dirLoading.value = false;
      listingInFlight = false;
    }
  }
}

/** 进入当前目录下的这一行。用目录加名称，不依赖列表里可能不准的 path。 */
function childDirectoryPath(node: TreeNode): string {
  const base = currentDir.value.replace(/\/+$/, "") || activeRoot.value;
  return `${base}/${node.name}`;
}

function navigateToDir(path: string) {
  syncRootFor(path);
  currentDir.value = path;
  emit("dir-change", path);
  void loadCurrentDir();
}

/** Follow the root a path belongs to; `/shared` only exists inside a project. */
function syncRootFor(path: string) {
  const root = virtualRootOf(path);
  if (root === SHARED_ROOT && hasSharedRoot.value) {
    if (activeRoot.value !== SHARED_ROOT) void refreshSharedMeta();
    activeRoot.value = SHARED_ROOT;
  } else if (root === DATA_ROOT) activeRoot.value = DATA_ROOT;
  else if (root === WORKSPACE_ROOT) activeRoot.value = WORKSPACE_ROOT;
}

function switchRoot(root: string) {
  if (root === activeRoot.value) return;
  activeRoot.value = root;
  navigateToDir(root);
  if (root === SHARED_ROOT) void refreshSharedMeta();
}

function onRowClick(node: TreeNode) {
  if (node.is_dir) {
    navigateToDir(childDirectoryPath(node));
  } else {
    emit("select-file", node.path);
  }
}

const {
  draggingPath,
  dropTargetPath,
  moveOpen,
  moveSource,
  moveDest,
  moveCrumbs,
  moveFolders,
  moveLoading,
  moving,
  canMoveInto,
  moveChildPath,
  loadMoveDir,
  openMove,
  confirmMove,
  onRowDragStart,
  onRowDragEnd,
  onRowDragOver,
  onRowDragLeave,
  onRowDrop,
  onCrumbDragOver,
  onCrumbDrop,
  deletingPath,
  deleteConfirm,
  requestDelete,
  confirmDelete,
  promptOpen,
  promptTitle,
  promptDescription,
  promptValue,
  promptBusy,
  promptSubmitError,
  promptError,
  canSubmitPrompt,
  closePrompt,
  createFolder,
  confirmPrompt,
} = useFilePanelMutations({
  activeRoot,
  currentDir,
  currentEntries,
  dirCache,
  canUpload,
  promptInput,
  getProjectId: () => props.projectId,
  getSessionId: () => props.sessionId,
  rootLabel,
  fetchDir,
  loadCurrentDir,
  jsonHeaders,
  onMoved: (from, to) => emit("moved", from, to),
});

const {
  uploading,
  uploadCancelling,
  uploadItems,
  uploadTrayOpen,
  isDragOver,
  openUploadPicker,
  onFilesSelected,
  cancelUpload,
  resumeUpload,
  closeUploadTray,
  onDragEnter,
  onDragOver,
  onDragLeave,
  onDrop,
} = useFilePanelUpload({
  fileInput,
  canUploadFiles,
  currentDir,
  getProjectId: () => props.projectId,
  getSessionId: () => props.sessionId,
  isRowDragging: () => Boolean(draggingPath.value),
  onRowDragEnd,
  jsonHeaders,
  multipartHeaders,
  reloadCurrentDir: loadCurrentDir,
});

function onDownloadRow(node: TreeNode) {
  if (isStatic.value) {
    emit("download-file", node.path);
    return;
  }
  const scope = { projectId: props.projectId, sessionId: props.sessionId };
  if (node.is_dir) {
    void downloadWorkspaceFolder(node.path, scope);
  } else {
    void downloadWorkspaceFile(node.path, scope);
  }
}

type RowActionId = "download" | "move" | "delete" | "publish" | "copy";

const menuPath = ref("");
const menuEl = ref<HTMLElement | null>(null);
const menuAnchor = ref<HTMLElement | null>(null);
const menuPos = ref({ top: 0, right: 8, maxWidth: 320 });

const menuNode = computed(
  () => flatTree.value.find((node) => node.path === menuPath.value) ?? null,
);
const menuActions = computed(() => (menuNode.value ? rowMenuActions(menuNode.value) : []));
const menuItems = computed<AtlasMenuItem[]>(() =>
  menuActions.value.map((action) => ({
    id: action.id,
    icon: action.icon,
    label: action.label,
    danger: action.id === "delete",
    disabled: action.id === "download" && downloading.value,
  })),
);
const menuStyle = computed(() => ({
  top: `${menuPos.value.top}px`,
  right: `${menuPos.value.right}px`,
  maxWidth: `${menuPos.value.maxWidth}px`,
}));

function rowMenuActions(node: TreeNode): Array<{ id: RowActionId; icon: string; label: string }> {
  const actions: Array<{ id: RowActionId; icon: string; label: string }> = [];
  if (!isStatic.value || !node.is_dir) {
    actions.push({
      id: "download",
      icon: "i-download",
      label: node.is_dir ? t("files.downloadFolder") : t("common.download"),
    });
  }
  if (canUpload.value) {
    actions.push({ id: "move", icon: "i-arrow-ur", label: t("files.move") });
  }
  if (canCopyToWorkspace.value) {
    actions.push({
      id: "copy",
      icon: "i-copy",
      label: t("files.copyToWorkspaceMenu"),
    });
  }
  if (
    canUpload.value ||
    (!props.hideUpload && !isStatic.value && isSharedView.value && !node.is_dir && canDeleteShared(node.path))
  ) {
    actions.push({ id: "delete", icon: "i-trash", label: t("common.delete") });
  }
  if (canPublish.value) {
    actions.push({
      id: "publish",
      icon: "i-share-upload",
      label: t("files.publishMenu"),
    });
  }
  return actions;
}

function closeRowMenu() {
  menuPath.value = "";
}

function onDocPointerDown(event: PointerEvent) {
  const target = event.target;
  if (target instanceof Element && target.closest(".file-row-menu, .row-menu-btn")) return;
  closeRowMenu();
}

function estimateMenuHeight(node: TreeNode): number {
  return rowMenuActions(node).length * 38 + 14;
}

function menuCoordinates(rect: DOMRect, menuHeight: number) {
  const margin = 8;
  const gap = 6;
  const spaceBelow = window.innerHeight - rect.bottom - margin;
  const spaceAbove = rect.top - margin;
  let top = rect.bottom + gap;
  if (menuHeight + gap > spaceBelow && spaceAbove > spaceBelow) {
    top = Math.max(margin, rect.top - gap - menuHeight);
  }
  if (top + menuHeight > window.innerHeight - margin) {
    top = Math.max(margin, window.innerHeight - margin - menuHeight);
  }
  const right = Math.max(margin, window.innerWidth - rect.right);
  const maxWidth = Math.max(168, Math.min(320, window.innerWidth - right - margin));
  return { top, right, maxWidth };
}

function toggleRowMenu(event: MouseEvent, node: TreeNode) {
  if (deletingPath.value) return;
  if (menuPath.value === node.path) {
    closeRowMenu();
    return;
  }
  const anchor = event.currentTarget;
  if (!(anchor instanceof HTMLElement)) return;
  menuAnchor.value = anchor;
  menuPos.value = menuCoordinates(anchor.getBoundingClientRect(), estimateMenuHeight(node));
  menuPath.value = node.path;
}

function onMenuSelect(id: string) {
  if (!menuNode.value) return;
  runRowAction(id as RowActionId, menuNode.value);
}

function runRowAction(id: RowActionId, node: TreeNode) {
  closeRowMenu();
  if (id === "download") {
    onDownloadRow(node);
    return;
  }
  if (id === "move") {
    openMove(node);
    return;
  }
  if (id === "publish") {
    openSharedDialog("publish", node.path, node.is_dir);
    return;
  }
  if (id === "copy") {
    openSharedDialog("copy", node.path, node.is_dir);
    return;
  }
  if (isSharedView.value) {
    openSharedDialog("delete", node.path);
    return;
  }
  requestDelete(node);
}

function onMenuKey(event: KeyboardEvent) {
  if (event.key === "Escape") closeRowMenu();
}

function placeOpenMenu() {
  const anchor = menuAnchor.value;
  const el = menuEl.value;
  if (!anchor || !el) return;
  menuPos.value = menuCoordinates(anchor.getBoundingClientRect(), el.offsetHeight);
}

watch(menuPath, async (path) => {
  if (path) {
    document.addEventListener("pointerdown", onDocPointerDown);
    document.addEventListener("keydown", onMenuKey);
    await nextTick();
    placeOpenMenu();
    return;
  }
  document.removeEventListener("pointerdown", onDocPointerDown);
  document.removeEventListener("keydown", onMenuKey);
});

onUnmounted(() => {
  document.removeEventListener("pointerdown", onDocPointerDown);
  document.removeEventListener("keydown", onMenuKey);
});

/** Show the file's folder. Skip list when that folder is already on screen. */
async function revealInTree(path: string | null | undefined) {
  if (!path) return;
  const parent = workspaceParentDir(path, WORKSPACE_ROOT);
  if (virtualRootOf(parent) === SHARED_ROOT && !hasSharedRoot.value) return;
  syncRootFor(parent);
  if (
    !shouldFetchDirForReveal({
      parentDir: parent,
      currentDir: currentDir.value,
      hasEntries: currentEntries.value.length > 0,
      listingInFlight,
    })
  ) {
    return;
  }
  currentDir.value = parent;
  emit("dir-change", parent);
  await loadCurrentDir();
}

function browseInto(path: string | null | undefined) {
  if (!path) return;
  navigateToDir(normalizeWorkspacePath(path));
}

/** Reload current directory entries. */
async function refreshTree() {
  if (isSharedView.value) void refreshSharedMeta();
  await loadCurrentDir();
}

onMounted(() => void loadCurrentDir());

watch(
  () => [props.projectId, props.sessionId, props.scopeKey] as const,
  () => {
    dirCache.value.clear();
    const home = props.userDisk ? DATA_ROOT : WORKSPACE_ROOT;
    activeRoot.value = home;
    currentDir.value = home;
    emit("dir-change", home);
    sharedFiles.value = [];
    projectOwnerId.value = null;
    void loadCurrentDir();
  },
);

watch(
  () => props.staticFiles?.join("\n"),
  () => void loadCurrentDir(),
);

watch(() => props.revealPath, (v) => void revealInTree(v));

watch(
  () => [props.browsePath, props.browseKey] as const,
  ([path]) => void browseInto(path),
);

watch(() => props.refreshKey, () => void refreshTree());

watch(() => props.previewPath, (v) => void revealInTree(v));

defineExpose({
  openUploadPicker,
  createFolder,
  canUpload,
  canUploadFiles,
  uploading,
  currentDir,
  refreshTree,
});
</script>

<style scoped src="./files/filePanel.css"></style>
