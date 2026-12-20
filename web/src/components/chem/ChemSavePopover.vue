<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { t } from "@/i18n";

const props = withDefaults(
  defineProps<{
    open: boolean;
    filename: string;
    targetDirDisplay: string;
    sourceIs3d?: boolean;
    readOnlySource?: boolean;
    disabled?: boolean;
    busy?: boolean;
    error?: string;
  }>(),
  {
    sourceIs3d: false,
    readOnlySource: false,
    disabled: false,
    busy: false,
    error: "",
  },
);

const emit = defineEmits<{
  toggle: [];
  close: [];
  confirm: [];
  "update:filename": [value: string];
}>();

const wrapRef = ref<HTMLElement | null>(null);
const inputRef = ref<HTMLInputElement | null>(null);

function onGlobalPointerDown(event: PointerEvent): void {
  if (!props.open) return;
  const target = event.target as Node | null;
  if (target && wrapRef.value?.contains(target)) return;
  emit("close");
}

function onWindowBlur(): void {
  // Clicking back into the same-origin Ketcher iframe blurs the parent window.
  if (props.open) emit("close");
}

function onGlobalKeydown(event: KeyboardEvent): void {
  if (event.key === "Escape" && props.open) {
    event.preventDefault();
    emit("close");
  }
}

function onFilenameInput(event: Event): void {
  const target = event.target as HTMLInputElement | null;
  emit("update:filename", target?.value ?? "");
}

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) return;
    void nextTick(() => {
      const input = inputRef.value;
      if (!input) return;
      input.focus();
      const dot = input.value.lastIndexOf(".");
      input.setSelectionRange(0, dot > 0 ? dot : input.value.length);
    });
  },
);

onMounted(() => {
  window.addEventListener("pointerdown", onGlobalPointerDown);
  window.addEventListener("blur", onWindowBlur);
  window.addEventListener("keydown", onGlobalKeydown);
});

onUnmounted(() => {
  window.removeEventListener("pointerdown", onGlobalPointerDown);
  window.removeEventListener("blur", onWindowBlur);
  window.removeEventListener("keydown", onGlobalKeydown);
});
</script>

<template>
  <div ref="wrapRef" class="chem-save-wrap">
    <button
      type="button"
      class="chem-btn chem-btn--ghost"
      :class="{ 'chem-btn--active': open }"
      :disabled="disabled || busy"
      :title="t('preview.chemEditor.saveHint')"
      :aria-expanded="open"
      data-testid="chem-save-btn"
      @click="$emit('toggle')"
    >
      <span>{{ t("preview.chemEditor.save") }}</span>
    </button>

    <form
      v-if="open"
      class="chem-save-popover"
      data-testid="chem-save-popover"
      @submit.prevent="$emit('confirm')"
    >
      <label class="chem-save-label" for="chem-save-filename">
        {{ t("preview.chemEditor.filenameAria") }}
      </label>
      <input
        id="chem-save-filename"
        ref="inputRef"
        :value="filename"
        type="text"
        class="chem-filename"
        :disabled="busy"
        :placeholder="t('preview.chemEditor.filenamePlaceholder')"
        @input="onFilenameInput"
      />
      <p class="chem-save-dest" data-testid="chem-save-dest">
        {{
          sourceIs3d
            ? t("preview.chemEditor.save3dReadOnlyDir", { dir: targetDirDisplay })
            : readOnlySource
              ? t("preview.chemEditor.saveReadOnlyDir", { dir: targetDirDisplay })
              : t("preview.chemEditor.saveToDir", { dir: targetDirDisplay })
        }}
      </p>
      <p v-if="error" class="chem-save-err" role="alert">
        {{ error }}
      </p>
      <div class="chem-save-footer">
        <button
          type="button"
          class="chem-btn chem-btn--ghost"
          :disabled="busy"
          @click="$emit('close')"
        >
          {{ t("common.cancel") }}
        </button>
        <button
          type="submit"
          class="chem-btn chem-btn--primary"
          :disabled="busy"
          data-testid="chem-save-confirm"
        >
          {{ t("preview.chemEditor.saveConfirm") }}
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.chem-save-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.chem-save-popover {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 40;
  width: 276px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  border-radius: 10px;
  border: 1px solid var(--line, var(--atlas-border, #d1d5db));
  background: var(--surface, var(--atlas-surface, #fff));
  box-shadow: 0 10px 28px rgba(0, 0, 0, 0.18), 0 2px 6px rgba(0, 0, 0, 0.08);
  color: var(--ink, var(--atlas-fg, #111827));
}

.chem-save-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--ink, var(--atlas-fg, #111827));
}

.chem-filename {
  box-sizing: border-box;
  width: 100%;
  height: 30px;
  padding: 0 9px;
  border: 1px solid var(--line, var(--atlas-border, #d1d5db));
  border-radius: 7px;
  background: var(--bg, var(--atlas-bg, #fff));
  color: var(--ink, var(--atlas-fg, #111827));
  font-size: 12.5px;
  outline: none;
}

.chem-filename:focus {
  border-color: var(--blue, var(--atlas-accent, #2563eb));
}

.chem-save-dest {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.4;
  color: var(--muted, var(--atlas-fg-muted, #6b7280));
  word-break: break-all;
}

.chem-save-err {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.4;
  color: var(--danger, #dc2626);
}

.chem-save-footer {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 2px;
}

.chem-btn {
  height: 26px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  border: 1px solid transparent;
  transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease, opacity 0.15s ease;
}

.chem-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.chem-btn--ghost {
  background: transparent;
  border-color: var(--line, var(--atlas-border, #d1d5db));
  color: var(--ink, var(--atlas-fg, #111827));
}

.chem-btn--ghost:hover:not(:disabled),
.chem-btn--active {
  background: color-mix(in srgb, var(--ink, var(--atlas-fg, #111827)) 7%, transparent);
}

.chem-btn--primary {
  background: var(--blue, var(--atlas-accent, #2563eb));
  color: #fff;
}

.chem-btn--primary:hover:not(:disabled) {
  filter: brightness(1.06);
}
</style>
