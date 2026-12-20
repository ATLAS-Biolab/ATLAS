<script setup lang="ts">
import { computed } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { canInsertIntoComposer } from "@/composables/useComposerInsert";
import { addCanvasImage } from "@/composables/useImageCanvas";
import { t } from "@/i18n";
import { previewKindFromPath } from "@/lib/previewKind";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  path?: string | null;
  buttonClass?: string;
}>();

const visible = computed(
  () => Boolean(props.path) && previewKindFromPath(props.path) === "image" && canInsertIntoComposer(),
);

function putOnCanvas() {
  if (props.path) addCanvasImage(props.path);
}
</script>

<template>
  <button
    v-if="visible"
    type="button"
    class="image-to-canvas"
    :class="buttonClass"
    :title="t('preview.canvas.put')"
    :aria-label="t('preview.canvas.put')"
    @click="putOnCanvas"
  >
    <AtlasIcon name="i-pencil" size="sm" class="image-to-canvas-ico" />
  </button>
</template>

<style scoped>
.image-to-canvas {
  flex: none;
  display: inline-grid;
  place-items: center;
}
.image-to-canvas-ico {
  width: 16px;
  height: 16px;
  display: block;
}
</style>
