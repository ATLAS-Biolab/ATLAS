<template>
  <div v-if="safeSvg" ref="innerEl" class="chat-svg" role="img" v-html="safeSvg" />
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { sanitizeChatSvg } from "@/lib/chatUiSvg";
import { downloadSvg, safeDownloadName } from "@/lib/downloadSvg";

const props = defineProps<{
  payload: Record<string, unknown>;
  filename?: string;
}>();

const innerEl = ref<HTMLElement | null>(null);
const title = computed(() => {
  const value = props.payload.title;
  return typeof value === "string" ? value : "";
});
const safeSvg = computed(() => sanitizeChatSvg(String(props.payload.svg || "")));

function download() {
  const live = innerEl.value?.querySelector("svg") ?? innerEl.value;
  const markup = live instanceof SVGSVGElement ? live.outerHTML : safeSvg.value;
  downloadSvg(markup, safeDownloadName(props.filename || title.value, "diagram", "svg"));
}

defineExpose({ download });
</script>

<style scoped>
.chat-svg {
  width: 100%;
  overflow: hidden;
  background: transparent;
}
.chat-svg :deep(svg) {
  display: block;
  width: 100%;
  height: auto;
  max-width: 680px;
  background: transparent;
}
</style>
