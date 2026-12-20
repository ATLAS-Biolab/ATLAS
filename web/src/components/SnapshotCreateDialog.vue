<template>
  <BaseDialog
    :open="open"
    :title="t('snapshots.createTitle')"
    size="md"
    @close="emit('close')"
  >
    <div v-if="created" class="snap-done">
      <p class="snap-lead">{{ t("snapshots.linkCreated") }}</p>
      <div class="snap-link">
        <label class="atlas-search">
          <input :value="createdUrl" readonly @focus="selectAll" />
        </label>
        <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary snap-copy" @click="copyLink">
          <AtlasIcon v-if="copied" name="i-check" size="sm" />
          {{ copied ? t("common.copied") : t("common.copy") }}
        </button>
      </div>
      <p class="snap-hint">{{ t("snapshots.linkOnce") }}</p>
    </div>

    <form v-else class="snap-form" @submit.prevent="submit">
      <div class="snap-field">
        <span>{{ t("snapshots.titleLabel") }}</span>
        <label class="atlas-search">
          <input v-model="title" maxlength="200" :placeholder="sessionTitle" />
        </label>
      </div>

      <div class="snap-field">
        <span>{{ t("snapshots.audienceLabel") }}</span>
        <div class="snap-audience" role="radiogroup" :aria-label="t('snapshots.audienceLabel')">
          <label class="snap-audience-opt" :class="{ disabled: allowPublicSnapshots === false }">
            <input
              v-model="audience"
              type="radio"
              value="link"
              :disabled="allowPublicSnapshots === false"
            />
            <span>{{ t("snapshots.audiencePublic") }}</span>
          </label>
          <label class="snap-audience-opt">
            <input v-model="audience" type="radio" value="authenticated" />
            <span>{{ t("snapshots.audienceAuthenticated") }}</span>
          </label>
        </div>
        <p v-if="allowPublicSnapshots === false" class="snap-hint">
          {{ t("snapshots.publicDisabledHint") }}
        </p>
      </div>

      <div class="snap-field">
        <div class="snap-files-head">
          <span>{{ t("snapshots.filesLabel") }}</span>
          <span class="snap-optional">{{ t("snapshots.filesOptional") }}</span>
          <button
            v-if="files.length"
            type="button"
            class="snap-add-more"
            @click="pickerOpen = true"
          >
            <AtlasIcon name="i-plus" size="sm" />
            {{ t("snapshots.addMore") }}
          </button>
        </div>
        <ul v-if="files.length" class="snap-files">
          <li v-for="item in fileItems" :key="item.path">
            <span class="snap-file-icon">
              <AtlasIcon v-if="item.isDir" name="i-folder" size="sm" />
              <FileTypeGlyph v-else :filename="item.name" />
            </span>
            <span class="snap-file-text">
              <span class="snap-file-name">{{ item.name }}</span>
              <span v-if="item.parent" class="snap-file-parent">{{ item.parent }}</span>
            </span>
            <button
              type="button"
              class="snap-file-remove"
              :title="t('common.remove')"
              :aria-label="t('common.remove')"
              @click="removeFile(item.path)"
            >
              <AtlasIcon name="i-x" size="sm" />
            </button>
          </li>
        </ul>
        <button v-else type="button" class="snap-pick" @click="pickerOpen = true">
          <AtlasIcon name="i-plus" size="sm" />
          {{ t("snapshots.addFile") }}
        </button>
        <div v-if="remainingSuggestions.length" class="snap-suggestions">
          <span class="snap-suggestions-label">{{ t("snapshots.referencedInChat") }}</span>
          <div class="snap-suggestions-list">
            <button
              v-for="item in remainingSuggestions"
              :key="item.path"
              type="button"
              class="snap-suggestion-pill"
              :title="item.path"
              @click="addSuggestedFile(item.path)"
            >
              <AtlasIcon name="i-plus" size="sm" class="snap-suggestion-plus" />
              <FileTypeGlyph :filename="item.name" compact />
              <span class="snap-suggestion-name">{{ item.name }}</span>
            </button>
          </div>
        </div>
      </div>

      <p v-if="error" class="snap-error">{{ error }}</p>
    </form>

    <template #footer>
      <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="emit('close')">
        {{ created ? t("common.close") : t("common.cancel") }}
      </button>
      <button
        v-if="!created"
        type="button"
        class="atlas-alert-btn atlas-alert-btn--primary"
        :disabled="busy || !sessionId"
        @click="submit"
      >
        {{ busy ? t("common.creating") : t("snapshots.create") }}
      </button>
    </template>
  </BaseDialog>
  <WorkspacePathPicker
    :open="pickerOpen"
    :project-id="projectId"
    :session-id="sessionId"
    multiple
    :initial-selection="files"
    :title="t('snapshots.pickTitle')"
    description=""
    @close="pickerOpen = false"
    @select-many="setFiles"
  />
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import WorkspacePathPicker from "@/components/WorkspacePathPicker.vue";
import { snapshotPageUrl, useSnapshots } from "@/composables/useSnapshots";
import { useToast } from "@/composables/useToast";
import type { PickedEntry } from "@/composables/workspacePath";
import { t } from "@/i18n";
import type { SnapshotCreated } from "@/types/snapshot";
import { copyTextToClipboard } from "@/utils/clipboard";

const props = defineProps<{
  open: boolean;
  sessionId: string | null;
  projectId?: string | null;
  sessionTitle?: string;
  /** 勾选的条 id；缺省为整段会话。 */
  turnIds?: string[];
  /** 勾选轮次中引用的工作区文件，供用户按需一键添加。 */
  suggestedFiles?: Array<{ path: string; name: string }>;
  /** 服务端部署配置是否允许免登录公开快照。 */
  allowPublicSnapshots?: boolean;
}>();

const emit = defineEmits<{ close: []; created: [] }>();

const { createSnapshot } = useSnapshots();
const toast = useToast();

const title = ref("");
const audience = ref<"link" | "authenticated">("link");
/** Ticked folders are sent as-is; the server expands them to their files. */
const files = ref<PickedEntry[]>([]);
const pickerOpen = ref(false);
const busy = ref(false);
const error = ref("");
const created = ref<SnapshotCreated | null>(null);
const copied = ref(false);
let copiedTimer: ReturnType<typeof setTimeout> | null = null;

function clearCopiedTimer() {
  if (!copiedTimer) return;
  clearTimeout(copiedTimer);
  copiedTimer = null;
}

const createdUrl = computed(() => {
  if (!created.value) return "";
  return snapshotPageUrl(created.value.link_path || created.value.path);
});

const fileItems = computed(() =>
  files.value.map(({ path, is_dir }) => {
    const relative = path.replace(/^\/workspace\/?/, "");
    const cut = relative.lastIndexOf("/");
    return {
      path,
      name: cut >= 0 ? relative.slice(cut + 1) : relative,
      parent: cut >= 0 ? relative.slice(0, cut) : "",
      isDir: is_dir,
    };
  }),
);

function setFiles(entries: PickedEntry[]) {
  pickerOpen.value = false;
  files.value = entries;
}

function removeFile(path: string) {
  files.value = files.value.filter((item) => item.path !== path);
}

const remainingSuggestions = computed(() =>
  (props.suggestedFiles ?? []).filter(
    (item) =>
      !files.value.some(
        (selected) =>
          selected.path === item.path ||
          (selected.is_dir && item.path.startsWith(`${selected.path.replace(/\/+$/, "")}/`)),
      ),
  ),
);

function addSuggestedFile(path: string) {
  if (files.value.some((item) => item.path === path)) return;
  files.value = [...files.value, { path, is_dir: false }];
}

async function submit() {
  if (!props.sessionId || busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    created.value = await createSnapshot({
      sessionId: props.sessionId,
      files: files.value.map((item) => item.path),
      title: title.value.trim() || undefined,
      turnIds: props.turnIds,
      audience: audience.value,
    });
    emit("created");
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("snapshots.createFailed");
  } finally {
    busy.value = false;
  }
}

async function copyLink() {
  const ok = await copyTextToClipboard(createdUrl.value);
  if (!ok) {
    copied.value = false;
    toast.warning(t("snapshots.copyFailed"));
    return;
  }
  copied.value = true;
  toast.success(t("snapshots.linkCopied"));
  clearCopiedTimer();
  copiedTimer = setTimeout(() => {
    copied.value = false;
    copiedTimer = null;
  }, 2000);
}

function selectAll(event: FocusEvent) {
  (event.target as HTMLInputElement).select();
}

onBeforeUnmount(clearCopiedTimer);

watch(
  () => props.allowPublicSnapshots,
  (allowed) => {
    if (allowed === false && audience.value === "link") audience.value = "authenticated";
  },
  { immediate: true },
);

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    title.value = "";
    audience.value = props.allowPublicSnapshots === false ? "authenticated" : "link";
    files.value = [];
    error.value = "";
    created.value = null;
    copied.value = false;
    clearCopiedTimer();
  },
  { immediate: true },
);
</script>

<style scoped>
.snap-form,
.snap-done {
  display: grid;
  gap: 1rem;
}

.snap-field {
  display: grid;
  gap: 0.45rem;
  font-size: 0.85rem;
}

.snap-audience {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
}

.snap-audience-opt {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-size: 0.83rem;
  color: var(--atlas-fg);
  cursor: pointer;
}

.snap-audience-opt.disabled {
  color: var(--atlas-fg-subtle);
  cursor: not-allowed;
}

.snap-files-head {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}

.snap-optional {
  color: var(--atlas-fg-subtle);
  font-size: 0.78rem;
}

.snap-add-more {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.2rem 0.45rem;
  border: 0;
  border-radius: var(--atlas-radius-sm);
  background: transparent;
  color: var(--atlas-accent);
  font-size: 0.82rem;
  cursor: pointer;
}

.snap-add-more:hover {
  background: var(--atlas-accent-muted);
}

.snap-pick {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  padding: 0.85rem;
  border: 1px dashed var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  background: transparent;
  color: var(--atlas-fg-muted);
  font-size: 0.85rem;
  cursor: pointer;
  transition:
    border-color 0.12s,
    color 0.12s,
    background 0.12s;
}

.snap-pick:hover {
  border-color: var(--atlas-accent);
  color: var(--atlas-accent);
  background: var(--atlas-accent-muted);
}

.snap-files {
  list-style: none;
  margin: 0;
  padding: 0.25rem;
  display: grid;
  gap: 1px;
  max-height: 14rem;
  overflow: auto;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
}

.snap-files li {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.4rem 0.45rem 0.4rem 0.55rem;
  border-radius: var(--atlas-radius-sm);
}

.snap-files li:hover {
  background: var(--atlas-surface-hover);
}

.snap-file-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 1.4rem;
  color: var(--atlas-accent);
}

.snap-file-text {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
}

.snap-file-name,
.snap-file-parent {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.snap-file-name {
  flex: none;
  max-width: 70%;
  color: var(--atlas-fg);
}

.snap-file-parent {
  min-width: 0;
  color: var(--atlas-fg-subtle);
  font-size: 0.78rem;
}

.snap-file-remove {
  flex: none;
  display: grid;
  place-items: center;
  width: 1.6rem;
  height: 1.6rem;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--atlas-fg-subtle);
  cursor: pointer;
}

.snap-file-remove:hover {
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
}

.snap-suggestions {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.snap-suggestions-label {
  color: var(--atlas-fg-subtle);
  font-size: 0.76rem;
}

.snap-suggestions-list {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}

.snap-suggestion-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  max-width: 100%;
  height: 28px;
  padding: 0 0.6rem 0 0.45rem;
  border: 1px solid var(--atlas-border);
  border-radius: 999px;
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
  font: inherit;
  font-size: 0.78rem;
  cursor: pointer;
  transition:
    border-color 0.12s,
    background 0.12s,
    color 0.12s;
}

.snap-suggestion-pill:hover {
  border-color: var(--atlas-accent);
  background: var(--atlas-accent-muted);
  color: var(--atlas-accent);
}

.snap-suggestion-plus {
  width: 13px;
  height: 13px;
  flex: none;
}

.snap-suggestion-pill :deep(.ft-glyph) {
  width: 14px;
  height: 14px;
  flex: none;
}

.snap-suggestion-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.snap-error {
  margin: 0;
  color: var(--atlas-danger);
  font-size: 0.82rem;
}

.snap-hint {
  margin: 0;
  color: var(--atlas-fg-subtle);
  font-size: 0.78rem;
  line-height: 1.5;
}

.snap-lead {
  margin: 0;
  line-height: 1.6;
}

.snap-link {
  display: flex;
  align-items: center;
  gap: 8px;
}

.snap-link .atlas-search {
  flex: 1;
  min-width: 0;
  width: auto;
}

.snap-link .atlas-search input {
  font-family: var(--atlas-font-mono, monospace);
  font-size: 13px;
}

.snap-link .atlas-alert-btn {
  flex: none;
}

.snap-copy {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
</style>
