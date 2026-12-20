<template>
  <Teleport to="body">
    <div
      v-if="visible"
      class="slash-menu"
      :style="floatStyle"
        @pointerdown.stop
      role="listbox"
      :aria-label="t('chat.slashMenu.label')"
    >
      <div v-if="loading" class="menu-state">{{ t("common.loading") }}</div>
      <div v-else-if="error" class="menu-state error">{{ error }}</div>
      <div v-else-if="!filtered.length" class="menu-state">{{ t("chat.slashMenu.noMatch") }}</div>
      <button
        v-for="(cmd, index) in filtered"
        :key="cmd.name"
        type="button"
        class="menu-item"
        :class="{ active: index === activeIndex }"
        role="option"
        :aria-selected="index === activeIndex"
        @mouseenter="activeIndex = index"
        @mousedown.prevent="choose(cmd)"
      >
        <span class="cmd-name">/{{ cmd.name }}</span>
        <span class="cmd-scope" :class="`scope-${cmd.scope}`">{{ cmd.scope }}</span>
        <span class="cmd-desc">{{ cmd.description }}</span>
      </button>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, ref, watch, type CSSProperties } from "vue";
import { apiFetch } from "@/api/client";
import type { ComposerMenuPosition } from "@/lib/composerMenuPosition";
import { t } from "@/i18n";

export interface SlashCommand {
  name: string;
  description: string;
  args_schema: Record<string, unknown> | null;
  scope: "query" | "session" | "ui";
  /** Filled when the parent executes a completed command (e.g. /model gpt-4). */
  invocationArgs?: string[];
}

const props = defineProps<{
  query: string;
  visible: boolean;
  position?: ComposerMenuPosition;
  /** When set, skip the registry fetch and show these rows (model / plan args). */
  items?: SlashCommand[] | null;
}>();

const emit = defineEmits<{
  select: [command: SlashCommand];
  close: [];
}>();

const commands = ref<SlashCommand[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const activeIndex = ref(0);
let loaded = false;

const floatStyle = computed<CSSProperties>(() => {
  if (!props.position) return {};
  const style: CSSProperties = {
    left: `${props.position.left}px`,
    width: `${props.position.width ?? 420}px`,
    maxHeight: `${props.position.maxHeight ?? 288}px`,
  };
  if (props.position.bottom != null) {
    style.bottom = `${props.position.bottom}px`;
  } else if (props.position.top != null) {
    style.top = `${props.position.top}px`;
  }
  return style;
});

const source = computed(() => props.items ?? commands.value);

const filtered = computed(() => {
  const needle = props.query.trim().toLowerCase();
  const list = source.value;
  if (!needle) return list;
  return [...list]
    .filter(
      (cmd) =>
        cmd.name.toLowerCase().includes(needle) ||
        cmd.description.toLowerCase().includes(needle),
    )
    .sort((a, b) => rankCommand(a, needle) - rankCommand(b, needle));
});

function rankCommand(cmd: SlashCommand, needle: string): number {
  const name = cmd.name.toLowerCase();
  if (name === needle) return 0;
  if (name.startsWith(needle)) return 1;
  if (name.includes(needle)) return 2;
  return 3;
}

async function fetchCommands(): Promise<void> {
  loading.value = true;
  error.value = null;
  try {
    const res = await apiFetch("/api/composer/slash-commands");
    if (!res.ok) {
      error.value = t("common.error.withStatus", {
        message: t("chat.slashMenu.loadFailed"),
        status: res.status,
      });
      commands.value = [];
      return;
    }
    const data = await res.json();
    commands.value = (data.items || []) as SlashCommand[];
    loaded = true;
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("chat.slashMenu.loadFailed");
    commands.value = [];
  } finally {
    loading.value = false;
  }
}

watch(
  () => [props.visible, props.items] as const,
  ([visible, items]) => {
    if (visible && !items && !loaded) void fetchCommands();
  },
  { immediate: true },
);

// Reset highlight when the filter changes, keeping index in bounds.
watch(filtered, (list) => {
  if (activeIndex.value >= list.length) activeIndex.value = 0;
});

function choose(cmd: SlashCommand): void {
  emit("select", cmd);
}

function onKeydown(event: KeyboardEvent): boolean {
  if (!props.visible) return false;
  const total = filtered.value.length;
  switch (event.key) {
    case "ArrowDown":
      event.preventDefault();
      if (total) activeIndex.value = (activeIndex.value + 1) % total;
      return true;
    case "ArrowUp":
      event.preventDefault();
      if (total) activeIndex.value = (activeIndex.value - 1 + total) % total;
      return true;
    case "Enter":
    case "Tab": {
      const cmd = filtered.value[activeIndex.value];
      if (cmd) {
        event.preventDefault();
        choose(cmd);
        return true;
      }
      return false;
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
.slash-menu {
  position: fixed;
  z-index: 1000;
  box-sizing: border-box;
  overflow-y: auto;
  padding: 0.3rem;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  background: var(--atlas-surface);
  box-shadow: var(--atlas-shadow-lg);
}

.menu-state {
  padding: 0.6rem 0.75rem;
  font-size: 0.82rem;
  color: var(--atlas-fg-muted);
}

.menu-state.error {
  color: var(--atlas-danger);
}

.menu-item {
  display: grid;
  grid-template-columns: auto auto;
  align-items: baseline;
  column-gap: 0.5rem;
  width: 100%;
  padding: 0.4rem 0.55rem;
  border: none;
  border-radius: var(--atlas-radius-sm);
  background: transparent;
  color: var(--atlas-fg);
  text-align: left;
  cursor: pointer;
}

.menu-item.active,
.menu-item:hover {
  background: var(--atlas-surface-hover);
}

.cmd-name {
  font-family: var(--atlas-font-mono);
  font-size: 0.85rem;
  font-weight: 600;
  color: var(--atlas-accent);
}

.cmd-scope {
  justify-self: end;
  font-size: 0.65rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  padding: 0.05rem 0.4rem;
  border-radius: var(--atlas-radius-full);
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-subtle);
}

.scope-ui {
  color: var(--atlas-accent);
  background: var(--atlas-accent-muted);
}
.scope-session {
  color: var(--atlas-warning);
  background: color-mix(in srgb, var(--atlas-warning) 14%, transparent);
}

.cmd-desc {
  grid-column: 1 / -1;
  font-size: 0.75rem;
  color: var(--atlas-fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
