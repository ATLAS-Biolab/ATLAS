<template>
  <BaseDialog
    :open="open"
    :title="dialogTitle"
    :description="dialogDescription"
    size="md"
    :z-index="zIndex"
    @close="$emit('close')"
  >
    <div class="picker">
      <nav class="picker-crumbs" :aria-label="t('files.breadcrumb')">
        <button
          type="button"
          class="picker-back"
          :disabled="atRoot || loading"
          :title="t('picker.up')"
          :aria-label="t('picker.up')"
          @click="goUp"
        >
          <AtlasIcon name="i-arrow-left" size="sm" />
        </button>
        <template v-for="(crumb, index) in crumbs" :key="crumb.path">
          <AtlasIcon v-if="index > 0" name="i-chevron-r" class="picker-sep" />
          <button
            type="button"
            class="picker-crumb"
            :class="{ active: index === crumbs.length - 1 }"
            :title="displayWorkspacePath(crumb.path)"
            :disabled="loading"
            @click="load(crumb.path)"
          >
            {{ crumb.name }}
          </button>
        </template>
      </nav>

      <div class="picker-body">
        <p v-if="error" class="picker-state err">{{ error }}</p>
        <p v-else-if="loading" class="picker-state">{{ t("common.loading") }}</p>
        <p v-else-if="!visibleEntries.length" class="picker-state">{{ t("picker.emptyDir") }}</p>
        <ul v-else class="picker-list">
          <li
            v-for="entry in visibleEntries"
            :key="entry.path"
            class="picker-item"
            :class="{ checked: multiple && isChecked(entry.path) }"
          >
            <label v-if="multiple" class="picker-check">
              <input
                type="checkbox"
                class="atlas-check"
                :checked="isChecked(entry.path)"
                :disabled="coveredByParent(entry.path)"
                :aria-label="entry.name"
                @change="toggle(entry)"
              />
            </label>
            <button
              type="button"
              class="picker-entry"
              :class="{ 'is-dir': entry.is_dir, 'is-inert': selectMode === 'dir' && !entry.is_dir }"
              :title="entry.name"
              @click="onEntry(entry)"
            >
              <span class="picker-icon">
                <AtlasIcon v-if="entry.is_dir" name="i-folder" size="sm" />
                <FileTypeGlyph v-else :filename="entry.name" />
              </span>
              <span class="picker-name">{{ entry.name }}</span>
              <AtlasIcon v-if="entry.is_dir" name="i-chevron-r" class="picker-enter" />
            </button>
            <button
              v-if="entry.is_dir && selectMode !== 'file' && !multiple"
              type="button"
              class="atlas-btn atlas-btn-sm atlas-btn-ghost picker-pick"
              @click="select(entry.path)"
            >
              {{ t("picker.select") }}
            </button>
          </li>
        </ul>
      </div>
    </div>

    <template #footer>
      <span v-if="multiple" class="picker-count">
        {{ t("picker.selectedCount", { count: picked.length }) }}
      </span>
      <button type="button" class="atlas-alert-btn atlas-alert-btn--tertiary" @click="$emit('close')">
        {{ t("common.cancel") }}
      </button>
      <button
        v-if="multiple"
        type="button"
        class="atlas-alert-btn atlas-alert-btn--primary"
        :disabled="!picked.length"
        @click="emit('select-many', [...picked])"
      >
        {{ t("picker.addSelected") }}
      </button>
      <button
        v-else-if="selectMode !== 'file'"
        type="button"
        class="atlas-alert-btn atlas-alert-btn--primary"
        @click="select(currentPath)"
      >
        {{ t("picker.selectCurrentDir") }}
      </button>
    </template>
  </BaseDialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import { apiFetch } from "@/api/client";
import {
  isVisibleWorkspaceName,
  type PickedEntry,
  WORKSPACE_ROOT,
} from "@/composables/workspacePath";
import { t } from "@/i18n";
import { displayWorkspacePath } from "@/lib/displayWorkspacePath";

interface Entry {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number;
}

const props = withDefaults(
  defineProps<{
    open: boolean;
    projectId?: string | null;
    sessionId?: string | null;
    selectMode?: "any" | "file" | "dir";
    /** 浏览起点。默认工作区根。 */
    root?: string;
    rootLabel?: string;
    /** 打开时进入的目录，必须位于 root 之下。 */
    initialPath?: string;
    zIndex?: number;
    title?: string;
    description?: string;
    /** Keep directories; filter files. Return true to show. */
    fileFilter?: ((entry: Entry) => boolean) | null;
    /** Checkbox mode: files and folders can be ticked across directories, emitted via `select-many`. */
    multiple?: boolean;
    initialSelection?: readonly PickedEntry[];
  }>(),
  {
    selectMode: "any",
    root: WORKSPACE_ROOT,
    rootLabel: "",
    initialPath: "",
    zIndex: 100,
    title: "",
    description: undefined,
    fileFilter: null,
    multiple: false,
    initialSelection: () => [],
  },
);

// 默认标题走字典而非 withDefaults：后者在模块求值期固化，切换语言不会重算。
const dialogTitle = computed(() => props.title || t("picker.title"));
const dialogDescription = computed(() =>
  props.description === undefined ? t("picker.description") : props.description,
);

const emit = defineEmits<{
  close: [];
  select: [path: string];
  "select-many": [entries: PickedEntry[]];
}>();

const currentPath = ref(props.root);
const entries = ref<Entry[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const picked = ref<PickedEntry[]>([]);

const atRoot = computed(() => currentPath.value === props.root);

const crumbs = computed(() => {
  const segments = currentPath.value.slice(props.root.length).split("/").filter(Boolean);
  const result = [{ name: props.rootLabel || t("picker.root"), path: props.root }];
  let path = props.root;
  for (const name of segments) {
    path = `${path}/${name}`;
    result.push({ name, path });
  }
  return result;
});

const visibleEntries = computed(() => {
  const filter = props.fileFilter;
  return entries.value.filter(
    (entry) => isVisibleWorkspaceName(entry.name) && (entry.is_dir || !filter || filter(entry)),
  );
});

async function load(path: string) {
  loading.value = true;
  error.value = null;
  try {
    const query = new URLSearchParams({ path });
    if (props.projectId) query.set("project_id", props.projectId);
    else if (props.sessionId) query.set("session_id", props.sessionId);
    const res = await apiFetch(`/api/filesystem/list?${query.toString()}`);
    if (!res.ok) {
      if (path !== props.root) {
        await load(props.root);
        return;
      }
      error.value = t("common.error.withStatus", {
        message: t("picker.loadFailed"),
        status: res.status,
      });
      entries.value = [];
      return;
    }
    const data = await res.json();
    entries.value = (data.items || []) as Entry[];
    currentPath.value = path;
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("picker.loadFailed");
    entries.value = [];
  } finally {
    loading.value = false;
  }
}

function enter(entry: Entry) {
  void load(entry.path);
}

function goUp() {
  if (atRoot.value) return;
  void load(crumbs.value[crumbs.value.length - 2]?.path ?? props.root);
}

function startPath(): string {
  const start = props.initialPath;
  if (start === props.root || start.startsWith(`${props.root}/`)) return start;
  return props.root;
}

function select(path: string) {
  emit("select", path);
}

function onEntry(entry: Entry) {
  if (props.selectMode === "dir") {
    if (entry.is_dir) enter(entry);
    return;
  }
  if (entry.is_dir) enter(entry);
  else if (props.multiple) toggle(entry);
  else select(entry.path);
}

/** A ticked folder already covers everything below it. */
function coveredByParent(path: string): boolean {
  return picked.value.some((item) => item.is_dir && path.startsWith(`${item.path}/`));
}

function isChecked(path: string): boolean {
  return picked.value.some((item) => item.path === path) || coveredByParent(path);
}

function toggle(entry: Entry) {
  const { path, is_dir } = entry;
  if (coveredByParent(path)) return;
  picked.value = picked.value.some((item) => item.path === path)
    ? picked.value.filter((item) => item.path !== path)
    : [...picked.value.filter((item) => !item.path.startsWith(`${path}/`)), { path, is_dir }];
}

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    picked.value = props.initialSelection.map((item) => ({ ...item }));
    void load(startPath());
  },
  { immediate: true },
);
</script>

<style scoped>
.picker {
  display: grid;
  gap: 0.75rem;
  min-width: 0;
}

.picker-crumbs {
  display: flex;
  align-items: center;
  gap: 0.15rem;
  min-width: 0;
  padding: 0.25rem;
  border-radius: var(--atlas-radius-md);
  background: var(--atlas-bg-muted);
  overflow-x: auto;
  scrollbar-width: none;
}

.picker-back {
  flex: none;
  display: grid;
  place-items: center;
  width: 1.9rem;
  height: 1.9rem;
  padding: 0;
  margin-right: 0.2rem;
  border: 0;
  border-radius: var(--atlas-radius-full, 999px);
  background: transparent;
  color: var(--atlas-fg-muted);
  cursor: pointer;
}

.picker-back :deep(.ico) {
  width: 14px;
  height: 14px;
}

.picker-back:hover:not(:disabled) {
  background: var(--atlas-surface);
  color: var(--atlas-fg);
}

.picker-back:disabled {
  opacity: 0.35;
  cursor: default;
}

.picker-sep {
  flex: none;
  width: 0.8rem;
  height: 0.8rem;
  color: var(--atlas-fg-subtle);
}

.picker-crumb {
  flex: none;
  max-width: 14rem;
  padding: 0.3rem 0.45rem;
  border: 0;
  border-radius: var(--atlas-radius-sm);
  background: transparent;
  color: var(--atlas-fg-muted);
  font-size: 0.84rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}

.picker-crumb:hover:not(:disabled) {
  background: var(--atlas-surface);
  color: var(--atlas-fg);
}

.picker-crumb.active {
  color: var(--atlas-fg);
  font-weight: 600;
}

.picker-body {
  height: 18rem;
  padding: 0.3rem;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  overflow-x: hidden;
  overflow-y: auto;
}

.picker-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1px;
  min-width: 0;
}

.picker-item {
  display: flex;
  align-items: center;
  gap: 0.3rem;
  min-width: 0;
  width: 100%;
  border-radius: var(--atlas-radius-sm);
}

.picker-item:hover {
  background: var(--atlas-surface-hover);
}

.picker-item.checked {
  background: var(--atlas-accent-muted);
}

.picker-check {
  flex: none;
  display: grid;
  place-items: center;
  padding-left: 0.6rem;
  cursor: pointer;
}

.picker-check input {
  cursor: pointer;
}

.picker-count {
  margin-right: auto;
  align-self: center;
  color: var(--atlas-fg-subtle);
  font-size: 0.85rem;
}

.picker-entry {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.5rem 0.6rem;
  border: 0;
  background: transparent;
  cursor: pointer;
  text-align: left;
  color: var(--atlas-fg);
  font-size: 0.88rem;
}

.picker-entry.is-inert {
  cursor: default;
}

.picker-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 1.4rem;
  color: var(--atlas-accent);
}

.picker-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.picker-enter {
  flex: none;
  width: 0.9rem;
  height: 0.9rem;
  color: var(--atlas-fg-subtle);
  opacity: 0;
  transition: opacity 0.12s;
}

.picker-item:hover .picker-enter,
.picker-entry:focus-visible .picker-enter {
  opacity: 1;
}

.picker-pick {
  flex: none;
  margin-right: 0.35rem;
  padding: 0 12px;
  border-radius: var(--atlas-radius-full, 999px);
  white-space: nowrap;
}

.picker-state {
  display: grid;
  place-items: center;
  height: 100%;
  margin: 0;
  color: var(--atlas-fg-subtle);
  font-size: 0.85rem;
}

.picker-state.err {
  color: var(--atlas-danger);
}
</style>
