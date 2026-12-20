<script lang="ts">
export const FILLED_ICONS = new Set([
  "i-mcp",
  "i-file",
  "i-dots",
  "i-trash",
  "i-locale",
  "i-copy",
  "i-quote",
  "i-resource",
  "i-members",
  "i-link",
  "i-share",
  "i-share-upload",
  "i-review",
  "i-help",
  "i-compute-host",
  "i-cloud-drive",
  "i-pencil",
  "i-key",
  "i-arrow-left",
  "i-attach",
  "i-close-all",
  "i-expand-tree",
  "i-chat-lines",
  "i-paper-plane",
  "i-status-info",
  "i-status-success",
  "i-status-warning",
  "i-status-error",
]);
</script>

<script setup lang="ts">
defineProps<{
  name: string;
  size?: "xs" | "sm" | "md" | "lg";
}>();
</script>

<template>
  <svg
    class="ico"
    :class="[size && size !== 'md' ? size : '', FILLED_ICONS.has(name) ? 'fill' : '']"
    :data-icon="name"
    aria-hidden="true"
  >
    <use :href="`#${name}`" />
  </svg>
</template>
