<template>
  <BaseDialog
    :open="open && isTransferMode"
    :title="dialogTitle"
    size="md"
    @close="$emit('close')"
  >
    <div class="sf-body">
      <label class="atlas-label">
        <span>{{ t("files.publishSource") }}</span>
        <code class="sf-path">{{ displayWorkspacePath(path) }}</code>
      </label>
      <label class="atlas-label">
        <span>{{ t(isCopyMode ? "files.copyTarget" : "files.publishTarget") }}</span>
        <span class="sf-target">
          <span class="sf-target-prefix">{{ targetRootLabel }}/</span>
          <input
            v-model="target"
            class="sf-target-input"
            type="text"
            :aria-label="t(isCopyMode ? 'files.copyTarget' : 'files.publishTarget')"
            @input="resetConflict"
            @keydown.enter="submit(false)"
          />
          <button
            type="button"
            class="sf-target-browse"
            :aria-label="t(isCopyMode ? 'files.copyPickFolder' : 'files.publishPickFolder')"
            :title="t(isCopyMode ? 'files.copyPickFolder' : 'files.publishPickFolder')"
            @click="pickerOpen = true"
          >
            <AtlasIcon name="i-folder" size="sm" />
          </button>
        </span>
      </label>
      <div
        v-if="!isCopyMode && publishPreview && (publishPreview.assets.length || publishPreview.warnings.length)"
        class="sf-preview"
      >
        <p v-if="publishPreview.assets.length" class="sf-preview-line">
          {{ t("files.publishPreviewAssets", { count: publishPreview.assets.length }) }}
        </p>
        <p v-if="publishPreview.warnings.length" class="sf-preview-warn">
          {{ t("files.publishPreviewWarnings", { count: publishPreview.warnings.length }) }}
        </p>
      </div>
    </div>
    <template #footer>
      <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="$emit('close')">
        {{ t("common.cancel") }}
      </button>
      <button
        v-if="isCopyMode"
        type="button"
        class="atlas-alert-btn atlas-alert-btn--primary"
        :disabled="busy || !destinationPath"
        @click="submit(false)"
      >
        {{ busy ? t("files.copyingToWorkspace") : t("files.copyToWorkspace") }}
      </button>
      <button
        v-else
        type="button"
        class="atlas-alert-btn atlas-alert-btn--primary"
        :disabled="busy || !destinationPath"
        @click="submit(false)"
      >
        {{ busy ? t("files.publishing") : t("files.publish") }}
      </button>
    </template>
  </BaseDialog>

  <AtlasAlertDialog
    :open="open && mode === 'delete'"
    :title="t('files.sharedDeleteTitle')"
    status="danger"
    confirm-variant="danger"
    :confirm-label="busy ? t('common.deleting') : t('common.confirmDelete')"
    :cancel-label="t('common.cancel')"
    :busy="busy"
    dismissible
    @cancel="$emit('close')"
    @confirm="remove"
  >
    <p>{{ t("files.sharedDeleteHint") }}</p>
    <p class="sf-alert-path"><code>{{ displayWorkspacePath(path) }}</code></p>
  </AtlasAlertDialog>

  <AtlasAlertDialog
    :open="alertState.open"
    :title="alertState.title"
    status="warning"
    confirm-variant="primary"
    :confirm-label="alertConfirmLabel"
    :cancel-label="alertState.cancelLabel"
    :busy="busy"
    dismissible
    @cancel="closeAlert"
    @confirm="onAlertConfirm"
  >
    <p>{{ alertState.body }}</p>
  </AtlasAlertDialog>

  <WorkspacePathPicker
    :open="pickerOpen"
    :project-id="projectId"
    :root="pickerRoot"
    :root-label="targetRootLabel"
    select-mode="dir"
    :initial-path="pickerDir"
    :z-index="220"
    :title="t(isCopyMode ? 'files.copyPickFolder' : 'files.publishPickFolder')"
    description=""
    @close="pickerOpen = false"
    @select="onPickFolder"
  />
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import WorkspacePathPicker from "@/components/WorkspacePathPicker.vue";
import {
  ProjectApiError,
  useProjectMembers,
  type SharedPublishPreview,
} from "@/composables/useProjectMembers";
import { useToast } from "@/composables/useToast";
import {
  placeInSharedDir,
  placeInWorkspaceDir,
  SHARED_ROOT,
  sharedPublishTarget,
  WORKSPACE_ROOT,
  workspaceCopyTarget,
} from "@/composables/workspacePath";
import { t } from "@/i18n";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";
import { publicName } from "@/lib/publicName";
import { useAuthStore } from "@/stores/auth";
import type { SharedFileItem } from "@/types/project";

interface AlertState {
  open: boolean;
  title: string;
  body: string;
  confirmLabel: string;
  cancelLabel: string;
  overwriteOnConfirm: boolean;
}

const props = defineProps<{
  open: boolean;
  mode: "publish" | "delete" | "copy";
  projectId: string | null;
  /** publish：本人 /workspace 下的源文件；copy/delete：/shared 下的源文件。 */
  path: string;
  /** publish/copy 源是目录。 */
  folder?: boolean;
}>();

const emit = defineEmits<{ close: []; done: [targetPath: string] }>();

const auth = useAuthStore();
const toast = useToast();
const {
  sharedFiles,
  projectOwnerId,
  loadSharedFiles,
  previewSharedPublish,
  publishShared,
  publishSharedFolder,
  copySharedToWorkspace,
  deleteShared,
} = useProjectMembers();

const isCopyMode = computed(() => props.mode === "copy");
const isTransferMode = computed(() => props.mode === "publish" || props.mode === "copy");
const dialogTitle = computed(() => {
  if (props.mode === "copy") {
    return t(props.folder ? "files.copyFolderToWorkspaceTitle" : "files.copyToWorkspaceTitle");
  }
  return t(props.folder ? "files.publishFolderTitle" : "files.publishTitle");
});
const pickerRoot = computed(() => (isCopyMode.value ? WORKSPACE_ROOT : SHARED_ROOT));
const targetRootLabel = computed(() =>
  isCopyMode.value ? t("files.projectWorkspace") : t("files.sharedArea"),
);

const target = ref("");
const pickerOpen = ref(false);
const busy = ref(false);
const conflict = ref<SharedFileItem | null>(null);
const conflictUnregistered = ref(false);
const conflictIsTarget = ref(true);
const publishPreview = ref<SharedPublishPreview | null>(null);
let previewSeq = 0;
const alertState = ref<AlertState>({
  open: false,
  title: "",
  body: "",
  confirmLabel: "",
  cancelLabel: "",
  overwriteOnConfirm: false,
});

const alertConfirmLabel = computed(() => {
  if (!busy.value || !alertState.value.overwriteOnConfirm) return alertState.value.confirmLabel;
  return isCopyMode.value ? t("files.copyingToWorkspace") : t("files.publishing");
});

function closeAlert() {
  alertState.value = { ...alertState.value, open: false };
}

function openAlert(next: Omit<AlertState, "open">) {
  alertState.value = { open: true, ...next };
}

function resetConflict() {
  conflict.value = null;
  conflictUnregistered.value = false;
  conflictIsTarget.value = true;
  closeAlert();
}

const conflictIsMine = computed(() => conflict.value?.owner.user_id === auth.userId);
const conflictOwnerName = computed(() => {
  if (conflict.value && !conflictIsMine.value) {
    return publicName(conflict.value.owner.nickname);
  }
  return conflictUnregistered.value ? t("files.projectOwner") : "";
});

function describe(exc: unknown, fallback: string): string {
  return exc instanceof Error ? exc.message : fallback;
}

async function locateConflict(sharedPath: string, isTarget = true) {
  if (!props.projectId) return;
  await loadSharedFiles(props.projectId);
  conflict.value = sharedFiles.value.find((item) => item.path === sharedPath) ?? null;
  conflictUnregistered.value =
    conflict.value === null && projectOwnerId.value !== auth.userId;
  conflictIsTarget.value = isTarget;
}

const destinationPath = computed(() =>
  isCopyMode.value ? workspaceCopyTarget(target.value) : sharedPublishTarget(target.value),
);
const pickerDir = computed(() => {
  const parts = target.value.split("/").filter(Boolean);
  parts.pop();
  return parts.length ? `${pickerRoot.value}/${parts.join("/")}` : pickerRoot.value;
});

function onPickFolder(dir: string) {
  pickerOpen.value = false;
  target.value = isCopyMode.value
    ? placeInWorkspaceDir(target.value, dir)
    : placeInSharedDir(target.value, dir);
  resetConflict();
  void refreshPublishPreview();
}

function wantsAssets(): boolean {
  return Boolean(props.folder) || /\.(md|markdown|mdx)$/i.test(props.path);
}

async function refreshPublishPreview() {
  const seq = ++previewSeq;
  publishPreview.value = null;
  if (!props.open || props.mode !== "publish" || !props.projectId || !props.path || !wantsAssets()) {
    return;
  }
  const dest = destinationPath.value;
  if (!dest) return;
  try {
    const result = await previewSharedPublish(props.projectId, {
      source: props.path,
      target: dest,
    });
    if (seq === previewSeq) publishPreview.value = result;
  } catch {
    if (seq === previewSeq) publishPreview.value = null;
  }
}

async function onAlertConfirm() {
  if (!alertState.value.overwriteOnConfirm) {
    closeAlert();
    return;
  }
  await submit(true);
}

async function submitCopy(overwrite: boolean) {
  if (!props.projectId) return;
  const destination = destinationPath.value;
  if (!destination) return;
  busy.value = true;
  try {
    const result = await copySharedToWorkspace(props.projectId, {
      source: props.path,
      target: destination,
      overwrite,
      include_assets: wantsAssets(),
    });
    closeAlert();
    emit("done", result.target);
    emit("close");
  } catch (exc) {
    const canOverwrite =
      !overwrite &&
      exc instanceof ProjectApiError &&
      exc.status === 409 &&
      exc.code === "conflict" &&
      exc.message.includes("already exists");
    if (canOverwrite) {
      openAlert({
        title: t("files.overwriteConfirmTitle"),
        body: t(props.folder ? "files.copyFolderConflict" : "files.copyConflict"),
        confirmLabel: t("files.copyOverwrite"),
        cancelLabel: t("common.cancel"),
        overwriteOnConfirm: true,
      });
    } else {
      closeAlert();
      toast.danger(describe(exc, t("files.copyFailed")));
    }
  } finally {
    busy.value = false;
  }
}

async function submitFolder(overwrite: boolean) {
  if (!props.projectId) return;
  const destination = destinationPath.value;
  if (!destination) return;
  busy.value = true;
  try {
    await publishSharedFolder(props.projectId, {
      source: props.path,
      target: destination,
      overwrite,
      include_assets: wantsAssets(),
    });
    closeAlert();
    emit("done", destination);
    emit("close");
  } catch (exc) {
    // 409：目标下已有同名文件，可选择覆盖本人拥有的那些；他人文件会 403 拒绝整体发布。
    const canOverwrite =
      !overwrite && exc instanceof ProjectApiError && exc.status === 409 && exc.code === "conflict";
    if (canOverwrite) {
      openAlert({
        title: t("files.overwriteConfirmTitle"),
        body: t("files.publishFolderConflict"),
        confirmLabel: t("files.publishOverwrite"),
        cancelLabel: t("common.cancel"),
        overwriteOnConfirm: true,
      });
    } else {
      closeAlert();
      toast.danger(describe(exc, t("files.publishFailed")));
    }
  } finally {
    busy.value = false;
  }
}

async function submit(overwrite: boolean) {
  if (!props.projectId || busy.value) return;
  if (isCopyMode.value) {
    await submitCopy(overwrite);
    return;
  }
  if (props.folder) {
    await submitFolder(overwrite);
    return;
  }
  const destination = destinationPath.value;
  if (!destination) return;
  busy.value = true;
  try {
    const result = await publishShared(props.projectId, {
      source: props.path,
      target: destination,
      overwrite,
      expected_version: overwrite && conflictIsTarget.value ? conflict.value?.version : undefined,
      include_assets: wantsAssets(),
    });
    closeAlert();
    emit("done", result.file.path);
    emit("close");
  } catch (exc) {
    if (
      exc instanceof ProjectApiError &&
      exc.status === 409 &&
      exc.code === "conflict" &&
      exc.message.includes("already exists")
    ) {
      const match = exc.message.match(/^(\/shared\/.+?)\s+already exists$/);
      const conflictPath = match ? sharedPublishTarget(match[1]) || destination : destination;
      const isTarget = conflictPath === destination;
      await locateConflict(conflictPath, isTarget);
      if (!overwrite && !conflict.value && !conflictUnregistered.value) {
        // 存量无记录文件或附带配图冲突：统一弹出确认，禁止静默覆盖。
        openAlert({
          title: t("files.overwriteConfirmTitle"),
          body: t("files.publishOverwriteGeneric"),
          confirmLabel: t("files.publishOverwrite"),
          cancelLabel: t("common.cancel"),
          overwriteOnConfirm: true,
        });
      } else if (!overwrite && conflict.value && conflictIsMine.value) {
        openAlert({
          title: t("files.overwriteConfirmTitle"),
          body: isTarget
            ? t("files.publishOverwriteMine", { version: conflict.value.version })
            : t("files.publishOverwriteGeneric"),
          confirmLabel: t("files.publishOverwrite"),
          cancelLabel: t("common.cancel"),
          overwriteOnConfirm: true,
        });
      } else if (conflictOwnerName.value) {
        openAlert({
          title: t("files.publishTakenTitle"),
          body: t("files.publishTakenBy", { owner: conflictOwnerName.value }),
          confirmLabel: t("common.confirm"),
          cancelLabel: "",
          overwriteOnConfirm: false,
        });
      } else {
        closeAlert();
        toast.danger(describe(exc, t("files.publishFailed")));
      }
    } else if (exc instanceof ProjectApiError && exc.code === "version_mismatch") {
      await locateConflict(destination);
      openAlert({
        title: t("files.publishVersionTitle"),
        body: t("files.publishVersionChanged"),
        confirmLabel: t("files.publishOverwrite"),
        cancelLabel: t("common.cancel"),
        overwriteOnConfirm: true,
      });
    } else {
      closeAlert();
      toast.danger(describe(exc, t("files.publishFailed")));
    }
  } finally {
    busy.value = false;
  }
}

async function remove() {
  if (!props.projectId || busy.value) return;
  busy.value = true;
  try {
    await deleteShared(props.projectId, props.path);
    emit("done", props.path);
    emit("close");
  } catch (exc) {
    toast.danger(describe(exc, t("files.sharedDeleteFailed")));
  } finally {
    busy.value = false;
  }
}

watch(
  () => [props.open, props.mode, props.path] as const,
  ([open, , path]) => {
    if (!open) {
      closeAlert();
      return;
    }
    resetConflict();
    target.value = path.split("/").filter(Boolean).pop() || "";
    pickerOpen.value = false;
    void refreshPublishPreview();
  },
  { immediate: true },
);
</script>

<style scoped>
.sf-body {
  display: grid;
  gap: 0.9rem;
  padding: 4px 0 8px;
}

.sf-path {
  display: flex;
  align-items: center;
  box-sizing: border-box;
  width: 100%;
  min-height: 36px;
  padding: 7px 14px;
  border: 1px solid transparent;
  border-radius: 18px;
  background: var(--atlas-surface-hover);
  color: var(--atlas-fg-muted);
  font-size: 13px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.sf-target {
  display: flex;
  align-items: center;
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  height: 38px;
  border: 1px solid transparent;
  border-radius: var(--atlas-radius-full, 999px);
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}

.sf-target:hover {
  background: color-mix(in srgb, var(--atlas-bg-muted) 72%, var(--atlas-border));
}

.sf-target:focus-within {
  background: color-mix(in srgb, var(--atlas-fg) 4%, var(--atlas-bg-muted));
  border-color: color-mix(in srgb, var(--atlas-fg) 18%, transparent);
}

.sf-target-prefix {
  flex: none;
  padding-left: 15px;
  color: var(--atlas-fg-muted);
  font-size: 13px;
  line-height: 1;
}

.sf-target-input {
  flex: 1;
  min-width: 0;
  width: 100%;
  height: 100%;
  padding: 0 10px 0 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  box-shadow: none;
}

.sf-target-input:focus,
.sf-target-input:focus-visible {
  outline: none;
  box-shadow: none;
  border-radius: 0;
}

.sf-target-browse {
  flex: none;
  display: grid;
  place-items: center;
  width: 2rem;
  height: 2rem;
  padding: 0;
  margin-right: 0.2rem;
  border: 0;
  border-radius: var(--atlas-radius-full, 999px);
  background: transparent;
  color: var(--atlas-fg-muted);
  cursor: pointer;
}

.sf-target-browse:hover,
.sf-target-browse:focus-visible {
  outline: none;
  box-shadow: none;
  background: var(--atlas-surface-hover);
  color: var(--atlas-fg);
}

.sf-alert-path {
  margin-top: 8px;
}

.sf-alert-path code {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--atlas-surface-hover);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.sf-preview {
  display: grid;
  gap: 4px;
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--atlas-surface-hover);
  font-size: 12.5px;
  line-height: 1.45;
}

.sf-preview-line,
.sf-preview-warn {
  margin: 0;
}

.sf-preview-line {
  color: var(--atlas-fg-muted);
}

.sf-preview-warn {
  color: var(--atlas-warning, var(--atlas-danger));
}
</style>
