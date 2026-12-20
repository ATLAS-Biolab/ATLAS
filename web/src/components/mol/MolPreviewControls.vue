<script setup lang="ts">
import MolLeftPanelSwitch from "@/components/mol/MolLeftPanelSwitch.vue";
import MolOverlayStructuresControl from "@/components/mol/MolOverlayStructuresControl.vue";
import MolSequenceSwitch from "@/components/mol/MolSequenceSwitch.vue";

defineOptions({ inheritAttrs: false });

defineProps<{
  path?: string | null;
  projectId?: string | null;
  sessionId?: string | null;
}>();
</script>

<template>
  <MolOverlayStructuresControl :path="path" :project-id="projectId" :session-id="sessionId" />
  <MolSequenceSwitch :path="path" />
  <MolLeftPanelSwitch :path="path" />
</template>
