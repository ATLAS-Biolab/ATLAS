<script setup lang="ts">
import EditInChemEditorButton from "@/components/chem/EditInChemEditorButton.vue";
import { openChemWorkspaceFile } from "./actions";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    path?: string | null;
    projectId?: string | null;
    sessionId?: string | null;
    buttonClass?: string;
  }>(),
  {
    path: null,
    projectId: null,
    sessionId: null,
    buttonClass: "",
  },
);

function onEdit(path: string) {
  openChemWorkspaceFile(path, {
    projectId: props.projectId,
    sessionId: props.sessionId,
  });
}
</script>

<template>
  <EditInChemEditorButton
    :path="path"
    :button-class="buttonClass"
    @edit="onEdit"
  />
</template>
