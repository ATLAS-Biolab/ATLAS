<script setup lang="ts">
import ChemEditorToolbarButton from "@/components/chem/ChemEditorToolbarButton.vue";
import { openBlankChemEditor } from "./actions";

withDefaults(
  defineProps<{
    disabled?: boolean;
  }>(),
  {
    disabled: false,
  },
);
</script>

<template>
  <ChemEditorToolbarButton :disabled="disabled" @open="openBlankChemEditor" />
</template>
