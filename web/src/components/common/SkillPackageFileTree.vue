<template>
  <div class="skill-tree">
    <AtlasSearch
      v-if="showSearch && files.length > 0"
      v-model="query"
      class="skill-tree-search"
      :placeholder="searchPlaceholder || t('portal.skills.companionFilterPlaceholder')"
    />

    <div class="skill-tree-list" role="tree">
      <p v-if="!files.length" class="skill-tree-empty">
        {{ emptyText || t("portal.skills.companionsEmpty") }}
      </p>
      <p v-else-if="!visibleRows.length" class="skill-tree-empty">
        {{ filterEmptyText || t("portal.skills.companionFilterEmpty") }}
      </p>

      <template v-else>
        <button
          v-for="row in visibleRows"
          :key="`${row.kind}:${row.path}`"
          type="button"
          role="treeitem"
          class="skill-tree-row"
          :class="[
            row.kind === 'dir' ? 'is-dir' : 'is-file',
            { active: row.kind === 'file' && selectedPath === row.path },
          ]"
          :style="{ '--depth': row.depth }"
          :aria-expanded="row.kind === 'dir' ? row.open : undefined"
          :aria-selected="row.kind === 'file' ? selectedPath === row.path : undefined"
          :disabled="row.kind === 'file' && !row.previewable"
          @click="onRowClick(row)"
        >
          <template v-if="row.kind === 'dir'">
            <AtlasIcon
              name="i-chevron"
              size="sm"
              class="tree-chevron"
              :class="{ open: row.open }"
            />
            <AtlasIcon name="i-folder" size="sm" class="tree-folder-ic" />
            <span class="tree-name" :title="row.path">{{ row.name }}</span>
            <span v-if="row.hasFlag" class="tree-flag-dot" aria-hidden="true" />
            <span class="tree-count tabular">{{ row.fileCount }}</span>
          </template>
          <template v-else>
            <span class="tree-file-indent" aria-hidden="true" />
            <FileTypeGlyph :filename="row.name" compact />
            <span class="tree-name" :title="row.path">{{ row.name }}</span>
            <span v-if="row.hasFlag" class="tree-flag-dot" aria-hidden="true" />
            <span v-if="row.size != null" class="tree-size tabular">
              {{ formatSkillFileSize(row.size) }}
            </span>
          </template>
        </button>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import { t } from "@/i18n";
import {
  type FlatSkillTreeRow,
  type SkillTreeFileInput,
  ancestorFolderPaths,
  buildSkillFileTree,
  filterSkillFileTree,
  flattenVisibleSkillTree,
  formatSkillFileSize,
} from "@/lib/skillFileTree";

const props = withDefaults(
  defineProps<{
    files: readonly SkillTreeFileInput[];
    selectedPath?: string | null;
    flaggedPaths?: ReadonlySet<string>;
    showSearch?: boolean;
    searchPlaceholder?: string;
    emptyText?: string;
    filterEmptyText?: string;
    /** Reset expanded folders and search when the inspected skill/request changes. */
    resetKey?: string | number | null;
  }>(),
  {
    selectedPath: null,
    flaggedPaths: undefined,
    showSearch: true,
    searchPlaceholder: "",
    emptyText: "",
    filterEmptyText: "",
    resetKey: null,
  },
);

const emit = defineEmits<{
  select: [path: string];
}>();

const query = ref("");
const expandedDirs = ref<Set<string>>(new Set());

const fullTree = computed(() => buildSkillFileTree(props.files, props.flaggedPaths));
const filteredTree = computed(() => filterSkillFileTree(fullTree.value, query.value));
const visibleRows = computed(() =>
  flattenVisibleSkillTree(filteredTree.value, expandedDirs.value, Boolean(query.value.trim())),
);

function revealPath(path: string | null | undefined) {
  const ancestors = ancestorFolderPaths(path);
  if (!ancestors.length) return;
  const next = new Set(expandedDirs.value);
  let changed = false;
  for (const dir of ancestors) {
    if (!next.has(dir)) {
      next.add(dir);
      changed = true;
    }
  }
  if (changed) expandedDirs.value = next;
}

function toggleDir(path: string) {
  const next = new Set(expandedDirs.value);
  if (next.has(path)) next.delete(path);
  else next.add(path);
  expandedDirs.value = next;
}

function onRowClick(row: FlatSkillTreeRow) {
  if (row.kind === "dir") {
    toggleDir(row.path);
    return;
  }
  if (!row.previewable) return;
  emit("select", row.path);
}

watch(
  () => props.resetKey,
  () => {
    query.value = "";
    expandedDirs.value = new Set();
  },
);

watch(
  () => props.selectedPath,
  (path) => {
    revealPath(path);
  },
);
</script>

<style scoped>
.skill-tree {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
}

.skill-tree-search {
  flex: none;
  margin: 8px 10px 4px;
  width: auto;
}

.skill-tree-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px 8px 10px;
}

.skill-tree-empty {
  margin: 20px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

.skill-tree-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-height: 30px;
  padding: 5px 8px 5px calc(8px + var(--depth, 0) * 14px);
  margin-bottom: 1px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  text-align: left;
  transition:
    background 120ms ease,
    color 120ms ease;
}

.skill-tree-row:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.skill-tree-row.is-dir {
  font-weight: 500;
  color: var(--ink);
}

.skill-tree-row.active {
  background: var(--blue-soft);
  color: var(--blue);
  font-weight: 550;
}

.skill-tree-row:disabled {
  opacity: 0.55;
  cursor: default;
}

.tree-chevron {
  flex: none;
  opacity: 0.55;
  transform: rotate(-90deg);
  transition: transform 150ms cubic-bezier(0.23, 1, 0.32, 1);
}

.tree-chevron.open {
  transform: rotate(0deg);
}

.tree-folder-ic {
  flex: none;
  color: var(--muted);
}

.tree-file-indent {
  width: 14px;
  flex: none;
}

.tree-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tree-flag-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warn);
  flex: none;
}

.tree-count,
.tree-size {
  flex: none;
  font-size: 11px;
  color: var(--muted);
}

.tree-count {
  padding: 0 5px;
  border-radius: 999px;
  background: var(--surface-2);
  line-height: 1.5;
}

.tabular {
  font-variant-numeric: tabular-nums;
}
</style>
