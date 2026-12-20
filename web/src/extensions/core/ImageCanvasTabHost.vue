<script setup lang="ts">
import { defineAsyncComponent } from "vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";

const ImageCanvasBoard = defineAsyncComponent({
  loader: () => import("@/components/imageCanvas/ImageCanvasBoard.vue"),
  delay: 0,
  loadingComponent: PreviewLoading,
});

defineProps<{
  projectId?: string | null;
  sessionId?: string | null;
  readonly?: boolean;
  toolbarTarget?: HTMLElement | null;
}>();
</script>

<template>
  <ImageCanvasBoard :project-id="projectId" :session-id="sessionId" />
</template>
