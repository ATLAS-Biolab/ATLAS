<script setup lang="ts">
import { computed } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { isChemEditablePath } from "@/lib/chemEditor";

const props = withDefaults(
  defineProps<{
    path?: string | null;
    buttonClass?: string;
  }>(),
  {
    path: null,
    buttonClass: "",
  },
);

const emit = defineEmits<{
  edit: [path: string];
}>();

const visible = computed(() => Boolean(props.path) && isChemEditablePath(props.path));

function onClick() {
  if (props.path) emit("edit", props.path);
}
</script>

<template>
  <button
    v-if="visible"
    type="button"
    class="chem-edit-btn"
    :class="buttonClass"
    :title="t('preview.chemEditor.editFile')"
    :aria-label="t('preview.chemEditor.editFile')"
    data-testid="preview-edit-chem-btn"
    @click="onClick"
  >
    <AtlasIcon name="i-chem-draw" size="sm" class="chem-edit-ico" />
  </button>
</template>

<style scoped>
.chem-edit-btn {
  flex: none;
  display: inline-grid;
  place-items: center;
}

.chem-edit-ico {
  width: 16px;
  height: 16px;
  display: block;
}
</style>
