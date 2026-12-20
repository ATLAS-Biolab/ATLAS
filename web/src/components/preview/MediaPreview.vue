<template>
  <div class="media-preview" :class="`media-preview-${kind}`">
    <video
      v-if="kind === 'video' && src"
      class="media-el"
      controls
      preload="metadata"
      :src="src"
    />
    <audio
      v-else-if="kind === 'audio' && src"
      class="media-el audio-el"
      controls
      preload="metadata"
      :src="src"
    />
  </div>
</template>

<script setup lang="ts">
defineProps<{
  kind: "video" | "audio";
  src: string | null;
}>();
</script>

<style scoped>
.media-preview {
  min-height: 0;
  height: 100%;
  display: grid;
  place-items: center;
  padding: 22px;
  overflow: auto;
}
.media-el {
  max-width: 100%;
  max-height: 100%;
  border-radius: var(--atlas-radius-md, 8px);
  background: #000;
}
.audio-el {
  width: min(100%, 480px);
  background: transparent;
}
</style>
