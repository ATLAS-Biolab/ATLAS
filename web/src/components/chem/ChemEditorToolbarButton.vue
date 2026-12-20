<script setup lang="ts">
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";

withDefaults(
  defineProps<{
    disabled?: boolean;
  }>(),
  {
    disabled: false,
  },
);

defineEmits<{
  open: [];
}>();
</script>

<template>
  <button
    type="button"
    class="chem-composer-btn"
    :title="t('chat.composer.drawStructure')"
    :aria-label="t('chat.composer.drawStructure')"
    :disabled="disabled"
    data-testid="composer-chem-editor-btn"
    @click="$emit('open')"
  >
    <AtlasIcon name="i-chem-draw" class="chem-composer-ico" />
  </button>
</template>

<style scoped>
.chem-composer-btn {
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-2, var(--ink));
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.chem-composer-btn:hover:not(:disabled),
.chem-composer-btn:focus-visible:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.chem-composer-btn:active:not(:disabled) {
  background: var(--surface-3);
  color: var(--ink);
}

.chem-composer-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.chem-composer-ico {
  width: 20px;
  height: 20px;
  display: block;
}
</style>
