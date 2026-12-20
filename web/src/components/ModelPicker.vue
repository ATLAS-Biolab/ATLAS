<template>
  <div class="picker" :class="variant === 'composer' ? 'in-composer' : variant">
    <button
      ref="triggerRef"
      type="button"
      class="picker-trigger"
      :class="{ open }"
      :aria-expanded="open"
      aria-haspopup="dialog"
      :title="triggerTitle"
      @click="toggle"
    >
      <span class="picker-trigger-content">
        <span class="picker-name">{{ triggerLabel }}</span>
        <span v-if="isPersonalSelected" class="personal-label">{{ personalBadge(selectedModel) }}</span>
      </span>
      <AtlasIcon name="i-chevron" size="sm" class="picker-chev" />
    </button>
    <Teleport to="body">
      <div
        v-if="open"
        ref="menuRef"
        class="model-picker-menu"
        :class="`pane-${pane}`"
        :style="menuStyle"
        role="dialog"
        :aria-label="t('chat.model.pickerLabel')"
      >
        <template v-if="pane === 'settings'">
          <button type="button" class="setting-row" @click="openPane('models')">
            <span class="setting-label">{{ t("chat.model.field") }}</span>
            <span class="setting-value">
              <span class="picker-name" :title="selectedDisplayName">{{ selectedDisplayName }}</span>
              <span v-if="isPersonalSelected" class="personal-label">{{ personalBadge(selectedModel) }}</span>
              <AtlasIcon name="i-chevron-r" size="sm" />
            </span>
          </button>
          <button
            v-if="showThinkingControls && activeEfforts.length"
            type="button"
            class="setting-row"
            :class="{ disabled: !thinkingOn }"
            :disabled="!thinkingOn"
            @click="openPane('effort')"
          >
            <span class="setting-label">{{ t("chat.model.effort") }}</span>
            <span class="setting-value">
              {{ thinkingOn ? effortLabel(currentEffort) : "—" }}
              <AtlasIcon name="i-chevron-r" size="sm" />
            </span>
          </button>
          <div v-if="showThinkingControls" class="setting-row setting-row--switch">
            <span class="setting-label">{{ t("chat.model.thinkingMode") }}</span>
            <AtlasSwitch :model-value="thinkingOn" @update:model-value="onToggleThinking" />
          </div>
        </template>
        <template v-else>
          <button type="button" class="pane-back" @click="openPane('settings')">
            <AtlasIcon name="i-chevron-r" size="sm" class="pane-back-ic" />
            <span>{{ pane === "models" ? t("chat.model.field") : t("chat.model.effort") }}</span>
          </button>
          <template v-if="pane === 'models'">
            <button
              type="button"
              class="model-row"
              :class="{ selected: llm.selection === 'auto' }"
              @click="chooseModel('auto')"
            >
              <span>{{ autoOptionLabel }}</span>
              <AtlasIcon v-if="llm.selection === 'auto'" name="i-check" size="sm" />
            </button>
            <p v-if="allModels.length" class="group-label">{{ t("chat.model.all") }}</p>
            <button
              v-for="model in allModels"
              :key="model.id"
              type="button"
              class="model-row"
              :class="{ selected: llm.selection === model.id }"
              @click="chooseModel(model.id)"
            >
              <span class="model-row-label">
                <span class="picker-name" :title="model.display_name">{{ model.display_name }}</span>
                <span v-if="model.credential_source === 'personal'" class="personal-label">
                  {{ personalBadge(model) }}
                </span>
              </span>
              <AtlasIcon v-if="llm.selection === model.id" name="i-check" size="sm" />
            </button>
          </template>
          <template v-else>
            <button
              v-for="effort in activeEfforts"
              :key="effort"
              type="button"
              class="model-row"
              :class="{ selected: currentEffort === effort }"
              @click="chooseEffort(effort)"
            >
              <span>{{ effortLabel(effort) }}</span>
              <AtlasIcon v-if="currentEffort === effort" name="i-check" size="sm" />
            </button>
          </template>
        </template>
      </div>
    </Teleport>
    <template v-if="variant === 'default'">
      <small v-if="!llm.hasCredentials" class="hint">
        {{ t("chat.model.noCredentials") }}
      </small>
      <small v-else-if="resolvedLabel" class="resolved">
        <span class="picker-name" :title="resolvedLabel">{{ resolvedLabel }}</span>
        <span v-if="isPersonalResolved" class="personal-label">{{ personalBadge(resolvedModel) }}</span>
      </small>
      <small v-if="routeReason" class="debug">{{ routeReason }}</small>
    </template>
    <small v-if="degradedLabel && variant !== 'composer'" class="hint" :title="degradedLabel">{{ degradedLabel }}</small>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import { t, tEnum } from "@/i18n";
import { useLlmStore } from "@/stores/llm";
import type { LlmChoicePatch } from "@/composables/useModelSelection";

const props = withDefaults(
  defineProps<{
    onSelect?: (selection: string) => void;
    onApply?: (patch: LlmChoicePatch) => void;
    variant?: "default" | "composer";
  }>(),
  { variant: "default" },
);

const llm = useLlmStore();
const open = ref(false);
const pane = ref<"settings" | "models" | "effort">("settings");
const triggerRef = ref<HTMLButtonElement | null>(null);
const menuRef = ref<HTMLElement | null>(null);
const menuStyle = ref<Record<string, string>>({});

const allModels = computed(() => llm.models);

const selectedModel = computed(() => llm.models.find((m) => m.id === llm.selection) || null);
const isPersonalSelected = computed(() => selectedModel.value?.credential_source === "personal");
const platformDefaultModel = computed(() => {
  const id = llm.platformDefaultSelection;
  if (!id || id === "auto") return null;
  return llm.models.find((m) => m.id === id) || null;
});
const autoOptionLabel = computed(() =>
  platformDefaultModel.value
    ? t("chat.model.autoWithDefault", { model: platformDefaultModel.value.display_name })
    : "Auto",
);

const selectedDisplayName = computed(() => {
  if (llm.selection === "auto") return "Auto";
  if (!selectedModel.value) {
    if (llm.selection.startsWith("personal:")) return t("chat.model.personalUnavailable");
    if (llm.loaded) return t("chat.model.unavailable");
  }
  return selectedModel.value?.display_name || llm.selection;
});

const showThinkingControls = computed(
  () => llm.selection !== "auto" && Boolean(selectedModel.value?.thinking_supported),
);

const activeEfforts = computed(() => selectedModel.value?.thinking_efforts || []);

const thinkingOn = computed(() => {
  if (!showThinkingControls.value || !selectedModel.value) return false;
  const pref = llm.thinking[selectedModel.value.id];
  if (pref) return pref.enabled;
  return selectedModel.value.thinking_default_enabled !== false;
});

const currentEffort = computed(() => {
  if (!selectedModel.value) return "";
  const pref = llm.thinking[selectedModel.value.id];
  return pref?.effort || selectedModel.value.thinking_default_effort || activeEfforts.value[0] || "";
});

const triggerLabel = computed(() => {
  if (!showThinkingControls.value || !thinkingOn.value || !currentEffort.value) {
    return selectedDisplayName.value;
  }
  return `${selectedDisplayName.value} ${effortLabel(currentEffort.value)}`;
});

const resolvedModel = computed(() => {
  const resolved = llm.lastResolved;
  if (!resolved) return selectedModel.value;
  const id = resolved.was_auto ? resolved.model_id : (resolved.selection_id ?? resolved.model_id);
  return llm.models.find((model) => model.id === id);
});
const isPersonalResolved = computed(() => resolvedModel.value?.credential_source === "personal");

const resolvedLabel = computed(() => {
  if (!llm.lastResolved) {
    return selectedDisplayName.value;
  }
  const name = resolvedModel.value?.display_name || llm.lastResolved.model_id;
  return llm.lastResolved.was_auto ? `Auto → ${name}` : name;
});

const degradedLabel = computed(() => {
  const notice = llm.degradedNotice;
  if (!notice) return "";
  const name = (id: string) => llm.models.find((m) => m.id === id)?.display_name || id;
  return t("chat.model.degraded", { from: name(notice.from), to: name(notice.to) });
});

function personalBadge(model?: { provider_id?: string; provider_label?: string } | null): string {
  if (model?.provider_id?.startsWith("custom-openai")) {
    return model.provider_label || t("chat.model.custom");
  }
  return t("chat.model.personal");
}

const triggerTitle = computed(() => {
  const base =
    llm.selection === "auto" && platformDefaultModel.value
      ? autoOptionLabel.value
      : triggerLabel.value;
  const label = isPersonalSelected.value
    ? `${base} · ${personalBadge(selectedModel.value)}`
    : base;
  return props.variant === "composer" && degradedLabel.value ? `${label}\n${degradedLabel.value}` : label;
});

const routeReason = computed(() => {
  const reason = llm.lastResolved?.route_reason;
  if (!reason) return "";
  return import.meta.env.DEV ? `route: ${reason}` : "";
});

function effortLabel(effort: string): string {
  return tEnum("chat.model.effortLevels", effort);
}

function apply(patch: LlmChoicePatch) {
  if (props.onApply) {
    props.onApply(patch);
    return;
  }
  if (patch.selection && props.onSelect) props.onSelect(patch.selection);
}

function chooseModel(selection: string) {
  apply({ selection });
  void openPane("settings");
}

function chooseEffort(effort: string) {
  apply({ thinkingEnabled: true, thinkingEffort: effort });
  void openPane("settings");
}

function onToggleThinking(enabled: boolean) {
  apply({
    thinkingEnabled: enabled,
    thinkingEffort: enabled ? currentEffort.value || null : currentEffort.value || null,
  });
  if (!enabled && pane.value === "effort") void openPane("settings");
}

async function openPane(next: "settings" | "models" | "effort") {
  pane.value = next;
  await nextTick();
  positionMenu();
}

function positionMenu() {
  const trigger = triggerRef.value;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  const gap = 8;
  const pad = 8;
  const width = Math.min(pane.value === "settings" ? 300 : 280, window.innerWidth - pad * 2);
  const left = Math.max(pad, Math.min(rect.left, window.innerWidth - width - pad));
  const spaceAbove = rect.top - gap - pad;
  const spaceBelow = window.innerHeight - rect.bottom - gap - pad;
  const openUp = spaceBelow < 220 && spaceAbove > spaceBelow;
  menuStyle.value = {
    position: "fixed",
    left: `${left}px`,
    width: `${width}px`,
    zIndex: "1200",
    ...(openUp
      ? { bottom: `${window.innerHeight - rect.top + gap}px`, top: "auto" }
      : { top: `${rect.bottom + gap}px`, bottom: "auto" }),
  };
}

async function toggle() {
  if (open.value) {
    close();
    return;
  }
  open.value = true;
  pane.value = "settings";
  await nextTick();
  positionMenu();
}

function close() {
  open.value = false;
  pane.value = "settings";
}

function onDocPointerDown(event: PointerEvent) {
  if (!open.value) return;
  const target = event.target as Node | null;
  if (triggerRef.value?.contains(target) || menuRef.value?.contains(target)) return;
  close();
}

function onKeydown(event: KeyboardEvent) {
  if (!open.value) return;
  if (event.key === "Escape") {
    event.preventDefault();
    if (pane.value !== "settings") {
      void openPane("settings");
      return;
    }
    close();
    triggerRef.value?.focus();
  }
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointerDown);
  document.addEventListener("keydown", onKeydown);
  window.addEventListener("resize", positionMenu);
});

onUnmounted(() => {
  document.removeEventListener("pointerdown", onDocPointerDown);
  document.removeEventListener("keydown", onKeydown);
  window.removeEventListener("resize", positionMenu);
});
</script>

<style scoped>
.personal-label {
  flex: none;
  padding-inline: 4px;
  border-radius: var(--r-pill);
  background: color-mix(in srgb, var(--blue) 23%, var(--surface-2));
  color: color-mix(in srgb, var(--blue) 45%, var(--ink));
  font-size: 11px;
  font-weight: 600;
  line-height: 14px;
  white-space: nowrap;
}
.picker {
  display: flex;
  gap: 0.75rem;
  align-items: center;
}
.picker.in-composer {
  position: relative;
  display: flex;
  align-items: center;
  height: auto;
  gap: 0;
  margin: 0;
  padding: 0;
  max-inline-size: 10rem;
  min-inline-size: 0;
}
.picker-trigger {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 14rem;
  min-height: 0;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
}
.picker.in-composer .picker-trigger {
  max-inline-size: 100%;
  min-inline-size: 0;
  padding: 5px 8px;
  border-radius: 999px;
  background: var(--surface-2, #f3f4f7);
  color: var(--ink, #0b0c0e);
}
.picker-trigger:hover,
.picker-trigger.open {
  color: var(--ink, #0b0c0e);
}
.picker-trigger-content,
.resolved {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
@container chat-composer (max-width: 13rem) {
  .picker.in-composer .picker-trigger {
    padding-inline: 3px;
  }
  .picker.in-composer .picker-trigger-content > .personal-label {
    display: none;
  }
}
.picker-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.picker-chev {
  flex: none;
  width: 12px;
  height: 12px;
  color: var(--muted);
  transition: transform 0.15s ease;
}
.picker-trigger.open .picker-chev {
  transform: rotate(180deg);
}
small {
  color: var(--atlas-fg-muted);
}
.hint {
  color: var(--atlas-warning);
  max-width: 16rem;
}
.resolved {
  font-size: 0.85rem;
}
.debug {
  color: var(--atlas-accent);
  font-family: var(--atlas-font-mono);
  font-size: 0.75rem;
}
</style>

<style>
.model-picker-menu {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  max-height: min(420px, calc(100vh - 24px));
  overflow: auto;
  padding: 6px;
  border: 1px solid var(--atlas-border, var(--line-2));
  border-radius: 16px;
  background: var(--atlas-surface, var(--bg));
  color: var(--atlas-fg, var(--ink));
  box-shadow: var(--atlas-shadow-md, 0 8px 24px rgba(15, 23, 42, 0.12));
}
.model-picker-menu .pane-back {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  margin: 0 0 2px;
  padding: 8px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--atlas-fg-muted, var(--muted));
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
}
.model-picker-menu .pane-back:hover {
  background: var(--atlas-surface-hover, var(--surface-2));
  color: var(--atlas-fg, var(--ink));
}
.model-picker-menu .pane-back-ic {
  transform: rotate(180deg);
}
.model-picker-menu .group-label {
  margin: 8px 8px 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--atlas-fg-muted, var(--muted));
}
.model-picker-menu .model-row,
.model-picker-menu .setting-row {
  box-sizing: border-box;
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.model-picker-menu .model-row:hover,
.model-picker-menu .setting-row:hover,
.model-picker-menu .setting-row.active {
  background: var(--atlas-surface-hover, var(--surface-2));
}
.model-picker-menu .model-row.selected {
  font-weight: 560;
}
.model-picker-menu .setting-row--switch {
  cursor: default;
}
.model-picker-menu .setting-row.disabled {
  opacity: 0.45;
  cursor: default;
}
.model-picker-menu .setting-label {
  flex: none;
  white-space: nowrap;
}
.model-picker-menu .setting-value,
.model-picker-menu .model-row-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
.model-picker-menu .setting-value {
  color: var(--atlas-fg-muted, var(--muted));
}
</style>
