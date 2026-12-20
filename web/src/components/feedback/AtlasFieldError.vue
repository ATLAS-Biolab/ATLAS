<template>
  <p class="atlas-field-error" :data-visible="visible ? 'true' : 'false'">
    <slot>{{ message }}</slot>
  </p>
</template>

<script setup lang="ts">
import { computed } from "vue";

const props = defineProps<{
  message?: string;
}>();

const visible = computed(() => Boolean(props.message));
</script>
