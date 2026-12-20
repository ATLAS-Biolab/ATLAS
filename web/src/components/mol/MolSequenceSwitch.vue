<script setup lang="ts">
import { computed } from "vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import { useMolPreviewPanel } from "@/composables/useMolPreviewPanel";
import { t } from "@/i18n";

const props = defineProps<{
  path?: string | null;
}>();

const pathRef = computed(() => props.path ?? null);
const { showSequence, isMolStructure, setSequence } = useMolPreviewPanel(pathRef);
</script>

<template>
  <AtlasSwitch
    v-if="isMolStructure"
    :model-value="showSequence"
    :label="t('mol.sequenceBar')"
    :title="showSequence ? t('mol.hideSequence') : t('mol.showSequence')"
    @update:model-value="setSequence"
  />
</template>
