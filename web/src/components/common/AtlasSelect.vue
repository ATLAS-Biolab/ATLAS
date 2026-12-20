<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, useAttrs, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";

defineOptions({ inheritAttrs: false });
const attrs = useAttrs();

export type AtlasSelectOption = {
  value: string;
  label: string;
  disabled?: boolean;
};

export type AtlasSelectGroup = {
  label: string;
  options: AtlasSelectOption[];
};

const props = withDefaults(
  defineProps<{
    modelValue: string | null;
    options?: AtlasSelectOption[];
    groups?: AtlasSelectGroup[];
    disabled?: boolean;
    placeholder?: string;
    size?: "sm" | "md";
    /** Extra class on the trigger (e.g. legacy `atlas-select` / `remember-select`). */
    triggerClass?: string;
    /**
     * Minimum floating-menu width in px. When the trigger is narrower (e.g. "Auto"),
     * the menu still stays readable instead of collapsing to the trigger width.
     */
    menuMinWidth?: number;
  }>(),
  {
    options: () => [],
    groups: () => [],
    disabled: false,
    placeholder: "",
    size: "md",
    triggerClass: "",
    menuMinWidth: 0,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: string];
  change: [value: string];
}>();

const open = ref(false);
const rootRef = ref<HTMLElement | null>(null);
const triggerRef = ref<HTMLButtonElement | null>(null);
const menuRef = ref<HTMLElement | null>(null);
const menuStyle = ref<Record<string, string>>({});
const activeIndex = ref(-1);

const flatOptions = computed((): AtlasSelectOption[] => {
  if (props.groups.length) {
    return props.groups.flatMap((g) => g.options);
  }
  return props.options;
});

const selectedLabel = computed(() => {
  const hit = flatOptions.value.find((o) => o.value === props.modelValue);
  return hit?.label || props.placeholder || t("common.select");
});

const hasValue = computed(() =>
  flatOptions.value.some((o) => o.value === props.modelValue),
);

function close() {
  open.value = false;
  activeIndex.value = -1;
}

function menuContentWidth(menu: HTMLElement): number {
  const prev = menu.style.width;
  menu.style.width = "max-content";
  menu.classList.add("is-measuring");
  const width = menu.offsetWidth;
  menu.classList.remove("is-measuring");
  menu.style.width = prev;
  return width;
}

function positionMenu() {
  const trigger = triggerRef.value;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  const gap = 4;
  const viewportPad = 8;
  const maxMenu = 280;
  const contentWidth = menuRef.value ? menuContentWidth(menuRef.value) : 0;
  const menuWidth = Math.min(
    Math.max(rect.width, props.menuMinWidth || 0, contentWidth),
    window.innerWidth - viewportPad * 2,
  );
  const spaceBelow = window.innerHeight - rect.bottom - gap - viewportPad;
  const spaceAbove = rect.top - gap - viewportPad;
  const openUp = spaceBelow < 160 && spaceAbove > spaceBelow;
  const maxHeight = Math.max(120, Math.min(maxMenu, openUp ? spaceAbove : spaceBelow));
  // Keep the trigger's left edge when the menu fits; otherwise grow left so a
  // narrow pill (e.g.「浅色」) can still show「跟随系统」inside the viewport.
  let left = rect.left;
  if (left + menuWidth > window.innerWidth - viewportPad) left = rect.right - menuWidth;
  left = Math.max(viewportPad, Math.min(left, window.innerWidth - menuWidth - viewportPad));
  menuStyle.value = {
    position: "fixed",
    left: `${left}px`,
    width: `${menuWidth}px`,
    maxHeight: `${maxHeight}px`,
    zIndex: "1200",
    ...(openUp
      ? { bottom: `${window.innerHeight - rect.top + gap}px`, top: "auto" }
      : { top: `${rect.bottom + gap}px`, bottom: "auto" }),
  };
}

async function toggle() {
  if (props.disabled) return;
  if (open.value) {
    close();
    return;
  }
  open.value = true;
  const idx = flatOptions.value.findIndex((o) => o.value === props.modelValue);
  activeIndex.value = idx >= 0 ? idx : 0;
  await nextTick();
  positionMenu();
}

function selectOption(option: AtlasSelectOption) {
  if (option.disabled) return;
  emit("update:modelValue", option.value);
  emit("change", option.value);
  close();
  triggerRef.value?.focus();
}

function onDocPointerDown(event: PointerEvent) {
  if (!open.value) return;
  const target = event.target as Node | null;
  if (rootRef.value?.contains(target) || menuRef.value?.contains(target)) return;
  close();
}

function onKeydown(event: KeyboardEvent) {
  if (!open.value) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter" || event.key === " ") {
      if (document.activeElement === triggerRef.value) {
        event.preventDefault();
        void toggle();
      }
    }
    return;
  }
  const enabled = flatOptions.value
    .map((opt, index) => ({ opt, index }))
    .filter((row) => !row.opt.disabled);
  if (!enabled.length) return;

  if (event.key === "Escape") {
    event.preventDefault();
    close();
    triggerRef.value?.focus();
    return;
  }
  if (event.key === "ArrowDown") {
    event.preventDefault();
    const cur = enabled.findIndex((row) => row.index === activeIndex.value);
    const next = enabled[(cur + 1) % enabled.length];
    activeIndex.value = next.index;
    return;
  }
  if (event.key === "ArrowUp") {
    event.preventDefault();
    const cur = enabled.findIndex((row) => row.index === activeIndex.value);
    const prev = enabled[(cur - 1 + enabled.length) % enabled.length];
    activeIndex.value = prev.index;
    return;
  }
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    const opt = flatOptions.value[activeIndex.value];
    if (opt) selectOption(opt);
  }
}

function onResize() {
  if (open.value) positionMenu();
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocPointerDown, true);
  window.addEventListener("keydown", onKeydown);
  window.addEventListener("resize", onResize);
  window.addEventListener("scroll", onResize, true);
});

onUnmounted(() => {
  document.removeEventListener("pointerdown", onDocPointerDown, true);
  window.removeEventListener("keydown", onKeydown);
  window.removeEventListener("resize", onResize);
  window.removeEventListener("scroll", onResize, true);
});

watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) close();
  },
);

function flatIndexInGroup(groupIndex: number, optionIndex: number): number {
  let n = 0;
  for (let i = 0; i < groupIndex; i++) n += props.groups[i]?.options.length || 0;
  return n + optionIndex;
}
</script>

<template>
  <div
    ref="rootRef"
    class="atlas-select-root"
    :class="[`size-${size}`, { open, disabled }]"
    :data-testid="attrs['data-testid'] as string | undefined"
  >
    <button
      ref="triggerRef"
      type="button"
      class="atlas-select-trigger"
      :class="triggerClass"
      :disabled="disabled"
      :aria-expanded="open"
      :aria-label="(attrs['aria-label'] as string | undefined) || undefined"
      aria-haspopup="listbox"
      @click="toggle"
    >
      <span class="atlas-select-value" :class="{ placeholder: !hasValue }">{{ selectedLabel }}</span>
      <AtlasIcon name="i-chevron" size="sm" class="atlas-select-chev" />
    </button>

    <Teleport to="body">
      <div
        v-if="open"
        ref="menuRef"
        class="atlas-select-menu"
        :style="menuStyle"
        role="listbox"
      >
        <template v-if="groups.length">
          <div v-for="(group, gi) in groups" :key="`g-${gi}-${group.label}`" class="atlas-select-group">
            <div v-if="group.label" class="atlas-select-group-label">{{ group.label }}</div>
            <button
              v-for="(option, oi) in group.options"
              :key="option.value"
              type="button"
              class="atlas-select-option"
              role="option"
              :aria-selected="option.value === modelValue"
              :class="{
                active: flatIndexInGroup(gi, oi) === activeIndex,
                selected: option.value === modelValue,
                disabled: option.disabled,
              }"
              :disabled="option.disabled"
              @mouseenter="activeIndex = flatIndexInGroup(gi, oi)"
              @click="selectOption(option)"
            >
              <span class="atlas-select-option-label">{{ option.label }}</span>
            </button>
          </div>
        </template>
        <template v-else>
          <button
            v-for="(option, index) in options"
            :key="option.value"
            type="button"
            class="atlas-select-option"
            role="option"
            :aria-selected="option.value === modelValue"
            :class="{
              active: index === activeIndex,
              selected: option.value === modelValue,
              disabled: option.disabled,
            }"
            :disabled="option.disabled"
            @mouseenter="activeIndex = index"
            @click="selectOption(option)"
          >
            <span class="atlas-select-option-label">{{ option.label }}</span>
          </button>
        </template>
        <p v-if="!flatOptions.length" class="atlas-select-empty">{{ t("common.noOptions") }}</p>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.atlas-select-root {
  position: relative;
  width: 100%;
  min-width: 0;
}
.atlas-select-trigger {
  box-sizing: border-box;
  width: 100%;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 38px;
  padding: 0 15px;
  border-radius: var(--atlas-radius-full, 999px);
  border: 1px solid transparent;
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg, var(--ink));
  font: inherit;
  font-size: 0.875rem;
  text-align: left;
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.size-sm .atlas-select-trigger {
  min-height: 2rem;
  padding: 0 12px;
  font-size: 0.8rem;
  border-radius: 999px;
}
.atlas-select-trigger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--atlas-bg-muted) 72%, var(--atlas-border));
}
.atlas-select-trigger:focus,
.atlas-select-trigger:focus-visible,
.atlas-select-root.open .atlas-select-trigger {
  outline: none;
  background: color-mix(in srgb, var(--atlas-fg) 4%, var(--atlas-bg-muted));
  border-color: color-mix(in srgb, var(--atlas-fg) 18%, transparent);
  box-shadow: none;
}
.atlas-select-trigger:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.atlas-select-value {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.atlas-select-value.placeholder {
  color: var(--atlas-fg-muted, var(--muted));
}
.atlas-select-chev {
  flex: none;
  color: var(--atlas-fg-muted, var(--muted));
  transition: transform 0.15s ease;
}
.atlas-select-root.open .atlas-select-chev {
  transform: rotate(180deg);
}
</style>

<!-- Menu is teleported; unscoped styles keyed by class name. -->
<style>
.atlas-select-menu.is-measuring,
.atlas-select-menu.is-measuring .atlas-select-option {
  width: max-content;
  max-width: none;
}
.atlas-select-menu.is-measuring .atlas-select-option-label {
  overflow: visible;
  text-overflow: clip;
}
.atlas-select-menu {
  box-sizing: border-box;
  overflow: auto;
  padding: 6px;
  border: 1px solid var(--atlas-border, var(--line-2));
  border-radius: var(--atlas-radius-sm, var(--r-sm, 8px));
  background: var(--atlas-surface, var(--bg));
  color: var(--atlas-fg, var(--ink));
  box-shadow: var(--atlas-shadow-md, 0 8px 24px rgba(15, 23, 42, 0.12));
}
.atlas-select-group + .atlas-select-group {
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px solid var(--atlas-border, var(--line));
}
.atlas-select-group-label {
  padding: 6px 10px 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--atlas-fg-muted, var(--muted));
  letter-spacing: 0.02em;
}
.atlas-select-option {
  box-sizing: border-box;
  width: 100%;
  display: flex;
  align-items: center;
  padding: 8px 12px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.atlas-select-option:hover,
.atlas-select-option.active {
  background: var(--atlas-surface-hover, var(--surface-2));
}
.atlas-select-option.selected {
  color: var(--atlas-accent, var(--blue-press));
  background: color-mix(in srgb, var(--atlas-accent, var(--blue)) 8%, transparent);
  font-weight: 560;
}
.atlas-select-option.disabled,
.atlas-select-option:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.atlas-select-option-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.atlas-select-empty {
  margin: 0;
  padding: 10px;
  font-size: 12px;
  color: var(--atlas-fg-muted, var(--muted));
  text-align: center;
}
</style>
