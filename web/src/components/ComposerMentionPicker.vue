<template>
  <Teleport to="body">
    <div
      v-if="visible"
      class="mention-picker"
      :style="floatStyle"
      @pointerdown.stop
      role="listbox"
      :aria-label="t('chat.mentionPicker.label')"
    >
      <div v-if="!hideFilters" class="picker-chrome">
        <div class="picker-toolbar">
          <div class="picker-filters" :aria-label="t('chat.mentionPicker.categoryFilter')">
            <button
              v-for="filter in categoryFilters"
              :key="filter.value"
              type="button"
              class="filter-chip"
              :class="{ active: categoryFilter === filter.value }"
              @click="categoryFilter = filter.value"
            >
              <AtlasIcon :name="filter.icon" size="sm" />
              {{ filter.label }}
            </button>
          </div>
        </div>
        <div class="picker-search">
          <AtlasSearch
            v-model="panelSearch"
            :placeholder="t('chat.mentionPicker.searchPlaceholder')"
            :aria-label="t('chat.mentionPicker.searchLabel')"
            @keydown="onSearchKeydown"
          />
        </div>
      </div>
      <div class="picker-body">
        <div v-if="loading" class="picker-state">{{ t("common.loading") }}</div>
        <div v-else-if="error" class="picker-state error">{{ error }}</div>
        <div v-else-if="!items.length" class="picker-state">{{ t("chat.mentionPicker.noMatch") }}</div>
        <div v-else-if="!filteredItems.length" class="picker-state">
          {{ t("chat.mentionPicker.noMatchInCategory") }}
        </div>
        <template v-else>
          <div v-for="group in groups" :key="group.kind" class="picker-group">
            <div v-if="showGroupHeaders" class="group-header">{{ group.title }}</div>
            <button
              v-for="item in group.items"
              :key="item.id"
              type="button"
              class="picker-item"
              :class="{ active: item.flatIndex === activeIndex }"
              role="option"
              :aria-selected="item.flatIndex === activeIndex"
              @mouseenter="activeIndex = item.flatIndex"
              @mousedown.prevent="choose(item)"
            >
              <span class="item-icon" aria-hidden="true">
                <AtlasIcon v-if="isWorkspaceDirectory(item)" name="i-folder" size="sm" />
                <FileTypeGlyph
                  v-else-if="item.kind === 'workspace_path'"
                  :filename="item.label || item.id"
                />
                <PluginPackIcon
                  v-else-if="item.icon_url"
                  :src="item.icon_url"
                  :fallback="mentionItemIcon(item)"
                  size="sm"
                />
                <AtlasIcon v-else :name="mentionItemIcon(item)" size="sm" />
              </span>
              <span class="item-body">
                <span class="item-label" :title="item.label">{{ item.label }}</span>
                <span v-if="item.subtitle" class="item-subtitle" :title="item.subtitle">{{
                  item.subtitle
                }}</span>
              </span>
              <span
                v-if="item.kind === 'resource' && item.scope_type"
                class="scope-tag"
                :class="`scope-${item.scope_type}`"
              >
                {{ scopeLabel(item.scope_type) }}
              </span>
              <span v-if="isWorkspaceDirectory(item)" class="item-enter" aria-hidden="true">
                <AtlasIcon name="i-chevron-r" size="sm" />
              </span>
              <span
                v-if="showHealth(item)"
                class="health-dot"
                :class="`health-${item.health_status}`"
                :title="item.health_status"
              />
            </button>
          </div>
        </template>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch, type CSSProperties } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import PluginPackIcon from "@/components/PluginPackIcon.vue";
import { apiFetch } from "@/api/client";
import type { ResourceKind } from "@/composables/useResourceCatalog";
import type {
  ComposerMention,
  MentionKind,
  MentionScopeType,
} from "@/composables/useComposerContext";
import type { ComposerMenuPosition } from "@/lib/composerMenuPosition";
import { cycleChoice } from "@/lib/cycleChoice";
import { resourceKindIcon } from "@/lib/resourceKindIcon";
import { isWorkspaceDirectory, mentionDiskOf, parentWorkspaceDir } from "@/lib/workspaceMention";
import { t } from "@/i18n";

type ProductCategory =
  | "all"
  | "workspace"
  | "data"
  | "skill"
  | "agent"
  | "team"
  | "connector"
  | "plugin"
  | "compute";

interface MentionSuggestItem {
  kind: MentionKind;
  id: string;
  label: string;
  slug?: string;
  subtitle?: string;
  description?: string;
  enabled?: boolean;
  scope_type?: MentionScopeType;
  origin?: "local" | "system";
  resource_kind?: ResourceKind;
  tags?: string[];
  capabilities?: string[];
  health_status?: "unknown" | "ok" | "degraded" | "error";
  is_dir?: boolean;
  icon_url?: string;
}

interface FlatItem extends MentionSuggestItem {
  flatIndex: number;
  subtitle?: string;
}

const props = defineProps<{
  query: string;
  visible: boolean;
  position?: ComposerMenuPosition;
  projectId?: string | null;
  sessionId?: string | null;
  /** Slash-arg mode: only this resource_kind (or agent_profile). */
  lockResourceKind?: ResourceKind | "agent_profile" | null;
  hideFilters?: boolean;
}>();

const emit = defineEmits<{
  select: [mention: ComposerMention];
  close: [];
}>();

const items = ref<MentionSuggestItem[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const activeIndex = ref(0);
const categoryFilter = ref<ProductCategory>("all");
const panelSearch = ref("");
const workspaceDir = ref<string | null>(null);
const PARENT_ITEM_ID = "__workspace_parent__";

const requestQuery = computed(() =>
  props.hideFilters ? props.query : panelSearch.value.trim() || props.query,
);

/** 芯片行暂不展示；对应资源仍可在「全部」中按分组看到。 */
const HIDDEN_CATEGORY_CHIPS = new Set<ProductCategory>(["connector", "team", "compute"]);
const GROUP_ORDER: ProductCategory[] = [
  "workspace",
  "data",
  "skill",
  "agent",
  "plugin",
  "connector",
  "team",
  "compute",
];

function categoryMeta(): Array<{ value: ProductCategory; label: string; icon: string }> {
  return [
    { value: "all", label: t("common.all"), icon: "i-grid" },
    { value: "workspace", label: t("chat.mentionPicker.categoryWorkspace"), icon: "i-drive" },
    { value: "data", label: t("files.personalData"), icon: "i-cloud-drive" },
    { value: "skill", label: "Skill", icon: "i-skill" },
    { value: "agent", label: "Agent", icon: "i-bot" },
    { value: "plugin", label: t("chat.mentionPicker.categoryPlugin"), icon: "i-mcp" },
    { value: "connector", label: "Connector", icon: "i-layers" },
    { value: "team", label: "Team", icon: "i-users" },
    { value: "compute", label: "Compute", icon: "i-cpu" },
  ];
}

const categoryFilters = computed(() =>
  categoryMeta().filter((filter) => !HIDDEN_CATEGORY_CHIPS.has(filter.value)),
);

const floatStyle = computed<CSSProperties>(() => {
  if (!props.position) return {};
  const style: CSSProperties = {
    left: `${props.position.left}px`,
    width: `${props.position.width ?? 420}px`,
    maxHeight: `${props.position.maxHeight ?? 420}px`,
  };
  if (props.position.bottom != null) {
    style.bottom = `${props.position.bottom}px`;
  } else if (props.position.top != null) {
    style.top = `${props.position.top}px`;
  }
  return style;
});

function matchesSearch(item: MentionSuggestItem, needle: string): boolean {
  if (!needle) return true;
  const haystack = [
    item.label,
    item.slug,
    item.description,
    item.subtitle,
    item.resource_kind,
    ...(item.tags ?? []),
    ...(item.capabilities ?? []),
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle.toLowerCase());
}

const filteredItems = computed(() => {
  const needle = props.hideFilters ? props.query.trim() : panelSearch.value.trim();
  const rows = items.value.filter((item) => {
    if (props.lockResourceKind) {
      if (props.lockResourceKind === "agent_profile") {
        if (item.kind !== "agent_profile" && item.resource_kind !== "agent_profile") {
          return false;
        }
      } else if (item.resource_kind !== props.lockResourceKind) {
        return false;
      }
    }
    if (!matchesSearch(item, needle)) return false;
    if (
      !props.hideFilters &&
      categoryFilter.value !== "all" &&
      productCategory(item) !== categoryFilter.value
    ) {
      return false;
    }
    return true;
  });
  if (workspaceDir.value) {
    rows.unshift({
      kind: "workspace_path",
      id: PARENT_ITEM_ID,
      label: "..",
      subtitle: t("chat.mentionPicker.parentDir"),
      is_dir: true,
    });
  }
  return rows;
});

// Flatten into display order with a stable per-item index for keyboard nav.
const flatItems = computed<FlatItem[]>(() => {
  const flat: FlatItem[] = [];
  let idx = 0;
  for (const category of GROUP_ORDER) {
    for (const item of filteredItems.value.filter((i) => productCategory(i) === category)) {
      flat.push({ ...item, subtitle: item.subtitle ?? item.description, flatIndex: idx });
      idx += 1;
    }
  }
  return flat;
});

const groups = computed(() => {
  const meta = new Map(categoryMeta().map((item) => [item.value, item]));
  return GROUP_ORDER.map((value) => {
    const info = meta.get(value);
    return {
      kind: value,
      title: info?.label ?? value,
      items: flatItems.value.filter((item) => productCategory(item) === value),
    };
  }).filter((group) => group.items.length > 0);
});

const showGroupHeaders = computed(
  () => !props.hideFilters && (categoryFilter.value === "all" || groups.value.length > 1),
);

const visibleCategories = computed(() => categoryFilters.value.map((filter) => filter.value));

function cycleCategory(delta: number): void {
  categoryFilter.value = cycleChoice(visibleCategories.value, categoryFilter.value, delta);
}

function scrollActiveIntoView(): void {
  void nextTick(() => {
    document
      .querySelector<HTMLElement>(".mention-picker .picker-item.active")
      ?.scrollIntoView({ block: "nearest" });
  });
}

function mentionItemIcon(item: MentionSuggestItem): string {
  if (item.kind === "agent_profile") return resourceKindIcon("agent_profile");
  return resourceKindIcon(item.resource_kind);
}

function productCategory(item: MentionSuggestItem): ProductCategory {
  if (item.kind === "workspace_path") {
    if (item.id === PARENT_ITEM_ID) {
      return mentionDiskOf(workspaceDir.value) === "data" ? "data" : "workspace";
    }
    return mentionDiskOf(item.id) === "data" ? "data" : "workspace";
  }
  if (item.kind === "agent_profile") return "agent";
  switch (item.resource_kind) {
    case "skill":
      return "skill";
    case "agent_profile":
      return "agent";
    case "team_profile":
      return "team";
    case "plugin":
      return "plugin";
    case "mcp_server":
    case "http_api":
    case "database":
      return "connector";
    case "cloud_service":
    case "software_package":
    case "compute_host":
      return "compute";
    case "workspace_path":
      return "workspace";
    default:
      return item.kind === "resource" ? "connector" : "workspace";
  }
}

function scopeLabel(scope: MentionScopeType): string {
  return scope === "public" ? t("resources.scopePublic") : t("resources.scopePrivate");
}

function showHealth(item: MentionSuggestItem): boolean {
  return (
    item.kind === "resource" &&
    item.resource_kind !== "skill" &&
    item.health_status !== undefined &&
    item.health_status !== "unknown"
  );
}

let requestSeq = 0;

async function fetchSuggestions(q: string): Promise<void> {
  const seq = ++requestSeq;
  if (!items.value.length) loading.value = true;
  error.value = null;
  try {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (props.projectId) params.set("project_id", props.projectId);
    else if (props.sessionId) params.set("session_id", props.sessionId);
    if (props.lockResourceKind === "agent_profile") {
      params.set("kinds", "agent_profile");
    } else if (props.lockResourceKind) {
      params.set("resource_kinds", props.lockResourceKind);
    }
    const browse =
      workspaceDir.value || (categoryFilter.value === "data" ? "/data" : "");
    if (browse) {
      params.set("workspace_dir", browse);
      params.set("kinds", "workspace_path");
    }
    params.set("limit", "200");
    const res = await apiFetch(`/api/composer/mentions/suggest?${params.toString()}`);
    if (seq !== requestSeq) return; // stale response, discard
    if (!res.ok) {
      error.value = t("common.error.withStatus", {
        message: t("chat.mentionPicker.loadFailed"),
        status: res.status,
      });
      items.value = [];
      return;
    }
    const data = await res.json();
    items.value = (data.items || []) as MentionSuggestItem[];
    activeIndex.value = 0;
  } catch (exc) {
    if (seq !== requestSeq) return;
    error.value = exc instanceof Error ? exc.message : t("chat.mentionPicker.loadFailed");
    items.value = [];
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}

let debounceTimer: ReturnType<typeof setTimeout> | undefined;

watch(
  () =>
    [
      props.visible,
      requestQuery.value,
      props.projectId,
      props.sessionId,
      props.lockResourceKind,
      workspaceDir.value,
      categoryFilter.value,
    ] as const,
  ([visible, query]) => {
    if (!visible) return;
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => void fetchSuggestions(query), 120);
  },
  { immediate: true },
);

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      panelSearch.value = "";
      workspaceDir.value = null;
    }
  },
);

watch(categoryFilter, (category) => {
  const disk = mentionDiskOf(workspaceDir.value);
  if (category !== "workspace" && category !== "data") workspaceDir.value = null;
  else if (disk === "data" && category !== "data") workspaceDir.value = null;
  else if (disk === "workspace" && category !== "workspace") workspaceDir.value = null;
});

watch([categoryFilter, panelSearch], () => {
  activeIndex.value = 0;
  scrollActiveIntoView();
});

function onSearchKeydown(event: KeyboardEvent): void {
  if (["ArrowDown", "ArrowUp", "Enter", "Tab", "Escape"].includes(event.key)) {
    onKeydown(event);
    return;
  }
  event.stopPropagation();
}

function choose(item: FlatItem): void {
  if (item.id === PARENT_ITEM_ID) {
    const root = mentionDiskOf(workspaceDir.value) === "data" ? "/data" : "/workspace";
    workspaceDir.value = parentWorkspaceDir(workspaceDir.value, root);
    return;
  }
  if (isWorkspaceDirectory(item)) {
    workspaceDir.value = item.id;
    categoryFilter.value = mentionDiskOf(item.id) === "data" ? "data" : "workspace";
    return;
  }
  const mention: ComposerMention = {
    kind: item.kind,
    id: item.id,
    label: item.label,
  };
  if (item.slug) mention.slug = item.slug;
  if (item.scope_type) mention.scope_type = item.scope_type;
  if (item.origin) mention.origin = item.origin;
  if (item.resource_kind) mention.resource_kind = item.resource_kind;
  if (item.icon_url) mention.icon_url = item.icon_url;
  if (item.resource_kind === "mcp_server" || item.resource_kind === "plugin") {
    mention.intent = "invoke";
  }
  emit("select", mention);
}

// Keyboard navigation driven by the parent composer via exposed handler.
function onKeydown(event: KeyboardEvent): boolean {
  if (!props.visible) return false;
  const total = flatItems.value.length;
  switch (event.key) {
    case "ArrowDown":
      event.preventDefault();
      if (total) activeIndex.value = (activeIndex.value + 1) % total;
      scrollActiveIntoView();
      return true;
    case "ArrowUp":
      event.preventDefault();
      if (total) activeIndex.value = (activeIndex.value - 1 + total) % total;
      scrollActiveIntoView();
      return true;
    case "ArrowRight":
      if (props.hideFilters) return false;
      event.preventDefault();
      cycleCategory(1);
      return true;
    case "ArrowLeft":
      if (props.hideFilters) return false;
      event.preventDefault();
      cycleCategory(-1);
      return true;
    case "Enter":
    case "Tab": {
      event.preventDefault();
      const item = flatItems.value[activeIndex.value];
      if (item) choose(item);
      return true;
    }
    case "Escape":
      event.preventDefault();
      emit("close");
      return true;
    default:
      return false;
  }
}

defineExpose({ onKeydown });
</script>

<style scoped>
.mention-picker {
  position: fixed;
  z-index: 1000;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  min-height: 0;
  overflow: hidden;
  padding: 0.3rem;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  background: var(--atlas-surface);
  box-shadow: var(--atlas-shadow-lg);
}

.picker-chrome {
  flex: none;
}

.picker-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
}

.picker-search {
  display: block;
  padding: 0.2rem 0.35rem 0.35rem;
  background: var(--atlas-surface);
}

.picker-state {
  padding: 0.6rem 0.75rem;
  font-size: 0.82rem;
  color: var(--atlas-fg-muted);
}

.picker-state.error {
  color: var(--atlas-danger);
}

.picker-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.4rem 0.65rem;
  padding: 0.35rem 0.4rem 0.1rem;
}

.picker-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  flex: 1 1 14rem;
  min-width: 0;
}

.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.28rem;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-full);
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-muted);
  font-size: 0.72rem;
  font-weight: 600;
  padding: 0.18rem 0.55rem;
  white-space: nowrap;
  cursor: pointer;
}

.filter-chip :deep(.ico) {
  width: 0.85rem;
  height: 0.85rem;
}

.filter-chip.active {
  border-color: color-mix(in srgb, var(--atlas-accent) 45%, var(--atlas-border));
  background: var(--atlas-accent-muted);
  color: var(--atlas-accent);
}

.picker-group + .picker-group {
  margin-top: 0.25rem;
}

.group-header {
  padding: 0.35rem 0.55rem 0.2rem;
  font-size: 0.72rem;
  font-weight: 700;
  color: var(--atlas-fg);
}

.picker-item {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  width: 100%;
  padding: 0.28rem 0.5rem;
  border: none;
  border-radius: var(--atlas-radius-sm);
  background: transparent;
  color: var(--atlas-fg);
  text-align: left;
  cursor: pointer;
}

.picker-item.active,
.picker-item:hover {
  background: var(--atlas-surface-hover);
}

.item-icon {
  flex-shrink: 0;
  width: 1.35rem;
  height: 1.35rem;
  display: grid;
  place-items: center;
  color: var(--atlas-fg-muted);
}

.item-icon :deep(.ico) {
  width: 1.05rem;
  height: 1.05rem;
}

.item-body {
  display: flex;
  flex-direction: row;
  align-items: baseline;
  gap: 0.5rem;
  min-width: 0;
  flex: 1;
}

.item-label {
  flex: none;
  max-width: 46%;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--atlas-fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.item-subtitle {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 0.7rem;
  font-weight: 400;
  color: var(--atlas-fg-subtle);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.health-dot {
  flex-shrink: 0;
  width: 0.55rem;
  height: 0.55rem;
  border-radius: 50%;
  background: currentColor;
}

.item-enter {
  flex-shrink: 0;
  display: grid;
  place-items: center;
  color: var(--atlas-fg-subtle);
}

.item-enter :deep(.ico) {
  width: 0.85rem;
  height: 0.85rem;
}

.scope-tag {
  flex-shrink: 0;
  border-radius: var(--atlas-radius-full);
  padding: 0.08rem 0.38rem;
  font-size: 0.6rem;
  font-weight: 700;
  border: 1px solid var(--atlas-border);
  color: var(--atlas-fg-subtle);
  background: var(--atlas-bg-muted);
}

.scope-public {
  color: var(--atlas-accent);
  background: var(--atlas-accent-muted);
  border-color: color-mix(in srgb, var(--atlas-accent) 35%, var(--atlas-border));
}

.scope-user {
  color: var(--atlas-success);
  background: color-mix(in srgb, var(--atlas-success) 10%, transparent);
  border-color: color-mix(in srgb, var(--atlas-success) 30%, var(--atlas-border));
}

.scope-project {
  color: var(--atlas-warning);
  background: color-mix(in srgb, var(--atlas-warning) 10%, transparent);
  border-color: color-mix(in srgb, var(--atlas-warning) 30%, var(--atlas-border));
}

.health-unknown {
  color: var(--atlas-fg-subtle);
}
.health-ok {
  color: var(--atlas-success);
}
.health-degraded {
  color: var(--atlas-warning);
}
.health-error {
  color: var(--atlas-danger);
}
</style>
