<script setup lang="ts">
import { computed } from "vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import { useMolPreviewPanel } from "@/composables/useMolPreviewPanel";
import { t } from "@/i18n";

const props = defineProps<{
  path?: string | null;
}>();

const pathRef = computed(() => props.path ?? null);
const { showLeftPanel, isMolPreview, setLeftPanel } = useMolPreviewPanel(pathRef);
</script>

<template>
  <AtlasSwitch
    v-if="isMolPreview"
    :model-value="showLeftPanel"
    :label="t('mol.structurePanel')"
    :title="showLeftPanel ? t('mol.hidePanel') : t('mol.showPanel')"
    @update:model-value="setLeftPanel"
  />
</template>
