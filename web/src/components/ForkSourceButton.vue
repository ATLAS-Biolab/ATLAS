<script setup lang="ts">
import { computed } from "vue";
import { t } from "@/i18n";
import type { SessionForkOrigin } from "@/types/session";

const props = defineProps<{
  origin?: SessionForkOrigin | null;
  unavailable?: boolean;
}>();

const emit = defineEmits<{ open: [] }>();

const label = computed(() =>
  t(props.unavailable ? "chat.fork.sourceUnavailable" : "chat.fork.fromSource"),
);

function openSource() {
  if (!props.unavailable) emit("open");
}
</script>

<template>
  <span
    v-if="origin"
    class="fork-source-link"
    :class="{ 'is-static': unavailable }"
    data-testid="fork-origin"
    :role="unavailable ? undefined : 'link'"
    :tabindex="unavailable ? undefined : 0"
    :style="{ textDecoration: unavailable ? 'none' : 'underline', textUnderlineOffset: '2px' }"
    @click="openSource"
    @keydown.enter.prevent="openSource"
  >{{ label }}</span>
</template>

<style scoped>
.fork-source-link {
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  text-underline-offset: 2px;
  cursor: pointer;
  white-space: nowrap;
}
.fork-source-link.is-static {
  cursor: default;
}
</style>
