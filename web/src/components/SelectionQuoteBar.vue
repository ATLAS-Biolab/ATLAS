<template>
  <Teleport to="body">
    <button
      type="button"
      class="selection-quote-bar"
      :style="{ top: `${top}px`, left: `${left}px` }"
      @mousedown.prevent
      @click="$emit('quote')"
    >
      <AtlasIcon name="i-quote" size="sm" />
      <span>{{ t("chat.composer.quote") }}</span>
    </button>
  </Teleport>
</template>

<script setup lang="ts">
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";

defineProps<{
  top: number;
  left: number;
}>();

defineEmits<{
  quote: [];
}>();
</script>

<style scoped>
.selection-quote-bar {
  position: fixed;
  z-index: 110;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  box-sizing: border-box;
  height: 28px;
  padding: 0 11px 0 9px;
  border-radius: 999px;
  border: 1px solid var(--blue);
  background: var(--blue);
  color: #fff;
  font-size: 12px;
  font-weight: 550;
  line-height: 1;
  box-shadow: 0 1px 2px rgba(47, 91, 234, 0.16);
  cursor: pointer;
  white-space: nowrap;
}
.selection-quote-bar:hover {
  background: var(--blue-press);
  border-color: var(--blue-press);
}
.selection-quote-bar :deep(.ico) {
  color: #fff;
  width: 14px;
  height: 14px;
}
</style>
