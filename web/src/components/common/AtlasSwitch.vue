<script setup lang="ts">
import { t } from "@/i18n";
const props = withDefaults(
  defineProps<{
    modelValue: boolean;
    label?: string;
    title?: string;
    disabled?: boolean;
  }>(),
  {
    label: "",
    title: "",
    disabled: false,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: boolean];
}>();

function onClick() {
  if (props.disabled) return;
  emit("update:modelValue", !props.modelValue);
}
</script>

<template>
  <button
    type="button"
    class="atlas-switch"
    role="switch"
    :aria-checked="modelValue"
    :aria-label="label || title || t('common.toggle')"
    :title="title || label || undefined"
    :disabled="disabled"
    @click="onClick"
  >
    <span v-if="label" class="atlas-switch__label">{{ label }}</span>
    <span class="atlas-switch__track" aria-hidden="true">
      <span class="atlas-switch__thumb" />
    </span>
  </button>
</template>

<style scoped>
.atlas-switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 28px;
  padding: 0 2px;
  border: 0;
  border-radius: var(--r-sm, 6px);
  background: transparent;
  color: var(--muted, #6b7079);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  line-height: 1;
  white-space: nowrap;
}
.atlas-switch:hover:not(:disabled) {
  color: var(--ink, #0b0c0e);
}
.atlas-switch:disabled {
  opacity: 0.35;
  cursor: default;
}
.atlas-switch__label {
  font-weight: 550;
  letter-spacing: 0.01em;
}
.atlas-switch__track {
  position: relative;
  width: 32px;
  height: 18px;
  flex: none;
  border-radius: var(--r-pill, 999px);
  background: var(--surface-3, #e8eaef);
  transition: background 0.16s ease;
}
.atlas-switch[aria-checked="true"] .atlas-switch__track {
  background: var(--blue, #2f5bea);
}
.atlas-switch__thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: #fff;
  box-shadow: var(--shadow-xs, 0 1px 2px rgba(11, 12, 14, 0.12));
  transition: transform 0.16s ease;
}
.atlas-switch[aria-checked="true"] .atlas-switch__thumb {
  transform: translateX(14px);
}
</style>
