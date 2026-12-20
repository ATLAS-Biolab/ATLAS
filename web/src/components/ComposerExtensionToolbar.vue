<script setup lang="ts">
import { computed } from "vue";
import { getComposerToolbarItems } from "@/extensions/registry";

withDefaults(
  defineProps<{
    disabled?: boolean;
  }>(),
  { disabled: false },
);

const items = computed(() => getComposerToolbarItems());
</script>

<template>
  <component
    :is="item.component"
    v-for="item in items"
    :key="item.id"
    :disabled="disabled"
  />
</template>
