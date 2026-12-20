<script setup lang="ts">
import AtlasIcon from "@/components/common/AtlasIcon.vue";

export type AtlasMenuItem = {
  id: string;
  label: string;
  icon?: string;
  danger?: boolean;
  disabled?: boolean;
  /** Draw a divider above this item. */
  separator?: boolean;
};

defineProps<{
  items: AtlasMenuItem[];
}>();

const emit = defineEmits<{
  select: [id: string];
}>();
</script>

<template>
  <div class="atlas-menu" role="menu" @pointerdown.stop @click.stop>
    <template v-for="item in items" :key="item.id">
      <div v-if="item.separator" class="atlas-menu-sep" role="separator" />
      <button
        type="button"
        role="menuitem"
        :class="{ 'is-danger': item.danger }"
        :disabled="item.disabled"
        @click="emit('select', item.id)"
      >
        <AtlasIcon v-if="item.icon" :name="item.icon" size="sm" />
        {{ item.label }}
      </button>
    </template>
  </div>
</template>
