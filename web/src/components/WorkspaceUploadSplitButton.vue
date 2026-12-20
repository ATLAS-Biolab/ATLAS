<template>
  <div ref="rootRef" class="ws-split" :class="[`ws-split--${variant}`, { 'is-open': open }]">
    <button
      type="button"
      class="ws-split-main"
      :disabled="disabled"
      :title="labelText"
      @click="onPrimaryClick"
    >
      <AtlasIcon name="i-upload" size="sm" />
      <span>{{ labelText }}</span>
    </button>
    <button
      type="button"
      class="ws-split-caret"
      :title="t('files.moreActions')"
      :aria-label="t('files.moreActions')"
      aria-haspopup="menu"
      :aria-expanded="open"
      @click.stop="toggleMenu"
      @keydown.esc.prevent="closeMenu"
    >
      <AtlasIcon name="i-chevron" size="sm" class="ws-split-chevron" :class="{ open }" />
    </button>

    <Teleport to="body">
      <div
        v-if="open"
        ref="menuEl"
        class="ws-split-menu"
        :style="menuStyle"
        @pointerdown.stop
      >
        <AtlasMenu :items="menuItems" @select="onSelect" />
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import { t } from "@/i18n";

const props = withDefaults(
  defineProps<{
    label?: string;
    disabled?: boolean;
    variant?: "primary" | "compact";
  }>(),
  {
    label: "",
    disabled: false,
    variant: "primary",
  },
);

const emit = defineEmits<{
  upload: [];
  "create-folder": [];
}>();

const rootRef = ref<HTMLElement | null>(null);
const menuEl = ref<HTMLElement | null>(null);
const open = ref(false);
const menuPos = ref({ top: 0, right: 8, maxWidth: 220 });

const labelText = computed(() => props.label || t("chat.bench.uploadFile"));

const menuItems = computed<AtlasMenuItem[]>(() => [
  {
    id: "upload",
    label: t("files.uploadFiles"),
    icon: "i-upload",
    disabled: props.disabled,
  },
  {
    id: "new-folder",
    label: t("files.newFolder"),
    icon: "i-folder-plus",
  },
]);

const menuStyle = computed(() => ({
  top: `${menuPos.value.top}px`,
  right: `${menuPos.value.right}px`,
  maxWidth: `${menuPos.value.maxWidth}px`,
}));

function placeMenu() {
  const anchor = rootRef.value;
  if (!anchor) return;
  const rect = anchor.getBoundingClientRect();
  const margin = 8;
  const gap = 6;
  const estHeight = 92;
  const spaceBelow = window.innerHeight - rect.bottom - margin;
  const spaceAbove = rect.top - margin;
  const top =
    spaceBelow >= estHeight || spaceBelow >= spaceAbove
      ? Math.min(rect.bottom + gap, Math.max(margin, window.innerHeight - estHeight - margin))
      : Math.max(margin, rect.top - estHeight - gap);
  const right = Math.max(margin, Math.min(window.innerWidth - rect.right, window.innerWidth - 168));
  const maxWidth = Math.max(156, window.innerWidth - right - margin);
  menuPos.value = { top, right, maxWidth };
}

function closeMenu() {
  open.value = false;
}

function toggleMenu() {
  if (open.value) {
    closeMenu();
    return;
  }
  placeMenu();
  open.value = true;
}

function onPrimaryClick() {
  closeMenu();
  emit("upload");
}

function onSelect(id: string) {
  closeMenu();
  if (id === "upload") {
    emit("upload");
  } else if (id === "new-folder") {
    emit("create-folder");
  }
}

function onOutsidePointer(event: PointerEvent) {
  const target = event.target;
  if (!(target instanceof Node)) return;
  if (rootRef.value?.contains(target) || menuEl.value?.contains(target)) return;
  closeMenu();
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") closeMenu();
}

watch(open, (isOpen) => {
  if (isOpen) {
    window.addEventListener("pointerdown", onOutsidePointer, true);
    window.addEventListener("keydown", onKeydown);
    window.addEventListener("resize", placeMenu);
    window.addEventListener("scroll", closeMenu, true);
  } else {
    window.removeEventListener("pointerdown", onOutsidePointer, true);
    window.removeEventListener("keydown", onKeydown);
    window.removeEventListener("resize", placeMenu);
    window.removeEventListener("scroll", closeMenu, true);
  }
});

onUnmounted(() => {
  window.removeEventListener("pointerdown", onOutsidePointer, true);
  window.removeEventListener("keydown", onKeydown);
  window.removeEventListener("resize", placeMenu);
  window.removeEventListener("scroll", closeMenu, true);
});
</script>

<style scoped>
.ws-split {
  display: inline-flex;
  align-items: stretch;
  flex: none;
  box-sizing: border-box;
  height: 28px;
  border-radius: 999px;
  overflow: hidden;
  user-select: none;
}

.ws-split--primary {
  background: var(--blue, var(--atlas-accent));
  color: #fff;
  box-shadow: 0 1px 2px rgba(47, 91, 234, 0.16);
}

.ws-split--compact {
  height: 24px;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-sm);
  background: var(--atlas-surface);
  color: var(--atlas-fg-muted);
}

.ws-split-main,
.ws-split-caret {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
}

.ws-split-main {
  gap: 5px;
  padding: 0 8px 0 10px;
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
  white-space: nowrap;
}

.ws-split--compact .ws-split-main {
  gap: 4px;
  padding: 0 6px 0 8px;
  font-size: 0.78rem;
  font-weight: 500;
}

.ws-split-caret {
  width: 24px;
  padding: 0 2px 0 0;
}

.ws-split--compact .ws-split-caret {
  width: 20px;
}

.ws-split--primary .ws-split-caret {
  border-left: 1px solid rgba(255, 255, 255, 0.24);
}

.ws-split--compact .ws-split-caret {
  border-left: 1px solid var(--atlas-border);
}

.ws-split--primary .ws-split-main:hover:not(:disabled),
.ws-split--primary .ws-split-caret:hover:not(:disabled),
.ws-split--primary.is-open .ws-split-caret {
  background: var(--blue-press, var(--atlas-accent-hover));
}

.ws-split--compact .ws-split-main:hover:not(:disabled),
.ws-split--compact .ws-split-caret:hover:not(:disabled),
.ws-split--compact.is-open .ws-split-caret {
  background: var(--atlas-surface-hover);
  color: var(--atlas-fg);
}

.ws-split-main:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.ws-split-main:focus-visible,
.ws-split-caret:focus-visible {
  outline: 2px solid var(--blue, var(--atlas-accent));
  outline-offset: -2px;
}

.ws-split--primary :deep(.ico) {
  width: 14px;
  height: 14px;
  color: #fff;
}

.ws-split--compact :deep(.ico) {
  width: 13px;
  height: 13px;
  color: currentColor;
}

.ws-split-chevron {
  width: 13px !important;
  height: 13px !important;
  transition: transform 0.16s ease;
}

.ws-split-chevron.open {
  transform: rotate(180deg);
}
</style>

<style>
.ws-split-menu {
  position: fixed;
  z-index: 1300;
}

.ws-split-menu .atlas-menu {
  min-width: 156px;
  border-radius: 16px;
  padding: 5px;
}

.ws-split-menu .atlas-menu [role="menuitem"] {
  min-height: 32px;
  border-radius: 11px;
  padding: 5px 10px;
  font-size: 13px;
}
</style>
